from __future__ import annotations

import base64
import hmac
import os
import sys
import time
from pathlib import Path
from typing import Any

from flask import Flask, Response, g, jsonify, make_response, request, send_from_directory
from werkzeug.exceptions import HTTPException

from .constants import (
    AVAILABLE_MODELS,
    DEFAULT_MODEL,
    DEFAULT_OUTPUT_FORMAT,
    LANGUAGE_OPTIONS,
    MODEL_CATALOG,
    OUTPUT_FORMATS,
)
from .docs import build_openapi_spec, detect_lan_ips, render_docs_html
from .pool import AccountPool, PoolError


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = default
    return max(low, min(high, num))


def _parse_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in {"1", "true", "yes", "on"}:
        return True
    if low in {"0", "false", "no", "off"}:
        return False
    return default


def _is_loopback(remote_addr: str | None) -> bool:
    addr = (remote_addr or "").strip()
    return addr in {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", ""}


def create_app(
    pool: AccountPool,
    ui_dir: str | os.PathLike[str],
    *,
    bind_host: str = "0.0.0.0",
    port: int = 8787,
) -> Flask:
    ui_path = Path(ui_dir).expanduser().resolve()
    app = Flask(__name__, static_folder=None)
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

    def network_info() -> dict[str, Any]:
        lan_ips = detect_lan_ips() if bind_host in {"0.0.0.0", "::", ""} else []
        lan_urls = [f"http://{ip}:{port}" for ip in lan_ips]
        local_url = f"http://127.0.0.1:{port}"
        primary = lan_urls[0] if lan_urls else local_url
        with pool._lock:
            auth_enabled = bool(str(pool.config.get("api_key") or "").strip())
        return {
            "bind_host": bind_host,
            "port": port,
            "lan_enabled": bind_host in {"0.0.0.0", "::", ""},
            "lan_ips": lan_ips,
            "lan_urls": lan_urls,
            "local_url": local_url,
            "primary_url": primary,
            "docs_url": f"{primary}/docs",
            "openapi_url": f"{primary}/openapi.json",
            "auth_enabled": auth_enabled,
        }

    def json_body() -> dict[str, Any]:
        data = request.get_json(silent=True, force=True)
        return data if isinstance(data, dict) else {}

    def request_base_url() -> str:
        return (request.host_url or "").rstrip("/")

    def _extract_provided_key() -> str:
        header_key = (request.headers.get("X-API-Key") or request.headers.get("xi-api-key") or "").strip()
        if header_key:
            return header_key
        auth_header = (request.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        query_key = (request.args.get("api_key") or "").strip()
        return query_key

    @app.before_request
    def handle_cors_and_auth():
        g._req_started = time.time()
        if request.method == "OPTIONS":
            resp = make_response("", 204)
            resp.headers["Access-Control-Allow-Origin"] = "*"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = (
                "Content-Type, Authorization, X-API-Key, xi-api-key"
            )
            resp.headers["Access-Control-Max-Age"] = "86400"
            return resp

        path = request.path or ""
        is_protected_route = path.startswith("/api/") or path.startswith("/v1/")
        public_routes = {
            "/api/health",
            "/api/docs",
            "/api/openapi.json",
            "/docs",
            "/openapi.json",
        }
        if not is_protected_route or path in public_routes:
            return None

        with pool._lock:
            configured_key = str(pool.config.get("api_key") or "").strip()
        if not configured_key:
            return None
        if _is_loopback(request.remote_addr):
            return None

        provided = _extract_provided_key()
        if not provided or not hmac.compare_digest(provided, configured_key):
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "需要提供有效的内网 API Key（请通过 X-API-Key 或 Authorization: Bearer 传递）",
                        "code": "unauthorized",
                    }
                ),
                401,
            )
        return None

    @app.errorhandler(PoolError)
    def handle_pool_error(exc: PoolError):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": exc.message,
                    "code": exc.code,
                    "detail": exc.detail,
                    "account_id": exc.account_id,
                }
            ),
            exc.status_code,
        )

    @app.errorhandler(404)
    def handle_404(_exc):
        if request.path.startswith("/api/") or request.path.startswith("/v1/"):
            return jsonify({"ok": False, "error": "API 不存在", "code": "not_found"}), 404
        return jsonify({"ok": False, "error": "页面不存在", "code": "not_found"}), 404

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        if request.path.startswith("/api/") or request.path.startswith("/v1/"):
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": exc.description or "请求错误",
                        "code": exc.name.lower().replace(" ", "_"),
                    }
                ),
                exc.code or 500,
            )
        return exc

    @app.errorhandler(Exception)
    def handle_exception(exc):
        if isinstance(exc, HTTPException):
            return handle_http_error(exc)
        app.logger.exception("Unhandled API error: %s", exc)
        return (
            jsonify(
                {
                    "ok": False,
                    "error": f"服务内部错误: {type(exc).__name__}: {exc}",
                    "code": "internal_error",
                }
            ),
            500,
        )

    @app.after_request
    def add_headers(response: Response):
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, Authorization, X-API-Key, xi-api-key"
        )
        response.headers["Access-Control-Expose-Headers"] = (
            "X-Audio-Id, X-Audio-Url, X-Account-Id, X-Voice-Id, X-Model-Id, "
            "X-Endpoint-Kind, X-Output-Format, X-Characters"
        )
        path = request.path or ""
        if path.startswith("/api/") or path.startswith("/v1/"):
            response.headers["Cache-Control"] = "no-store"

        # Print clean HTTP request logs to terminal (skip noisy 1.4s state polling & static assets).
        noisy = path in {"/api/state", "/api/health"} or path.startswith("/ui/") or request.method == "OPTIONS"
        if not noisy or response.status_code >= 400:
            elapsed = time.time() - float(getattr(g, "_req_started", time.time()))
            size = response.calculate_content_length()
            size_txt = f"{size} bytes, " if size is not None else ""
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
            remote = request.remote_addr or "-"
            try:
                if sys.stdout is not None:
                    sys.stdout.write(
                        f"{ts} [HTTP] {remote} {request.method} {path} -> {response.status_code} ({size_txt}{elapsed:.2f}s)\n"
                    )
                    sys.stdout.flush()
            except Exception:
                pass
        return response

    def _build_tts_response(audio: bytes, meta: dict[str, Any], response_format: str) -> Response:
        if response_format == "json":
            base = request_base_url()
            audio_url = str(meta.get("audio_url") or "")
            return jsonify(
                {
                    "ok": True,
                    "id": meta.get("id") or "",
                    "account_id": meta.get("account_id") or "",
                    "account_label": meta.get("account_label") or "",
                    "voice_id": meta.get("voice_id") or "",
                    "model_id": meta.get("model_id") or "",
                    "endpoint_kind": meta.get("endpoint_kind") or "",
                    "output_format": meta.get("output_format") or DEFAULT_OUTPUT_FORMAT,
                    "language_code": meta.get("language_code") or "",
                    "characters": int(meta.get("characters") or 0),
                    "bytes": len(audio),
                    "content_type": meta.get("content_type") or "audio/mpeg",
                    "audio_url": audio_url,
                    "download_url": f"{base}{audio_url}" if base and audio_url else audio_url,
                    "audio_base64": base64.b64encode(audio).decode("ascii"),
                }
            )

        content_type = meta.get("content_type") or "audio/mpeg"
        if "json" in content_type.lower():
            content_type = "audio/mpeg"
        response = make_response(audio)
        response.headers["Content-Type"] = content_type
        response.headers["Content-Length"] = str(len(audio))
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Audio-Id"] = str(meta.get("id") or "")
        response.headers["X-Audio-Url"] = str(meta.get("audio_url") or "")
        response.headers["X-Account-Id"] = str(meta.get("account_id") or "")
        response.headers["X-Voice-Id"] = str(meta.get("voice_id") or "")
        response.headers["X-Model-Id"] = str(meta.get("model_id") or "")
        response.headers["X-Endpoint-Kind"] = str(meta.get("endpoint_kind") or "")
        response.headers["X-Output-Format"] = str(meta.get("output_format") or DEFAULT_OUTPUT_FORMAT)
        response.headers["X-Characters"] = str(meta.get("characters") or 0)
        return response

    def _run_tts_from_payload(data: dict[str, Any], *, force_mode: str | None = None) -> Response:
        text = str(data.get("text") or "").strip()
        voice_id = str(data.get("voice_id") or data.get("voice") or "").strip()
        model_id = str(data.get("model_id") or data.get("model") or DEFAULT_MODEL).strip()
        endpoint_mode = (force_mode or str(data.get("endpoint_mode") or "auto")).strip().lower()
        account_id = str(data.get("account_id") or "").strip() or None
        language_code = str(data.get("language_code") or "").strip() or None
        output_format = str(
            data.get("output_format") or request.args.get("output_format") or DEFAULT_OUTPUT_FORMAT
        ).strip()
        response_format = str(
            data.get("response_format") or request.args.get("format") or "audio"
        ).strip().lower()

        vs = data.get("voice_settings") if isinstance(data.get("voice_settings"), dict) else {}
        stability = _clamp_float(
            data.get("stability", vs.get("stability", 0.5)), 0.5, 0.0, 1.0
        )
        similarity_boost = _clamp_float(
            data.get("similarity_boost", data.get("similarity", vs.get("similarity_boost", 0.75))),
            0.75,
            0.0,
            1.0,
        )
        style = _clamp_float(data.get("style", vs.get("style", 0.0)), 0.0, 0.0, 1.0)
        speed = _clamp_float(data.get("speed", vs.get("speed", 1.0)), 1.0, 0.7, 1.2)
        use_speaker_boost = _parse_bool(
            data.get("use_speaker_boost", vs.get("use_speaker_boost")), True
        )
        inputs = data.get("inputs") if isinstance(data.get("inputs"), list) else None

        audio, meta = pool.synthesize(
            text,
            voice_id,
            model_id=model_id,
            account_id=account_id,
            endpoint_mode=endpoint_mode,
            stability=stability,
            similarity_boost=similarity_boost,
            style=style,
            speed=speed,
            use_speaker_boost=use_speaker_boost,
            output_format=output_format,
            language_code=language_code,
            inputs=inputs,
        )
        return _build_tts_response(audio, meta, response_format)

    # ------------------------------------------------------------------ UI & Docs
    @app.get("/")
    def index():
        return send_from_directory(ui_path, "index.html")

    @app.get("/ui/<path:filename>")
    def ui_asset(filename: str):
        return send_from_directory(ui_path, filename)

    @app.get("/audio/<path:filename>")
    def audio_asset(filename: str):
        return send_from_directory(pool.audio_dir, filename, conditional=True)

    @app.get("/docs")
    @app.get("/api/docs")
    def api_docs():
        net = network_info()
        html_text = render_docs_html(
            request_base_url() or net["primary_url"],
            net["lan_urls"] or [net["local_url"]],
            auth_enabled=bool(net["auth_enabled"]),
        )
        return Response(html_text, mimetype="text/html; charset=utf-8")

    @app.get("/openapi.json")
    @app.get("/api/openapi.json")
    def openapi_json():
        net = network_info()
        spec = build_openapi_spec(
            request_base_url() or net["primary_url"],
            auth_enabled=bool(net["auth_enabled"]),
        )
        return jsonify(spec)

    # ------------------------------------------------------------------ system / metadata
    @app.get("/api/health")
    def health():
        net = network_info()
        return jsonify(
            {
                "ok": True,
                "service": "elevenlabs-account-pool",
                "accounts": len(pool.accounts),
                "active_tasks": sum(
                    1
                    for t in pool.tasks.values()
                    if t.get("status") in {"queued", "running", "needs_human"}
                ),
                "network": net,
            }
        )

    @app.get("/api/state")
    def state():
        payload = pool.state()
        payload["network"] = network_info()
        return jsonify(payload)

    @app.get("/api/pool/status")
    def pool_status():
        return jsonify(pool.pool_status())

    @app.get("/api/models")
    def models_meta():
        return jsonify(
            {
                "ok": True,
                "default_model": DEFAULT_MODEL,
                "default_output_format": DEFAULT_OUTPUT_FORMAT,
                "models": MODEL_CATALOG,
                "output_formats": OUTPUT_FORMATS,
                "languages": LANGUAGE_OPTIONS,
            }
        )

    @app.get("/api/history")
    def history_list():
        limit = max(1, min(120, int(request.args.get("limit", 30) or 30)))
        base = request_base_url()
        with pool._lock:
            items = list(reversed(pool.history[-limit:]))
        enriched = []
        for item in items:
            row = dict(item)
            audio_url = str(row.get("audio_url") or "")
            if base and audio_url:
                row["download_url"] = f"{base}{audio_url}"
            enriched.append(row)
        return jsonify({"ok": True, "history": enriched, "count": len(enriched)})

    # ------------------------------------------------------------------ accounts
    @app.post("/api/accounts/import")
    def import_accounts():
        data = json_body()
        text = str(data.get("text") or "")
        if not text.strip():
            raise PoolError(
                "请粘贴账号，每行一个：邮箱----密码",
                status_code=400,
                code="empty_import",
            )
        added = pool.import_accounts(text)
        return jsonify({"ok": True, "added": added, "count": len(added)}), 201

    @app.delete("/api/accounts/<account_id>")
    def delete_account(account_id: str):
        pool.delete_account(account_id)
        return jsonify({"ok": True})

    @app.post("/api/accounts/<account_id>/login")
    def login_account(account_id: str):
        task_id = pool.queue_login(account_id)
        return jsonify({"ok": True, "task_id": task_id}), 202

    @app.post("/api/login-all")
    def login_all():
        data = json_body()
        task_ids = pool.queue_login_all(force=bool(data.get("force")))
        return jsonify({"ok": True, "task_ids": task_ids}), 202

    @app.post("/api/accounts/<account_id>/refresh-token")
    def refresh_token(account_id: str):
        account = pool.refresh_token(account_id)
        return jsonify({"ok": True, "account": account})

    @app.post("/api/accounts/<account_id>/credit")
    def refresh_credit(account_id: str):
        account = pool.refresh_credit(account_id)
        return jsonify({"ok": True, "account": account})

    @app.post("/api/accounts/<account_id>/refresh")
    def refresh_account(account_id: str):
        data = json_body()
        do_tokens = bool(data.get("tokens", True))
        do_credits = bool(data.get("credits", True))
        token_account = None
        if do_tokens:
            token_account = pool.refresh_token(account_id)
        account = pool.refresh_credit(account_id) if do_credits else token_account
        if account is None:
            account = pool.get_account_public(account_id)
        return jsonify({"ok": True, "account": account})

    @app.post("/api/refresh-all")
    def refresh_all():
        data = json_body()
        result = pool.refresh_all(
            tokens=bool(data.get("tokens", True)),
            credits=bool(data.get("credits", True)),
        )
        return jsonify({"ok": bool(result.get("ok")), **result})

    @app.get("/api/accounts/<account_id>")
    def account_detail(account_id: str):
        return jsonify({"ok": True, "account": pool.get_account_public(account_id)})

    @app.post("/api/accounts/<account_id>/config")
    def account_config(account_id: str):
        _ = account_id
        return jsonify({"ok": False, "error": "暂未开放账号级配置", "code": "not_supported"}), 400

    # ------------------------------------------------------------------ endpoints
    @app.get("/api/endpoints")
    def endpoints():
        return jsonify({"ok": True, "endpoints": pool.endpoints_snapshot()})

    @app.post("/api/sniff")
    def sniff():
        data = json_body()
        account_id = str(data.get("account_id") or "").strip()
        duration = data.get("duration")
        if not account_id:
            with pool._lock:
                candidates = [a for a in pool.accounts if a.get("refresh_token")]
            if not candidates:
                raise PoolError(
                    "没有已登录账号可用于抓包，请先登录一个账号。",
                    status_code=409,
                    code="no_login",
                )
            account_id = candidates[0]["id"]
        task_id = pool.queue_capture(account_id, float(duration) if duration else None)
        return jsonify({"ok": True, "task_id": task_id}), 202

    # ------------------------------------------------------------------ generation
    @app.get("/api/voices")
    @app.get("/v1/voices")
    def voices():
        force = request.args.get("force", "").lower() in {"1", "true", "yes"}
        try:
            items = pool.list_voices(force=force)
        except PoolError:
            raise
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc), "voices": []}), 200
        return jsonify({"ok": True, "voices": items})

    @app.post("/api/tts")
    @app.post("/api/v1/tts")
    def tts():
        return _run_tts_from_payload(json_body())

    @app.post("/api/v1/dialogue")
    def dialogue():
        data = json_body()
        if not isinstance(data.get("inputs"), list) or not data.get("inputs"):
            raise PoolError(
                "请提供非空的 inputs 数组，每项包含 text 和 voice_id",
                status_code=400,
                code="missing_inputs",
            )
        return _run_tts_from_payload(data, force_mode="web")

    @app.post("/v1/text-to-speech/<voice_id>")
    @app.post("/v1/text-to-speech/<voice_id>/stream")
    def elevenlabs_compat_tts(voice_id: str):
        data = json_body()
        data["voice_id"] = voice_id
        if "output_format" not in data and request.args.get("output_format"):
            data["output_format"] = request.args.get("output_format")
        return _run_tts_from_payload(data)

    @app.post("/v1/audio/speech")
    def openai_compat_speech():
        data = json_body()
        text = str(data.get("input") or data.get("text") or "").strip()
        voice = str(data.get("voice") or data.get("voice_id") or "pNInz6obpgDQGcFmaJgB").strip()
        raw_model = str(data.get("model") or data.get("model_id") or DEFAULT_MODEL).strip()
        model_id = raw_model if raw_model in AVAILABLE_MODELS else DEFAULT_MODEL
        speed = _clamp_float(data.get("speed", 1.0), 1.0, 0.7, 1.2)
        fmt_req = str(data.get("response_format") or "mp3").strip().lower()
        fmt_map = {
            "mp3": "mp3_44100_128",
            "pcm": "pcm_16000",
            "ulaw": "ulaw_8000",
        }
        output_format = fmt_map.get(fmt_req, fmt_req if fmt_req.startswith(("mp3_", "pcm_", "ulaw_")) else DEFAULT_OUTPUT_FORMAT)
        payload = {
            "text": text,
            "voice_id": voice,
            "model_id": model_id,
            "speed": speed,
            "output_format": output_format,
            "endpoint_mode": "classic" if abs(speed - 1.0) > 1e-3 and model_id not in {"eleven_v4_exp_baseref_pi"} else "auto",
            "response_format": "audio",
        }
        return _run_tts_from_payload(payload)

    # ------------------------------------------------------------------ settings / tasks
    @app.post("/api/config")
    def update_config():
        data = json_body()
        config = pool.update_config(data)
        return jsonify({"ok": True, "config": config, "network": network_info()})

    @app.get("/api/tasks")
    def tasks():
        return jsonify({"ok": True, "tasks": pool.list_tasks()})

    return app
