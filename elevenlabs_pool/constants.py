from __future__ import annotations

import os

FIREBASE_API_KEY = os.environ.get(
    "ELEVENLABS_FIREBASE_API_KEY",
    "AIzaSyBSsRE_1Os04-bxpd5JTLIniy3UK4OqKys",
).strip()
FIREBASE_GMP_ID = os.environ.get(
    "ELEVENLABS_FIREBASE_GMP_ID",
    "1:265222077342:web:3acce90d1596672570348f",
).strip()
FIREBASE_REFRESH_URL = (
    f"https://securetoken.googleapis.com/v1/token?key={FIREBASE_API_KEY}"
)

ELEVENLABS_ORIGIN = "https://elevenlabs.io"
ELEVENLABS_REFERER = "https://elevenlabs.io/app/speech-synthesis"
SPEECH_PAGE = "https://elevenlabs.io/app/speech-synthesis"
SIGN_IN_PAGE = "https://elevenlabs.io/app/sign-in"

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

API_HOSTS = (
    os.environ.get("ELEVENLABS_API_HOST", "").strip(),
    "https://api.us.elevenlabs.io",
    "https://api.elevenlabs.io",
)
# Drop an empty override while preserving order and uniqueness.
API_HOSTS = tuple(dict.fromkeys(h.rstrip("/") for h in API_HOSTS if h))

DIALOGUE_PATH = "/v1/text-to-dialogue/stream"
DIALOGUE_FALLBACK_PATH = "/v1/text-to-dialogue"
TTS_PATH_TEMPLATE = "/v1/text-to-speech/{voice_id}"
SUBSCRIPTION_PATH = "/v1/user/subscription"
VOICES_PATH = "/v1/voices"

DEFAULT_MODEL = "eleven_v3"
AVAILABLE_MODELS = (
    "eleven_v3",
    "eleven_v4_exp_baseref_pi",
    "eleven_multilingual_v2",
    "eleven_turbo_v2_5",
    "eleven_flash_v2_5",
)
WEB_ONLY_MODELS = ("eleven_v4_exp_baseref_pi",)
WEB_PREFERRED_MODELS = ("eleven_v3", "eleven_v4_exp_baseref_pi")

MODEL_CATALOG = [
    {
        "id": "eleven_v3",
        "name": "Eleven v3（推荐）",
        "channel": "web",
        "description": "网页主力模型，支持情绪标签与多语言，走 text-to-dialogue/stream。",
    },
    {
        "id": "eleven_v4_exp_baseref_pi",
        "name": "Eleven v4 Exp（网页最新）",
        "channel": "web",
        "description": "ElevenLabs 网页端当前默认实验模型，支持 stability 与 similarity。",
    },
    {
        "id": "eleven_multilingual_v2",
        "name": "Multilingual v2（多语言稳定）",
        "channel": "classic",
        "description": "经典多语言高质量模型，支持 speed / style / similarity_boost。",
    },
    {
        "id": "eleven_turbo_v2_5",
        "name": "Turbo v2.5（低延迟）",
        "channel": "classic",
        "description": "低延迟均衡模型，支持语速与语言代码控制。",
    },
    {
        "id": "eleven_flash_v2_5",
        "name": "Flash v2.5（极速）",
        "channel": "classic",
        "description": "最快响应模型，适合内网批量实时播报。",
    },
]

DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"
OUTPUT_FORMATS = [
    {"id": "mp3_44100_128", "label": "MP3 · 44.1kHz · 128kbps（推荐）", "ext": "mp3", "content_type": "audio/mpeg"},
    {"id": "mp3_44100_64", "label": "MP3 · 44.1kHz · 64kbps（省流量）", "ext": "mp3", "content_type": "audio/mpeg"},
    {"id": "mp3_22050_32", "label": "MP3 · 22.05kHz · 32kbps（极小体积）", "ext": "mp3", "content_type": "audio/mpeg"},
    {"id": "pcm_16000", "label": "PCM · 16kHz（原始波形）", "ext": "pcm", "content_type": "audio/pcm"},
    {"id": "ulaw_8000", "label": "u-law · 8kHz（电话语音）", "ext": "ulaw", "content_type": "audio/basic"},
]
OUTPUT_FORMAT_MAP = {item["id"]: item for item in OUTPUT_FORMATS}

LANGUAGE_OPTIONS = [
    {"code": "", "label": "自动检测"},
    {"code": "zh", "label": "中文 (zh)"},
    {"code": "en", "label": "英语 (en)"},
    {"code": "ja", "label": "日语 (ja)"},
    {"code": "ko", "label": "韩语 (ko)"},
    {"code": "es", "label": "西班牙语 (es)"},
    {"code": "fr", "label": "法语 (fr)"},
    {"code": "de", "label": "德语 (de)"},
    {"code": "pt", "label": "葡萄牙语 (pt)"},
    {"code": "ru", "label": "俄语 (ru)"},
    {"code": "ar", "label": "阿拉伯语 (ar)"},
]

FIREBASE_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "User-Agent": DEFAULT_UA,
    "Origin": ELEVENLABS_ORIGIN,
    "Referer": f"{ELEVENLABS_ORIGIN}/",
    "X-Client-Version": "Chrome/JsCore/11.2.0/FirebaseCore-web",
    "X-Firebase-gmpid": FIREBASE_GMP_ID,
}

API_HEADERS = {
    "User-Agent": DEFAULT_UA,
    "Accept": "audio/mpeg, application/json;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": ELEVENLABS_ORIGIN,
    "Referer": f"{ELEVENLABS_ORIGIN}/",
    "x-generation-actor": "User",
    "x-generation-surface": "Speech Synthesis",
}

DEFAULT_ENDPOINTS = {
    "generation": {
        "label": "网页生成接口",
        "method": "POST",
        "url": "https://api.us.elevenlabs.io/v1/text-to-dialogue/stream",
        "auth": "Authorization: Bearer <firebase_id_token>",
        "headers": {
            "content-type": "application/json",
            "referer": "https://elevenlabs.io/",
            "x-generation-actor": "User",
            "x-generation-surface": "Speech Synthesis",
        },
        "body": {
            "inputs": [{"text": "<text>", "voice_id": "<voice_id>"}],
            "model_id": "eleven_v3",
            "settings": {"stability": 0.5},
        },
        "source": "builtin",
        "note": "ElevenLabs 网页 Speech Synthesis 实际使用的流式 Bearer 接口，直接返回 audio/mpeg。",
    },
    "classic_tts": {
        "label": "经典 TTS 接口（备用）",
        "method": "POST",
        "url": "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        "auth": "Authorization: Bearer <firebase_id_token>",
        "body": {
            "text": "<text>",
            "model_id": "<model_id>",
            "voice_settings": {
                "stability": 0.45,
                "similarity_boost": 0.8,
                "style": 0.2,
                "use_speaker_boost": True,
            },
        },
        "source": "builtin",
        "note": "Bearer 认证同样可用，API key 的权限和网页登录态是两套体系。",
    },
    "refresh": {
        "label": "Firebase Token 刷新接口",
        "method": "POST",
        "url": FIREBASE_REFRESH_URL,
        "form": {
            "grant_type": "refresh_token",
            "refresh_token": "<firebase_refresh_token>",
        },
        "source": "builtin",
        "note": "必须带 Origin/Referer=https://elevenlabs.io/，返回 id_token 和轮换后的 refresh_token。",
    },
    "subscription": {
        "label": "额度查询接口",
        "method": "GET",
        "url": "https://api.elevenlabs.io/v1/user/subscription",
        "auth": "Authorization: Bearer <firebase_id_token>",
        "source": "builtin",
        "note": "读取 tier、character_count、character_limit 和重置时间。",
    },
    "voices": {
        "label": "音色列表接口",
        "method": "GET",
        "url": "https://api.elevenlabs.io/v1/voices",
        "auth": "Authorization: Bearer <firebase_id_token>",
        "source": "builtin",
        "note": "账号可见的音色列表。",
    },
}

QUOTA_MARKERS = (
    "quota_exceeded",
    "quota exceeded",
    "out of credits",
    "insufficient credit",
    "not enough credit",
    "credit limit",
    "usage limit",
    "payment required",
    "character_limit_exceeded",
    "insufficient_credits",
)

FALLBACK_VOICES = [
    {"voice_id": "21m00Tcm4TlvDq8ikWAM", "name": "Rachel", "labels": {"gender": "female", "accent": "american", "description": "calm"}},
    {"voice_id": "pNInz6obpgDQGcFmaJgB", "name": "Adam", "labels": {"gender": "male", "accent": "american", "description": "deep"}},
    {"voice_id": "ErXwobaYiN019PkySvjV", "name": "Antoni", "labels": {"gender": "male", "accent": "american", "description": "well-rounded"}},
    {"voice_id": "EXAVITQu4vr4xnSDxMaL", "name": "Bella", "labels": {"gender": "female", "accent": "american", "description": "soft"}},
    {"voice_id": "AZnzlk1XvdvUeBnXmlld", "name": "Domi", "labels": {"gender": "female", "accent": "american", "description": "strong"}},
    {"voice_id": "MF3mGyEYCl7XYWbV9V6O", "name": "Elli", "labels": {"gender": "female", "accent": "american", "description": "emotional"}},
    {"voice_id": "TxGEqnHWrfWFTfGW9XjX", "name": "Josh", "labels": {"gender": "male", "accent": "american", "description": "young"}},
    {"voice_id": "yoZ06aMxZJJ28mfd3POQ", "name": "Sam", "labels": {"gender": "male", "accent": "american", "description": "raspy"}},
]
