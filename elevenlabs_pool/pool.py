from __future__ import annotations

import copy
import json
import os
import queue
import secrets
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

from . import auth
from . import browser
from .auth import AuthError, UpstreamError
from .browser import LoginError
from .constants import (
    API_HOSTS,
    AVAILABLE_MODELS,
    DEFAULT_ENDPOINTS,
    DEFAULT_MODEL,
    DEFAULT_OUTPUT_FORMAT,
    DIALOGUE_FALLBACK_PATH,
    DIALOGUE_PATH,
    FALLBACK_VOICES,
    LANGUAGE_OPTIONS,
    MODEL_CATALOG,
    OUTPUT_FORMATS,
    OUTPUT_FORMAT_MAP,
    SUBSCRIPTION_PATH,
    TTS_PATH_TEMPLATE,
    VOICES_PATH,
    WEB_ONLY_MODELS,
    WEB_PREFERRED_MODELS,
)


class PoolError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        code: str = "pool_error",
        detail: Any = None,
        account_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.account_id = account_id


class LoginRequired(PoolError):
    def __init__(self, message: str, *, account_id: str | None = None) -> None:
        super().__init__(
            message,
            status_code=409,
            code="login_required",
            account_id=account_id,
        )


def _now() -> float:
    return time.time()


def _fmt_time(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _parse_accounts_text(text: str) -> list[tuple[str, str]]:
    """Parse the common account-list shapes.

    Supported: ``email----password``, ``email<TAB>password``, ``email,password``
    and ``email:password``.  Blank lines and ``#`` comments are ignored.
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        email = ""
        password = ""
        if "----" in line:
            email, password = line.split("----", 1)
        elif "\t" in line:
            email, password = line.split("\t", 1)
        elif "," in line:
            email, password = line.split(",", 1)
        elif ":" in line:
            email, password = line.split(":", 1)
        email = email.strip()
        password = password.strip()
        if not email or "@" not in email or " " in email or not password:
            continue
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append((email, password))
    return out


def _default_account(email: str, password: str, label: str) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex[:10],
        "label": label,
        "email": email,
        "password": password,
        "refresh_token": "",
        "id_token": "",
        "token_expires_at": 0.0,
        "status": "needs_login",
        "tier": "",
        "character_count": 0,
        "character_limit": 0,
        "reset_at": 0,
        "last_error": "",
        "last_login_at": 0.0,
        "last_login_attempt_at": 0.0,
        "last_generation_at": 0.0,
        "last_token_refresh_at": 0.0,
        "last_credit_at": 0.0,
        "cooldown_until": 0.0,
        "created_at": _now(),
    }


class AccountPool:
    def __init__(
        self,
        data_dir: str | os.PathLike[str],
        accounts_file: str | os.PathLike[str] | None = None,
        *,
        start_workers: bool = True,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.audio_dir = self.data_dir / "audio"
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.profile_dir = self.data_dir / "profiles"
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.accounts_file = (
            Path(accounts_file).expanduser().resolve()
            if accounts_file is not None
            else self.data_dir.parent / "accounts.txt"
        )

        self._lock = threading.RLock()
        self._account_locks: dict[str, threading.Lock] = {}
        self._log_lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=600)
        self._event_seq = 0
        self.tasks: dict[str, dict[str, Any]] = {}
        self.accounts: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self.voices: list[dict[str, Any]] = []
        self._rr = 0
        self.config: dict[str, Any] = {
            "auto_relogin": False,
            "headless_login": False,
            "human_timeout": 300,
            "overall_timeout": 420,
            "capture_duration": 90,
            "credit_refresh_seconds": 900,
            "tts_timeout": 180,
            "api_key": "",
        }
        self.endpoints: dict[str, Any] = copy.deepcopy(DEFAULT_ENDPOINTS)
        self._stop = threading.Event()
        self._queue: queue.Queue[tuple[str, str, str, dict[str, Any]] | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._maintenance: threading.Thread | None = None
        self._started_at = _now()
        self._last_credit_scan_at = 0.0

        self._load()
        if not self.accounts and self.accounts_file.exists():
            try:
                imported = self.import_accounts(self.accounts_file.read_text(encoding="utf-8"))
                if imported:
                    self.log("info", f"已从 {self.accounts_file.name} 导入 {len(imported)} 个账号")
            except Exception as exc:
                self.log("error", f"导入 accounts.txt 失败: {exc}")

        if start_workers:
            self._start_workers()

    # ------------------------------------------------------------------ state
    def _load(self) -> None:
        pool_file = self.data_dir / "pool.json"
        if pool_file.exists():
            try:
                data = json.loads(pool_file.read_text(encoding="utf-8"))
            except Exception as exc:
                self.log("error", f"读取 pool.json 失败，将使用空号池: {exc}")
                data = {}
            accounts = data.get("accounts")
            if isinstance(accounts, list):
                for item in accounts:
                    if not isinstance(item, dict) or not item.get("email"):
                        continue
                    base = _default_account(str(item["email"]), str(item.get("password") or ""), str(item.get("label") or ""))
                    base.update({k: v for k, v in item.items() if k != "label"})
                    if not base.get("label"):
                        base["label"] = f"卡{len(self.accounts) + 1}"
                    base.setdefault("status", "needs_login")
                    if base.get("status") in {"logging_in", "needs_human"}:
                        base["status"] = "ok" if base.get("refresh_token") else "needs_login"
                    if not base.get("refresh_token") and base.get("status") == "ok":
                        base["status"] = "needs_login"
                    self.accounts.append(base)
            conf = data.get("config")
            if isinstance(conf, dict):
                self.config.update(conf)
            endpoints = data.get("endpoints")
            if isinstance(endpoints, dict):
                for key, value in endpoints.items():
                    if key in self.endpoints and isinstance(value, dict):
                        merged = copy.deepcopy(self.endpoints[key])
                        merged.update(value)
                        self.endpoints[key] = merged
            try:
                self._rr = int(data.get("rr") or 0)
            except (TypeError, ValueError):
                self._rr = 0

        for filename, target in (("history.json", self.history), ("voices.json", self.voices)):
            path = self.data_dir / filename
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    target[:] = data
            except Exception:
                pass

        for account in self.accounts:
            self._lock_for(account["id"])

    def _lock_for(self, account_id: str) -> threading.Lock:
        with self._lock:
            lock = self._account_locks.get(account_id)
            if lock is None:
                lock = threading.Lock()
                self._account_locks[account_id] = lock
            return lock

    def _save_locked(self) -> None:
        payload = {
            "version": 1,
            "accounts": self.accounts,
            "config": self.config,
            "endpoints": self.endpoints,
            "rr": self._rr,
        }
        path = self.data_dir / "pool.json"
        tmp = self.data_dir / f".pool.{secrets.token_hex(4)}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _save(self) -> None:
        with self._lock:
            self._save_locked()

    def _save_history_locked(self) -> None:
        path = self.data_dir / "history.json"
        tmp = self.data_dir / f".history.{secrets.token_hex(4)}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.history[-120:], handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _save_voices_locked(self) -> None:
        path = self.data_dir / "voices.json"
        tmp = self.data_dir / f".voices.{secrets.token_hex(4)}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.voices, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    # ------------------------------------------------------------------ logging
    def log(self, level: str, message: str, account_id: str | None = None, **extra: Any) -> dict[str, Any]:
        ts = _now()
        account_label = ""
        with self._lock:
            self._event_seq += 1
            if account_id:
                for acc in self.accounts:
                    if acc.get("id") == account_id:
                        account_label = str(acc.get("label") or "")
                        break
            event = {
                "id": self._event_seq,
                "ts": ts,
                "time": _fmt_time(ts),
                "level": level,
                "message": message,
                "account_id": account_id,
            }
            if extra:
                event.update(extra)
            self._events.append(event)
        prefix = f"[{account_label}] " if (account_label and not message.startswith(f"{account_label}:") and not message.startswith(f"[{account_label}]")) else ""
        line = f"{_fmt_time(ts)} [{level.upper()}] {prefix}{message}\n"
        try:
            with self._log_lock:
                if sys.stdout is not None:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                with open(self.data_dir / "app.log", "a", encoding="utf-8") as handle:
                    handle.write(line)
        except Exception:
            pass
        return event

    def _console(self, message: str) -> None:
        line = f"{_fmt_time(_now())} [STREAM] {message}\n"
        try:
            with self._log_lock:
                if sys.stdout is not None:
                    sys.stdout.write(line)
                    sys.stdout.flush()
        except Exception:
            pass

    def events_since(self, last_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._events if int(e["id"]) > last_id]

    # ------------------------------------------------------------------ accounts
    def _add_accounts_locked(self, pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
        existing = {str(a.get("email", "")).lower() for a in self.accounts}
        added: list[dict[str, Any]] = []
        for email, password in pairs:
            if email.lower() in existing:
                continue
            label = f"卡{len(self.accounts) + 1}"
            account = _default_account(email, password, label)
            self.accounts.append(account)
            self._lock_for(account["id"])
            existing.add(email.lower())
            added.append(account)
        if added:
            self._save_locked()
        return added

    def import_accounts(self, text: str) -> list[dict[str, Any]]:
        pairs = _parse_accounts_text(text)
        with self._lock:
            added = self._add_accounts_locked(pairs)
        if added:
            self.log("info", f"导入 {len(added)} 个账号: {', '.join(a['label'] for a in added)}")
        return [self._public_account(a) for a in added]

    def _find_locked(self, account_id: str) -> dict[str, Any]:
        for account in self.accounts:
            if account.get("id") == account_id:
                return account
        raise PoolError(f"账号不存在: {account_id}", status_code=404, code="account_not_found")

    def _normalize_locked(self, account: dict[str, Any], now: float | None = None) -> bool:
        now = now or _now()
        changed = False
        if account.get("status") == "exhausted" and account.get("reset_at"):
            if now >= float(account["reset_at"]):
                account["status"] = "ok"
                account["last_error"] = ""
                changed = True
        if account.get("status") == "cooldown" and account.get("cooldown_until"):
            if now >= float(account["cooldown_until"]):
                account["status"] = "ok"
                account["cooldown_until"] = 0
                changed = True
        if account.get("status") == "ok" and not account.get("refresh_token"):
            account["status"] = "needs_login"
            changed = True
        return changed

    def _active_task_for_account_locked(self, account_id: str) -> dict[str, Any] | None:
        for task in self.tasks.values():
            if task.get("account_id") != account_id:
                continue
            if task.get("status") in {"queued", "running", "needs_human"}:
                return task
        return None

    def _public_account(self, account: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._normalize_locked(account)
            limit = int(account.get("character_limit") or 0)
            used = int(account.get("character_count") or 0)
            task = self._active_task_for_account_locked(account["id"])
            status = account.get("status") or "needs_login"
            if status == "logging_in" and task and task.get("status") == "needs_human":
                status = "needs_human"
            return {
                "id": account["id"],
                "label": account.get("label") or "",
                "email": account.get("email") or "",
                "status": status,
                "tier": account.get("tier") or "",
                "character_count": used,
                "character_limit": limit,
                "remaining": max(0, limit - used) if limit else None,
                "used_percent": round(min(100.0, (used / limit) * 100.0), 1) if limit else 0,
                "reset_at": account.get("reset_at") or 0,
                "token_expires_at": account.get("token_expires_at") or 0,
                "has_password": bool(account.get("password")),
                "has_refresh_token": bool(account.get("refresh_token")),
                "refresh_token_preview": auth.mask_secret(str(account.get("refresh_token") or "")),
                "last_error": str(account.get("last_error") or "")[:800],
                "last_login_at": account.get("last_login_at") or 0,
                "last_login_attempt_at": account.get("last_login_attempt_at") or 0,
                "last_generation_at": account.get("last_generation_at") or 0,
                "last_token_refresh_at": account.get("last_token_refresh_at") or 0,
                "last_credit_at": account.get("last_credit_at") or 0,
                "cooldown_until": account.get("cooldown_until") or 0,
                "created_at": account.get("created_at") or 0,
                "active_task": self._task_public(task) if task else None,
            }

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            changed = False
            for account in self.accounts:
                changed = self._normalize_locked(account) or changed
            if changed:
                self._save_locked()
            accounts = list(self.accounts)
        return [self._public_account(a) for a in accounts]

    def get_account_public(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            return self._public_account(self._find_locked(account_id))

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "auto_relogin": bool,
            "headless_login": bool,
            "human_timeout": float,
            "overall_timeout": float,
            "capture_duration": float,
            "credit_refresh_seconds": float,
            "tts_timeout": int,
            "api_key": str,
        }
        with self._lock:
            for key, cast in allowed.items():
                if key not in patch:
                    continue
                try:
                    value = cast(patch[key])
                except (TypeError, ValueError):
                    continue
                if key == "api_key":
                    value = str(value).strip()[:128]
                elif key == "human_timeout":
                    value = max(30.0, min(900.0, value))
                elif key == "overall_timeout":
                    value = max(60.0, min(1200.0, value))
                elif key == "capture_duration":
                    value = max(15.0, min(600.0, value))
                elif key == "credit_refresh_seconds":
                    value = max(120.0, min(86400.0, value))
                elif key == "tts_timeout":
                    value = max(30, min(600, int(value)))
                self.config[key] = value
            self._save_locked()
            return dict(self.config)

    def delete_account(self, account_id: str) -> None:
        with self._lock:
            account = self._find_locked(account_id)
            active = self._active_task_for_account_locked(account_id)
            if active:
                raise PoolError(
                    "该账号还有运行中的登录/抓包任务，请等任务结束后再删除。",
                    status_code=409,
                    code="task_running",
                )
            self.accounts = [a for a in self.accounts if a.get("id") != account_id]
            self._account_locks.pop(account_id, None)
            self._save_locked()
            label = account.get("label") or account_id
        self.log("info", f"已删除账号 {label}", account_id)

    # ------------------------------------------------------------------ tasks
    def _task_public(self, task: dict[str, Any] | None) -> dict[str, Any] | None:
        if not task:
            return None
        return {
            "id": task.get("id"),
            "type": task.get("type"),
            "account_id": task.get("account_id"),
            "status": task.get("status"),
            "message": task.get("message") or "",
            "created_at": task.get("created_at") or 0,
            "updated_at": task.get("updated_at") or 0,
        }

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_tasks_locked()
            tasks = sorted(self.tasks.values(), key=lambda t: t.get("created_at") or 0, reverse=True)
            return [self._task_public(t) for t in tasks[:40] if t]

    def _prune_tasks_locked(self) -> None:
        now = _now()
        for task_id, task in list(self.tasks.items()):
            if task.get("status") in {"done", "failed", "cancelled"}:
                if now - float(task.get("updated_at") or 0) > 3600:
                    self.tasks.pop(task_id, None)
        if len(self.tasks) > 150:
            ordered = sorted(self.tasks.values(), key=lambda t: t.get("created_at") or 0)
            for task in ordered[: len(self.tasks) - 120]:
                self.tasks.pop(task["id"], None)

    def _new_task_locked(
        self,
        task_type: str,
        account_id: str,
        message: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now()
        task = {
            "id": uuid.uuid4().hex[:10],
            "type": task_type,
            "account_id": account_id,
            "status": "queued",
            "message": message,
            "created_at": now,
            "updated_at": now,
        }
        if extra:
            task.update(extra)
        self.tasks[task["id"]] = task
        return task

    def _update_task(self, task_id: str, **fields: Any) -> None:
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return
            task.update(fields)
            task["updated_at"] = _now()

    def _set_account_status(
        self,
        account_id: str,
        status: str,
        *,
        last_error: str | None = None,
        cooldown_until: float | None = None,
        reset_at: float | None = None,
    ) -> None:
        with self._lock:
            try:
                account = self._find_locked(account_id)
            except PoolError:
                return
            account["status"] = status
            if last_error is not None:
                account["last_error"] = last_error[:800]
            if cooldown_until is not None:
                account["cooldown_until"] = cooldown_until
            if reset_at is not None:
                account["reset_at"] = reset_at
            self._save_locked()

    def queue_login(self, account_id: str, *, force: bool = False) -> str:
        with self._lock:
            account = self._find_locked(account_id)
            active = self._active_task_for_account_locked(account_id)
            if active:
                return active["id"]
            task = self._new_task_locked("login", account_id, "排队等待登录")
            self._queue.put(("login", account_id, task["id"], {}))
            label = account.get("label") or account_id
        self.log("info", f"已加入登录队列: {label}", account_id)
        return task["id"]

    def queue_login_all(self, *, force: bool = False) -> list[str]:
        with self._lock:
            targets = []
            for account in self.accounts:
                if force or not account.get("refresh_token") or account.get("status") in {
                    "needs_login",
                    "needs_human",
                    "error",
                }:
                    targets.append(account["id"])
        task_ids = []
        for account_id in targets:
            try:
                task_ids.append(self.queue_login(account_id, force=force))
            except PoolError:
                pass
        return task_ids

    def queue_capture(self, account_id: str, duration: float | None = None) -> str:
        with self._lock:
            account = self._find_locked(account_id)
            active = self._active_task_for_account_locked(account_id)
            if active:
                raise PoolError(
                    "该账号已有进行中的登录/抓包任务。",
                    status_code=409,
                    code="task_running",
                )
            dur = float(duration or self.config.get("capture_duration") or 90)
            task = self._new_task_locked(
                "capture",
                account_id,
                f"准备打开浏览器监听 {int(dur)} 秒",
                {"duration": dur},
            )
            self._queue.put(("capture", account_id, task["id"], {"duration": dur}))
            label = account.get("label") or account_id
        self.log("info", f"已加入抓包队列: {label}", account_id)
        return task["id"]

    def _start_workers(self) -> None:
        if self._worker is not None:
            return
        self._worker = threading.Thread(target=self._worker_loop, name="elevenlabs-login-worker", daemon=True)
        self._maintenance = threading.Thread(
            target=self._maintenance_loop,
            name="elevenlabs-pool-maintenance",
            daemon=True,
        )
        self._worker.start()
        self._maintenance.start()

    def shutdown(self) -> None:
        self._stop.set()
        self._queue.put(None)
        if self._worker:
            self._worker.join(timeout=4)
        if self._maintenance:
            self._maintenance.join(timeout=4)

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            task_type, account_id, task_id, extra = item
            try:
                self._run_task(task_type, account_id, task_id, extra)
            except Exception as exc:
                self.log("error", f"任务 {task_id} 异常: {exc}", account_id)
                self._update_task(task_id, status="failed", message=f"任务异常: {exc}")

    def _event_handler(self, task_id: str, account_id: str):
        def on_event(kind: str, message: str, data: dict[str, Any] | None = None) -> None:
            data = data or {}
            if kind == "human":
                self._update_task(task_id, status="needs_human", message=message)
                self._set_account_status(account_id, "needs_human", last_error=message)
                self.log("warn", message, account_id)
            elif kind == "progress":
                with self._lock:
                    task = self.tasks.get(task_id)
                    if task and task.get("status") == "needs_human":
                        task["status"] = "running"
                        task["updated_at"] = _now()
                        try:
                            account = self._find_locked(account_id)
                            if account.get("status") == "needs_human":
                                account["status"] = "logging_in"
                                account["last_error"] = ""
                        except PoolError:
                            pass
                self._update_task(task_id, message=message)
                self.log("info", message, account_id)
            else:
                self.log("info", message, account_id, **{k: v for k, v in data.items() if k in {"url"}})
        return on_event

    def _run_task(self, task_type: str, account_id: str, task_id: str, extra: dict[str, Any]) -> None:
        with self._lock:
            account = self._find_locked(account_id)
            label = account.get("label") or account_id
            email = account.get("email") or ""
            password = account.get("password") or ""
        if not email:
            raise PoolError("账号缺少邮箱", status_code=400)
        self._update_task(task_id, status="running", message="启动浏览器")
        self._set_account_status(account_id, "logging_in", last_error="")
        with self._lock:
            try:
                self._find_locked(account_id)["last_login_attempt_at"] = _now()
                self._save_locked()
            except PoolError:
                pass
        self.log("info", f"{label}: 启动浏览器任务 ({task_type})", account_id)

        on_event = self._event_handler(task_id, account_id)
        sink: dict[str, Any] = {}
        profile_dir = str(self.profile_dir / account_id)
        try:
            if task_type == "login":
                result = browser.login_account(
                    profile_dir,
                    email,
                    password,
                    on_event=on_event,
                    headless=bool(self.config.get("headless_login")),
                    human_timeout=float(self.config.get("human_timeout") or 300),
                    overall_timeout=float(self.config.get("overall_timeout") or 420),
                    endpoint_sink=sink,
                )
            else:
                duration = float(extra.get("duration") or self.config.get("capture_duration") or 90)
                result = browser.capture_endpoints(
                    profile_dir,
                    email,
                    password,
                    duration=duration,
                    on_event=on_event,
                    headless=bool(self.config.get("headless_login")),
                    human_timeout=float(self.config.get("human_timeout") or 300),
                    overall_timeout=float(self.config.get("overall_timeout") or 420),
                    endpoint_sink=sink,
                )

            raw_token = (result or {}).get("token") or {}
            refresh_token = str(raw_token.get("refresh_token") or "")
            if not refresh_token:
                raise LoginError("登录完成，但未能从浏览器存储中提取到 Firebase refresh token")
            self._apply_login_refresh_token(account_id, refresh_token)
            self.merge_captured((result or {}).get("endpoints") or sink)

            credit_error = ""
            try:
                self.refresh_credit(account_id)
            except Exception as exc:
                credit_error = str(exc)
                self.log("warn", f"{label}: 登录成功，但额度查询失败: {exc}", account_id)

            # refresh_credit normalizes ok/exhausted; if no limit info, keep ok.
            with self._lock:
                account = self._find_locked(account_id)
                if account.get("status") not in {"exhausted", "needs_login", "error"}:
                    account["status"] = "ok"
                self._save_locked()

            if task_type == "capture":
                gen = self.endpoints.get("generation") or {}
                captured = gen.get("source") == "captured"
                message = (
                    "抓包完成，已更新生成接口"
                    if captured
                    else "监听完成，未抓到生成请求；已保留内置接口"
                )
            else:
                message = "登录成功"
            if credit_error:
                message += f"（额度查询失败: {credit_error[:120]}）"
            self._update_task(task_id, status="done", message=message)
            self.log("info", f"{label}: {message}", account_id)
        except LoginError as exc:
            msg = str(exc)
            with self._lock:
                task = self.tasks.get(task_id) or {}
                was_human = task.get("status") == "needs_human"
            status = "needs_human" if was_human else "needs_login"
            self._set_account_status(account_id, status, last_error=msg)
            self._update_task(task_id, status="failed", message=msg)
            self.log("error", f"{label}: {msg}", account_id)
        except auth.AuthError as exc:
            self._set_account_status(account_id, "needs_login", last_error=str(exc))
            self._update_task(task_id, status="failed", message=str(exc))
            self.log("error", f"{label}: 登录后换取 Firebase token 失败: {exc}", account_id)
        except Exception as exc:
            msg = f"浏览器任务异常: {type(exc).__name__}: {exc}"
            with self._lock:
                try:
                    has_token = bool(self._find_locked(account_id).get("refresh_token"))
                except PoolError:
                    has_token = False
            fallback_status = "ok" if (task_type == "capture" and has_token) else "needs_login"
            self._set_account_status(account_id, fallback_status, last_error=msg)
            self._update_task(task_id, status="failed", message=msg)
            self.log("error", f"{label}: {msg}", account_id)
        finally:
            with self._lock:
                task = self.tasks.get(task_id)
                if task and task.get("status") == "failed":
                    # Keep the failure message, but normalize stale running flags.
                    task["updated_at"] = _now()

    # ------------------------------------------------------------------ auth
    def _apply_login_refresh_token(self, account_id: str, refresh_token: str) -> dict[str, Any]:
        lock = self._lock_for(account_id)
        with lock:
            try:
                data = auth.refresh_firebase(refresh_token)
            except AuthError:
                raise
            with self._lock:
                account = self._find_locked(account_id)
                account["refresh_token"] = data["refresh_token"]
                account["id_token"] = data["id_token"]
                account["token_expires_at"] = _now() + max(60, int(data["expires_in"]) - 120)
                account["status"] = "ok"
                account["last_error"] = ""
                account["last_login_at"] = _now()
                account["last_token_refresh_at"] = _now()
                self._save_locked()
                return self._public_account(account)

    def _bearer_for(self, account: dict[str, Any], *, force: bool = False) -> str:
        account_id = account["id"]
        lock = self._lock_for(account_id)
        with lock:
            with self._lock:
                current = self._find_locked(account_id)
                token = str(current.get("id_token") or "")
                expires_at = float(current.get("token_expires_at") or 0)
                refresh_token = str(current.get("refresh_token") or "")
            if not force and token and expires_at - _now() > 120:
                return token
            if not refresh_token:
                raise LoginRequired("账号没有 Firebase refresh token，需要先登录。", account_id=account_id)
            try:
                data = auth.refresh_firebase(refresh_token)
            except AuthError as exc:
                if exc.invalid:
                    self._set_account_status(account_id, "needs_login", last_error=str(exc))
                    raise LoginRequired(str(exc), account_id=account_id) from exc
                self._set_account_status(account_id, "error", last_error=str(exc))
                raise PoolError(
                    f"Firebase token 刷新失败: {exc}",
                    status_code=502,
                    code="token_refresh_failed",
                    account_id=account_id,
                ) from exc
            with self._lock:
                current = self._find_locked(account_id)
                current["refresh_token"] = data["refresh_token"]
                current["id_token"] = data["id_token"]
                current["token_expires_at"] = _now() + max(60, int(data["expires_in"]) - 120)
                current["last_token_refresh_at"] = _now()
                if current.get("status") in {"needs_login", "error"}:
                    current["status"] = "ok"
                self._save_locked()
            return str(data["id_token"])

    def refresh_token(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            account = self._find_locked(account_id)
        with self._lock_for(account_id):
            refresh_token = str(account.get("refresh_token") or "")
            if not refresh_token:
                raise LoginRequired("没有可刷新的 Firebase refresh token。", account_id=account_id)
            try:
                data = auth.refresh_firebase(refresh_token)
            except AuthError as exc:
                status = "needs_login" if exc.invalid else "error"
                self._set_account_status(account_id, status, last_error=str(exc))
                raise PoolError(
                    str(exc),
                    status_code=401 if exc.invalid else 502,
                    code="refresh_failed",
                    account_id=account_id,
                ) from exc
            with self._lock:
                account = self._find_locked(account_id)
                account["refresh_token"] = data["refresh_token"]
                account["id_token"] = data["id_token"]
                account["token_expires_at"] = _now() + max(60, int(data["expires_in"]) - 120)
                account["last_token_refresh_at"] = _now()
                if account.get("status") in {"needs_login", "error"}:
                    account["status"] = "ok"
                account["last_error"] = ""
                self._save_locked()
                public = self._public_account(account)
        self.log("info", "Firebase token 已刷新", account_id)
        return public

    def _subscription_urls(self) -> list[str]:
        urls: list[str] = []
        entry = self.endpoints.get("subscription") or {}
        if entry.get("source") == "captured" and entry.get("url"):
            urls.append(str(entry["url"]))
        for host in API_HOSTS:
            urls.append(f"{host}{SUBSCRIPTION_PATH}")
        return list(dict.fromkeys(urls))

    def _apply_credit_data(self, account: dict[str, Any], data: dict[str, Any]) -> None:
        account["tier"] = str(data.get("tier") or account.get("tier") or "")
        try:
            account["character_count"] = int(data.get("character_count") or 0)
        except (TypeError, ValueError):
            pass
        try:
            account["character_limit"] = int(data.get("character_limit") or 0)
        except (TypeError, ValueError):
            pass
        try:
            account["reset_at"] = int(data.get("next_character_count_reset_unix") or 0)
        except (TypeError, ValueError):
            pass
        account["last_credit_at"] = _now()
        limit = int(account.get("character_limit") or 0)
        used = int(account.get("character_count") or 0)
        if limit > 0 and used >= limit:
            account["status"] = "exhausted"
            account["last_error"] = f"额度已用尽 ({used}/{limit})"
        elif account.get("status") == "exhausted":
            account["status"] = "ok"
            account["last_error"] = ""

    def refresh_credit(self, account_id: str) -> dict[str, Any]:
        with self._lock:
            account = self._find_locked(account_id)
        try:
            bearer = self._bearer_for(account)
        except LoginRequired:
            raise
        try:
            data, url = auth.get_subscription(bearer, urls=self._subscription_urls())
        except UpstreamError as exc:
            if exc.status in {401, 403}:
                try:
                    bearer = self._bearer_for(account, force=True)
                    data, url = auth.get_subscription(bearer, urls=self._subscription_urls())
                except LoginRequired:
                    raise
                except Exception as retry_exc:
                    self._set_account_status(account_id, "error", last_error=str(retry_exc))
                    raise PoolError(
                        f"额度查询失败: {retry_exc}",
                        status_code=502,
                        code="subscription_failed",
                        account_id=account_id,
                    ) from retry_exc
            else:
                self._set_account_status(account_id, "error", last_error=str(exc))
                raise PoolError(
                    f"额度查询失败: {exc}",
                    status_code=502,
                    code="subscription_failed",
                    detail=exc.body,
                    account_id=account_id,
                ) from exc
        with self._lock:
            account = self._find_locked(account_id)
            self._apply_credit_data(account, data)
            self._save_locked()
            public = self._public_account(account)
        self.log("info", f"额度已刷新: {public.get('character_count')}/{public.get('character_limit')}", account_id)
        return public

    # ------------------------------------------------------------------ endpoints
    def _endpoint_urls(self, key: str, default_path: str) -> list[str]:
        urls: list[str] = []
        entry = self.endpoints.get(key) or {}
        if entry.get("source") == "captured" and entry.get("url"):
            urls.append(str(entry["url"]))
        if key in {"generation", "classic_tts"}:
            # A captured URL may lack a voice placeholder or be regional; always
            # keep the built-in hosts as fallbacks.
            if key == "generation":
                for host in API_HOSTS:
                    urls.append(f"{host}{default_path}")
            else:
                for host in API_HOSTS:
                    urls.append(f"{host}{TTS_PATH_TEMPLATE}")
        else:
            for host in API_HOSTS:
                urls.append(f"{host}{default_path}")
        return list(dict.fromkeys(urls))

    def merge_captured(self, sink: dict[str, Any] | None) -> dict[str, Any]:
        if not sink:
            return {}
        changed = []
        with self._lock:
            for key in ("generation", "classic_tts", "refresh", "subscription", "voices"):
                value = sink.get(key)
                if not isinstance(value, dict) or not value.get("url"):
                    continue
                merged = copy.deepcopy(self.endpoints.get(key) or {})
                merged.update(value)
                merged["source"] = "captured"
                merged["captured_at"] = value.get("captured_at") or _now()
                self.endpoints[key] = merged
                changed.append(key)
            if changed:
                self._save_locked()
        if changed:
            self.log("info", f"接口配置已更新: {', '.join(changed)}")
        return {key: self.endpoints[key] for key in changed}

    def endpoints_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.endpoints)

    # ------------------------------------------------------------------ synthesis
    def _ordered_candidates(self, preferred_id: str | None = None) -> list[dict[str, Any]]:
        now = _now()
        with self._lock:
            changed = False
            for account in self.accounts:
                changed = self._normalize_locked(account, now) or changed
            if changed:
                self._save_locked()
            pool = list(self.accounts)
            rr = self._rr % len(pool) if pool else 0

        ordered = []
        if preferred_id:
            preferred = next((a for a in pool if a.get("id") == preferred_id), None)
            if preferred:
                ordered.append(preferred)
        ordered.extend(pool[rr:] + pool[:rr])

        unique: list[dict[str, Any]] = []
        seen = set()
        for account in ordered:
            if account.get("id") in seen:
                continue
            seen.add(account.get("id"))
            status = account.get("status") or "needs_login"
            if status in {"exhausted", "cooldown"}:
                if account.get("cooldown_until") and now < float(account["cooldown_until"]):
                    continue
                if status == "exhausted":
                    continue
            if not account.get("refresh_token"):
                continue
            unique.append(account)
        return unique

    def _classic_urls(self, voice_id: str) -> list[str]:
        urls: list[str] = []
        entry = self.endpoints.get("classic_tts") or {}
        if entry.get("source") == "captured" and entry.get("url"):
            template = str(entry["url"])
            try:
                if "{voice_id}" in template:
                    urls.append(template.format(voice_id=voice_id))
                else:
                    # Replace the voice segment when a captured URL was stored verbatim.
                    urls.append(template.replace("/v1/text-to-speech/", f"/v1/text-to-speech/{voice_id}/", 1))
            except Exception:
                pass
        for host in API_HOSTS:
            urls.append(f"{host}{TTS_PATH_TEMPLATE.format(voice_id=voice_id)}")
        return list(dict.fromkeys(urls))

    def _dialogue_urls(self) -> list[str]:
        urls: list[str] = []
        entry = self.endpoints.get("generation") or {}
        if entry.get("source") == "captured" and entry.get("url"):
            urls.append(str(entry["url"]).rstrip("?"))
        for path in (DIALOGUE_PATH, DIALOGUE_FALLBACK_PATH):
            for host in API_HOSTS:
                urls.append(f"{host}{path}")
        return list(dict.fromkeys(urls))

    def _mark_exhausted(self, account_id: str, message: str) -> None:
        now = _now()
        with self._lock:
            account = self._find_locked(account_id)
            reset_at = float(account.get("reset_at") or 0)
            if reset_at <= now:
                reset_at = now + 3600
            self._set_account_status(
                account_id,
                "exhausted",
                last_error=message,
                reset_at=reset_at,
            )
        self.log("warn", f"账号额度耗尽/被限流，已切换: {message[:180]}", account_id)

    def _mark_login_required(self, account_id: str, message: str) -> None:
        self._set_account_status(account_id, "needs_login", last_error=message)
        self.log("warn", f"账号登录态失效: {message[:180]}", account_id)

    def _save_audio(self, audio: bytes, ext: str = "mp3") -> tuple[str, str]:
        safe_ext = ext if ext in {"mp3", "pcm", "ulaw", "wav"} else "mp3"
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}.{safe_ext}"
        path = self.audio_dir / name
        with open(path, "wb") as handle:
            handle.write(audio)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return name, f"/audio/{name}"

    def _with_output_format(self, url: str, output_format: str) -> str:
        if not output_format:
            return url
        parsed = urlparse(url)
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False) if k != "output_format"]
        query.append(("output_format", output_format))
        return urlunparse(parsed._replace(query=urlencode(query)))

    def resolve_voice_id(self, voice: str) -> str:
        raw = (voice or "").strip()
        if not raw:
            return ""
        with self._lock:
            catalog = list(self.voices) if self.voices else list(FALLBACK_VOICES)
        low = raw.lower()
        for item in catalog:
            if str(item.get("voice_id") or "") == raw:
                return raw
        for item in catalog:
            name = str(item.get("name") or "").strip().lower()
            if name == low or name.startswith(low + " ") or name.startswith(low + " -"):
                return str(item.get("voice_id") or raw)
        return raw

    def _record_history(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.history.append(entry)
            self.history = self.history[-120:]
            self._save_history_locked()

    def _post_generation(
        self,
        url: str,
        body: dict[str, Any],
        bearer: str,
        *,
        timeout: int = 180,
        label: str = "",
    ) -> tuple[int, dict[str, str], bytes, float]:
        headers = auth.bearer_headers(bearer, accept="audio/mpeg, application/json;q=0.9, */*;q=0.8")
        headers["Content-Type"] = "application/json"
        started = _now()
        connect_timeout = min(20, max(10, int(timeout)))
        with requests.post(
            url,
            headers=headers,
            json=body,
            timeout=(connect_timeout, timeout),
            stream=True,
        ) as resp:
            ttfb = _now() - started
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            ct = resp_headers.get("content-type", "")
            self._console(f"{label}: 收到响应 HTTP {resp.status_code} (TTFB {ttfb:.1f}s, {ct})")
            chunks: list[bytes] = []
            total_bytes = 0
            last_report = _now()
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                chunks.append(chunk)
                total_bytes += len(chunk)
                now_ts = _now()
                if now_ts - last_report >= 3.0:
                    self._console(
                        f"{label}: 接收音频流中... {total_bytes / 1024:.1f} KB (已耗时 {now_ts - started:.1f}s)"
                    )
                    last_report = now_ts
            elapsed = _now() - started
            return resp.status_code, resp_headers, b"".join(chunks), elapsed

    def _extract_response_audio(self, content_type: str, raw: bytes, output_format: str) -> bytes:
        if output_format.startswith(("pcm_", "ulaw_")) and raw and raw[:1] not in (b"{", b"["):
            return raw
        return auth.extract_audio(content_type, raw)

    def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        model_id: str = DEFAULT_MODEL,
        account_id: str | None = None,
        endpoint_mode: str = "auto",
        stability: float = 0.5,
        similarity_boost: float = 0.75,
        style: float = 0.0,
        speed: float = 1.0,
        use_speaker_boost: bool = True,
        output_format: str = DEFAULT_OUTPUT_FORMAT,
        language_code: str | None = None,
        inputs: list[dict[str, str]] | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        text = (text or "").strip()
        voice_id = self.resolve_voice_id(voice_id)

        normalized_inputs: list[dict[str, str]] | None = None
        if inputs:
            normalized_inputs = []
            for item in inputs:
                if not isinstance(item, dict):
                    continue
                seg_text = str(item.get("text") or "").strip()
                seg_voice = self.resolve_voice_id(str(item.get("voice_id") or voice_id or ""))
                if not seg_text or not seg_voice:
                    continue
                normalized_inputs.append({"text": seg_text, "voice_id": seg_voice})
            if not normalized_inputs:
                raise PoolError("inputs 中至少需要包含一条有效的 {text, voice_id}", status_code=400, code="empty_inputs")
            if not text:
                text = " ".join(seg["text"] for seg in normalized_inputs)
            if not voice_id:
                voice_id = normalized_inputs[0]["voice_id"]

        if not text:
            raise PoolError("文本不能为空", status_code=400, code="empty_text")
        if len(text) > 5000:
            raise PoolError("文本过长，单次最多 5000 字符", status_code=400, code="text_too_long")
        if not voice_id:
            raise PoolError("请选择音色", status_code=400, code="missing_voice")
        if model_id not in AVAILABLE_MODELS:
            model_id = DEFAULT_MODEL
        endpoint_mode = endpoint_mode if endpoint_mode in {"auto", "web", "classic"} else "auto"
        output_format = output_format if output_format in OUTPUT_FORMAT_MAP else DEFAULT_OUTPUT_FORMAT
        fmt_info = OUTPUT_FORMAT_MAP[output_format]
        stability = max(0.0, min(1.0, float(stability)))
        similarity_boost = max(0.0, min(1.0, float(similarity_boost)))
        style = max(0.0, min(1.0, float(style)))
        speed = max(0.7, min(1.2, float(speed)))
        language_code = (language_code or "").strip() or None

        candidates = self._ordered_candidates(account_id)
        if not candidates:
            with self._lock:
                has_accounts = bool(self.accounts)
                has_tokens = any(a.get("refresh_token") for a in self.accounts)
            if not has_accounts:
                raise PoolError("号池为空，请先导入账号。", status_code=409, code="no_accounts")
            if not has_tokens:
                raise PoolError("没有已登录账号，请先执行一键登录。", status_code=409, code="no_login")
            raise PoolError(
                "所有账号额度已耗尽或处于冷却中，请刷新额度或更换账号。",
                status_code=402,
                code="quota_exceeded",
            )

        # Endpoint order.
        if normalized_inputs and len(normalized_inputs) > 1:
            if model_id not in WEB_PREFERRED_MODELS:
                model_id = "eleven_v3"
            modes = ["web"]
        elif endpoint_mode == "web":
            if model_id not in WEB_PREFERRED_MODELS:
                model_id = "eleven_v3"
            modes = ["web"] if model_id in WEB_ONLY_MODELS else ["web", "classic"]
        elif endpoint_mode == "classic":
            if model_id in WEB_ONLY_MODELS:
                model_id = "eleven_multilingual_v2"
            modes = ["classic"]
        elif model_id in WEB_ONLY_MODELS:
            modes = ["web"]
        elif model_id in WEB_PREFERRED_MODELS:
            modes = ["web", "classic"]
        else:
            modes = ["classic"]

        total_started = _now()
        self.log(
            "info",
            f"开始合成: {len(text)} 字符 | 模型 {model_id} | 音色 {voice_id} | 格式 {output_format} | 通道 {endpoint_mode}",
        )

        last_error = ""
        last_status = 0
        attempted: list[str] = []
        for account in candidates:
            aid = account["id"]
            label = account.get("label") or aid
            attempted.append(label)
            try:
                bearer = self._bearer_for(account)
            except LoginRequired as exc:
                self.log("warn", f"账号未登录或 token 失效，跳过: {exc}", aid)
                last_error = str(exc)
                last_status = 409
                continue
            except PoolError as exc:
                self.log("warn", f"刷新 token 失败，跳过: {exc.message}", aid)
                last_error = exc.message
                last_status = exc.status_code
                continue

            for mode in modes:
                if mode == "web":
                    urls = [self._with_output_format(u, output_format) for u in self._dialogue_urls()]
                    body = auth.build_dialogue_payload(
                        text,
                        voice_id,
                        model_id=model_id if model_id in WEB_PREFERRED_MODELS else "eleven_v3",
                        stability=stability,
                        similarity_boost=similarity_boost,
                        language_code=language_code,
                        inputs=normalized_inputs,
                    )
                    kind = "dialogue"
                else:
                    urls = [self._with_output_format(u, output_format) for u in self._classic_urls(voice_id)]
                    body = auth.build_tts_payload(
                        text,
                        model_id,
                        stability=stability,
                        similarity_boost=similarity_boost,
                        style=style,
                        speed=speed,
                        use_speaker_boost=use_speaker_boost,
                        language_code=language_code,
                    )
                    kind = "text-to-speech"

                for url in urls:
                    self.log("info", f"请求上游 ({kind}): {url}", aid)
                    try:
                        status_code, resp_headers, raw_content, elapsed = self._post_generation(
                            url,
                            body,
                            bearer,
                            timeout=int(self.config.get("tts_timeout") or 180),
                            label=label,
                        )
                    except requests.RequestException as exc:
                        last_error = f"上游网络错误: {exc}"
                        last_status = 502
                        self.log("warn", f"上游请求超时或网络错误: {exc}", aid)
                        continue

                    ct = resp_headers.get("content-type", "")
                    body_text = raw_content[:1600].decode("utf-8", errors="replace") if raw_content else ""

                    if status_code == 200:
                        try:
                            audio = self._extract_response_audio(ct, raw_content, output_format)
                        except Exception as exc:
                            last_error = f"响应中没有音频: {exc}"
                            last_status = 502
                            self.log("warn", f"解析响应音频失败: {exc}", aid)
                            continue
                        audio_name, audio_url = self._save_audio(audio, ext=fmt_info["ext"])
                        public = self.get_account_public(aid)
                        entry = {
                            "id": uuid.uuid4().hex[:10],
                            "created_at": _now(),
                            "account_id": aid,
                            "account_label": label,
                            "voice_id": voice_id,
                            "model_id": model_id,
                            "endpoint_mode": endpoint_mode,
                            "endpoint_kind": kind,
                            "output_format": output_format,
                            "language_code": language_code or "",
                            "stability": stability,
                            "similarity_boost": similarity_boost,
                            "style": style,
                            "speed": speed,
                            "use_speaker_boost": bool(use_speaker_boost),
                            "url": url,
                            "characters": len(text),
                            "text_preview": text[:140],
                            "audio_name": audio_name,
                            "audio_url": audio_url,
                        }
                        with self._lock:
                            current = self._find_locked(aid)
                            current["status"] = "ok"
                            current["last_error"] = ""
                            current["last_generation_at"] = _now()
                            limit = int(current.get("character_limit") or 0)
                            if limit > 0:
                                current["character_count"] = min(
                                    limit,
                                    int(current.get("character_count") or 0) + len(text),
                                )
                            try:
                                index = next(
                                    i for i, a in enumerate(self.accounts) if a.get("id") == aid
                                )
                                self._rr = (index + 1) % max(1, len(self.accounts))
                            except StopIteration:
                                pass
                            self._save_locked()
                        self._record_history(entry)
                        self.log(
                            "info",
                            f"合成完成: {audio_name} | {len(audio) / 1024:.1f} KB | {len(text)} 字符 | 耗时 {_now() - total_started:.1f}s (上游 {elapsed:.1f}s)",
                            aid,
                        )
                        meta = {
                            **entry,
                            "account": public,
                            "content_type": fmt_info["content_type"],
                        }
                        return audio, meta

                    if auth.is_quota_error(status_code, body_text):
                        last_error = body_text
                        last_status = 402
                        self._mark_exhausted(aid, body_text or "quota exceeded")
                        break

                    if status_code in {401, 403}:
                        self.log("warn", f"上游返回 HTTP {status_code}，尝试强制刷新 Token 后重试", aid)
                        try:
                            bearer = self._bearer_for(account, force=True)
                            retry_status, retry_headers, retry_content, retry_elapsed = self._post_generation(
                                url,
                                body,
                                bearer,
                                timeout=int(self.config.get("tts_timeout") or 180),
                                label=label,
                            )
                        except (LoginRequired, PoolError):
                            self._mark_login_required(aid, body_text or "authorization failed")
                            last_error = body_text or "authorization failed"
                            last_status = 401
                            break
                        except requests.RequestException as exc:
                            last_error = str(exc)
                            last_status = 502
                            self.log("warn", f"重试请求网络错误: {exc}", aid)
                            continue

                        retry_ct = retry_headers.get("content-type", "")
                        retry_text = retry_content[:1600].decode("utf-8", errors="replace") if retry_content else ""
                        if retry_status == 200:
                            try:
                                audio = self._extract_response_audio(retry_ct, retry_content, output_format)
                            except Exception as exc:
                                last_error = f"响应中没有音频: {exc}"
                                last_status = 502
                                continue
                            audio_name, audio_url = self._save_audio(audio, ext=fmt_info["ext"])
                            public = self.get_account_public(aid)
                            entry = {
                                "id": uuid.uuid4().hex[:10],
                                "created_at": _now(),
                                "account_id": aid,
                                "account_label": label,
                                "voice_id": voice_id,
                                "model_id": model_id,
                                "endpoint_mode": endpoint_mode,
                                "endpoint_kind": kind,
                                "output_format": output_format,
                                "language_code": language_code or "",
                                "stability": stability,
                                "similarity_boost": similarity_boost,
                                "style": style,
                                "speed": speed,
                                "use_speaker_boost": bool(use_speaker_boost),
                                "url": url,
                                "characters": len(text),
                                "text_preview": text[:140],
                                "audio_name": audio_name,
                                "audio_url": audio_url,
                            }
                            with self._lock:
                                current = self._find_locked(aid)
                                current["status"] = "ok"
                                current["last_error"] = ""
                                current["last_generation_at"] = _now()
                                self._save_locked()
                            self._record_history(entry)
                            self.log(
                                "info",
                                f"重试合成完成: {audio_name} | {len(audio) / 1024:.1f} KB | 耗时 {_now() - total_started:.1f}s (上游 {retry_elapsed:.1f}s)",
                                aid,
                            )
                            return audio, {
                                **entry,
                                "account": public,
                                "content_type": fmt_info["content_type"],
                            }
                        if auth.is_quota_error(retry_status, retry_text):
                            last_error = retry_text
                            last_status = 402
                            self._mark_exhausted(aid, last_error)
                            break
                        last_error = retry_text or f"HTTP {retry_status}"
                        last_status = retry_status
                        self._mark_login_required(aid, last_error)
                        break

                    if status_code == 429:
                        last_error = body_text or "rate limited"
                        last_status = 429
                        self.log("warn", f"触发限流 HTTP 429，冷却 90 秒并切换账号", aid)
                        with self._lock:
                            self._set_account_status(
                                aid,
                                "cooldown",
                                last_error=last_error[:400],
                                cooldown_until=_now() + 90,
                            )
                        break

                    if auth.is_captcha_error(status_code, body_text):
                        last_error = f"该接口要求浏览器 hCaptcha: {body_text[:300]}"
                        last_status = 400
                        self.log("warn", last_error, aid)
                        if kind == "dialogue" and "classic" in modes:
                            break
                        raise PoolError(
                            last_error,
                            status_code=400,
                            code="captcha_required",
                            detail=body_text[:800],
                            account_id=aid,
                        )

                    if status_code in {404, 405}:
                        last_error = f"接口不存在 ({status_code}): {url}"
                        last_status = 404
                        self.log("warn", last_error, aid)
                        continue

                    if status_code in {400, 422}:
                        low = body_text.lower()
                        if any(
                            marker in low
                            for marker in (
                                "model_not_found",
                                "model_access_denied",
                                "model_not_supported",
                                "unsupported_model",
                                "voice_not_found",
                            )
                        ):
                            last_error = body_text or f"HTTP {status_code}"
                            last_status = status_code
                            self.log("warn", f"上游拒绝模型/音色 ({status_code})，尝试切换通道: {last_error[:180]}", aid)
                            if kind == "dialogue" and "classic" in modes:
                                break
                            continue
                        self.log("error", f"生成请求被拒绝 ({status_code}): {body_text[:300]}", aid)
                        raise PoolError(
                            f"生成请求被拒绝 ({status_code}): {body_text[:400]}",
                            status_code=status_code,
                            code="generation_rejected",
                            detail=body_text[:800],
                            account_id=aid,
                        )

                    last_error = body_text or f"上游返回 HTTP {status_code}"
                    last_status = status_code
                    self.log("warn", f"上游返回 HTTP {status_code}: {last_error[:200]}", aid)
                    if status_code >= 500:
                        continue
                    break

                # end url loop
                if last_status == 402 or last_status == 401:
                    break
            # end mode loop
            if last_status and last_status not in {401, 402, 404, 405}:
                # Non-auth/non-quota failures should surface immediately rather
                # than silently trying every account.
                if last_status in {400, 422} and last_error:
                    break
        if last_status == 402:
            raise PoolError(
                "所有可用账号额度不足或已被限流。",
                status_code=402,
                code="quota_exceeded",
                detail=last_error[:800],
            )
        if last_status == 401:
            raise PoolError(
                "账号登录态已失效，请重新登录。",
                status_code=401,
                code="login_required",
                detail=last_error[:800],
            )
        raise PoolError(
            last_error or "生成失败：没有返回音频",
            status_code=last_status or 502,
            code="generation_failed",
            detail=last_error[:800],
        )

    # ------------------------------------------------------------------ voices
    def list_voices(self, force: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if self.voices and not force:
                return copy.deepcopy(self.voices)
        candidates = self._ordered_candidates()
        for account in candidates:
            try:
                bearer = self._bearer_for(account)
            except Exception:
                continue
            urls: list[str] = []
            entry = self.endpoints.get("voices") or {}
            if entry.get("source") == "captured" and entry.get("url"):
                urls.append(str(entry["url"]))
            for host in API_HOSTS:
                urls.append(f"{host}{VOICES_PATH}")
            try:
                voices, _url = auth.get_voices(bearer, urls=list(dict.fromkeys(urls)))
            except Exception as exc:
                self.log("warn", f"音色列表刷新失败: {exc}", account["id"])
                continue
            if voices:
                with self._lock:
                    self.voices = voices
                    self._save_voices_locked()
                return copy.deepcopy(voices)
        fallback = copy.deepcopy(FALLBACK_VOICES)
        with self._lock:
            if not self.voices:
                self.voices = fallback
                self._save_voices_locked()
        return fallback

    # ------------------------------------------------------------------ refresh all / state
    def refresh_all(self, *, tokens: bool = True, credits: bool = True) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        with self._lock:
            accounts = list(self.accounts)
        for account in accounts:
            aid = account["id"]
            label = account.get("label") or aid
            item: dict[str, Any] = {"account_id": aid, "label": label, "ok": True}
            if tokens:
                if not account.get("refresh_token"):
                    item["token_error"] = "未登录"
                else:
                    try:
                        self.refresh_token(aid)
                    except Exception as exc:
                        item["ok"] = False
                        item["token_error"] = str(exc)
            if credits:
                try:
                    public = self.refresh_credit(aid)
                    item["credit"] = {
                        "count": public.get("character_count"),
                        "limit": public.get("character_limit"),
                        "status": public.get("status"),
                    }
                except Exception as exc:
                    item["ok"] = False
                    item["credit_error"] = str(exc)
            results.append(item)
        return {"ok": all(r.get("ok") for r in results), "results": results}

    def pool_status(self) -> dict[str, Any]:
        accounts = self.list_accounts()
        available = [a for a in accounts if a["status"] == "ok" and a["has_refresh_token"]]
        total_used = sum(int(a.get("character_count") or 0) for a in accounts)
        total_limit = sum(int(a.get("character_limit") or 0) for a in accounts)
        return {
            "ok": True,
            "total_accounts": len(accounts),
            "available_accounts": len(available),
            "exhausted_accounts": sum(1 for a in accounts if a["status"] == "exhausted"),
            "needs_login_accounts": sum(1 for a in accounts if a["status"] in {"needs_login", "error"}),
            "total_used": total_used,
            "total_limit": total_limit,
            "total_remaining": max(0, total_limit - total_used) if total_limit else 0,
            "accounts": [
                {
                    "id": a["id"],
                    "label": a["label"],
                    "status": a["status"],
                    "tier": a["tier"],
                    "character_count": a["character_count"],
                    "character_limit": a["character_limit"],
                    "remaining": a["remaining"],
                }
                for a in accounts
            ],
        }

    def state(self) -> dict[str, Any]:
        accounts = self.list_accounts()
        with self._lock:
            self._prune_tasks_locked()
            tasks = [self._task_public(t) for t in sorted(
                self.tasks.values(),
                key=lambda t: t.get("created_at") or 0,
                reverse=True,
            )[:30]]
            events = [dict(e) for e in list(self._events)[-120:]]
            history = list(self.history[-30:])
            endpoints = copy.deepcopy(self.endpoints)
            config = dict(self.config)
        stats = {
            "total": len(accounts),
            "available": sum(1 for a in accounts if a["status"] == "ok" and a["has_refresh_token"]),
            "exhausted": sum(1 for a in accounts if a["status"] == "exhausted"),
            "needs_login": sum(1 for a in accounts if a["status"] in {"needs_login", "error"}),
            "needs_human": sum(1 for a in accounts if a["status"] == "needs_human"),
            "logging_in": sum(1 for a in accounts if a["status"] == "logging_in"),
            "total_used": sum(int(a.get("character_count") or 0) for a in accounts),
            "total_limit": sum(int(a.get("character_limit") or 0) for a in accounts),
        }
        active_tasks = sum(1 for t in tasks if t and t.get("status") in {"queued", "running", "needs_human"})
        return {
            "ok": True,
            "accounts": accounts,
            "tasks": [t for t in tasks if t],
            "events": events,
            "history": history,
            "endpoints": endpoints,
            "config": config,
            "stats": stats,
            "active_tasks": active_tasks,
            "models": list(AVAILABLE_MODELS),
            "model_catalog": copy.deepcopy(MODEL_CATALOG),
            "output_formats": copy.deepcopy(OUTPUT_FORMATS),
            "languages": copy.deepcopy(LANGUAGE_OPTIONS),
            "uptime": _now() - self._started_at,
            "server_time": _now(),
        }

    # ------------------------------------------------------------------ maintenance
    def _maintenance_loop(self) -> None:
        # Give the web UI time to come up before doing background network work.
        self._stop.wait(4)
        while not self._stop.is_set():
            try:
                self._maintenance_once()
            except Exception as exc:
                self.log("error", f"后台维护异常: {exc}")
            self._stop.wait(20)

    def _maintenance_once(self) -> None:
        now = _now()
        with self._lock:
            accounts = [dict(a) for a in self.accounts]
            auto_relogin = bool(self.config.get("auto_relogin"))
        for account in accounts:
            aid = account["id"]
            if not account.get("refresh_token"):
                continue
            expires_at = float(account.get("token_expires_at") or 0)
            if account.get("status") not in {"exhausted", "cooldown"} and expires_at - now < 600:
                try:
                    self._bearer_for(account, force=True)
                except Exception as exc:
                    self.log("warn", f"后台刷新 token 失败: {exc}", aid)

        if auto_relogin:
            with self._lock:
                candidates = [
                    a for a in self.accounts
                    if a.get("status") in {"needs_login", "error"}
                    and (now - float(a.get("last_login_attempt_at") or 0)) > 300
                    and not self._active_task_for_account_locked(a["id"])
                ]
            for account in candidates[:2]:
                try:
                    self.queue_login(account["id"])
                except PoolError:
                    pass

        credit_interval = float(self.config.get("credit_refresh_seconds") or 900)
        if now - self._last_credit_scan_at >= credit_interval:
            self._last_credit_scan_at = now
            with self._lock:
                targets = [
                    a for a in self.accounts
                    if a.get("refresh_token")
                    and a.get("status") in {"ok", "exhausted"}
                    and now - float(a.get("last_credit_at") or 0) >= credit_interval
                ]
            for account in targets[:4]:
                try:
                    self.refresh_credit(account["id"])
                except Exception:
                    pass
