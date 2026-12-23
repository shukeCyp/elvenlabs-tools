from __future__ import annotations

import argparse
import logging
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

import os

from elevenlabs_pool.api import create_app
from elevenlabs_pool.docs import detect_lan_ips
from elevenlabs_pool.pool import AccountPool

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
UI_DIR = BUNDLE_ROOT / "ui"


def _default_data_dir() -> Path:
    if not IS_FROZEN:
        return ROOT / "data"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ElvenLabs Tools" / "data"
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return base / "ElvenLabs Tools" / "data"
    return Path.home() / ".local" / "share" / "elvenlabs-tools" / "data"


def _default_accounts_file(data_dir: Path) -> Path:
    if not IS_FROZEN:
        return ROOT / "accounts.txt"
    portable = ROOT / "accounts.txt"
    if portable.exists():
        return portable
    return data_dir / "accounts.txt"


def _port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _choose_port(host: str, preferred: int) -> int:
    if _port_is_free(host, preferred):
        return preferred
    for port in range(preferred + 1, preferred + 50):
        if _port_is_free(host, port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _wait_for_server(url: str, timeout: float = 12.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1.5) as response:
                if response.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def _print_banner(bind_host: str, port: int) -> None:
    local_url = f"http://127.0.0.1:{port}"
    print(f"[ElevenLabs Pool] 本机访问: {local_url}")
    if bind_host in {"0.0.0.0", "::", ""}:
        lan_ips = detect_lan_ips()
        for ip in lan_ips:
            print(f"[ElevenLabs Pool] 内网访问: http://{ip}:{port}")
            print(f"[ElevenLabs Pool] API 文档: http://{ip}:{port}/docs")
        if not lan_ips:
            print(f"[ElevenLabs Pool] 已监听所有网卡 0.0.0.0:{port}，内网文档路径 /docs")
    else:
        print(f"[ElevenLabs Pool] API 文档: {local_url}/docs")


def main() -> int:
    parser = argparse.ArgumentParser(description="ElevenLabs web-session account pool")
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="监听地址（默认 0.0.0.0 允许局域网其他电脑访问；加 --local-only 可限制仅本机）",
    )
    parser.add_argument("--local-only", action="store_true", help="仅监听 127.0.0.1，不开放局域网访问")
    parser.add_argument("--port", type=int, default=8787)
    default_data_dir = _default_data_dir()
    parser.add_argument("--data-dir", default=str(default_data_dir))
    parser.add_argument("--accounts-file", default=str(_default_accounts_file(default_data_dir)))
    parser.add_argument("--no-gui", action="store_true", help="只启动 Flask API/网页，不打开 pywebview 窗口")
    parser.add_argument("--debug", action="store_true", help="打开 pywebview 调试工具")
    args = parser.parse_args()

    try:
        if sys.stdout is not None:
            sys.stdout.reconfigure(line_buffering=True)
        if sys.stderr is not None:
            sys.stderr.reconfigure(line_buffering=True)
    except Exception:
        pass
    bind_host = "127.0.0.1" if args.local_only else args.host
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    pool = AccountPool(args.data_dir, args.accounts_file, start_workers=True)

    if args.no_gui:
        port = args.port
        flask_app = create_app(pool, UI_DIR, bind_host=bind_host, port=port)
        _print_banner(bind_host, port)
        try:
            flask_app.run(
                host=bind_host,
                port=port,
                threaded=True,
                use_reloader=False,
                debug=False,
            )
        finally:
            pool.shutdown()
        return 0

    port = _choose_port(bind_host, args.port)
    flask_app = create_app(pool, UI_DIR, bind_host=bind_host, port=port)
    local_url = f"http://127.0.0.1:{port}"
    server_thread = threading.Thread(
        target=lambda: flask_app.run(
            host=bind_host,
            port=port,
            threaded=True,
            use_reloader=False,
            debug=False,
        ),
        name="elevenlabs-flask",
        daemon=True,
    )
    server_thread.start()
    if not _wait_for_server(local_url):
        print("Flask 服务启动失败", file=sys.stderr)
        return 1
    _print_banner(bind_host, port)

    try:
        import webview
    except Exception as exc:
        print(f"pywebview 不可用，改为浏览器模式: {exc}", file=sys.stderr)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            pool.shutdown()
        return 0

    try:
        webview.create_window(
            "ElevenLabs 号池",
            local_url,
            width=1440,
            height=940,
            min_size=(1080, 700),
            background_color="#0b0d10",
        )
        webview.start(debug=args.debug)
    finally:
        pool.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
