"""观播台 · LiveScope 本地服务（aiohttp）。

职责：
- 托管 frontend/dist 静态产物，并做 SPA fallback（刷新子路由不 404）
- /api/health      健康与运行环境
- /api/mock/stream Phase 0 的 SSE 压测流（Phase 1 后由真实引擎替换）

端口固定 18766，与旧版 18765 彻底隔离，允许新旧双开。
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import random
import sys
import time
from pathlib import Path

from aiohttp import web

# 允许以 `python backend/server.py` 或 `python desktop/main.py` 两种方式启动
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import license as license_mod  # noqa: E402
import paths as paths_mod  # noqa: E402
import updater as updater_mod  # noqa: E402
import hub  # noqa: E402
import engine_host  # noqa: E402

APP_NAME = "观播台 · LiveScope"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18766

DIST_DIR = BACKEND_DIR.parent / "frontend" / "dist"
PROGRAM_DIR = BACKEND_DIR.parent


def _resolve_version() -> str:
    """版本号以安装目录下的 VERSION 文件为准，便于更新包在不改代码的情况下升级。"""
    marker = PROGRAM_DIR / "VERSION"
    if marker.is_file():
        try:
            text = marker.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    return "0.1.0"


APP_VERSION = _resolve_version()

# 桌面壳在创建窗口后注册的真实窗口对象；纯后端模式（浏览器调试）下为 None
_window_ref = None
# 自行跟踪最大化状态：pywebview 的 window.maximized 是事件驱动更新的，
# Invoke 之后立刻读会读到旧值，导致「还原」被误判成再最大化一次。
_win_state = {"maximized": False}


def set_window(win) -> None:
    """由 desktop/main.py 在 create_window 之后调用。"""
    global _window_ref
    _window_ref = win
    _win_state["maximized"] = False


def app_window():
    return _window_ref


# 视口校准：Win32 细节只存在于桌面壳，后端保持跨平台可导入
_window_fitter = None


def set_window_fitter(fn) -> None:
    global _window_fitter
    _window_fitter = fn


# 更新完成后需要让主进程退出：由桌面壳注册真正能关闭窗口的回调
_quit_callback = None


def set_quit_callback(fn) -> None:
    global _quit_callback
    _quit_callback = fn


def request_quit(delay: float = 0.6) -> None:
    """延迟退出，先把 HTTP 响应发回前端。"""
    if _quit_callback is None:
        return
    loop = asyncio.get_event_loop()
    loop.call_later(delay, _quit_callback)


async def api_window_fit(request: web.Request) -> web.Response:
    """按前端上报的 CSS 目标尺寸 + devicePixelRatio 校准窗口物理尺寸。

    请求体：{"target_w": 1440, "target_h": 900, "dpr": 1.55}
    返回实际生效的 CSS / 物理尺寸，供前端核对。
    """
    win = app_window()
    if win is None or _window_fitter is None:
        return web.json_response({"ok": False, "error": "当前不在桌面壳内运行"}, status=503)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"ok": False, "error": "请求体不是合法 JSON"}, status=400)

    try:
        target_w = max(320.0, float(body.get("target_w", 1440)))
        target_h = max(240.0, float(body.get("target_h", 900)))
        dpr = float(body.get("dpr") or 1.0)
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "target_w / target_h / dpr 必须是数字"}, status=400)

    try:
        result = _window_fitter(win, target_w, target_h, dpr)
    except Exception as exc:  # noqa: BLE001
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    _win_state["maximized"] = False
    return web.json_response({"ok": True, **result})


CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; "
    "connect-src 'self'; "
    "font-src 'self' data:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)

LOG = logging.getLogger("livescope")

CHAT_NAMES = ["小鹿", "阿哲", "Forest", "零点", "橘子汽水", "Nova", "山有木兮", "晚风", "K.", "青柠"]
CHAT_TEXTS = [
    "这个颜色好显白", "主播身高体重多少呀", "30 号还有货吗", "刚拍了一件", "链接在哪",
    "这个和上次那件一样吗", "面料是纯棉吗", "已下单，等发货", "能便宜点吗",
    "有没有大码", "好看好看", "库存还有多少",
]
SPEECH_TEXTS = [
    "欢迎刚进来的宝宝，我们现在在播的是这一季的新款外套，面料是双面呢，垂感特别好。",
    "手上这个尺码是 M 码，160 身高 100 斤穿 M 码刚好，喜欢宽松的可以拍大一码。",
    "这件有三个颜色，黑色、燕麦色和雾霾蓝，黑色最百搭，燕麦色最显白。",
    "价格是 399，今天直播间下单减 50，到手 349，还包邮。",
    "小黄车 12 号链接就是这一件，点进去可以直接拍，尺码表在商品详情里。",
]

_seq = 0


def _next_id() -> int:
    global _seq
    _seq += 1
    return _seq


def _now_ms() -> int:
    return int(time.time() * 1000)


def _make_chat() -> dict:
    return {
        "id": _next_id(),
        "user": random.choice(CHAT_NAMES),
        "text": random.choice(CHAT_TEXTS),
        "ts": _now_ms(),
    }


def _make_speech() -> dict:
    return {"id": _next_id(), "ts": _now_ms(), "text": random.choice(SPEECH_TEXTS)}


@web.middleware
async def security_headers(request: web.Request, handler):
    response = await handler(request)
    response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


# ── API ────────────────────────────────────────────────────────────────
async def api_health(request: web.Request) -> web.Response:
    ctx: dict = request.app["ctx"]
    status = license_mod.verify_license()
    return web.json_response(
        {
            "ok": True,
            "name": "观播台 · LiveScope",
            "version": APP_VERSION,
            "data_dir": str(ctx["paths"].root),
            "paths": ctx["paths"].as_dict(),
            "license": status.as_dict(),
            "legacy_data_detected": ctx["legacy"].detected,
            "legacy_paths": ctx["legacy"].paths,
            "legacy_details": ctx["legacy"].details,
            "desktop": ctx["desktop"],
            "engine": {**ctx["host"].status(), "error": ctx.get("engine_error", "")},
        }
    )


async def api_update_check(request: web.Request) -> web.Response:
    """检查更新。超时/断网一律静默降级，绝不让前端卡住。"""
    ctx: dict = request.app["ctx"]
    repo = request.query.get("repo") or ctx.get("update_repo", "")
    if not repo:
        return web.json_response(
            {"update_available": False, "current": APP_VERSION, "error": "未配置更新源", "source": ""}
        )
    result = await updater_mod.check_update(repo, APP_VERSION)
    ctx["manifest"] = result.manifest
    ctx["update_check"] = result.as_dict()
    return web.json_response(result.as_dict())


async def api_update_download(request: web.Request) -> web.Response:
    """开始下载（后台任务 + 前端轮询进度）。只接受 check 阶段缓存的 manifest。"""
    ctx: dict = request.app["ctx"]
    manifest = ctx.get("manifest")
    if manifest is None:
        return web.json_response({"ok": False, "error": "请先检查更新"}, status=409)
    try:
        state = updater_mod.start_download(manifest)
    except Exception as exc:  # noqa: BLE001
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response({"ok": True, **state})


async def api_update_progress(request: web.Request) -> web.Response:
    return web.json_response(updater_mod.progress())


async def api_update_apply(request: web.Request) -> web.Response:
    """拉起独立替换进程，然后主进程优雅退出。"""
    ctx: dict = request.app["ctx"]
    manifest = ctx.get("manifest")
    if manifest is None:
        return web.json_response({"ok": False, "error": "请先检查更新"}, status=409)
    if not ctx.get("desktop"):
        return web.json_response({"ok": False, "error": "浏览器调试模式下不支持自更新"}, status=503)
    try:
        result = updater_mod.request_apply(manifest)
    except Exception as exc:  # noqa: BLE001
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    request_quit()
    return web.json_response({"ok": True, **result})


# ── 授权 ──────────────────────────────────────────────────────────────
async def api_license_status(request: web.Request) -> web.Response:
    status = license_mod.verify_license()
    return web.json_response({"ok": True, "version": APP_VERSION, **status.as_dict()})


async def api_license_activate(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"ok": False, "error": "请求体不是合法 JSON"}, status=400)

    token = str(body.get("token", "")).strip()
    if not token:
        return web.json_response({"ok": False, "error": "授权码不能为空"}, status=400)

    status = license_mod.activate(token)
    return web.json_response(
        {"ok": status.valid, "error": "" if status.valid else status.reason, **status.as_dict()},
        status=200 if status.valid else 400,
    )


async def api_mock_stream(request: web.Request) -> web.StreamResponse:
    """SSE 压测流。

    参数：
    - rate: 弹幕条/秒（默认 25，压测用 50，限幅 1–200）
    - speech: 每隔多少条弹幕插一条话术（默认 40，0 = 不说话术）

    设计目的：让前端虚拟列表在接近真实高峰的速率下被压测，
    同时验证 rAF 合批是否把 React 重渲染次数压住了。
    """
    try:
        rate = int(request.query.get("rate", 25))
    except ValueError:
        rate = 25
    rate = max(1, min(200, rate))
    try:
        speech_every = int(request.query.get("speech", 40))
    except ValueError:
        speech_every = 40

    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )
    await response.prepare(request)

    # 50ms 一个 tick；按经过时间累计应发条数，避免 asyncio 计时抖动把速率拖低
    tick_sec = 0.05
    loop = asyncio.get_event_loop()
    start = loop.time()
    sent_total = 0
    marked = 0
    try:
        await response.write(b": connected\n\n")
        while True:
            await asyncio.sleep(tick_sec)
            due = int(rate * (loop.time() - start)) - sent_total
            if due <= 0:
                continue
            sent_total += due

            payload: dict = {"chats": [_make_chat() for _ in range(due)]}
            marked += due
            if speech_every > 0 and marked >= speech_every:
                marked = 0
                payload["speech"] = [_make_speech()]
            chunk = f"data: {json.dumps({'type': 'batch', 'payload': payload}, ensure_ascii=False)}\n\n"
            await response.write(chunk.encode("utf-8"))
    except (asyncio.CancelledError, ConnectionResetError, RuntimeError):
        pass
    finally:
        try:
            await response.write_eof()
        except (ConnectionResetError, RuntimeError):
            pass
    return response


# ── 真实引擎：房间 / 事件流 ────────────────────────────────────────────
def _host(request: web.Request) -> engine_host.EngineHost:
    return request.app["ctx"]["host"]


async def api_stream(request: web.Request) -> web.StreamResponse:
    """真实事件流（SSE）。形状与 /api/mock/stream 完全一致，前端只换 URL。

    - 参数 room=<rid>：订阅该房间；不带则只推心跳（用于探活）
    - 连接建立后先补一帧「房间状态 + 小黄车 + 最近 80 条弹幕」，切换直播间不空白
    - 200ms 合批由 hub 侧完成，这里只负责把批次写出去
    """
    rid = (request.query.get("room") or "").strip()
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )
    await response.prepare(request)
    host = _host(request)

    def send(payload: dict) -> bytes:
        return f"data: {json.dumps({'type': 'batch', 'payload': payload}, ensure_ascii=False)}\n\n".encode("utf-8")

    queue = None
    try:
        await response.write(b": connected\n\n")
        if rid:
            primed: dict = {}
            cached = hub.hub.last(rid)
            if cached.get("room"):
                primed["room"] = cached["room"]
            if cached.get("products"):
                primed["products"] = cached["products"]
            history = host.recent_chats(rid, 80)
            if history:
                primed["chats"] = history
            spoken = host.recent_speech(rid, 12)
            if spoken:
                primed["speech"] = spoken
            if primed:
                await response.write(send(primed))
            queue = hub.hub.subscribe(rid)

        while True:
            if queue is None:
                await asyncio.sleep(15)
                await response.write(b": ping\n\n")
                continue
            try:
                payload = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                await response.write(b": ping\n\n")  # 保活，顺便让浏览器知道连接还在
                continue
            await response.write(send(payload))
    except (asyncio.CancelledError, ConnectionResetError, RuntimeError):
        pass
    finally:
        if queue is not None:
            hub.hub.unsubscribe(rid, queue)
        try:
            await response.write_eof()
        except (ConnectionResetError, RuntimeError):
            pass
    return response


async def api_rooms(request: web.Request) -> web.Response:
    """GET 房间列表；POST 添加房间（body: {"url": "...", "name": "可选"}）。"""
    host = _host(request)
    if request.method == "GET":
        return web.json_response({"ok": True, "rooms": host.rooms()})

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"ok": False, "error": "请求体不是合法 JSON"}, status=400)
    url = str(body.get("url") or "").strip()
    name = str(body.get("name") or "").strip()
    if not url:
        return web.json_response({"ok": False, "error": "直播间链接不能为空"}, status=400)
    try:
        room = host.add_room(url, name)
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)
    except Exception as exc:  # noqa: BLE001
        LOG.exception("添加直播间失败")
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response({"ok": True, "room": room})


async def api_room(request: web.Request) -> web.Response:
    """单房间：GET 详情 / DELETE 删除。"""
    host = _host(request)
    rid = request.match_info["rid"]
    if request.method == "DELETE":
        try:
            host.delete_room(rid)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True})
    room = host.room(rid)
    if not room:
        return web.json_response({"ok": False, "error": "直播间不存在"}, status=404)
    return web.json_response({"ok": True, "room": {**room, "speech_detail": host.speech_status(rid)}})


async def api_room_monitor(request: web.Request) -> web.Response:
    """开/停监控。body: {"enabled": true|false}"""
    rid = request.match_info["rid"]
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"ok": False, "error": "请求体不是合法 JSON"}, status=400)
    enabled = bool(body.get("enabled"))
    try:
        room = _host(request).set_monitored(rid, enabled)
    except KeyError:
        return web.json_response({"ok": False, "error": "直播间不存在"}, status=404)
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)
    except Exception as exc:  # noqa: BLE001
        LOG.exception("切换监控失败")
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response({"ok": True, "room": room})


async def api_room_open(request: web.Request) -> web.Response:
    """打开直播间：拉起可见浏览器并导航到该房间页（人工登录/过验证入口）。"""
    rid = request.match_info["rid"]
    try:
        result = await _host(request).open_room(rid)
    except KeyError:
        return web.json_response({"ok": False, "error": "直播间不存在"}, status=404)
    except Exception as exc:  # noqa: BLE001
        LOG.exception("打开直播间失败")
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response(result)


async def api_room_login_done(request: web.Request) -> web.Response:
    """用户扫码/拖滑块完成后的收尾：收起窗口、清登录态标记、立刻重采一次。"""
    rid = request.match_info["rid"]
    try:
        result = await _host(request).finish_login(rid)
    except Exception as exc:  # noqa: BLE001
        LOG.exception("登录收尾失败")
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response(result)


async def api_room_chat(request: web.Request) -> web.Response:
    """历史弹幕（切房间时垫列表用）。"""
    rid = request.match_info["rid"]
    try:
        limit = int(request.query.get("limit", 200))
    except ValueError:
        limit = 200
    return web.json_response({"ok": True, "chats": _host(request).recent_chats(rid, limit)})


async def api_profile_bootstrap(request: web.Request) -> web.Response:
    """重新尝试复制旧版登录态（前端/运维手动触发，无需重启软件）。"""
    try:
        result = await _host(request).rebootstrap_profile(force=True)
    except Exception as exc:  # noqa: BLE001
        LOG.exception("登录态复制失败")
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    return web.json_response({"ok": result.get("action") in {"copied", "kept"}, **result})


async def api_engine(request: web.Request) -> web.Response:
    """引擎自检：谁在跑、跑得怎么样、模型指向哪里。"""
    return web.json_response({"ok": True, **_host(request).status()})


async def api_window(request: web.Request) -> web.Response:
    """窗口控制（最小化 / 最大化切换 / 关闭 / 状态）。

    为什么不用 pywebview 的 js_api：pywebview 6 的 js_api 由它自己的内置
    HTTP 服务器托管（window.js_api_endpoint 依赖 http.global_server），
    本项目自带 aiohttp 托管前端，因此 window.pywebview 永远不会被注入。
    改为自家 HTTP 接口 + 桌面壳注册的 window 对象，跨线程调用由 pywebview
    内部 Invoke 保证安全。
    """
    action = request.match_info["action"]
    win = app_window()

    if action == "state":
        return web.json_response(
            {
                "desktop": win is not None,
                "maximized": _win_state["maximized"] if win else False,
            }
        )

    if win is None:
        return web.json_response({"ok": False, "error": "当前不在桌面壳内运行"}, status=503)

    try:
        if action == "minimize":
            win.minimize()
        elif action == "maximize":
            if _win_state["maximized"]:
                win.restore()
                _win_state["maximized"] = False
            else:
                win.maximize()
                _win_state["maximized"] = True
        elif action == "close":
            win.destroy()
        else:
            raise web.HTTPNotFound()
    except web.HTTPNotFound:
        raise
    except Exception as exc:  # noqa: BLE001 — 窗口已销毁等情况不应让前端 500 崩掉
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    return web.json_response({"ok": True, "maximized": _win_state["maximized"]})


# ── 静态 + SPA fallback ────────────────────────────────────────────────
async def spa_handler(request: web.Request) -> web.StreamResponse:
    rel = request.match_info.get("tail", "")
    if rel.startswith("api/"):
        raise web.HTTPNotFound()

    dist = request.app["ctx"]["dist"]
    index = dist / "index.html"

    if rel:
        candidate = (dist / rel).resolve()
        try:
            inside = candidate.is_relative_to(dist.resolve())
        except AttributeError:  # Python < 3.9 兜底
            inside = str(candidate).startswith(str(dist.resolve()))
        if inside and candidate.is_file():
            ctype, _ = mimetypes.guess_type(str(candidate))
            headers = {}
            # 带 hash 的构建产物可长缓存，index.html 必须不缓存
            if "/assets/" in str(candidate) or "\\assets\\" in str(candidate):
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return web.FileResponse(candidate, headers=headers)

    if not index.is_file():
        return web.Response(
            status=503,
            text="前端尚未构建。请先执行：cd frontend && npm install && npm run build",
            content_type="text/plain",
        )

    return web.FileResponse(index, headers={"Cache-Control": "no-store"})


def create_app(*, dist: Path | None = None, desktop_mode: bool = False, update_repo: str = "") -> web.Application:
    data_paths = paths_mod.DataPaths.resolve()
    legacy = paths_mod.probe_legacy_data(data_paths)

    # 更新源优先级：显式参数 → 环境变量 → config.json → 内置 GitHub Release
    cfg = paths_mod.user_config(data_paths)
    source = update_repo or updater_mod.resolve_source(data_paths.root)
    updater_mod.configure(source, str(cfg.get("mirror_prefix") or ""))

    if legacy.detected:
        LOG.info("检测到旧版数据（只读，未修改）：%s", ", ".join(legacy.paths))
        paths_mod.write_first_run_marker(
            data_paths,
            {
                "first_run": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "version": APP_VERSION,
                "legacy_detected": legacy.paths,
            },
        )

    app = web.Application(middlewares=[security_headers])
    host = engine_host.EngineHost(data_paths)
    app["ctx"] = {
        "paths": data_paths,
        "legacy": legacy,
        "dist": (dist or DIST_DIR).resolve(),
        "desktop": desktop_mode,
        "update_repo": source,
        "manifest": None,
        "update_check": None,
        "host": host,
        "engine_error": "",
    }

    async def _startup(application: web.Application) -> None:
        # 引擎起不来也必须让前端能打开（否则用户只看到空白窗口，无从排查）
        try:
            await application["ctx"]["host"].start()
        except Exception as exc:  # noqa: BLE001
            LOG.exception("引擎启动失败")
            application["ctx"]["engine_error"] = f"{type(exc).__name__}: {exc}"
            return

        # 商品归档路由依赖 host.store / host.archive / host.product_store，
        # 这几个对象在 host.start() 之后才存在，所以只能在这里注册。
        try:
            from products import register_products

            host = application["ctx"]["host"]
            register_products(application, host.store, host.archive, host.product_store)
            LOG.info("商品归档路由已注册（/api/rooms/{rid}/products、导出、话术校准）")
        except Exception:  # noqa: BLE001
            LOG.exception("商品归档路由注册失败（不影响监控主链路）")

    async def _cleanup(application: web.Application) -> None:
        try:
            await application["ctx"]["host"].stop()
        except Exception:  # noqa: BLE001
            LOG.exception("引擎关闭异常")

    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)

    # ── 商品图本地缓存（由 engine_host.MediaCache 落盘到 data/media）──────
    # 历史场次回看时 CDN 链接早已失效，这里给前端一个稳定的本地地址。
    media_root = (data_paths.data / "media").resolve()

    async def api_media(request: web.Request) -> web.Response:
        tail = request.match_info.get("tail", "")
        try:
            target = (media_root / tail).resolve()
        except (OSError, ValueError):
            raise web.HTTPNotFound()
        if not target.is_relative_to(media_root) or not target.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(target, headers={"Cache-Control": "public, max-age=86400"})

    async def api_product_media(request: web.Request) -> web.Response:
        """已缓存的商品图映射 {product_id: "/media/..."}，前端按需合并。

        支持 `?broadcast_ids=a,b,c`（历史合并场次），也支持单个 `?broadcast_id=`。
        """
        host = request.app["ctx"]["host"]
        if host.store is None:
            return web.json_response({"broadcast_ids": [], "images": {}})

        raw = request.query.get("broadcast_ids") or request.query.get("broadcast_id", "")
        broadcast_ids = [part.strip() for part in raw.split(",") if part.strip()][:50]

        if not broadcast_ids:
            rid = request.match_info.get("rid", "")
            if rid and host.archive is not None:
                current = host.archive.current(rid)
                broadcast_ids = [(current or {}).get("id") or ""]
            if not broadcast_ids or not broadcast_ids[0]:
                row = host.store.db.execute(
                    "SELECT id FROM broadcasts WHERE room_id=? AND deleted_at IS NULL"
                    " ORDER BY first_seen DESC LIMIT 1",
                    (rid,),
                ).fetchone()
                broadcast_ids = [(row["id"] if row else "") or ""]
            broadcast_ids = [bid for bid in broadcast_ids if bid]

        images: dict[str, str] = {}
        for bid in broadcast_ids:
            for row in host.store.db.execute(
                "SELECT product_id, path FROM product_media WHERE broadcast_id=?",
                (bid,),
            ):
                images[row[0]] = f"/media/{row[1]}"
        return web.json_response({"broadcast_ids": broadcast_ids, "images": images})

    async def api_archives(request: web.Request) -> web.Response:
        """历史场次列表（商品归档页的左侧栏）。"""
        host = request.app["ctx"]["host"]
        if host.archive is None:
            return web.json_response({"items": []})
        rid = request.query.get("rid", "").strip()
        try:
            limit = max(1, min(2000, int(request.query.get("limit", "500"))))
        except (TypeError, ValueError):
            limit = 500
        rows = host.archive.list(rid or None, limit=limit)

        # 批量补「本场商品数」：左侧列表一眼能看出哪场有货
        counts: dict[str, int] = {}
        ids = [str(r.get("id") or "") for r in rows]
        for i in range(0, len(ids), 200):
            chunk = [x for x in ids[i:i + 200] if x]
            if not chunk:
                continue
            marks = ",".join("?" for _ in chunk)
            for bid, n in host.store.db.execute(
                f"SELECT broadcast_id, COUNT(*) FROM live_products WHERE broadcast_id IN ({marks})"
                " GROUP BY broadcast_id",
                chunk,
            ):
                counts[bid] = int(n)

        items = [
            {
                "id": r.get("id"),
                "room_id": r.get("room_id"),
                "name": r.get("name") or "",
                "first_seen": r.get("first_seen"),
                "last_seen": r.get("last_seen"),
                "transcript_count": r.get("transcript_count") or 0,
                "video_count": r.get("video_count") or 0,
                "product_count": counts.get(str(r.get("id") or ""), 0),
            }
            for r in rows
        ]
        return web.json_response({"items": items})

    app.router.add_get("/api/health", api_health)
    app.router.add_get("/api/license/status", api_license_status)
    app.router.add_post("/api/license/activate", api_license_activate)
    app.router.add_get("/api/update/check", api_update_check)
    app.router.add_post("/api/update/download", api_update_download)
    app.router.add_get("/api/update/progress", api_update_progress)
    app.router.add_post("/api/update/apply", api_update_apply)
    app.router.add_get("/api/mock/stream", api_mock_stream)
    # 真实数据流（Phase 3.1）
    app.router.add_get("/api/stream", api_stream)
    app.router.add_get("/api/engine", api_engine)
    app.router.add_post("/api/profile/bootstrap", api_profile_bootstrap)
    app.router.add_get("/api/rooms", api_rooms)
    app.router.add_post("/api/rooms", api_rooms)
    app.router.add_post("/api/rooms/{rid}/monitor", api_room_monitor)
    app.router.add_post("/api/rooms/{rid}/open", api_room_open)
    app.router.add_post("/api/rooms/{rid}/login/done", api_room_login_done)
    app.router.add_get("/api/rooms/{rid}/chat", api_room_chat)
    app.router.add_get("/api/rooms/{rid}/product-media", api_product_media)
    app.router.add_get("/api/archives", api_archives)
    # 静态商品图必须早于 SPA 通配，否则会被 index.html 吃掉
    app.router.add_get("/media/{tail:.*}", api_media)
    app.router.add_get("/api/rooms/{rid}", api_room)
    app.router.add_delete("/api/rooms/{rid}", api_room)
    # fit 必须先于 {action} 注册，否则会被通配路由吃掉
    app.router.add_post("/api/window/fit", api_window_fit)
    app.router.add_get("/api/window/{action}", api_window)
    app.router.add_post("/api/window/{action}", api_window)
    app.router.add_get("/{tail:.*}", spa_handler)

    return app


def run(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, desktop_mode: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = create_app(desktop_mode=desktop_mode)
    LOG.info("LiveScope 本地服务启动：http://%s:%d", host, port)
    web.run_app(app, host=host, port=port, print=None)


if __name__ == "__main__":
    run()
