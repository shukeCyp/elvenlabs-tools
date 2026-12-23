# ElevenLabs 号池 · 内网共享 API 文档

本服务基于 ElevenLabs 网页端 Firebase 登录态运行：**仅首次登录账号时需要打开浏览器**；登录态保存后，所有语音生成请求均通过纯 HTTP + Firebase Bearer Token 完成，后台自动刷新 Token、监控额度并轮换多账号，**不再启动浏览器**。

默认监听 `0.0.0.0:8787`，同一局域网下的 Windows / macOS / Linux 电脑与手机均可直接调用。

---

## 1. 快速启动与内网地址

在本机（宿主 Mac）启动服务：

```bash
# 带桌面管理界面启动（默认开放局域网 0.0.0.0:8787）
./run.sh

# 仅后台 API 服务模式（无桌面窗口，适合常驻运行）
./.venv/bin/python app.py --no-gui --host 0.0.0.0 --port 8787

# 如需限制只允许本机访问：
./run.sh --local-only
```

启动后终端会直接打印本机与内网地址，例如：

- **管理控制台**：`http://<宿主内网IP>:8787/`
- **交互式在线 API 文档 & 调试台**：`http://<宿主内网IP>:8787/docs`
- **OpenAPI 3.0 规范（可导入 Postman / Apifox / Insomnia）**：`http://<宿主内网IP>:8787/openapi.json`

> **macOS 防火墙提示**：如果其他内网电脑连不上，请在宿主 Mac 的「系统设置 → 网络 → 防火墙」中允许 Python 接收传入连接，或确认两台机器处于同一局域网网段且路由器未开启 AP 隔离。

---

## 2. 内网鉴权（可选）

- 默认 `api_key` 为空：同局域网免鉴权直接调用。
- 如需限制访问，可在主界面「设置 → 内网 API Key」填入密钥（支持一键随机生成）并保存：
  - 本机（`127.0.0.1`）桌面界面不受影响；
  - 所有**局域网其他电脑**调用 `/api/*` 与 `/v1/*` 需携带以下任一方式：
    - 请求头 `X-API-Key: <你的API_KEY>`
    - 请求头 `Authorization: Bearer <你的API_KEY>`
    - 请求头 `xi-api-key: <你的API_KEY>`（兼容 ElevenLabs SDK）

---

## 3. 接口总览

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/docs` | 离线可用的交互式中文 API 文档 + 在线试听调试台 |
| `GET` | `/openapi.json` | OpenAPI 3.0.3 JSON 规范 |
| `GET` | `/api/health` | 健康检查 + 返回本机与局域网访问地址 |
| `GET` | `/api/pool/status` | 查询号池可用账号数、总剩余字符额度（不含密码/token） |
| `GET` | `/api/models` | 查询所有支持的模型、输出格式与语言选项 |
| `GET` | `/api/voices` | 查询可用音色列表（`?force=1` 强制刷新） |
| `GET` | `/api/history` | 查询最近生成历史及下载链接（`?limit=30`） |
| `POST` | `/api/tts` | **主语音生成接口（推荐）**，支持全参数与音频/JSON双返回 |
| `POST` | `/api/v1/tts` | `/api/tts` 的版本化别名 |
| `POST` | `/api/v1/dialogue` | 多角色对话合成（`inputs` 数组，走网页流式接口） |
| `POST` | `/v1/text-to-speech/{voice_id}` | **ElevenLabs 官方兼容接口** |
| `POST` | `/v1/audio/speech` | **OpenAI TTS 兼容接口** |
| `GET` | `/audio/{filename}` | 下载历史生成的音频文件 |

---

## 4. 主接口：`POST /api/tts`

### 请求参数（JSON Body）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
|---|---|---|---|---|
| `text` | string | — | 是* | 要合成的文本（1~5000 字符）。使用 `inputs` 数组时可省略 |
| `voice_id` | string | — | 是* | 音色 ID（如 `pNInz6obpgDQGcFmaJgB`）或音色名称（如 `Adam`、`Rachel`） |
| `model_id` | string | `eleven_v3` | 否 | 见下方模型列表 |
| `endpoint_mode` | string | `auto` | 否 | `auto`（自动分流）/ `web`（网页流式）/ `classic`（经典接口） |
| `output_format` | string | `mp3_44100_128` | 否 | 见下方输出格式列表 |
| `language_code` | string | `null` | 否 | 可选 ISO 639-1 语言代码：`zh`、`en`、`ja`、`ko`、`es`、`fr`、`de` 等；留空自动识别 |
| `stability` | float | `0.50` | 否 | 稳定度 `0.0 ~ 1.0`（所有模型生效）。越低情绪变化越大，越高越稳定 |
| `similarity_boost` | float | `0.75` | 否 | 音色相似度 `0.0 ~ 1.0`（`eleven_v4_exp_baseref_pi` 与经典模型生效） |
| `style` | float | `0.00` | 否 | 风格夸张度 `0.0 ~ 1.0`（经典模型生效） |
| `speed` | float | `1.00` | 否 | 语速倍率 `0.70 ~ 1.20`（经典模型生效） |
| `use_speaker_boost` | bool | `true` | 否 | 说话人清晰度增强（经典模型生效） |
| `account_id` | string | `null` | 否 | 可选，优先指定某个号池账号；失败仍会自动轮换其他可用账号 |
| `response_format` | string | `audio` | 否 | `audio` 直接返回二进制音频流；`json` 返回含 `download_url` 和 `audio_base64` 的 JSON |
| `inputs` | array | `null` | 否 | 多角色对话数组：`[{"text":"...","voice_id":"..."}]`（仅网页流式接口支持） |

### 支持的模型 (`model_id`)

| `model_id` | 默认通道 | 特点与生效参数 |
|---|---|---|
| `eleven_v3` | 网页流式 (`text-to-dialogue/stream`) | 推荐主力模型；生效：`stability`、`language_code`、`output_format`、`inputs` |
| `eleven_v4_exp_baseref_pi` | 网页流式 (`text-to-dialogue/stream`) | ElevenLabs 网页端最新实验模型；生效：`stability`、`similarity_boost`、`language_code`、`output_format`、`inputs` |
| `eleven_multilingual_v2` | 经典接口 (`text-to-speech`) | 多语言稳健模型；全套 `stability`/`similarity_boost`/`style`/`speed`/`use_speaker_boost` 均生效 |
| `eleven_turbo_v2_5` | 经典接口 (`text-to-speech`) | 低延迟均衡模型；全套经典参数生效 |
| `eleven_flash_v2_5` | 经典接口 (`text-to-speech`) | 极速响应模型，适合批量/实时内网播报；全套经典参数生效 |

### 支持的输出格式 (`output_format`)

- `mp3_44100_128`（默认，44.1kHz 128kbps MP3，`audio/mpeg`）
- `mp3_44100_64`（44.1kHz 64kbps MP3，`audio/mpeg`）
- `mp3_22050_32`（22.05kHz 32kbps MP3，`audio/mpeg`）
- `pcm_16000`（16kHz 原始 PCM，`audio/pcm`）
- `ulaw_8000`（8kHz u-law，`audio/basic`）

### 响应格式

1. **默认 `response_format = "audio"`**：直接返回二进制音频流，并在响应头附带元数据：
   - `X-Audio-Id`：生成记录 ID
   - `X-Audio-Url`：服务端音频相对路径（如 `/audio/20261223-224128-xxxx.mp3`）
   - `X-Account-Id`：实际执行合成的账号 ID
   - `X-Voice-Id`：实际使用的音色 ID
   - `X-Model-Id`：实际使用的模型
   - `X-Endpoint-Kind`：`dialogue` 或 `text-to-speech`
   - `X-Output-Format`：输出格式
   - `X-Characters`：消耗字符数

2. **JSON 模式 `response_format = "json"`**：
   ```json
   {
     "ok": true,
     "id": "0dc0e1721c",
     "account_id": "4c9a71bace",
     "account_label": "卡1",
     "voice_id": "pNInz6obpgDQGcFmaJgB",
     "model_id": "eleven_v3",
     "endpoint_kind": "dialogue",
     "output_format": "mp3_44100_128",
     "language_code": "zh",
     "characters": 24,
     "bytes": 85307,
     "content_type": "audio/mpeg",
     "audio_url": "/audio/20261223-224128-80407948.mp3",
     "download_url": "http://192.168.x.x:8787/audio/20261223-224128-80407948.mp3",
     "audio_base64": "SUQzAwAAA..."
   }
   ```

---

## 5. 其他内网电脑调用示例

把下面示例中的 `192.168.1.100:8787` 替换成你宿主 Mac 实际显示的内网 IP。

### 5.1 curl（直接保存 MP3）

```bash
curl -X POST "http://192.168.1.100:8787/api/tts" \
  -H "Content-Type: application/json" \
  -d '{
    "text": "你好，这是从内网另一台电脑调用的语音合成接口。",
    "voice_id": "Adam",
    "model_id": "eleven_v3",
    "output_format": "mp3_44100_128",
    "language_code": "zh",
    "stability": 0.5
  }' \
  --output demo.mp3
```

### 5.2 Python (`requests`)

```python
import requests

BASE = "http://192.168.1.100:8787"
HEADERS = {
    "Content-Type": "application/json",
    # 若在设置中开启了内网 API Key，取消下行注释：
    # "X-API-Key": "elpool_xxxx",
}

# 1. 查询可用音色
voices = requests.get(f"{BASE}/api/voices", headers=HEADERS, timeout=15).json()["voices"]
print("可用音色数:", len(voices), "示例:", voices[0]["name"], voices[0]["voice_id"])

# 2. 生成语音并保存 MP3
resp = requests.post(
    f"{BASE}/api/tts",
    headers=HEADERS,
    json={
        "text": "Hello from another computer on the local network!",
        "voice_id": "pNInz6obpgDQGcFmaJgB",
        "model_id": "eleven_multilingual_v2",
        "output_format": "mp3_44100_128",
        "stability": 0.45,
        "similarity_boost": 0.80,
        "style": 0.15,
        "speed": 1.05,
        "use_speaker_boost": True,
    },
    timeout=120,
)
resp.raise_for_status()
with open("out.mp3", "wb") as f:
    f.write(resp.content)
print("完成！使用账号:", resp.headers.get("X-Account-Id"), "通道:", resp.headers.get("X-Endpoint-Kind"))
```

### 5.3 多角色对话合成（`POST /api/v1/dialogue`）

```bash
curl -X POST "http://192.168.1.100:8787/api/v1/dialogue" \
  -H "Content-Type: application/json" \
  -d '{
    "model_id": "eleven_v3",
    "stability": 0.5,
    "output_format": "mp3_44100_128",
    "inputs": [
      {"voice_id": "Adam", "text": "Hey Rachel, can our LAN server synthesize multi-speaker audio now?"},
      {"voice_id": "Rachel", "text": "Yes! It uses the captured web dialogue stream endpoint directly."}
    ]
  }' \
  --output dialogue.mp3
```

### 5.4 OpenAI TTS SDK 兼容调用（`POST /v1/audio/speech`）

任何支持自定义 OpenAI `base_url` 的内网工具或脚本均可直接接入：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://192.168.1.100:8787/v1",
    api_key="not-needed-unless-configured",
)
with client.audio.speech.with_streaming_response.create(
    model="eleven_v3",
    voice="Adam",
    input="Using OpenAI SDK directly against our LAN ElevenLabs pool.",
    speed=1.0,
) as response:
    response.stream_to_file("openai_compat.mp3")
```

### 5.5 ElevenLabs 官方接口兼容调用（`POST /v1/text-to-speech/{voice_id}`）

```bash
curl -X POST "http://192.168.1.100:8787/v1/text-to-speech/pNInz6obpgDQGcFmaJgB?output_format=mp3_44100_128" \
  -H "Content-Type: application/json" \
  -d '{
    "text": "ElevenLabs compatible route on LAN.",
    "model_id": "eleven_turbo_v2_5",
    "voice_settings": {
      "stability": 0.5,
      "similarity_boost": 0.75,
      "style": 0.0,
      "speed": 1.0,
      "use_speaker_boost": true
    }
  }' \
  --output eleven_compat.mp3
```

---

## 6. 常见错误码

| HTTP 状态码 | `code` | 含义与处理建议 |
|---|---|---|
| `400` | `empty_text` / `missing_voice` / `generation_rejected` | 检查必填参数或字符数是否超过 5000 |
| `401` | `unauthorized` | 已开启内网 API Key，请在请求头传 `X-API-Key` |
| `401` | `login_required` | 号池中所有账号登录态失效，需在宿主桌面界面重新登录 |
| `402` | `quota_exceeded` | 号池中所有账号额度耗尽或冷却中，请导入新账号或等待重置 |
| `409` | `no_accounts` / `no_login` | 号池尚未导入账号或没有已登录账号 |
| `502` | `generation_failed` / `token_refresh_failed` | 上游 ElevenLabs / Google 网络波动，稍后重试 |
