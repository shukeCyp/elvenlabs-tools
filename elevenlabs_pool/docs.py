from __future__ import annotations

import html
import json
import socket
from typing import Any

from .constants import AVAILABLE_MODELS, LANGUAGE_OPTIONS, MODEL_CATALOG, OUTPUT_FORMATS


def detect_lan_ips() -> list[str]:
    ips: list[str] = []

    def _is_tun_fake_ip(ip: str) -> bool:
        # Clash / Surge / Mihomo virtual TUN interfaces commonly use 198.18.0.0/15.
        return ip.startswith("198.18.") or ip.startswith("198.19.")

    def _lan_priority(ip: str) -> tuple[int, str]:
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        if ip.startswith("172."):
            parts = ip.split(".")
            if len(parts) == 4 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
                return (2, ip)
        return (3, ip)

    def _add(ip: str) -> None:
        ip = (ip or "").strip()
        if (
            not ip
            or ip.startswith("127.")
            or ip.startswith("169.254.")
            or _is_tun_fake_ip(ip)
            or ":" in ip
        ):
            return
        if ip not in ips:
            ips.append(ip)

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            _add(info[4][0])
    except Exception:
        pass

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.2)
            sock.connect(("8.8.8.8", 80))
            _add(sock.getsockname()[0])
    except Exception:
        pass

    ips.sort(key=_lan_priority)
    return ips


def build_openapi_spec(base_url: str, *, auth_enabled: bool = False) -> dict[str, Any]:
    base_url = base_url.rstrip("/")
    security_schemes = {
        "ApiKeyHeader": {
            "type": "apiKey",
            "in": "header",
            "name": "X-API-Key",
            "description": "当在设置中配置了内网 API Key 时，非本机请求需携带此请求头（或 Authorization: Bearer <key>）。",
        },
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "description": "当配置了内网 API Key 时，也可通过 Authorization: Bearer <api_key> 传递。",
        },
    }
    security = [{"ApiKeyHeader": []}, {"BearerAuth": []}] if auth_enabled else []

    tts_request_schema = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "要合成的文本（1~5000 字符）。若使用多角色 inputs 数组，可省略此字段。",
                "example": "你好，这是内网 ElevenLabs 号池接口生成的语音。",
            },
            "voice_id": {
                "type": "string",
                "description": "音色 ID（如 pNInz6obpgDQGcFmaJgB）或音色名称（如 Adam、Rachel）。",
                "example": "pNInz6obpgDQGcFmaJgB",
            },
            "model_id": {
                "type": "string",
                "enum": list(AVAILABLE_MODELS),
                "default": "eleven_v3",
                "description": "语音合成模型。",
            },
            "endpoint_mode": {
                "type": "string",
                "enum": ["auto", "web", "classic"],
                "default": "auto",
                "description": "auto 自动分流（v3/v4 走网页流式接口，其余走经典接口）；web 强制网页接口；classic 强制经典接口。",
            },
            "output_format": {
                "type": "string",
                "enum": [item["id"] for item in OUTPUT_FORMATS],
                "default": "mp3_44100_128",
                "description": "输出音频编码与码率格式。",
            },
            "language_code": {
                "type": "string",
                "nullable": True,
                "description": "可选 ISO 639-1 语言代码，如 zh / en / ja / ko；留空自动检测。",
                "example": "zh",
            },
            "stability": {
                "type": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "default": 0.5,
                "description": "稳定度（0.0~1.0）。数值越低情绪起伏越强，越高越平稳。",
            },
            "similarity_boost": {
                "type": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "default": 0.75,
                "description": "音色相似度（0.0~1.0，eleven_v4 与经典模型生效）。",
            },
            "style": {
                "type": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "default": 0.0,
                "description": "风格夸张度（0.0~1.0，经典模型生效）。",
            },
            "speed": {
                "type": "number",
                "minimum": 0.7,
                "maximum": 1.2,
                "default": 1.0,
                "description": "语速倍率（0.70~1.20，经典模型生效）。",
            },
            "use_speaker_boost": {
                "type": "boolean",
                "default": True,
                "description": "是否启用说话人清晰度增强（经典模型生效）。",
            },
            "account_id": {
                "type": "string",
                "nullable": True,
                "description": "可选，指定优先使用的号池账号 ID；失败仍会自动轮换。",
            },
            "response_format": {
                "type": "string",
                "enum": ["audio", "json"],
                "default": "audio",
                "description": "audio 直接返回二进制音频流；json 返回包含 audio_url、download_url 与 audio_base64 的 JSON。",
            },
            "inputs": {
                "type": "array",
                "description": "可选，多角色对话输入数组（仅网页流式接口支持）。",
                "items": {
                    "type": "object",
                    "required": ["text", "voice_id"],
                    "properties": {
                        "text": {"type": "string"},
                        "voice_id": {"type": "string"},
                    },
                },
            },
        },
    }

    tts_responses = {
        "200": {
            "description": "成功返回音频二进制流（response_format=audio）或 JSON 元数据（response_format=json）。",
            "headers": {
                "X-Audio-Id": {"schema": {"type": "string"}, "description": "生成记录 ID"},
                "X-Audio-Url": {"schema": {"type": "string"}, "description": "服务端缓存音频相对下载路径"},
                "X-Account-Id": {"schema": {"type": "string"}, "description": "实际扣费账号 ID"},
                "X-Voice-Id": {"schema": {"type": "string"}, "description": "实际使用的音色 ID"},
                "X-Model-Id": {"schema": {"type": "string"}, "description": "实际使用的模型 ID"},
                "X-Endpoint-Kind": {"schema": {"type": "string"}, "description": "实际通道 dialogue 或 text-to-speech"},
                "X-Output-Format": {"schema": {"type": "string"}, "description": "输出音频格式"},
            },
            "content": {
                "audio/mpeg": {"schema": {"type": "string", "format": "binary"}},
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "ok": {"type": "boolean"},
                            "id": {"type": "string"},
                            "account_id": {"type": "string"},
                            "voice_id": {"type": "string"},
                            "model_id": {"type": "string"},
                            "endpoint_kind": {"type": "string"},
                            "output_format": {"type": "string"},
                            "characters": {"type": "integer"},
                            "audio_url": {"type": "string"},
                            "download_url": {"type": "string"},
                            "audio_base64": {"type": "string"},
                        },
                    }
                },
            },
        },
        "400": {"description": "参数错误或上游要求验证"},
        "401": {"description": "API Key 无效或号池登录态已失效"},
        "402": {"description": "所有可用账号额度耗尽"},
        "409": {"description": "号池为空或暂无已登录账号"},
    }

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "ElevenLabs 内网号池 TTS API",
            "version": "1.1.0",
            "description": (
                "基于 ElevenLabs 网页 Firebase Session 的局域网共享语音合成服务。"
                "仅首次登录需浏览器完成 Google 认证，后续所有语音生成均通过纯 HTTP + Bearer Token 自动刷新与号池轮换完成，无需启动浏览器。"
            ),
        },
        "servers": [{"url": base_url, "description": "当前服务地址"}],
        "components": {
            "securitySchemes": security_schemes,
            "schemas": {"TTSRequest": tts_request_schema},
        },
        "security": security,
        "paths": {
            "/api/health": {
                "get": {
                    "tags": ["系统"],
                    "summary": "健康检查与网络信息",
                    "responses": {"200": {"description": "服务状态与内网地址"}},
                }
            },
            "/api/pool/status": {
                "get": {
                    "tags": ["号池"],
                    "summary": "查看号池可用账号与剩余额度（脱敏）",
                    "responses": {"200": {"description": "账号池可用数与额度汇总"}},
                }
            },
            "/api/models": {
                "get": {
                    "tags": ["元数据"],
                    "summary": "获取支持的模型、输出格式与语言列表",
                    "responses": {"200": {"description": "模型、输出格式与语言选项"}},
                }
            },
            "/api/voices": {
                "get": {
                    "tags": ["元数据"],
                    "summary": "获取可用音色列表",
                    "parameters": [
                        {
                            "name": "force",
                            "in": "query",
                            "schema": {"type": "boolean"},
                            "description": "设为 true 时强制从 ElevenLabs 重新拉取音色列表",
                        }
                    ],
                    "responses": {"200": {"description": "音色数组"}},
                }
            },
            "/api/tts": {
                "post": {
                    "tags": ["语音生成"],
                    "summary": "通用语音生成（推荐主接口）",
                    "description": "支持全参数控制、账号自动轮换、自动 Token 刷新。默认返回 audio/mpeg 二进制流，设置 response_format=json 可返回 JSON + base64 + 下载链接。",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TTSRequest"}}},
                    },
                    "responses": tts_responses,
                }
            },
            "/api/v1/tts": {
                "post": {
                    "tags": ["语音生成"],
                    "summary": "通用语音生成（/api/tts 的 v1 别名）",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TTSRequest"}}},
                    },
                    "responses": tts_responses,
                }
            },
            "/api/v1/dialogue": {
                "post": {
                    "tags": ["语音生成"],
                    "summary": "多角色对话合成（text-to-dialogue/stream）",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["inputs"],
                                    "properties": {
                                        "inputs": {
                                            "type": "array",
                                            "items": {
                                                "type": "object",
                                                "required": ["text", "voice_id"],
                                                "properties": {
                                                    "text": {"type": "string"},
                                                    "voice_id": {"type": "string"},
                                                },
                                            },
                                        },
                                        "model_id": {"type": "string", "default": "eleven_v3"},
                                        "stability": {"type": "number", "default": 0.5},
                                        "similarity_boost": {"type": "number", "default": 0.75},
                                        "language_code": {"type": "string"},
                                        "output_format": {"type": "string", "default": "mp3_44100_128"},
                                        "response_format": {"type": "string", "enum": ["audio", "json"], "default": "audio"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": tts_responses,
                }
            },
            "/v1/text-to-speech/{voice_id}": {
                "post": {
                    "tags": ["兼容接口"],
                    "summary": "ElevenLabs 官方兼容接口",
                    "description": "兼容 ElevenLabs REST / SDK 请求格式，可直接把其他程序里的 ElevenLabs Base URL 指向本机内网地址。",
                    "parameters": [
                        {"name": "voice_id", "in": "path", "required": True, "schema": {"type": "string"}},
                        {"name": "output_format", "in": "query", "schema": {"type": "string", "default": "mp3_44100_128"}},
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["text"],
                                    "properties": {
                                        "text": {"type": "string"},
                                        "model_id": {"type": "string", "default": "eleven_v3"},
                                        "language_code": {"type": "string"},
                                        "voice_settings": {
                                            "type": "object",
                                            "properties": {
                                                "stability": {"type": "number"},
                                                "similarity_boost": {"type": "number"},
                                                "style": {"type": "number"},
                                                "speed": {"type": "number"},
                                                "use_speaker_boost": {"type": "boolean"},
                                            },
                                        },
                                    },
                                }
                            }
                        },
                    },
                    "responses": tts_responses,
                }
            },
            "/v1/audio/speech": {
                "post": {
                    "tags": ["兼容接口"],
                    "summary": "OpenAI TTS 兼容接口",
                    "description": "兼容 OpenAI `/v1/audio/speech`（参数 input / voice / model / speed / response_format），支持直接接入任意支持 OpenAI TTS 的内网工具。",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["input"],
                                    "properties": {
                                        "input": {"type": "string", "description": "要合成的文本"},
                                        "voice": {"type": "string", "default": "pNInz6obpgDQGcFmaJgB", "description": "音色 ID 或名称（如 Adam、Rachel）"},
                                        "model": {"type": "string", "default": "eleven_v3"},
                                        "speed": {"type": "number", "default": 1.0},
                                        "response_format": {"type": "string", "default": "mp3"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": tts_responses,
                }
            },
            "/api/history": {
                "get": {
                    "tags": ["历史"],
                    "summary": "获取最近生成的音频记录与下载链接",
                    "responses": {"200": {"description": "最近生成记录列表"}},
                }
            },
        },
    }


def render_docs_html(
    base_url: str,
    lan_urls: list[str],
    *,
    auth_enabled: bool = False,
) -> str:
    safe_base = html.escape(base_url.rstrip("/"))
    primary_lan = html.escape((lan_urls[0] if lan_urls else base_url).rstrip("/"))
    lan_badges = "".join(
        f'<span class="pill"><code>{html.escape(u)}</code><button class="copy-mini" data-copy="{html.escape(u)}">复制</button></span>'
        for u in (lan_urls or [base_url])
    )
    models_json = json.dumps(MODEL_CATALOG, ensure_ascii=False)
    formats_json = json.dumps(OUTPUT_FORMATS, ensure_ascii=False)
    langs_json = json.dumps(LANGUAGE_OPTIONS, ensure_ascii=False)
    auth_badge = (
        '<span class="badge warn">已开启内网 API Key 校验（非本机请求需传 X-API-Key）</span>'
        if auth_enabled
        else '<span class="badge ok">内网免鉴权（可在主界面「设置」中开启 API Key）</span>'
    )
    auth_header_curl = ' \\\n  -H "X-API-Key: <你的API_KEY>"' if auth_enabled else ""
    auth_header_py = ',\n    "X-API-Key": "<你的API_KEY>"' if auth_enabled else ""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>ElevenLabs 号池 · 内网 API 文档与调试台</title>
  <style>
    :root {{
      --bg: #080a0d; --panel: #10141a; --panel-2: #0c1015; --line: #1e2732;
      --text: #e8eef6; --muted: #8a97a9; --accent: #c4f25a; --blue: #7dd3fc;
      --ok: #34d399; --warn: #fbbf24; --danger: #fb7185;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; background: var(--bg); color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Microsoft YaHei", sans-serif;
      font-size: 14px; line-height: 1.6;
    }}
    a {{ color: var(--blue); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    code {{
      font-family: "SFMono-Regular", Consolas, Menlo, monospace;
      color: #d8e5b8; font-size: 0.92em;
    }}
    .wrap {{ width: min(1220px, calc(100% - 36px)); margin: 0 auto; padding: 26px 0 48px; }}
    .hero {{
      display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 16px;
      padding: 20px 22px; border: 1px solid var(--line); border-radius: 16px; background: var(--panel);
      margin-bottom: 18px;
    }}
    .hero h1 {{ margin: 0 0 6px; font-size: 22px; }}
    .hero p {{ margin: 0; color: var(--muted); font-size: 13px; }}
    .hero-actions {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    .btn {{
      display: inline-flex; align-items: center; gap: 6px; padding: 8px 14px; border-radius: 10px;
      border: 1px solid #2b3542; background: #151c24; color: var(--text); font-size: 12.5px;
      font-weight: 600; cursor: pointer; text-decoration: none !important;
    }}
    .btn:hover {{ background: #1b242e; border-color: #3a485a; }}
    .btn.primary {{ background: var(--accent); color: #0d1504; border-color: var(--accent); }}
    .btn.primary:hover {{ filter: brightness(1.06); }}
    .pills {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; align-items: center; }}
    .pill {{
      display: inline-flex; align-items: center; gap: 8px; padding: 5px 10px;
      border: 1px solid #24303e; border-radius: 999px; background: #0a0e13; font-size: 12px;
    }}
    .copy-mini {{
      border: 1px solid #2b3644; background: transparent; color: var(--muted);
      border-radius: 6px; padding: 1px 7px; font-size: 11px; cursor: pointer;
    }}
    .copy-mini:hover {{ color: var(--accent); border-color: var(--accent); }}
    .badge {{
      display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 11.5px; font-weight: 600;
    }}
    .badge.ok {{ background: rgba(52, 211, 153, 0.12); color: var(--ok); border: 1px solid rgba(52, 211, 153, 0.3); }}
    .badge.warn {{ background: rgba(251, 191, 36, 0.12); color: var(--warn); border: 1px solid rgba(251, 191, 36, 0.3); }}
    .grid {{ display: grid; grid-template-columns: 1.12fr 0.88fr; gap: 18px; align-items: start; }}
    @media (max-width: 980px) {{ .grid {{ grid-template-columns: 1fr; }} }}
    .card {{
      border: 1px solid var(--line); border-radius: 16px; background: var(--panel);
      padding: 18px 20px; margin-bottom: 18px;
    }}
    .card h2 {{ margin: 0 0 10px; font-size: 16px; }}
    .card h3 {{ margin: 16px 0 8px; font-size: 13.5px; color: #cfd9e5; }}
    .route {{
      display: flex; align-items: center; gap: 10px; padding: 9px 11px; margin: 8px 0;
      border: 1px solid #1a222c; border-radius: 10px; background: var(--panel-2);
    }}
    .method {{
      min-width: 50px; text-align: center; padding: 2px 7px; border-radius: 6px;
      font-family: monospace; font-size: 11px; font-weight: 700;
    }}
    .method.post {{ background: rgba(196, 242, 90, 0.14); color: var(--accent); }}
    .method.get {{ background: rgba(125, 211, 252, 0.14); color: var(--blue); }}
    .route-desc {{ color: var(--muted); font-size: 12px; margin-left: auto; text-align: right; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; margin-top: 8px; }}
    th, td {{ text-align: left; padding: 8px 9px; border-bottom: 1px solid #19212b; vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 11.5px; }}
    pre {{
      position: relative; margin: 8px 0 0; padding: 12px 14px; border-radius: 11px;
      border: 1px solid #1b242f; background: #070a0e; color: #cde0ec;
      font-family: "SFMono-Regular", Consolas, Menlo, monospace; font-size: 11.8px;
      overflow-x: auto; line-height: 1.55;
    }}
    .code-tabs {{ display: flex; gap: 6px; margin-top: 8px; flex-wrap: wrap; }}
    .code-tab {{
      border: 1px solid #24303e; background: #0d1218; color: var(--muted);
      border-radius: 8px; padding: 5px 10px; font-size: 12px; cursor: pointer;
    }}
    .code-tab.active {{ color: #0d1504; background: var(--accent); border-color: var(--accent); font-weight: 700; }}
    .field {{ display: flex; flex-direction: column; gap: 5px; margin-bottom: 10px; }}
    .field label {{ font-size: 12px; color: #c4d0de; font-weight: 600; }}
    .row2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
    input, select, textarea {{
      width: 100%; padding: 8px 10px; border-radius: 9px; border: 1px solid #283341;
      background: #0b0f14; color: var(--text); font: inherit; font-size: 12.5px;
    }}
    textarea {{ min-height: 86px; resize: vertical; }}
    .try-result {{
      margin-top: 12px; padding: 11px 12px; border-radius: 10px;
      border: 1px solid #1d2732; background: #090d12; font-size: 12px;
    }}
    .try-result.err {{ border-color: rgba(251, 113, 133, 0.4); color: #f8b4be; }}
    .try-result audio {{ width: 100%; margin-top: 8px; }}
    .muted {{ color: var(--muted); font-size: 12px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <section class="hero">
      <div>
        <h1>ElevenLabs 号池 · 内网 API 文档</h1>
        <p>登录一次后即可无浏览器纯 HTTP 调用，自动刷新 Firebase Token 与轮换多账号额度。</p>
        <div class="pills">
          <span class="muted">内网访问地址：</span>
          {lan_badges}
          {auth_badge}
        </div>
      </div>
      <div class="hero-actions">
        <a class="btn" href="/">← 返回控制台</a>
        <a class="btn" href="/openapi.json" target="_blank">OpenAPI JSON</a>
        <a class="btn primary" href="#try">在线调试</a>
      </div>
    </section>

    <div class="grid">
      <div>
        <section class="card">
          <h2>接口总览</h2>
          <div class="route"><span class="method post">POST</span><code>/api/tts</code><span class="route-desc">主合成接口（推荐，支持全参数与 JSON/音频双模式）</span></div>
          <div class="route"><span class="method post">POST</span><code>/api/v1/tts</code><span class="route-desc">与 /api/tts 完全一致的版本化路径</span></div>
          <div class="route"><span class="method post">POST</span><code>/api/v1/dialogue</code><span class="route-desc">多角色对话合成（inputs 数组）</span></div>
          <div class="route"><span class="method post">POST</span><code>/v1/text-to-speech/{{voice_id}}</code><span class="route-desc">ElevenLabs 官方兼容接口</span></div>
          <div class="route"><span class="method post">POST</span><code>/v1/audio/speech</code><span class="route-desc">OpenAI TTS 兼容接口</span></div>
          <div class="route"><span class="method get">GET</span><code>/api/voices</code><span class="route-desc">获取所有可用音色 ID 与名称</span></div>
          <div class="route"><span class="method get">GET</span><code>/api/models</code><span class="route-desc">获取模型、输出格式与语言列表</span></div>
          <div class="route"><span class="method get">GET</span><code>/api/pool/status</code><span class="route-desc">查询号池可用数与剩余字符额度</span></div>
          <div class="route"><span class="method get">GET</span><code>/api/history</code><span class="route-desc">查询最近生成记录与音频下载链接</span></div>
          <div class="route"><span class="method get">GET</span><code>/openapi.json</code><span class="route-desc">OpenAPI 3.0 规范（可导入 Postman / Apifox）</span></div>
        </section>

        <section class="card">
          <h2>POST /api/tts 参数说明</h2>
          <table>
            <thead><tr><th>参数</th><th>类型 / 默认值</th><th>说明</th></tr></thead>
            <tbody>
              <tr><td><code>text</code></td><td>string（必填*）</td><td>要合成的文本（最多 5000 字）。传 <code>inputs</code> 多角色对话时可省略。</td></tr>
              <tr><td><code>voice_id</code></td><td>string（必填*）</td><td>音色 ID（如 <code>pNInz6obpgDQGcFmaJgB</code>）或音色名（如 <code>Adam</code>、<code>Rachel</code>）。</td></tr>
              <tr><td><code>model_id</code></td><td>string / <code>eleven_v3</code></td><td><code>eleven_v3</code>、<code>eleven_v4_exp_baseref_pi</code>、<code>eleven_multilingual_v2</code>、<code>eleven_turbo_v2_5</code>、<code>eleven_flash_v2_5</code></td></tr>
              <tr><td><code>endpoint_mode</code></td><td>string / <code>auto</code></td><td><code>auto</code>（自动分流）、<code>web</code>（网页 <code>text-to-dialogue/stream</code>）、<code>classic</code>（经典 <code>text-to-speech</code>）。</td></tr>
              <tr><td><code>output_format</code></td><td>string / <code>mp3_44100_128</code></td><td><code>mp3_44100_128</code>、<code>mp3_44100_64</code>、<code>mp3_22050_32</code>、<code>pcm_16000</code>、<code>ulaw_8000</code></td></tr>
              <tr><td><code>language_code</code></td><td>string / 自动</td><td>可选 ISO 639-1 语言代码：<code>zh</code>、<code>en</code>、<code>ja</code>、<code>ko</code>、<code>es</code>、<code>fr</code>、<code>de</code> 等。</td></tr>
              <tr><td><code>stability</code></td><td>float / <code>0.50</code></td><td>稳定度 <code>0.0 ~ 1.0</code>（所有模型生效）。越低表现力越强，越高越平稳。</td></tr>
              <tr><td><code>similarity_boost</code></td><td>float / <code>0.75</code></td><td>音色相似度 <code>0.0 ~ 1.0</code>（<code>eleven_v4_exp_baseref_pi</code> 与经典模型生效）。</td></tr>
              <tr><td><code>style</code></td><td>float / <code>0.00</code></td><td>风格夸张度 <code>0.0 ~ 1.0</code>（经典模型生效）。</td></tr>
              <tr><td><code>speed</code></td><td>float / <code>1.00</code></td><td>语速倍率 <code>0.70 ~ 1.20</code>（经典模型生效）。</td></tr>
              <tr><td><code>use_speaker_boost</code></td><td>bool / <code>true</code></td><td>说话人清晰度增强（经典模型生效）。</td></tr>
              <tr><td><code>account_id</code></td><td>string / 自动轮换</td><td>可选，指定优先使用的账号 ID；失败自动轮换其他账号。</td></tr>
              <tr><td><code>response_format</code></td><td>string / <code>audio</code></td><td><code>audio</code> 直接返回音频流；<code>json</code> 返回含 <code>audio_url</code> / <code>download_url</code> / <code>audio_base64</code> 的 JSON。</td></tr>
              <tr><td><code>inputs</code></td><td>array / 可选</td><td>多角色对话数组：<code>[{{"text":"...","voice_id":"..."}}]</code>，自动走网页流式接口。</td></tr>
            </tbody>
          </table>
          <h3>响应头（response_format=audio）</h3>
          <p class="muted">
            <code>X-Audio-Id</code>、<code>X-Audio-Url</code>、<code>X-Account-Id</code>、<code>X-Voice-Id</code>、<code>X-Model-Id</code>、<code>X-Endpoint-Kind</code>、<code>X-Output-Format</code>
          </p>
        </section>

        <section class="card">
          <h2>多语言调用示例（其他内网电脑直接复制）</h2>
          <div class="code-tabs" id="codeTabs">
            <button class="code-tab active" data-lang="curl">curl</button>
            <button class="code-tab" data-lang="python">Python</button>
            <button class="code-tab" data-lang="js">JavaScript / Node</button>
            <button class="code-tab" data-lang="openai">OpenAI 兼容</button>
            <button class="code-tab" data-lang="dialogue">多角色对话</button>
          </div>
          <pre id="codeSample"></pre>
          <div style="margin-top:8px;display:flex;gap:8px;">
            <button class="btn" id="btnCopySample">复制当前代码</button>
          </div>
        </section>
      </div>

      <div>
        <section class="card" id="try">
          <h2>在线调试台（Try It Out）</h2>
          <p class="muted" style="margin-top:0">直接在内网浏览器调用 <code>POST /api/tts</code> 并试听生成的音频。</p>
          <div class="field">
            <label>API Key（如未开启鉴权留空）</label>
            <input id="tryApiKey" type="text" placeholder="留空即可">
          </div>
          <div class="field">
            <label>音色（支持 ID 或名称）</label>
            <select id="tryVoice"></select>
          </div>
          <div class="row2">
            <div class="field">
              <label>模型</label>
              <select id="tryModel"></select>
            </div>
            <div class="field">
              <label>通道</label>
              <select id="tryMode">
                <option value="auto">auto（推荐）</option>
                <option value="web">web（text-to-dialogue/stream）</option>
                <option value="classic">classic（text-to-speech）</option>
              </select>
            </div>
          </div>
          <div class="row2">
            <div class="field">
              <label>输出格式</label>
              <select id="tryFormat"></select>
            </div>
            <div class="field">
              <label>语言</label>
              <select id="tryLang"></select>
            </div>
          </div>
          <div class="row2">
            <div class="field">
              <label>稳定度 stability: <span id="vStab">0.50</span></label>
              <input id="tryStab" type="range" min="0" max="1" step="0.05" value="0.5">
            </div>
            <div class="field">
              <label>相似度 similarity_boost: <span id="vSim">0.75</span></label>
              <input id="trySim" type="range" min="0" max="1" step="0.05" value="0.75">
            </div>
          </div>
          <div class="row2">
            <div class="field">
              <label>风格 style: <span id="vStyle">0.00</span></label>
              <input id="tryStyle" type="range" min="0" max="1" step="0.05" value="0.0">
            </div>
            <div class="field">
              <label>语速 speed: <span id="vSpeed">1.00</span></label>
              <input id="trySpeed" type="range" min="0.7" max="1.2" step="0.05" value="1.0">
            </div>
          </div>
          <div class="field">
            <label>返回模式</label>
            <select id="tryRespFmt">
              <option value="audio">audio（直接音频流）</option>
              <option value="json">json（返回 URL + base64）</option>
            </select>
          </div>
          <div class="field">
            <label>合成文本</label>
            <textarea id="tryText">你好，这是通过局域网 ElevenLabs 号池接口直接生成的测试语音。</textarea>
          </div>
          <button class="btn primary" id="btnTryRun" style="width:100%;justify-content:center;">发送 POST /api/tts 测试</button>
          <div id="tryResult" class="try-result" style="display:none"></div>
        </section>

        <section class="card">
          <h2>实时号池状态</h2>
          <div id="poolStatusBox" class="muted">加载中…</div>
          <div style="margin-top:10px">
            <button class="btn" id="btnReloadPool">刷新状态</button>
          </div>
        </section>
      </div>
    </div>
  </div>

  <script>
    const BASE = {json.dumps(primary_lan)};
    const ORIGIN = location.origin || {json.dumps(safe_base)};
    const MODELS = {models_json};
    const FORMATS = {formats_json};
    const LANGS = {langs_json};
    const SAMPLES = {{
      curl: `curl -X POST "${{BASE}}/api/tts"{auth_header_curl} \\
  -H "Content-Type: application/json" \\
  -d '{{
    "text": "你好，这是内网 ElevenLabs 号池生成的语音。",
    "voice_id": "pNInz6obpgDQGcFmaJgB",
    "model_id": "eleven_v3",
    "endpoint_mode": "auto",
    "output_format": "mp3_44100_128",
    "language_code": "zh",
    "stability": 0.5,
    "similarity_boost": 0.75,
    "style": 0.0,
    "speed": 1.0,
    "use_speaker_boost": true
  }}' \\
  --output output.mp3`,
      python: `import requests

url = "${{BASE}}/api/tts"
headers = {{
    "Content-Type": "application/json"{auth_header_py}
}}
payload = {{
    "text": "Hello from another computer on the LAN!",
    "voice_id": "Adam",  # 支持直接传音色名或 voice_id
    "model_id": "eleven_v3",
    "output_format": "mp3_44100_128",
    "stability": 0.5,
    "similarity_boost": 0.75,
}}
resp = requests.post(url, headers=headers, json=payload, timeout=120)
resp.raise_for_status()
with open("output.mp3", "wb") as f:
    f.write(resp.content)
print("Saved! Account:", resp.headers.get("X-Account-Id"), "Channel:", resp.headers.get("X-Endpoint-Kind"))`,
      js: `const resp = await fetch("${{BASE}}/api/tts", {{
  method: "POST",
  headers: {{
    "Content-Type": "application/json"{auth_header_py}
  }},
  body: JSON.stringify({{
    text: "Hello from Node or browser on LAN!",
    voice_id: "pNInz6obpgDQGcFmaJgB",
    model_id: "eleven_v3",
    output_format: "mp3_44100_128",
    response_format: "json"
  }})
}});
const data = await resp.json();
console.log("Audio URL:", data.download_url, "Characters:", data.characters);`,
      openai: `curl -X POST "${{BASE}}/v1/audio/speech"{auth_header_curl} \\
  -H "Content-Type: application/json" \\
  -d '{{
    "model": "eleven_v3",
    "voice": "Adam",
    "input": "OpenAI compatible TTS endpoint on your LAN.",
    "speed": 1.0,
    "response_format": "mp3"
  }}' \\
  --output openai_tts.mp3`,
      dialogue: `curl -X POST "${{BASE}}/api/v1/dialogue"{auth_header_curl} \\
  -H "Content-Type: application/json" \\
  -d '{{
    "model_id": "eleven_v3",
    "stability": 0.5,
    "output_format": "mp3_44100_128",
    "inputs": [
      {{"voice_id": "pNInz6obpgDQGcFmaJgB", "text": "Hey Rachel, is the LAN API live?"}},
      {{"voice_id": "21m00Tcm4TlvDq8ikWAM", "text": "Yes! Pure token HTTP generation is working."}}
    ]
  }}' \\
  --output dialogue.mp3`
    }};

    let currentLang = "curl";
    const sampleEl = document.getElementById("codeSample");
    function renderSample() {{ sampleEl.textContent = SAMPLES[currentLang] || ""; }}
    renderSample();
    document.getElementById("codeTabs").addEventListener("click", (e) => {{
      const btn = e.target.closest("[data-lang]");
      if (!btn) return;
      currentLang = btn.dataset.lang;
      document.querySelectorAll(".code-tab").forEach(b => b.classList.toggle("active", b === btn));
      renderSample();
    }});
    document.getElementById("btnCopySample").addEventListener("click", async () => {{
      await navigator.clipboard.writeText(sampleEl.textContent || "");
      document.getElementById("btnCopySample").textContent = "已复制";
      setTimeout(() => document.getElementById("btnCopySample").textContent = "复制当前代码", 1400);
    }});
    document.addEventListener("click", async (e) => {{
      const btn = e.target.closest("[data-copy]");
      if (!btn) return;
      await navigator.clipboard.writeText(btn.dataset.copy || "");
      const old = btn.textContent;
      btn.textContent = "已复制";
      setTimeout(() => btn.textContent = old, 1200);
    }});

    document.getElementById("tryModel").innerHTML = MODELS.map(m => `<option value="${{m.id}}">${{m.name}} (${{m.id}})</option>`).join("");
    document.getElementById("tryFormat").innerHTML = FORMATS.map(f => `<option value="${{f.id}}">${{f.label}}</option>`).join("");
    document.getElementById("tryLang").innerHTML = LANGS.map(l => `<option value="${{l.code}}">${{l.label}}</option>`).join("");
    [["tryStab","vStab"],["trySim","vSim"],["tryStyle","vStyle"],["trySpeed","vSpeed"]].forEach(([i, o]) => {{
      const el = document.getElementById(i);
      el.addEventListener("input", () => document.getElementById(o).textContent = Number(el.value).toFixed(2));
    }});

    function authHeaders() {{
      const key = document.getElementById("tryApiKey").value.trim();
      return key ? {{ "X-API-Key": key }} : {{}};
    }}

    async function loadVoices() {{
      try {{
        const r = await fetch("/api/voices", {{ headers: authHeaders() }});
        const d = await r.json();
        const list = (d.voices || []);
        document.getElementById("tryVoice").innerHTML = list.map(v => `<option value="${{v.voice_id}}">${{v.name}} — ${{v.voice_id}}</option>`).join("");
      }} catch (_) {{}}
    }}
    async function loadPoolStatus() {{
      const box = document.getElementById("poolStatusBox");
      try {{
        const r = await fetch("/api/pool/status", {{ headers: authHeaders() }});
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || r.status);
        box.innerHTML = `可用账号 <b>${{d.available_accounts}} / ${{d.total_accounts}}</b> · 剩余额度 <b>${{(d.total_remaining || 0).toLocaleString()}}</b> / ${{(d.total_limit || 0).toLocaleString()}} 字符`;
      }} catch (err) {{
        box.textContent = "状态加载失败：" + err.message;
      }}
    }}
    document.getElementById("btnReloadPool").addEventListener("click", loadPoolStatus);

    document.getElementById("btnTryRun").addEventListener("click", async () => {{
      const btn = document.getElementById("btnTryRun");
      const out = document.getElementById("tryResult");
      btn.disabled = true; btn.textContent = "生成中…";
      out.style.display = "block"; out.className = "try-result"; out.textContent = "正在请求 /api/tts …";
      try {{
        const payload = {{
          text: document.getElementById("tryText").value.trim(),
          voice_id: document.getElementById("tryVoice").value,
          model_id: document.getElementById("tryModel").value,
          endpoint_mode: document.getElementById("tryMode").value,
          output_format: document.getElementById("tryFormat").value,
          language_code: document.getElementById("tryLang").value || null,
          stability: Number(document.getElementById("tryStab").value),
          similarity_boost: Number(document.getElementById("trySim").value),
          style: Number(document.getElementById("tryStyle").value),
          speed: Number(document.getElementById("trySpeed").value),
          response_format: document.getElementById("tryRespFmt").value,
        }};
        const r = await fetch("/api/tts", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json", ...authHeaders() }},
          body: JSON.stringify(payload),
        }});
        if (!r.ok) {{
          const err = await r.json().catch(() => ({{ error: "HTTP " + r.status }}));
          throw new Error(err.error || ("HTTP " + r.status));
        }}
        if (payload.response_format === "json") {{
          const data = await r.json();
          const preview = {{ ...data, audio_base64: data.audio_base64 ? `<base64 ${{data.audio_base64.length}} chars>` : "" }};
          out.innerHTML = `<div>生成成功 · 通道 <code>${{data.endpoint_kind}}</code> · 账号 <code>${{data.account_id}}</code></div>` +
            `<audio controls src="${{data.audio_url}}"></audio>` +
            `<pre>${{JSON.stringify(preview, null, 2)}}</pre>`;
        }} else {{
          const blob = await r.blob();
          const url = URL.createObjectURL(blob);
          out.innerHTML = `<div>HTTP 200 · ${{blob.size.toLocaleString()}} bytes · 账号 <code>${{r.headers.get("X-Account-Id")}}</code> · 通道 <code>${{r.headers.get("X-Endpoint-Kind")}}</code> · 格式 <code>${{r.headers.get("X-Output-Format")}}</code></div>` +
            `<audio controls autoplay src="${{url}}"></audio>`;
        }}
        loadPoolStatus();
      }} catch (err) {{
        out.className = "try-result err";
        out.textContent = "请求失败：" + err.message;
      }} finally {{
        btn.disabled = false; btn.textContent = "发送 POST /api/tts 测试";
      }}
    }});

    loadVoices();
    loadPoolStatus();
  </script>
</body>
</html>
"""
