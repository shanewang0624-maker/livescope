"""引擎装配层 —— 把「原样搬运」的旧引擎接上 LiveScope 的数据层与事件总线。

这一层只做装配，不改业务逻辑：

    Store      ← engines/store.py    （DB：%LOCALAPPDATA%\\LiveScope\\data\\livescope.db）
    Collector  ← engines/collector.py（Chrome：%LOCALAPPDATA%\\LiveScope\\chrome-profile）
    Chat       ← engines/danmaku.py  （弹幕 → hub.publish_chat）
    Speech     ← engines/speech.py   （FFmpeg 切片 + ASR → hub.publish_speech）
    Monitor    ← engines/monitor.py  （轮询 + 观测落库 → hub.publish_room）

这里负责三件「注入」：
1. **路径注入**：Collector 的 `profile_dir` 与 `data_dir` 分离，登录态固定在
   `paths.chrome_profile`，其它零碎文件落到 `root/engine/`。
2. **模型注入**：`LIVE_TRANSCRIBE_MODEL_DIR` / `LIVE_QWEN_ASR_MODEL_DIR` 指向
   `model_root`（默认 `D:\\抖音直播监控台\\models`，只读），零拷贝复用旧模型。
3. **运行时注入**：`qwen3-asr-1.7b` 固定走外部解释器
   `D:\\qwen3-asr-test\\Scripts\\python.exe`，绝不把 torch/CUDA 搬进主环境。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import hub
import engines  # noqa: F401 —— 触发 sys.path 注入，让 `import store/collector/...` 命中 engines/

LOG = logging.getLogger("livescope.host")

# 模型只读挂载点（R1 已批准）：默认直接指向旧版的 models 目录，零拷贝
DEFAULT_MODEL_ROOT = Path(r"D:\抖音直播监控台\models")
# qwen3-asr-1.7b 专用外部解释器（R3 已批准：双运行时）
DEFAULT_QWEN_PYTHON = Path(r"D:\qwen3-asr-test\Scripts\python.exe")
WHISPER_DIRNAME = "whisper-large-v3-turbo"
QWEN_DIRNAME = "qwen3-asr-1.7b-hf"


def model_root() -> Path:
    raw = os.environ.get("LIVESCOPE_MODEL_ROOT", "").strip()
    return Path(raw) if raw else DEFAULT_MODEL_ROOT


# 录音/转写靠 FFmpeg 直连 http(s) 直播流，必须是带网络的 build。
# 本机 PATH 里排第一的 ffmpeg 是 --disable-network 的裁剪版，会直接打不开流。
FFMPEG_CANDIDATES = (
    Path(r"D:\Tools\ffmpeg"),
    Path(r"C:\ffmpeg\bin"),
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin",
)


def _ffmpeg_has_network(exe: Path) -> bool:
    try:
        out = subprocess.run([str(exe), "-hide_banner", "-protocols"],
                             capture_output=True, text=True, timeout=8,
                             encoding="utf-8", errors="replace").stdout
    except Exception:  # noqa: BLE001
        return False
    return bool(re.search(r"^\s*(https?|tcp)\s*$", out or "", re.MULTILINE))


def _bundled_ffmpeg() -> Path | None:
    """发行包里自带的 ffmpeg（runtime/bin/ffmpeg.exe），优先级最高。

    `sys.executable` 在发行包中是 `runtime/pythonw.exe`，所以 bin 就在它旁边；
    开发态再兜一个 `<repo>/runtime/bin`，方便本地验证与首次打包。
    """
    for folder in (Path(sys.executable).resolve().parent / "bin",
                   Path(__file__).resolve().parent.parent / "runtime" / "bin"):
        exe = folder / "ffmpeg.exe"
        if exe.is_file() and _ffmpeg_has_network(exe):
            return exe
    return None


def ensure_ffmpeg() -> str:
    """确保 `shutil.which("ffmpeg")` 命中的是支持网络的 FFmpeg。

    引擎侧写死的是 `shutil.which("ffmpeg")`，没有覆盖钩子；所以这里在装配层
    把可用目录顶到 PATH 最前面——这是唯一允许的注入点，不改引擎逻辑。

    优先级：显式环境变量 → 包内自带 → PATH（若支持网络）→ 常见安装位置。
    """
    override = os.environ.get("LIVESCOPE_FFMPEG", "").strip()
    if override and Path(override).is_file() and _ffmpeg_has_network(Path(override)):
        return override

    bundled = _bundled_ffmpeg()
    if bundled is not None:
        os.environ["PATH"] = str(bundled.parent) + os.pathsep + os.environ.get("PATH", "")
        return str(bundled)

    current = shutil.which("ffmpeg")
    if current and _ffmpeg_has_network(Path(current)):
        return current
    for folder in FFMPEG_CANDIDATES:
        exe = folder / "ffmpeg.exe"
        if exe.is_file() and _ffmpeg_has_network(exe):
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
            return str(exe)
    LOG.warning("未找到支持网络的 FFmpeg，录音与实时话术将不可用（当前：%s）", current or "无")
    return current or ""


def configure_runtime_env() -> dict:
    """在 import 引擎模块之前把模型/解释器环境变量钉死。

    为什么必须在 import 前：`speech.py` 在模块顶层就读取
    `LIVE_TRANSCRIBE_ENGINE` / `LIVE_TRANSCRIBE_DEVICE` 计算
    `configured_asr_engine()` 与 `ASR_WORKER_COUNT`，晚一步设置就会读到默认值。
    已存在的环境变量一律尊重（便于用户用环境变量覆盖）。
    """
    root = model_root()
    whisper = root / WHISPER_DIRNAME
    qwen = root / QWEN_DIRNAME
    wanted = {
        # 双运行时：默认走 qwen3（外部解释器 + CUDA），whisper 作为可选退路
        "LIVE_TRANSCRIBE_ENGINE": "qwen3-asr-1.7b",
        "LIVE_TRANSCRIBE_DEVICE": "cuda",
        "LIVE_QWEN_ASR_MODEL_DIR": str(qwen) if qwen.is_dir() else "",
        "LIVE_QWEN_ASR_PYTHON": str(DEFAULT_QWEN_PYTHON) if DEFAULT_QWEN_PYTHON.is_file() else "",
        "LIVE_TRANSCRIBE_MODEL_DIR": str(whisper) if whisper.is_dir() else "",
    }
    applied = {}
    for key, default in wanted.items():
        current = os.environ.get(key, "").strip()
        if current:
            applied[key] = current
            continue
        if default:
            os.environ[key] = default
            applied[key] = default
    # 模型缺失时不要硬撑：回落 whisper（至少不会拿着空路径去 mkdir）
    if not os.environ.get("LIVE_QWEN_ASR_MODEL_DIR") or not os.environ.get("LIVE_QWEN_ASR_PYTHON"):
        os.environ["LIVE_TRANSCRIBE_ENGINE"] = "whisper"
        os.environ["LIVE_TRANSCRIBE_DEVICE"] = "cpu"
        applied["LIVE_TRANSCRIBE_ENGINE"] = "whisper (qwen 不可用，已回落)"
    # 旧版日志级别：ASR 子进程会往 stderr 打印大量进度
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    # 录音链路：必须命中带网络的 FFmpeg，否则音频流打不开、话术永远不会出现
    applied["LIVESCOPE_FFMPEG"] = ensure_ffmpeg() or "未找到"
    return applied


def _avatar_hue(rid: str) -> int:
    """稳定色相：同一个房间每次刷新颜色不变。"""
    total = sum(ord(ch) for ch in rid)
    return total % 360


def room_view(room: dict, live_state: dict | None = None) -> dict:
    """Store 的 room 行 → 前端 `Room` 形状（多余字段一并带上，前端可选忽略）。"""
    latest = room.get("latest") or {}
    rid = room["id"]
    status = (live_state or {}).get("status") or room.get("status") or "unknown"
    return {
        "id": rid,
        "name": room.get("name") or latest.get("nickname") or (live_state or {}).get("name") or "未命名直播间",
        "title": latest.get("title") or (live_state or {}).get("title") or "",
        "live": status == "live",
        "online": int((live_state or {}).get("online") or latest.get("online") or 0),
        "avatarHue": _avatar_hue(rid),
        "monitored": bool(room.get("enabled") or room.get("chat_enabled")),
        "status": status,
        "url": room.get("url") or "",
        "avatar": latest.get("avatar_url") or (live_state or {}).get("avatar") or "",
        "chat": bool(room.get("chat_enabled")),
        "speech": bool(room.get("transcribe_enabled")),
        "error": room.get("error") or "",
        "last_success": room.get("last_success") or "",
    }


class EngineHost:
    """引擎集合的生命周期 + 房间操作门面。"""

    def __init__(self, paths):
        self.paths = paths
        self.store = None
        self.collector = None
        self.archive = None
        self.chat = None
        self.speech = None
        self.monitor = None
        self.product_store = None      # 商品归档（live_products / 场次商品明细）
        self.media = None              # 商品图本地缓存
        self.started_at = 0.0
        self.runtime_env: dict = {}
        self.bootstrap: dict = {}
        self.last_error = ""

    # ── 生命周期 ─────────────────────────────────────────────
    async def start(self) -> None:
        if self.store is not None:
            return
        self.runtime_env = configure_runtime_env()

        # 登录态最小集：源目录只读复制，目标已就绪则跳过
        bootstrap = {}
        try:
            import paths as paths_mod

            report = paths_mod.bootstrap_chrome_profile(self.paths)
            bootstrap = report.as_dict()
            LOG.info("登录态初始化：%s（%s）", report.action, report.message)
        except Exception as exc:  # noqa: BLE001
            LOG.exception("登录态初始化失败")
            bootstrap = {"action": "error", "message": f"{type(exc).__name__}: {exc}"}
        self.bootstrap = bootstrap

        # 引擎模块必须在此之后 import（它们读环境变量）
        from store import Store

        engine_dir = self.paths.root / "engine"
        audio_dir = self.paths.root / "tmp" / "audio"
        engine_dir.mkdir(parents=True, exist_ok=True)
        audio_dir.mkdir(parents=True, exist_ok=True)

        self.store = Store(self.paths.data, "livescope.db")

        from collector import DouyinCollector

        # data_dir 与 profile_dir 分离：登录态固定在 chrome_profile，
        # 其它零碎文件（product-window.json / 空 monitor.sqlite3）落到 engine/
        self.collector = DouyinCollector(engine_dir)
        self.collector.profile_dir = self.paths.chrome_profile

        from archive import Archive

        self.archive = Archive(self.store)

        from danmaku import ChatService

        self.chat = ChatService(self.store, self.collector, self.archive)

        from speech import SpeechService

        # worker 数走用户配置（默认 1）：模型 4.4GB fp16，每个 worker 一份显存，
        # 与旧版 18765 双开时不能各开 2 份抢 16GB 卡。
        self.config = paths_mod.user_config(self.paths)
        workers = max(1, min(4, int(self.config.get("asr_workers") or 1)))
        self.speech = SpeechService(audio_dir, self.store, worker_count=workers)

        from monitor import Monitor, NoopRecorder

        self.monitor = Monitor(self.store, self.collector, NoopRecorder(), self.speech)

        # 商品归档：引擎里 capture 的守卫是 `if self.product_store`，
        # 装配层不给它就被静默跳过 —— 接上这里，商品才会写进 live_products。
        from products import ProductStore

        self.product_store = ProductStore(self.store)
        self.monitor.product_store = self.product_store

        # 商品图本地缓存：独立后台循环，按「库里已有、本地没有」补图
        from media_cache import MediaCache

        self.media = MediaCache(self.paths.data, self.store)
        self.media.start()

        hub.hub.start()
        self.speech.scan()
        self.monitor.task = asyncio.create_task(self.monitor.run(), name="monitor")
        self.speech.task = asyncio.create_task(self.speech.run(), name="speech")
        self.chat.task = asyncio.create_task(self.chat.run(), name="chat")
        self.started_at = time.time()
        LOG.info("引擎已启动：db=%s profile=%s model_root=%s",
                 self.paths.data / "livescope.db", self.paths.chrome_profile, model_root())

    async def stop(self) -> None:
        if self.media is not None:
            try:
                await self.media.close()
            except Exception:  # noqa: BLE001
                LOG.exception("商品图缓存关闭失败")
            self.media = None
        for closer in (self.chat, self.speech, self.monitor):
            if closer is None:
                continue
            try:
                await closer.close()
            except Exception:  # noqa: BLE001
                LOG.exception("引擎关闭失败：%s", type(closer).__name__)
        await hub.hub.stop()
        if self.store is not None:
            try:
                self.store.close()
            except Exception:  # noqa: BLE001
                pass
        self.store = None

    # ── 房间操作 ─────────────────────────────────────────────
    def rooms(self) -> list[dict]:
        if self.store is None:
            return []
        out = []
        for room in self.store.rooms():
            live_state = hub.hub.last_rooms.get(room["id"])
            out.append(room_view(room, live_state))
        return out

    def room(self, rid: str) -> dict | None:
        room = self.store.get(rid) if self.store else None
        if not room:
            return None
        return room_view(room, hub.hub.last_rooms.get(rid))

    def recent_speech(self, rid: str, limit: int = 12) -> list[dict]:
        """刷新/切房间时用 DB 里最近几条已转写话术垫底，避免左栏空一大截。"""
        if self.store is None:
            return []
        rows = self.store.db.execute(
            "SELECT id,text,captured_at FROM speech_chunks "
            "WHERE room_id=? AND status IN ('done','silent') AND TRIM(text)<>'' "
            "ORDER BY id DESC LIMIT ?", (rid, max(1, min(200, limit)))
        ).fetchall()
        return [{"id": int(row["id"]), "ts": hub._to_ms(row["captured_at"]),
                 "text": (row["text"] or "").strip()} for row in reversed(rows)]

    def speech_status(self, rid: str) -> dict:
        """ASR 采集明细（音频状态/错误/积压），供前端左栏与排障使用。"""
        if self.speech is None or self.store is None:
            return {}
        try:
            return self.speech.status(rid)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"}

    def add_room(self, url: str, name: str = "") -> dict:
        room = self.store.add(url, name)
        return room_view(room)

    def delete_room(self, rid: str) -> None:
        hub.hub.last_rooms.pop(rid, None)
        hub.hub.last_products.pop(rid, None)
        self.store.delete(rid)

    def set_monitored(self, rid: str, enabled: bool) -> dict:
        """开/停监控：采集、弹幕、转写三个开关一起走（新版只有一个按钮）。"""
        changes = {"enabled": enabled}
        if enabled:
            changes.update({"chat_enabled": True, "transcribe_enabled": True})
        room = self.store.update(rid, changes)
        if enabled:
            self.monitor.queue(rid, force_avatar=not bool((room.get("latest") or {}).get("avatar_url")))
        return room_view(room)

    async def open_room(self, rid: str) -> dict:
        """「打开直播间」：拉起可见浏览器（顺带可登录/过验证），并导航到该房间页。

        只调用采集器已有的原语（`open_login` / `_login_page` / `bring_to_front`），
        不新增采集逻辑。
        """
        room = self.store.get(rid) if self.store else None
        if not room:
            raise KeyError(rid)
        result = await self.collector.open_login()
        page = getattr(self.collector, "_login_page", None)
        navigated = False
        if page is not None and not page.is_closed():
            try:
                await page.goto(room["url"], wait_until="domcontentloaded", timeout=30000)
                await page.bring_to_front()
                navigated = True
            except Exception as exc:  # noqa: BLE001
                LOG.warning("打开直播间页面失败：%s", type(exc).__name__)
        return {"ok": True, "navigated": navigated, **(result or {})}

    async def rebootstrap_profile(self, force: bool = True) -> dict:
        """重新尝试复制旧版登录态；成功后让采集器重开浏览器以加载新 Cookies。

        为什么要重开：Playwright 的 persistent context 在启动时把 Cookies 读进内存，
        往磁盘写新 Cookies 不会自动生效，必须重建 context。
        """
        import paths as paths_mod

        report = paths_mod.bootstrap_chrome_profile(self.paths, force=force)
        self.bootstrap = report.as_dict()
        reloaded = False
        if report.action == "copied" and self.collector is not None:
            ctx = getattr(self.collector, "_context", None)
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:  # noqa: BLE001
                    LOG.exception("关闭采集器浏览器失败")
                self.collector._context = None
                reloaded = True
        return {**self.bootstrap, "reloaded": reloaded}

    async def finish_login(self, rid: str | None = None) -> dict:
        """用户完成扫码/验证后收尾：把窗口收回去、清 _login_active、立刻重采一次。"""
        try:
            await self.collector.finish_login()
        except Exception as exc:  # noqa: BLE001
            LOG.exception("登录收尾失败")
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            has_login = await self.collector.has_saved_login()
        except Exception:  # noqa: BLE001
            has_login = False
        if rid and self.monitor is not None:
            self.monitor.queue(rid, force_avatar=True)
        return {"ok": True, "has_login": has_login}

    # ── 首页回填 ─────────────────────────────────────────────
    def recent_chats(self, rid: str, limit: int = 200) -> list[dict]:
        """切房间/刷新时用 DB 里最近 N 条弹幕把列表先垫满。"""
        if self.store is None:
            return []
        rows = self.store.db.execute(
            "SELECT message_id,nickname,content,captured_at,sent_at FROM chat_messages "
            "WHERE room_id=? ORDER BY id DESC LIMIT ?", (rid, max(1, min(1000, limit)))
        ).fetchall()
        out = []
        for row in reversed(rows):
            out.append({
                "id": hub.hub.next_seq(),
                "user": (row["nickname"] or "观众")[:24],
                "text": (row["content"] or "").strip(),
                "ts": hub._to_ms(row["sent_at"] or row["captured_at"]),
            })
        return out

    def status(self) -> dict:
        speech: dict = {}
        if self.speech is not None:
            try:
                from speech import configured_asr_engine

                speech = {
                    "engine": configured_asr_engine(),
                    "responsive": self.speech.responsive(),
                    "workers": self.speech.worker_count,
                }
            except Exception:  # noqa: BLE001
                speech = {}
        return {
            "started": bool(self.started_at),
            "uptime": round(time.time() - self.started_at, 1) if self.started_at else 0,
            "rooms": len(self.store.rooms()) if self.store else 0,
            "monitor_responsive": bool(self.monitor and self.monitor.responsive()),
            "chat_workers": len(self.chat.workers) if self.chat else 0,
            "hub": hub.hub.snapshot(),
            "speech": speech,
            "runtime_env": self.runtime_env,
            "profile": self.bootstrap,
            "profile_dir": str(self.paths.chrome_profile),
        }


def _is_sync(fn) -> bool:
    return not asyncio.iscoroutinefunction(fn)

