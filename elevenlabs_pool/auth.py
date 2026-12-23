from __future__ import annotations

import base64
import json
import time
from typing import Any

import requests

from .constants import (
    API_HEADERS,
    API_HOSTS,
    FIREBASE_HEADERS,
    FIREBASE_REFRESH_URL,
    QUOTA_MARKERS,
    SUBSCRIPTION_PATH,
    VOICES_PATH,
)


class AuthError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "",
        status: int = 0,
        invalid: bool = False,
        body: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.invalid = invalid
        self.body = body


class UpstreamError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        body: str = "",
        url: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body
        self.url = url
        self.headers = headers or {}


def _response_json(resp: requests.Response) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _firebase_error(resp: requests.Response) -> tuple[str, str]:
    data = _response_json(resp)
    err = data.get("error")
    if isinstance(err, dict):
        message = str(err.get("message") or err.get("status") or resp.text[:300])
        code = str(err.get("status") or "")
    else:
        message = str(data.get("message") or resp.text[:300])
        code = ""
    return message, code


def refresh_firebase(refresh_token: str, timeout: int = 30) -> dict[str, Any]:
    """Exchange a Firebase refresh token for a fresh short-lived bearer.

    ElevenLabs' browser app uses the Firebase ``id_token`` as
    ``Authorization: Bearer``.  The refresh endpoint requires an ElevenLabs
    Origin/Referer; without it Google returns 403 PERMISSION_DENIED.
    """
    if not refresh_token:
        raise AuthError("missing refresh token", code="missing_refresh_token", invalid=True)

    try:
        resp = requests.post(
            FIREBASE_REFRESH_URL,
            headers=FIREBASE_HEADERS,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token.strip(),
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise AuthError(f"Firebase refresh request failed: {exc}", code="network") from exc

    if resp.status_code != 200:
        message, code = _firebase_error(resp)
        upper = message.upper()
        invalid = any(
            marker in upper
            for marker in (
                "INVALID_REFRESH_TOKEN",
                "TOKEN_EXPIRED",
                "INVALID_GRANT",
                "USER_DISABLED",
                "USER_NOT_FOUND",
                "MISSING_REFRESH_TOKEN",
            )
        )
        raise AuthError(
            f"Firebase refresh rejected ({resp.status_code}): {message}",
            code=code or "refresh_rejected",
            status=resp.status_code,
            invalid=invalid,
            body=resp.text[:800],
        )

    data = _response_json(resp)
    id_token = str(data.get("id_token") or data.get("access_token") or "").strip()
    if not id_token:
        raise AuthError(
            f"Firebase refresh returned no token: {list(data.keys())}",
            code="no_token",
            invalid=True,
            body=resp.text[:800],
        )
    try:
        expires_in = int(float(data.get("expires_in") or 3600))
    except (TypeError, ValueError):
        expires_in = 3600

    rotated = str(data.get("refresh_token") or "").strip()
    return {
        "id_token": id_token,
        "access_token": str(data.get("access_token") or ""),
        "refresh_token": rotated or refresh_token,
        "expires_in": expires_in,
        "user_id": str(data.get("user_id") or ""),
    }


def bearer_headers(bearer: str, *, accept: str = "application/json") -> dict[str, str]:
    headers = dict(API_HEADERS)
    headers["Accept"] = accept
    headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _candidate_urls(urls: list[str] | tuple[str, ...] | None, path: str) -> list[str]:
    if urls:
        return [str(u) for u in urls if u]
    return [f"{host}{path}" for host in API_HOSTS]


def _terminal_auth_error(resp: requests.Response) -> bool:
    return resp.status_code in {401, 403}


def get_subscription(
    bearer: str,
    *,
    urls: list[str] | tuple[str, ...] | None = None,
    timeout: int = 30,
) -> tuple[dict[str, Any], str]:
    last: UpstreamError | None = None
    for url in _candidate_urls(urls, SUBSCRIPTION_PATH):
        try:
            resp = requests.get(
                url,
                headers=bearer_headers(bearer),
                timeout=timeout,
            )
        except requests.RequestException as exc:
            last = UpstreamError(f"subscription request failed: {exc}", url=url)
            continue
        if resp.status_code == 200:
            data = _response_json(resp)
            if not data:
                last = UpstreamError(
                    "subscription returned non-JSON body",
                    status=resp.status_code,
                    body=resp.text[:500],
                    url=url,
                )
                continue
            return data, url
        last = UpstreamError(
            f"subscription failed ({resp.status_code})",
            status=resp.status_code,
            body=resp.text[:800],
            url=url,
            headers=dict(resp.headers),
        )
        if _terminal_auth_error(resp):
            break
    raise last or UpstreamError("subscription request failed", url="")


def get_voices(
    bearer: str,
    *,
    urls: list[str] | tuple[str, ...] | None = None,
    timeout: int = 30,
) -> tuple[list[dict[str, Any]], str]:
    last: UpstreamError | None = None
    for url in _candidate_urls(urls, VOICES_PATH):
        try:
            resp = requests.get(
                url,
                headers=bearer_headers(bearer),
                timeout=timeout,
            )
        except requests.RequestException as exc:
            last = UpstreamError(f"voices request failed: {exc}", url=url)
            continue
        if resp.status_code == 200:
            data = _response_json(resp)
            voices = data.get("voices") if isinstance(data, dict) else None
            if not isinstance(voices, list):
                last = UpstreamError(
                    "voices response missing list",
                    status=resp.status_code,
                    body=resp.text[:500],
                    url=url,
                )
                continue
            normalized = []
            for voice in voices:
                if not isinstance(voice, dict) or not voice.get("voice_id"):
                    continue
                normalized.append(
                    {
                        "voice_id": str(voice.get("voice_id")),
                        "name": str(voice.get("name") or voice.get("voice_id")),
                        "labels": voice.get("labels") if isinstance(voice.get("labels"), dict) else {},
                        "preview_url": voice.get("preview_url") or "",
                    }
                )
            return normalized, url
        last = UpstreamError(
            f"voices failed ({resp.status_code})",
            status=resp.status_code,
            body=resp.text[:800],
            url=url,
            headers=dict(resp.headers),
        )
        if _terminal_auth_error(resp):
            break
    raise last or UpstreamError("voices request failed", url="")


def is_quota_error(status: int, body_text: str, headers: dict[str, str] | None = None) -> bool:
    if status == 402:
        return True
    low = (body_text or "").lower()
    return any(marker in low for marker in QUOTA_MARKERS)


def is_captcha_error(status: int, body_text: str) -> bool:
    if status not in {400, 401, 403, 422, 429}:
        return False
    low = (body_text or "").lower()
    return any(marker in low for marker in ("hcaptcha", "recaptcha", "captcha", "human verification"))


def is_audio_bytes(data: bytes) -> bool:
    if not data:
        return False
    if data[:3] == b"ID3":
        return True
    if len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        return True
    if data[:4] in (b"RIFF", b"OggS", b"fLaC"):
        return True
    return False


def _find_audio_base64(payload: Any, depth: int = 0) -> str | None:
    if depth > 5 or payload is None:
        return None
    if isinstance(payload, str):
        return None
    if isinstance(payload, list):
        for item in payload:
            found = _find_audio_base64(item, depth + 1)
            if found:
                return found
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("audio_base64", "audio_base_64", "audio", "data", "audio_base64_encoded"):
        value = payload.get(key)
        if isinstance(value, str) and len(value) > 32:
            if value.startswith("data:"):
                if "," in value:
                    return value.split(",", 1)[1]
            return value
    for key in ("result", "output", "response", "generation"):
        if key in payload:
            found = _find_audio_base64(payload[key], depth + 1)
            if found:
                return found
    return None


def extract_audio(content_type: str, body: bytes) -> bytes:
    """Return audio bytes from either a raw response or an audio_base64 JSON body."""
    ct = (content_type or "").lower()
    if body[:1] in (b"{", b"["):
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            payload = None
        if isinstance(payload, dict):
            encoded = _find_audio_base64(payload)
            if not encoded:
                raise ValueError(f"no audio field in JSON response: {list(payload.keys())[:12]}")
            try:
                decoded = base64.b64decode(encoded, validate=False)
            except Exception as exc:
                raise ValueError("audio_base64 could not be decoded") from exc
            if not decoded:
                raise ValueError("decoded audio is empty")
            return decoded

    if is_audio_bytes(body):
        return body
    if "audio/" in ct and body:
        return body
    if "octet-stream" in ct and body:
        try:
            decoded = base64.b64decode(body, validate=False)
            if is_audio_bytes(decoded):
                return decoded
        except Exception:
            pass
    if body and len(body) > 64:
        # Last resort: some endpoints return base64 without a JSON wrapper.
        try:
            decoded = base64.b64decode(body, validate=False)
            if is_audio_bytes(decoded):
                return decoded
        except Exception:
            pass
    raise ValueError(
        f"response is not recognizable audio (content-type={content_type!r}, bytes={len(body)})"
    )


def build_dialogue_payload(
    text: str,
    voice_id: str,
    *,
    model_id: str = "eleven_v3",
    stability: float = 0.5,
    similarity_boost: float | None = None,
    language_code: str | None = None,
    inputs: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    dialogue_inputs: list[dict[str, str]] = []
    if inputs:
        for item in inputs:
            if not isinstance(item, dict):
                continue
            seg_text = str(item.get("text") or "").strip()
            seg_voice = str(item.get("voice_id") or voice_id or "").strip()
            if seg_text and seg_voice:
                dialogue_inputs.append({"text": seg_text, "voice_id": seg_voice})
    if not dialogue_inputs:
        dialogue_inputs = [{"text": text, "voice_id": voice_id}]

    settings: dict[str, Any] = {"stability": round(float(stability), 3)}
    if model_id == "eleven_v4_exp_baseref_pi" and similarity_boost is not None:
        settings["similarity"] = round(float(similarity_boost), 3)

    payload: dict[str, Any] = {
        "inputs": dialogue_inputs,
        "model_id": model_id or "eleven_v3",
        "settings": settings,
    }
    if language_code:
        payload["language_code"] = language_code
    return payload


def build_tts_payload(
    text: str,
    model_id: str,
    *,
    stability: float = 0.45,
    similarity_boost: float = 0.75,
    style: float = 0.0,
    speed: float = 1.0,
    use_speaker_boost: bool = True,
    language_code: str | None = None,
) -> dict[str, Any]:
    voice_settings: dict[str, Any] = {
        "stability": round(float(stability), 3),
        "similarity_boost": round(float(similarity_boost), 3),
        "style": round(float(style), 3),
        "speed": round(float(speed), 3),
        "use_speaker_boost": bool(use_speaker_boost),
    }
    payload: dict[str, Any] = {
        "text": text,
        "model_id": model_id,
        "voice_settings": voice_settings,
    }
    if language_code:
        payload["language_code"] = language_code
    return payload


def mask_secret(value: str) -> str:
    value = value or ""
    if len(value) <= 12:
        return (value[:2] + "…") if value else ""
    return f"{value[:8]}…{value[-4:]}"


def jwt_expiry(token: str) -> int:
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return 0
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("utf-8")))
        exp = data.get("exp")
        return int(exp) if isinstance(exp, (int, float)) else 0
    except Exception:
        return 0


def now() -> float:
    return time.time()
