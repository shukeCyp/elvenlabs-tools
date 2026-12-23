from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import BrowserContext, Page, sync_playwright

from .constants import (
    ELEVENLABS_REFERER,
    SIGN_IN_PAGE,
    SPEECH_PAGE,
)

EventCallback = Callable[[str, str, dict[str, Any]], None]

EXTRACT_FIREBASE_JS = r"""
async () => {
  const results = [];
  const seen = new Set();
  function addToken(stm, source, user) {
    if (!stm || typeof stm !== 'object') return;
    const refresh = typeof stm.refreshToken === 'string' ? stm.refreshToken.trim() : '';
    const access = typeof stm.accessToken === 'string' ? stm.accessToken.trim() : '';
    if (!refresh && !access) return;
    const key = refresh || access;
    if (seen.has(key)) return;
    seen.add(key);
    results.push({
      refresh_token: refresh,
      access_token: access,
      expiration_time: stm.expirationTime || 0,
      email: (user && user.email) || '',
      uid: (user && user.uid) || '',
      source: source
    });
  }
  function inspect(obj, source, depth) {
    if (!obj || typeof obj !== 'object' || depth > 8) return;
    if (obj.stsTokenManager) addToken(obj.stsTokenManager, source, obj);
    if (obj.user && obj.user.stsTokenManager) addToken(obj.user.stsTokenManager, source, obj.user);
    if (obj.authUser && obj.authUser.stsTokenManager) addToken(obj.authUser.stsTokenManager, source, obj.authUser);
    for (const key of ['user', 'authUser', 'value', 'currentUser', 'auth']) {
      if (obj[key] && typeof obj[key] === 'object') inspect(obj[key], source, depth + 1);
    }
  }
  for (const [name, store] of [['localStorage', localStorage], ['sessionStorage', sessionStorage]]) {
    try {
      for (let i = 0; i < store.length; i++) {
        const key = store.key(i);
        if (!key || !key.toLowerCase().includes('firebase')) continue;
        const raw = store.getItem(key);
        if (!raw) continue;
        try { inspect(JSON.parse(raw), name + ':' + key, 0); } catch (e) {}
      }
    } catch (e) {}
  }
  try {
    const dbs = indexedDB.databases ? await indexedDB.databases() : [];
    for (const info of dbs) {
      const name = info && info.name;
      if (!name || !/firebase/i.test(name)) continue;
      let db;
      try {
        db = await new Promise((resolve) => {
          const req = indexedDB.open(name);
          req.onsuccess = () => resolve(req.result);
          req.onerror = () => resolve(null);
        });
      } catch (e) { continue; }
      if (!db) continue;
      for (const storeName of Array.from(db.objectStoreNames)) {
        let rows = [];
        try {
          rows = await new Promise((resolve) => {
            const tx = db.transaction(storeName, 'readonly');
            const req = tx.objectStore(storeName).getAll();
            req.onsuccess = () => resolve(req.result || []);
            req.onerror = () => resolve([]);
          });
        } catch (e) { rows = []; }
        for (const row of rows) inspect(row, 'idb:' + name + '/' + storeName, 0);
      }
      try { db.close(); } catch (e) {}
    }
  } catch (e) {}
  return { tokens: results, href: location.href };
}
"""


class LoginError(RuntimeError):
    pass


def _emit(on_event: EventCallback | None, kind: str, message: str, **data: Any) -> None:
    if not on_event:
        return
    try:
        on_event(kind, message, data)
    except Exception:
        pass


def _launch_context(playwright, profile_dir: str, headless: bool) -> BrowserContext:
    os.makedirs(profile_dir, exist_ok=True)
    common = dict(
        user_data_dir=profile_dir,
        headless=headless,
        locale="en-US",
        viewport={"width": 1440, "height": 960},
        accept_downloads=True,
        ignore_default_args=["--enable-automation"],
        args=[
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--disable-features=PasswordLeakDetection,PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-popup-blocking",
            "--lang=en-US",
        ],
    )
    last_error: Exception | None = None
    for channel in ("chrome", "msedge", None):
        try:
            if channel:
                context = playwright.chromium.launch_persistent_context(
                    channel=channel,
                    **common,
                )
            else:
                context = playwright.chromium.launch_persistent_context(**common)
            break
        except Exception as exc:
            last_error = exc
    else:
        raise LoginError(
            "无法启动浏览器。请确认本机已安装 Google Chrome 或 Microsoft Edge，或执行 "
            "`playwright install chromium`。"
            f" 错误: {last_error}"
        ) from last_error
    try:
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
    except Exception:
        pass
    return context


def _page_text(page: Page, limit: int = 5000) -> str:
    try:
        return page.locator("body").inner_text(timeout=1500)[:limit]
    except Exception:
        return ""


def _first_visible(page: Page, selector: str):
    try:
        locator = page.locator(selector)
        count = min(locator.count(), 8)
        for i in range(count):
            item = locator.nth(i)
            try:
                if item.is_visible():
                    return item
            except Exception:
                continue
    except Exception:
        pass
    return None


def _click_role(page: Page, names: tuple[str, ...], *, roles: tuple[str, ...] = ("button",), timeout_ms: int = 2500) -> bool:
    pattern = re.compile("|".join(names), re.I)
    for role in roles:
        try:
            locator = page.get_by_role(role, name=pattern)
            for i in range(min(locator.count(), 6)):
                item = locator.nth(i)
                try:
                    if item.is_visible() and item.is_enabled():
                        item.click(timeout=timeout_ms)
                        return True
                except Exception:
                    continue
        except Exception:
            continue
    return False


def _sink_merge(sink: dict[str, Any], key: str, entry: dict[str, Any]) -> None:
    sink[key] = entry


def _make_sniffer(sink: dict[str, Any]):
    def on_response(response) -> None:
        try:
            request = response.request
            url = request.url
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            path = parsed.path or ""
            now = time.time()

            if host == "securetoken.googleapis.com" and "/v1/token" in path:
                form: dict[str, str] = {}
                if request.post_data:
                    try:
                        parsed_form = parse_qs(request.post_data, keep_blank_values=True)
                        for k, values in parsed_form.items():
                            form[k] = "<refresh_token>" if k == "refresh_token" else (values[0] if values else "")
                    except Exception:
                        form = {}
                _sink_merge(
                    sink,
                    "refresh",
                    {
                        "label": "Firebase Token 刷新接口",
                        "method": request.method,
                        "url": url,
                        "form": form or {
                            "grant_type": "refresh_token",
                            "refresh_token": "<refresh_token>",
                        },
                        "source": "captured",
                        "captured_at": now,
                        "response_status": response.status,
                        "note": "已从浏览器网络请求中捕获；Origin/Referer 必须为 elevenlabs.io。",
                    },
                )
                return

            if not host.endswith("elevenlabs.io") or "/v1/" not in path:
                return

            clean_url = url.rstrip("?")
            entry: dict[str, Any] = {
                "method": request.method,
                "url": clean_url,
                "source": "captured",
                "captured_at": now,
                "response_status": response.status,
                "content_type": response.headers.get("content-type", ""),
                "auth": "Authorization: Bearer <firebase_id_token>",
            }
            request_headers = request.headers or {}
            entry["headers"] = {
                k: request_headers[k]
                for k in (
                    "content-type",
                    "accept",
                    "origin",
                    "referer",
                    "x-enhance-id",
                    "x-generation-actor",
                    "x-generation-surface",
                )
                if k in request_headers
            }
            if request.post_data:
                raw = request.post_data
                try:
                    body = json.loads(raw)
                    entry["body"] = body
                except Exception:
                    entry["body"] = raw[:2000]

            if "/v1/text-to-dialogue" in path:
                entry["label"] = "网页生成接口"
                entry["note"] = "从网页端 Speech Synthesis 网络请求抓到的 text-to-dialogue 接口。"
                existing = sink.get("generation")
                if not (isinstance(existing, dict) and existing.get("body") and not entry.get("body")):
                    _sink_merge(sink, "generation", entry)
            elif "/v1/text-to-speech/" in path:
                template = re.sub(
                    r"(/v1/text-to-speech/)[^/?]+",
                    r"\1{voice_id}",
                    url,
                    count=1,
                )
                entry["label"] = "经典 TTS 接口（备用）"
                entry["url"] = template
                entry["url_original"] = url
                entry["note"] = "从网页网络请求抓到的 text-to-speech 接口。"
                _sink_merge(sink, "classic_tts", entry)
            elif "/v1/user/subscription" in path:
                entry["label"] = "额度查询接口"
                entry["note"] = "读取账号 tier / character_count / character_limit。"
                _sink_merge(sink, "subscription", entry)
            elif path.rstrip("/").endswith("/v1/voices"):
                entry["label"] = "音色列表接口"
                entry["note"] = "账号可见音色。"
                _sink_merge(sink, "voices", entry)
        except Exception:
            pass

    return on_response


def _extract_tokens(page: Page, expected_email: str = "") -> dict[str, Any] | None:
    try:
        result = page.evaluate(EXTRACT_FIREBASE_JS)
    except Exception:
        return None
    if not isinstance(result, dict):
        return None
    tokens = [t for t in (result.get("tokens") or []) if isinstance(t, dict) and t.get("refresh_token")]
    if not tokens:
        return None
    email = (expected_email or "").strip().lower()
    if email:
        for token in tokens:
            if str(token.get("email") or "").strip().lower() == email:
                return token
    return tokens[0]


def _is_elevenlabs_url(url: str) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
        return host == "elevenlabs.io" or host.endswith(".elevenlabs.io")
    except Exception:
        return False


def _is_google_url(url: str) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
        return host == "accounts.google.com" or host.endswith(".accounts.google.com")
    except Exception:
        return False


def _try_extract_any(context: BrowserContext, expected_email: str = "") -> dict[str, Any] | None:
    for page in list(context.pages):
        try:
            if page.is_closed():
                continue
            if not _is_elevenlabs_url(page.url):
                continue
            token = _extract_tokens(page, expected_email)
            if token:
                return token
        except Exception:
            continue
    return None


def _pick_app_page(context: BrowserContext) -> Page:
    for page in context.pages:
        try:
            if not page.is_closed() and _is_elevenlabs_url(page.url):
                return page
        except Exception:
            continue
    for page in context.pages:
        try:
            if not page.is_closed():
                return page
        except Exception:
            continue
    return context.new_page()


def _safe_wait(context: BrowserContext, ms: int, preferred_page: Page | None = None) -> None:
    """Wait while pumping Playwright's sync event loop without crashing on closed tabs."""
    pages: list[Page] = []
    if preferred_page is not None:
        pages.append(preferred_page)
    try:
        for candidate in list(context.pages):
            if candidate not in pages:
                pages.append(candidate)
    except Exception:
        pass

    for candidate in pages:
        try:
            if not candidate.is_closed():
                candidate.wait_for_timeout(ms)
                return
        except Exception:
            continue
    time.sleep(ms / 1000.0)


def _open_google_page(
    context: BrowserContext,
    page: Page,
    *,
    email: str = "",
    deadline: float | None = None,
) -> tuple[Page | None, dict[str, Any] | None]:
    """Click 'Sign in with Google' and wait for either the Google OAuth page or an instant token."""
    google_btn_pattern = re.compile(r"(Sign in|Continue|Sign up)\s+with\s+Google", re.I)

    def _has_extra_open_page() -> bool:
        try:
            open_pages = [p for p in list(context.pages) if not p.is_closed()]
            return len(open_pages) > 1 or any(
                _is_google_url(p.url) or "/__/auth/handler" in (p.url or "")
                for p in open_pages
            )
        except Exception:
            return False

    for attempt in range(3):
        token = _try_extract_any(context, email)
        if token:
            return None, token

        if not _has_extra_open_page():
            clicked = False
            try:
                button = page.get_by_role("button", name=google_btn_pattern).first
                if button.count() and button.is_visible() and button.is_enabled():
                    button.click(timeout=8000)
                    clicked = True
            except Exception:
                clicked = False
            if not clicked:
                try:
                    link = page.get_by_text(google_btn_pattern).first
                    if link.count() and link.is_visible():
                        link.click(timeout=8000)
                except Exception:
                    pass

        remaining = (deadline - time.time()) if deadline else 90.0
        if remaining <= 0:
            break

        # First-load Firebase / Google can take 10-20s on a cold profile.
        # Only retry clicking if NO popup opened at all within 14s; once a popup
        # (e.g. elevenlabs.io/__/auth/handler) exists, wait patiently for Google.
        wait_limit = min(remaining, 45.0 if attempt == 0 else 30.0)
        no_popup_retry_at = time.time() + (14.0 if attempt < 2 else wait_limit)
        attempt_deadline = time.time() + wait_limit

        while time.time() < attempt_deadline:
            token = _try_extract_any(context, email)
            if token:
                return None, token

            google_page = _find_google_page(context)
            if google_page is not None:
                # Confirm the popup wasn't an ephemeral tab that immediately closed;
                # if it did close, check whether auto-login already produced a token.
                stable, fast_token = _confirm_google_page(context, google_page, email)
                if fast_token:
                    return None, fast_token
                if stable:
                    return google_page, None
                continue

            if time.time() >= no_popup_retry_at and not _has_extra_open_page():
                break

            _safe_wait(context, 350, preferred_page=page)

        _safe_wait(context, 800, preferred_page=page)

    token = _try_extract_any(context, email)
    if token:
        return None, token
    return _find_google_page(context), None


def _find_google_page(context: BrowserContext) -> Page | None:
    candidates: list[Page] = []
    try:
        for candidate in list(context.pages):
            try:
                if not candidate.is_closed() and _is_google_url(candidate.url):
                    candidates.append(candidate)
            except Exception:
                continue
    except Exception:
        return None
    return candidates[-1] if candidates else None


def _confirm_google_page(
    context: BrowserContext,
    candidate: Page,
    email: str = "",
) -> tuple[bool, dict[str, Any] | None]:
    """Briefly verify the Google OAuth popup is stable without breaking fast auto-login."""
    stable_until = time.time() + 1.0
    while time.time() < stable_until:
        token = _try_extract_any(context, email)
        if token:
            return False, token
        try:
            if candidate.is_closed():
                return False, _try_extract_any(context, email)
        except Exception:
            return False, _try_extract_any(context, email)
        _safe_wait(context, 220, preferred_page=candidate)
    try:
        return (not candidate.is_closed()), _try_extract_any(context, email)
    except Exception:
        return False, _try_extract_any(context, email)


def _wait_google_page(
    context: BrowserContext,
    timeout: float,
    *,
    preferred_page: Page | None = None,
    email: str = "",
) -> Page | None:
    """Wait for a stable Google OAuth page while pumping Playwright's event loop."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if email and _try_extract_any(context, email):
            return None
        candidate = _find_google_page(context)
        if candidate is not None:
            stable, fast_token = _confirm_google_page(context, candidate, email)
            if fast_token:
                return None
            if stable:
                return candidate
            continue
        _safe_wait(context, 250, preferred_page=preferred_page)
    return None


_CHALLENGE_MARKERS = (
    "type the text you hear or see",
    "enter the characters you see",
    "confirm you're not a robot",
    "confirm you’re not a robot",
    "i'm not a robot",
    "i’m not a robot",
    "this browser or app may not be secure",
    "couldn't sign you in",
    "couldn’t sign you in",
    "verify it’s you",
    "verify it's you",
    "verify your identity",
    "2-step verification",
    "choose how you want to sign in",
    "select a verification method",
    "enter a verification code",
    "get a verification code",
    "use your phone to sign in",
    "tap yes on your phone",
    "open the gmail app",
    "we didn’t recognize this device",
    "we didn't recognize this device",
    "check your phone",
    "confirm your recovery",
    "captcha",
    "recaptcha",
    "验证您的身份",
    "确认您不是机器人",
    "输入您看到的文字",
    "输入您听到的文字",
    "两步验证",
    "获取验证码",
    "输入验证码",
    "此浏览器或应用可能不安全",
)

_CHALLENGE_URL_PARTS = (
    "/challenge/recaptcha",
    "/challenge/totp",
    "/challenge/dp",
    "/challenge/ipp",
    "/challenge/kpe",
    "/challenge/selection",
    "/challenge/bc",
    "/challenge/az",
    "/challenge/sq",
    "/challenge/ootp",
    "/signin/rejected",
)

_FATAL_MARKERS = (
    "couldn't find your google account",
    "couldn’t find your google account",
    "wrong password",
    "incorrect password",
    "enter a valid email",
    "this account has been disabled",
    "your account has been disabled",
    "there was an unexpected error",
    "找不到您的 google 账号",
    "密码错误",
)

_CONSENT_BUTTONS = (
    "Continue",
    "Allow",
    "I agree",
    "I understand",
    "Accept",
    "Confirm",
    "Not now",
    "继续",
    "允许",
    "我明白",
    "接受",
    "确认",
    "以后再说",
)


def _has_challenge(page: Page, text: str) -> bool:
    low = (text or "").lower()
    if any(marker in low for marker in _CHALLENGE_MARKERS):
        return True
    try:
        url = (page.url or "").lower()
        if any(part in url for part in _CHALLENGE_URL_PARTS):
            return True
    except Exception:
        pass
    try:
        if _first_visible(page, 'input[name="ca"], img[src*="Captcha"], iframe[src*="recaptcha"]'):
            return True
    except Exception:
        pass
    return False


def _wait_human(
    page: Page,
    context: BrowserContext,
    app_page: Page,
    email: str,
    on_event: EventCallback | None,
    *,
    human_timeout: float,
    human_started: float,
) -> float:
    if human_started <= 0:
        human_started = time.time()
        try:
            url = page.url
        except Exception:
            url = ""
        _emit(
            on_event,
            "human",
            "Google 要求人工验证，请在打开的浏览器中完成验证；完成后程序会自动继续。",
            url=url,
        )
    if time.time() - human_started > human_timeout:
        raise LoginError("Google 人工验证超时")
    if _try_extract_any(context, email):
        return human_started
    _safe_wait(context, 1500, preferred_page=app_page)
    return human_started


def _google_flow(
    context: BrowserContext,
    page: Page,
    email: str,
    password: str,
    *,
    on_event: EventCallback | None,
    human_timeout: float,
    deadline: float,
) -> dict[str, Any]:
    google_page, fast_token = _open_google_page(
        context,
        page,
        email=email,
        deadline=deadline,
    )
    if fast_token:
        return fast_token
    if google_page is None:
        raise LoginError("未能打开 Google 登录页（可能被弹窗拦截或网络问题）")

    _emit(on_event, "progress", "已打开 Google 登录页，开始填写邮箱")
    email_submitted = False
    password_submitted = False
    human_started = 0.0
    last_progress = time.time()

    while time.time() < deadline:
        token = _try_extract_any(context, email)
        if token:
            return token

        try:
            closed = google_page.is_closed()
        except Exception:
            closed = True

        if closed:
            # Popup closed: either OAuth just completed (most common after password/consent),
            # or Firebase swapped popups. Poll for both token and replacement concurrently.
            wait_end = min(deadline, time.time() + (25.0 if password_submitted else 15.0))
            navigated = False
            close_started = time.time()
            replacement: Page | None = None
            while time.time() < wait_end:
                token = _try_extract_any(context, email)
                if token:
                    return token
                if not password_submitted:
                    replacement = _find_google_page(context)
                    if replacement is not None:
                        break
                if (
                    not navigated
                    and time.time() - close_started > 8.0
                    and "elevenlabs.io/app" not in (page.url or "")
                ):
                    try:
                        page.goto(SPEECH_PAGE, wait_until="domcontentloaded", timeout=30000)
                    except Exception:
                        pass
                    navigated = True
                _safe_wait(context, 500, preferred_page=page)

            if replacement is not None:
                google_page = replacement
                email_submitted = False
                password_submitted = False
                human_started = 0.0
                last_progress = time.time()
                _emit(on_event, "progress", "Google 登录窗口已切换，继续自动填写")
                continue

            token = _try_extract_any(context, email)
            if token:
                return token
            raise LoginError("Google 登录窗口已关闭，但没有拿到 ElevenLabs 登录态")

        try:
            current_url = google_page.url or ""
        except Exception:
            current_url = ""

        # Popup/tab is already redirecting back through ElevenLabs OAuth handler.
        if _is_elevenlabs_url(current_url):
            last_progress = time.time()
            _safe_wait(context, 600, preferred_page=page)
            continue

        text = _page_text(google_page)
        low = text.lower()

        if _has_challenge(google_page, text):
            human_started = _wait_human(
                google_page,
                context,
                page,
                email,
                on_event,
                human_timeout=human_timeout,
                human_started=human_started,
            )
            last_progress = time.time()
            continue

        if human_started > 0:
            human_started = 0.0
            # Reset submission flags so if Google re-prompts for email/password after
            # human verification, the automation can continue smoothly.
            email_submitted = False
            password_submitted = False
            last_progress = time.time()
            _emit(on_event, "progress", "人工验证已通过，继续自动登录")

        # Account chooser can appear when the browser profile already has a Google session.
        if not email_submitted and not _first_visible(
            google_page, 'input[type="email"], input[name="identifier"]'
        ):
            if "choose an account" in low or "选择账号" in text:
                try:
                    account_item = google_page.get_by_text(email, exact=False).first
                    if account_item.count() and account_item.is_visible():
                        account_item.click(timeout=4000)
                        _safe_wait(context, 2200, preferred_page=page)
                        password_submitted = False
                        last_progress = time.time()
                        continue
                except Exception:
                    pass
                if _click_role(
                    google_page,
                    ("Use another account", "使用其他账号"),
                    roles=("button", "link"),
                ):
                    _safe_wait(context, 2200, preferred_page=page)
                    last_progress = time.time()
                    continue

        password_input = _first_visible(
            google_page,
            'input[name="Passwd"], input[type="password"]',
        )
        if password_input is not None and not password_submitted:
            try:
                password_input.click(timeout=4000)
                password_input.fill("", timeout=4000)
                password_input.type(password, delay=45, timeout=12000)
                _safe_wait(context, 500, preferred_page=page)
                if not _click_role(google_page, ("Next", "下一步")):
                    try:
                        password_input.press("Enter", timeout=4000)
                    except Exception:
                        pass
                password_submitted = True
                human_started = 0.0
                last_progress = time.time()
                _emit(on_event, "progress", "已提交密码，等待 Google 返回")
                _safe_wait(context, 3000, preferred_page=page)
            except Exception:
                # Popup may have closed or navigated mid-interaction; re-check next tick.
                _safe_wait(context, 500, preferred_page=page)
            continue

        email_input = _first_visible(
            google_page,
            'input[type="email"], input[name="identifier"]',
        )
        if email_input is not None and not email_submitted:
            try:
                email_input.click(timeout=4000)
                email_input.fill("", timeout=4000)
                email_input.type(email, delay=40, timeout=12000)
                _safe_wait(context, 600, preferred_page=page)
                if not _click_role(google_page, ("Next", "下一步")):
                    try:
                        email_input.press("Enter", timeout=4000)
                    except Exception:
                        pass
                email_submitted = True
                human_started = 0.0
                last_progress = time.time()
                _emit(on_event, "progress", "已提交 Google 邮箱，等待下一步")
                _safe_wait(context, 3000, preferred_page=page)
            except Exception:
                _safe_wait(context, 500, preferred_page=page)
            continue

        fatal = next((marker for marker in _FATAL_MARKERS if marker in low), None)
        if fatal:
            first_lines = " | ".join(line.strip() for line in text.splitlines() if line.strip())[:500]
            raise LoginError(f"Google 登录失败: {fatal} ({first_lines})")

        if email_input is None and password_input is None:
            if _click_role(google_page, _CONSENT_BUTTONS, roles=("button", "link")):
                _emit(on_event, "progress", "已处理 Google 授权确认")
                last_progress = time.time()
                _safe_wait(context, 2500, preferred_page=page)
                continue

        # A page that says "Welcome" but has no visible fields can simply be loading.
        if time.time() - last_progress > 45:
            raise LoginError("Google 登录页长时间没有进展，请重试或手动完成验证")
        _safe_wait(context, 1200, preferred_page=page)

    raise LoginError("Google 登录流程超时")


def _wait_for_token(
    context: BrowserContext,
    page: Page,
    email: str,
    timeout: float,
) -> dict[str, Any] | None:
    deadline = time.time() + timeout
    navigated = False
    while time.time() < deadline:
        token = _try_extract_any(context, email)
        if token:
            return token
        try:
            if not navigated and "elevenlabs.io/app" not in (page.url or ""):
                # The OAuth popup may close and the original tab can be left on sign-in.
                # Navigating to the app once is enough to let the callback settle.
                page.goto(SPEECH_PAGE, wait_until="domcontentloaded", timeout=45000)
                navigated = True
        except Exception:
            navigated = True
        _safe_wait(context, 1000, preferred_page=page)
    return _try_extract_any(context, email)


def _ensure_session(
    context: BrowserContext,
    email: str,
    password: str,
    *,
    on_event: EventCallback | None,
    headless: bool,
    human_timeout: float,
    deadline: float,
) -> tuple[dict[str, Any], Page]:
    page = _pick_app_page(context)
    try:
        page.goto(SPEECH_PAGE, wait_until="domcontentloaded", timeout=60000)
    except Exception:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    _safe_wait(context, 2000, preferred_page=page)

    token = _extract_tokens(page, email) or _try_extract_any(context, email)
    if token:
        _emit(on_event, "progress", "检测到已有 ElevenLabs 登录态")
        return token, page

    try:
        if "/app/sign-in" not in (page.url or ""):
            page.goto(SIGN_IN_PAGE, wait_until="domcontentloaded", timeout=45000)
        try:
            page.get_by_role(
                "button",
                name=re.compile(r"(Sign in|Continue|Sign up)\s+with\s+Google", re.I),
            ).first.wait_for(state="visible", timeout=15000)
        except Exception:
            pass
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
    except Exception:
        try:
            page.goto(SIGN_IN_PAGE, wait_until="domcontentloaded", timeout=45000)
        except Exception:
            pass
    _safe_wait(context, 1500, preferred_page=page)

    # Some profiles already have an ElevenLabs session even if the page took a
    # moment to redirect. Check once more before invoking Google.
    token = _try_extract_any(context, email)
    if token:
        return token, page

    if not password:
        raise LoginError("该账号没有保存密码，请先在界面中导入邮箱----密码，或手动登录。")

    _emit(on_event, "progress", "未检测到登录态，准备使用 Google OAuth 登录")
    token = _google_flow(
        context,
        page,
        email,
        password,
        on_event=on_event,
        human_timeout=human_timeout,
        deadline=deadline,
    )
    page.wait_for_timeout(1500)
    # Load the speech page once after login. This also gives the network sniffer
    # a chance to observe subscription/voices requests.
    try:
        app_page = _pick_app_page(context)
        if app_page is not page:
            page = app_page
        if "/app/speech-synthesis" not in page.url:
            page.goto(SPEECH_PAGE, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
    except Exception:
        pass
    return token, page


def login_account(
    profile_dir: str,
    email: str,
    password: str,
    *,
    on_event: EventCallback | None = None,
    headless: bool = False,
    human_timeout: float = 300,
    overall_timeout: float = 420,
    endpoint_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sink: dict[str, Any] = endpoint_sink if endpoint_sink is not None else {}
    deadline = time.time() + overall_timeout
    with sync_playwright() as playwright:
        context = _launch_context(playwright, profile_dir, headless)
        try:
            context.on("response", _make_sniffer(sink))
            token, _page = _ensure_session(
                context,
                email,
                password,
                on_event=on_event,
                headless=headless,
                human_timeout=human_timeout,
                deadline=deadline,
            )
            _emit(on_event, "progress", "登录成功，已提取 Firebase 登录态")
            return {"token": token, "endpoints": sink}
        finally:
            try:
                context.close()
            except Exception:
                pass


def capture_endpoints(
    profile_dir: str,
    email: str,
    password: str,
    *,
    duration: float = 90,
    on_event: EventCallback | None = None,
    headless: bool = False,
    human_timeout: float = 300,
    overall_timeout: float = 480,
    endpoint_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Open the real web app, listen to its network traffic, and capture endpoints.

    The browser is left open for ``duration`` seconds. Clicking Generate once in
    the opened speech-synthesis page is enough; the waiter exits early as soon as
    a successful generation request is observed.
    """
    sink: dict[str, Any] = endpoint_sink if endpoint_sink is not None else {}
    deadline = time.time() + overall_timeout
    with sync_playwright() as playwright:
        context = _launch_context(playwright, profile_dir, headless)
        try:
            context.on("response", _make_sniffer(sink))
            token, page = _ensure_session(
                context,
                email,
                password,
                on_event=on_event,
                headless=headless,
                human_timeout=human_timeout,
                deadline=deadline,
            )
            try:
                if "/app/speech-synthesis" not in page.url:
                    page.goto(SPEECH_PAGE, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(2500)
            except Exception:
                pass

            _emit(
                on_event,
                "progress",
                "抓包浏览器已打开。请在 Speech Synthesis 页面点击一次 Generate；"
                f"最多监听 {int(duration)} 秒。",
                url=page.url,
            )
            end = time.time() + duration
            while time.time() < end:
                generation = sink.get("generation")
                if isinstance(generation, dict) and generation.get("response_status") == 200:
                    page.wait_for_timeout(1800)
                    break
                page.wait_for_timeout(1000)

            if isinstance(sink.get("generation"), dict):
                _emit(on_event, "progress", "已捕获生成接口，正在保存")
            else:
                _emit(
                    on_event,
                    "progress",
                    "监听结束，未捕获到生成请求；已保留内置生成接口配置。",
                )
            return {"token": token, "endpoints": sink}
        finally:
            try:
                context.close()
            except Exception:
                pass
