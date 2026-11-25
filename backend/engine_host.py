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

        self.speech = SpeechService(audio_dir, self.store)

        from monitor import Monitor, NoopRecorder

        self.monitor = Monitor(self.store, self.collector, NoopRecorder(), self.speech)

        hub.hub.start()
        self.speech.scan()
        self.monitor.task = asyncio.create_task(self.monitor.run(), name="monitor")
        self.speech.task = asyncio.create_task(self.speech.run(), name="speech")
        self.chat.task = asyncio.create_task(self.chat.run(), name="chat")
        self.started_at = time.time()
        LOG.info("引擎已启动：db=%s profile=%s model_root=%s",
                 self.paths.data / "livescope.db", self.paths.chrome_profile, model_root())

    async def stop(self) -> None:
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

