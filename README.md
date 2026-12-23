# ElvenLabs Tools

一个开源的 ElevenLabs 网页 Session 账号池与局域网共享 TTS 桌面工具：采用 **Linear 风格** 左侧抽屉桌面界面，**仅首次登录账号需要浏览器自动化**，拿到 Firebase 登录态后，所有语音合成、Token 自动刷新、额度查询与多账号轮换均通过**纯 HTTP + Bearer 接口**完成，无需启动浏览器。

## 核心特性

- **登录一次，全程纯接口合成**：使用本机 Chrome / Edge 完成 Google OAuth 登录并提取 Firebase `refresh_token`，后续语音生成直接请求 `POST https://api.us.elevenlabs.io/v1/text-to-dialogue/stream` 与经典 `POST /v1/text-to-speech/{voice_id}`，后台自动刷新 `id_token`。
- **Linear 风格 5 视图工作台**：
  1. **主页概览**：可用账号、总剩余额度进度条、账号池健康度、局域网地址、最近生成与实时动态。
  2. **账号池**：状态分组筛选、批量导入（`邮箱----密码`）、一键登录全部、人工验证自动接管、单账号刷新/抓包/删除。
  3. **TTS 生成 Studio**：左侧文本编辑器 + 播放器 + 历史记录，右侧属性检查器支持完整模型与参数（`eleven_v3`、`eleven_v4_exp_baseref_pi`、`eleven_multilingual_v2`、`eleven_turbo_v2_5`、`eleven_flash_v2_5`、输出格式、语言、`stability`、`similarity_boost`、`style`、`speed`、`use_speaker_boost`、优先账号），支持一键复制当前参数 `curl`。
  4. **API 与文档**：内置局域网地址卡片、完整接口与参数表、多语言示例代码（`curl` / `Python` / `JS` / `OpenAI SDK` / 多角色对话）、上游接口抓包与实时运行日志。
  5. **设置**：内网 API Key（可选）、自动补登、无头登录、超时与额度刷新间隔。
- **开箱即用局域网共享 API**：默认监听 `0.0.0.0:8787`，内置离线交互式文档 `http://<内网IP>:8787/docs` 与 OpenAPI 规范 `/openapi.json`，兼容原生 `/api/tts`、多角色 `/api/v1/dialogue`、ElevenLabs `/v1/text-to-speech/{voice_id}` 与 OpenAI `/v1/audio/speech`。详见 [API_DOCS.md](API_DOCS.md)。

## 下载安装（推荐）

前往 [Releases](../../releases) 下载对应系统的打包版本：

- **macOS (Apple Silicon)**：`ElvenLabs-Tools-*-macOS-arm64.dmg`
  - 拖入「应用程序」即可运行；首次打开若提示来自未识别开发者，右键选择「打开」或在终端执行：
    ```bash
    xattr -cr "/Applications/ElvenLabs Tools.app"
    ```
- **Windows (x64)**：`ElvenLabs-Tools-*-Windows-x64.exe`
  - 双击直接运行（自动复用系统已安装的 Chrome 或 Microsoft Edge 进行首次登录）。

> 打包版的数据目录保存在系统用户目录（macOS: `~/Library/Application Support/ElvenLabs Tools/data`，Windows: `%APPDATA%\ElvenLabs Tools\data`），升级软件不会丢失已登录账号。

## 源码运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 启动桌面窗口 + 局域网 API 服务（默认 0.0.0.0:8787）
./run.sh

# 仅启动后台 API 服务（无窗口）
./.venv/bin/python app.py --no-gui --host 0.0.0.0 --port 8787

# 仅限本机访问
./run.sh --local-only
```

首次使用可在「账号池 → 导入账号」粘贴账号（每行一个 `邮箱----密码`，参考 `accounts.example.txt`），点击 **一键登录全部** 即可。

## API 快速调用

```bash
curl -X POST "http://<内网IP>:8787/api/tts" \
  -H "Content-Type: application/json" \
  -d '{
    "text": "你好，这是通过局域网 ElevenLabs 号池生成的语音。",
    "voice_id": "Adam",
    "model_id": "eleven_v3",
    "output_format": "mp3_44100_128",
    "stability": 0.5
  }' \
  --output out.mp3
```

完整接口说明、多语言示例与错误码请查看 [API_DOCS.md](API_DOCS.md) 或服务运行后的 `/docs` 页面。

## 安全与隐私说明

- 所有账号凭据与 Firebase Token 仅保存在本机 `data/pool.json`（文件权限 `600`），本仓库不包含任何内置账号。
- 局域网共享模式下可在「设置」中配置 **内网 API Key**，启用后非本机请求需携带 `X-API-Key` 或 `Authorization: Bearer <key>`。

## License

[MIT](LICENSE)
