"""观播台 · LiveScope 桌面壳（pywebview / WebView2）。

启动顺序：
1. 后台线程拉起 aiohttp（18766）
2. 等端口就绪
3. 创建无边框 WebView2 窗口加载本地服务
4. 前端通过 window.pywebview.api 调用窗口控制

注意：frameless=True 时窗口整体不可拖，拖拽只发生在页面 .app-drag 区域
（WebView2 支持 -webkit-app-region），因此 easy_drag 必须为 False。
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
for p in (str(BACKEND), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import server as backend_server  # noqa: E402
import paths as paths_mod  # noqa: E402
import license as license_mod  # noqa: E402

HOST = "127.0.0.1"
PORT = 18766
TITLE = "观播台 · LiveScope"

# 设计基准尺寸（CSS px）。pywebview 会按系统 DPI 再乘一次缩放，
# 若直接传 CSS 值，窗口在实际显示比例下会偏小（本例 1440 只得到 1150 CSS px）。
WIN_W_CSS = 1440
WIN_H_CSS = 900
MIN_W_CSS = 1100
MIN_H_CSS = 700


def _dpi_scale() -> float:
    """系统 DPI 缩放比（96dpi = 1.0）。取不到时按 1.0 处理。"""
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        return max(dpi, 96) / 96.0
    except Exception:  # noqa: BLE001 — 非 Windows 或老系统
        return 1.0


def _wait_port(host: str, port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            if sock.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


def _serve() -> None:
    from aiohttp import web

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    app = backend_server.create_app(desktop_mode=True)
    runner = web.AppRunner(app, access_log=None)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, HOST, PORT)
    loop.run_until_complete(site.start())
    loop.run_forever()


class Api:
    """保留壳层自检能力；前端不通过 js_api 调用（见下）。

    pywebview 6 的 js_api 由它自己的内置 HTTP 服务器托管，
    本项目自带 aiohttp 托管前端，window.pywebview 不会被注入，
    因此窗口控制统一走 backend 的 /api/window/*。
    """

    def __init__(self) -> None:
        self.window = None

    def _bind(self, window) -> None:
        self.window = window

    def get_app_info(self) -> dict:
        data_paths = paths_mod.DataPaths.resolve()
        legacy = paths_mod.probe_legacy_data(data_paths)
        status = license_mod.verify_license()
        return {
            "name": TITLE,
            "version": backend_server.APP_VERSION,
            "data_dir": str(data_paths.root),
            "platform": sys.platform,
            "desktop": True,
            "licensed": status.valid,
            "plan": status.plan,
            "machine_code": status.machine_code,
            "legacy_data_detected": legacy.detected,
            "legacy_paths": legacy.paths,
        }


def main() -> int:
    try:
        import webview
    except ImportError:
        print("缺少依赖：pywebview。请执行  python -m pip install pywebview", file=sys.stderr)
        return 3

    # 仅在显式设置环境变量时打开 WebView2 远程调试端口，供 QA 抓图/自动化用。
    # 正式运行不设该变量，端口不会监听。
    debug_port = os.environ.get("LIVESCOPE_REMOTE_DEBUG_PORT", "").strip()
    if debug_port.isdigit():
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(debug_port)
        print(f"[qa] WebView2 remote debugging on 127.0.0.1:{debug_port}", file=sys.stderr)

    threading.Thread(target=_serve, name="livescope-backend", daemon=True).start()

    if not _wait_port(HOST, PORT):
        print("本地服务未能在 20 秒内启动，请检查 18766 端口占用。", file=sys.stderr)
        return 4

    api = Api()
    scale = _dpi_scale()
    window = webview.create_window(
        TITLE,
        f"http://{HOST}:{PORT}/",
        width=round(WIN_W_CSS * scale),
        height=round(WIN_H_CSS * scale),
        min_size=(round(MIN_W_CSS * scale), round(MIN_H_CSS * scale)),
        frameless=True,
        easy_drag=False,
        background_color="#09090b",
    )
    api._bind(window)
    # 把真实窗口交给 backend，/api/window/* 才能操作它
    backend_server.set_window(window)

    try:
        webview.start(gui="edgechromium", debug=False)
    except Exception as exc:  # noqa: BLE001
        print(f"WebView2 启动失败：{exc}\n请确认已安装 Microsoft Edge WebView2 Runtime。", file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
