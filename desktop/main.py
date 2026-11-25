"""观播台 · LiveScope 桌面壳（pywebview / WebView2）。

启动顺序：
1. 后台线程拉起 aiohttp（18766）
2. 等端口就绪
3. 创建无边框 WebView2 窗口加载本地服务
4. 前端上报真实 devicePixelRatio，调用 /api/window/fit 做一次视口校准

注意：frameless=True 时窗口整体不可拖，拖拽只发生在页面 .app-drag 区域
（WebView2 支持 -webkit-app-region），因此 easy_drag 必须为 False。
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import socket
import sys
import threading
import time
from ctypes import wintypes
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

# 设计基准尺寸（CSS px）
WIN_W_CSS = 1440
WIN_H_CSS = 900
MIN_W_CSS = 1100
MIN_H_CSS = 700

# 视口校准：目标尺寸不得超过工作区的这个比例。
# None = 按「工作区减去 FIT_MARGIN_PX 物理像素」钳制。
# 严格按 92% 会让 155% 缩放下的 900 CSS 高（=1395 物理）被压到 819 CSS，
# 反而吃不掉设计高度，故默认只留物理留白；需要严格 92% 就把这里改成 0.92。
WORK_AREA_RATIO = None
FIT_MARGIN_PX = 16


def _dpi_scale() -> float:
    """系统 DPI 缩放比（96dpi = 1.0）。

    进程在 webview.start() 之前处于 DPI-unaware 状态，这里通常只拿到 1.0，
    不足以推算物理像素；真实缩放比以「上次校准缓存的 dpr」或前端上报为准。
    """
    try:
        return max(ctypes.windll.user32.GetDpiForSystem(), 96) / 96.0
    except Exception:  # noqa: BLE001 — 非 Windows 或老系统
        return 1.0


def _state_file() -> Path | None:
    """窗口校准缓存文件路径（%LOCALAPPDATA%\\LiveScope\\window.json）。"""
    try:
        return paths_mod.DataPaths.resolve().root / "window.json"
    except Exception:  # noqa: BLE001
        return None


def _load_cached_dpr() -> float | None:
    """读上次校准成功的 dpr，用于 create_window 首帧就给对物理尺寸，避免启动闪跳。"""
    path = _state_file()
    if not path or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dpr = float(data.get("dpr", 0))
        return dpr if dpr > 0.1 else None
    except Exception:  # noqa: BLE001 — 文件损坏就当没有
        return None


def _save_cached_dpr(dpr: float) -> None:
    path = _state_file()
    if not path:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"dpr": round(dpr, 4), "updated": time.time()}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001 — 缓存失败不影响主流程
        pass


def _work_area() -> tuple[int, int, int, int]:
    """主显示器工作区（物理像素，已排除任务栏）：(left, top, width, height)。"""
    spi_getworkarea = 0x0030
    rect = wintypes.RECT()
    ok = ctypes.windll.user32.SystemParametersInfoW(spi_getworkarea, 0, ctypes.byref(rect), 0)
    if not ok:
        w = ctypes.windll.user32.GetSystemMetrics(0)
        h = ctypes.windll.user32.GetSystemMetrics(1)
        return 0, 0, w, h
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _find_hwnd_by_title(title: str) -> int | None:
    """按标题找本进程的顶层窗口句柄，避免依赖 pywebview 内部对象结构。"""
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value == title and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
        return True

    user32.EnumWindows(_cb, 0)
    return found[0] if found else None


def fit_window(win, target_w: float, target_h: float, dpr: float) -> dict:
    """把窗口调整到「target_w × target_h CSS px」对应的物理尺寸并居中。

    dpr 由前端上报（WebView2 真实 devicePixelRatio），比 GetDpiForSystem
    可靠：本机系统报 120dpi(125%)，WebView2 实际是 1.55。
    """
    user32 = ctypes.windll.user32
    hwnd = _find_hwnd_by_title(TITLE)
    if not hwnd:
        raise RuntimeError("未找到窗口句柄")

    scale = dpr if dpr and dpr > 0.1 else _dpi_scale()
    want_w = round(target_w * scale)
    want_h = round(target_h * scale)

    wl, wt, ww, wh = _work_area()
    if WORK_AREA_RATIO:
        cap_w, cap_h = int(ww * WORK_AREA_RATIO), int(wh * WORK_AREA_RATIO)
    else:
        cap_w, cap_h = ww - FIT_MARGIN_PX, wh - FIT_MARGIN_PX

    clamped = want_w > cap_w or want_h > cap_h
    # 注意：MIN_*_CSS 是 CSS px，必须先乘 scale 再和物理像素比较
    final_w = max(round(MIN_W_CSS * scale), min(want_w, cap_w))
    final_h = max(round(MIN_H_CSS * scale), min(want_h, cap_h))

    sw_restore = 9
    if user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, sw_restore)
        time.sleep(0.05)

    swp_nozorder, swp_noactivate = 0x0004, 0x0010
    x = wl + max(0, (ww - final_w) // 2)
    y = wt + max(0, (wh - final_h) // 2)

    before = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(before))

    ok = user32.SetWindowPos(hwnd, 0, x, y, final_w, final_h, swp_nozorder | swp_noactivate)

    after = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(after))
    moved = (after.right - after.left, after.bottom - after.top)

    # 兜底：极少数情况下（窗口被 DWM 托管动画中）SetWindowPos 会被吞掉，
    # 这时改走 pywebview 自己的 Invoke 通道再试一次。
    if not ok or abs(moved[0] - final_w) > 2 or abs(moved[1] - final_h) > 2:
        try:
            win.resize(final_w, final_h)
            win.move(x, y)
            time.sleep(0.05)
            user32.GetWindowRect(hwnd, ctypes.byref(after))
            moved = (after.right - after.left, after.bottom - after.top)
        except Exception:  # noqa: BLE001 — 保底路径，失败也继续返回诊断数据
            pass

    # 记住真实缩放比，下次启动 create_window 直接用，避免首帧 1440x900 物理再被拉大
    _save_cached_dpr(scale)

    return {
        "dpr": round(scale, 4),
        "requested_css": [target_w, target_h],
        "physical": [final_w, final_h],
        "css": [round(final_w / scale, 1), round(final_h / scale, 1)],
        "work_area": [ww, wh],
        "clamped": clamped,
        "origin": [x, y],
        "hwnd": int(hwnd),
        "rect_before": [before.right - before.left, before.bottom - before.top],
        "rect_after": [moved[0], moved[1]],
    }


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
    # 优先用上次校准缓存的真实缩放比：进程此时还是 DPI-unaware，
    # _dpi_scale() 只会返回 1.0，直接用会导致首帧弹出 1440x900 物理窗口再被拉大。
    scale = _load_cached_dpr() or _dpi_scale()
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
    backend_server.set_window_fitter(fit_window)

    def _quit_from_backend() -> None:
        """更新完成后由 /api/update/apply 触发：关窗口 → webview.start 返回 → 进程退出，"""
        try:
            window.destroy()
        except Exception:  # noqa: BLE001 — 窗口已销毁时直接硬退，别让更新器干等
            os._exit(0)

    backend_server.set_quit_callback(_quit_from_backend)

    try:
        webview.start(gui="edgechromium", debug=False)
    except Exception as exc:  # noqa: BLE001
        print(f"WebView2 启动失败：{exc}\n请确认已安装 Microsoft Edge WebView2 Runtime。", file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
