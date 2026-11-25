"""事件总线 —— 引擎侧 publish，SSE 侧 subscribe。

为什么需要这一层
────────────────────────────────────────────────────────────
旧版的实时性全靠前端轮询 `/api/state`（秒级），而新版 Phase 1 已经把弹幕与
话术做成 SSE + 虚拟列表（50 条/秒不丢帧）。两边契约必须对上：

    旧引擎（原样搬运，只加两行 publish）
        danmaku.py  → hub.publish_chat(room, nickname, content, sent_at, message_id)
        speech.py   → hub.publish_speech(room, text, captured_at, chunk_id)
        monitor.py  → hub.publish_room(room, latest, snapshot)

    新版 SSE（200ms 合批，形状与 /api/mock/stream 完全一致）
        data: {"type":"batch","payload":{"chats":[{"id","user","text","ts"}],
                                         "speech":[{"id","ts","text"}],
                                         "room":{...}, "products":[...]}}

三条铁律
────────────────────────────────────────────────────────────
1. **200ms 合批**：50 条/秒时每秒只有 5 帧，前端 rAF 合并刷一次即可，不做
   「一条一个 setState」。
2. **`id` 用自增序号**：抖音 `message_id` 是 19 位数字字符串，转 JS number 会
   丢精度（>2^53），拿它当 React key 会列表错乱。所以下发的 `id` 是本进程
   自增的 seq；`message_id` 只用于去重，保持字符串。
3. **房间级隔离**：每个房间一份缓冲与一组订阅者，切直播间不会串台。
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import time
from typing import Any

LOG = logging.getLogger("livescope.hub")

BATCH_INTERVAL = 0.2      # 200ms 合批
MAX_CHATS_PER_BATCH = 400  # 单批上限，防止积压后一次性灌爆前端
DEDUPE_WINDOW = 4096       # 每房间保留多少个 message_id 用于去重


class _RoomBuffer:
    __slots__ = ("chats", "speech", "room", "products", "seen", "seq_base")

    def __init__(self) -> None:
        self.chats: list[dict] = []
        self.speech: list[dict] = []
        self.room: dict | None = None
        self.products: list[dict] | None = None
        self.seen: collections.OrderedDict[str, None] = collections.OrderedDict()


class Hub:
    def __init__(self) -> None:
        self._seq = 0
        self._buffers: dict[str, _RoomBuffer] = {}
        self._subs: dict[str, set[asyncio.Queue]] = {}
        self._task: asyncio.Task | None = None
        self._dropped = 0
        # 快照不持久化商品与弹幕，这里留最近一份内存态供前端切房间回填
        self.last_rooms: dict[str, dict] = {}
        self.last_products: dict[str, list[dict]] = {}
        # 指标：便于 /api/health 里看引擎是否真的在出数据
        self.stats = {"chats": 0, "speech": 0, "rooms": 0, "dropped": 0, "batches": 0}

    # ── 生命周期 ──────────────────────────────────────────────
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._flush_loop(), name="hub-flush")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    # ── 发布（引擎侧调用，同步函数）────────────────────────────
    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _buf(self, rid: str) -> _RoomBuffer:
        buf = self._buffers.get(rid)
        if buf is None:
            buf = self._buffers[rid] = _RoomBuffer()
        return buf

    def publish_chat(self, rid: str, nickname: str, content: str,
                     sent_at: str | None = None, message_id: str | None = None) -> None:
        """一条弹幕。message_id 只用于去重，不参与前端 key。"""
        text = (content or "").strip()
        if not text:
            return
        buf = self._buf(rid)
        if message_id:
            key = str(message_id)
            if key in buf.seen:
                return
            buf.seen[key] = None
            if len(buf.seen) > DEDUPE_WINDOW:
                buf.seen.popitem(last=False)
        buf.chats.append({
            "id": self.next_seq(),
            "user": (nickname or "观众").strip()[:24] or "观众",
            "text": text,
            "ts": _to_ms(sent_at),
        })
        self.stats["chats"] += 1

    def publish_speech(self, rid: str, text: str, captured_at: str | None = None,
                       chunk_id: int | None = None) -> None:
        body = (text or "").strip()
        if not body:
            return
        seq = int(chunk_id) if isinstance(chunk_id, int) and chunk_id > 0 else self.next_seq()
        self._buf(rid).speech.append({"id": seq, "ts": _to_ms(captured_at), "text": body})
        self.stats["speech"] += 1

    def publish_room(self, rid: str, room: dict | None, snapshot: dict | None) -> None:
        """房间状态（直播中/在线人数/标题）+ 小黄车商品。"""
        snap = snapshot or {}
        latest = (room or {}).get("latest") or {}
        payload = {
            "id": rid,
            "name": latest.get("nickname") or (room or {}).get("name") or "未命名直播间",
            "title": latest.get("title") or snap.get("title") or "",
            "live": (snap.get("status") or latest.get("status")) == "live",
            "online": _as_int(snap.get("online", latest.get("online"))),
            "monitored": bool((room or {}).get("enabled")),
            "status": snap.get("status") or latest.get("status") or "unknown",
            "avatar": snap.get("avatar_url") or latest.get("avatar_url") or "",
            "started_at": snap.get("started_at") or latest.get("started_at") or "",
        }
        buf = self._buf(rid)
        buf.room = payload
        products = snap.get("products") or []
        if products:
            current_id = str(snap.get("current_product_id") or "")
            buf.products = [_product_item(i, p, current_id) for i, p in enumerate(products, 1)]
            # 快照不落商品，切回房间时要能立刻回填 → 这里留一份内存缓存
            self.last_products[rid] = buf.products
        self.last_rooms[rid] = payload
        self.stats["rooms"] += 1

    def last(self, rid: str) -> dict:
        """该房间最近一次的房间状态与商品（用于前端切房间时秒回填）。"""
        return {"room": self.last_rooms.get(rid), "products": self.last_products.get(rid) or []}


    # ── 订阅（SSE 侧）──────────────────────────────────────────
    def subscribe(self, rid: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._subs.setdefault(rid, set()).add(q)
        return q

    def unsubscribe(self, rid: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(rid)
        if subs:
            subs.discard(q)
            if not subs:
                self._subs.pop(rid, None)

    def snapshot(self) -> dict[str, Any]:
        return {
            "subscribers": {rid: len(s) for rid, s in self._subs.items()},
            **self.stats,
        }

    # ── 合批循环 ──────────────────────────────────────────────
    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(BATCH_INTERVAL)
            try:
                self._flush_once()
            except Exception:  # noqa: BLE001 — 总线绝不能把引擎带崩
                LOG.exception("hub flush failed")

    def _flush_once(self) -> None:
        for rid, buf in list(self._buffers.items()):
            if not (buf.chats or buf.speech or buf.room or buf.products):
                continue
            subs = self._subs.get(rid)
            payload: dict[str, Any] = {}
            if buf.chats:
                payload["chats"] = buf.chats[:MAX_CHATS_PER_BATCH]
                overflow = len(buf.chats) - MAX_CHATS_PER_BATCH
                buf.chats = [] if overflow <= 0 else buf.chats[MAX_CHATS_PER_BATCH:]
                if overflow > 0:
                    self._dropped += overflow
                    self.stats["dropped"] += overflow
            if buf.speech:
                payload["speech"] = buf.speech
                buf.speech = []
            if buf.room is not None:
                payload["room"] = buf.room
                buf.room = None
            if buf.products is not None:
                payload["products"] = buf.products
                buf.products = None

            if not subs:
                # 没人订阅就丢掉这一批，避免内存无上限增长
                continue
            self.stats["batches"] += 1
            for q in list(subs):
                try:
                    q.put_nowait(payload)
                except asyncio.QueueFull:
                    self._dropped += 1
                    self.stats["dropped"] += 1


def _as_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def _to_ms(stamp: Any) -> int:
    """ISO8601 → 毫秒时间戳；解析失败就用当前时间（前端只用来显示 HH:MM:SS）。"""
    if isinstance(stamp, (int, float)) and stamp > 0:
        return int(stamp * 1000) if stamp < 1e11 else int(stamp)
    if isinstance(stamp, str) and stamp:
        from datetime import datetime
        try:
            return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            pass
    return int(time.time() * 1000)


def _product_item(index: int, raw: dict, current_id: str = "") -> dict:
    """把引擎吐出的商品映射成前端 `Product` 形状。

    引擎字段（products.extract_products）：
        product_id / name / price / original_price / image_url / product_url
    """
    pid = raw.get("product_id") or raw.get("id") or index
    price = raw.get("price")
    origin = raw.get("original_price") or raw.get("origin_price") or raw.get("origin")
    return {
        "id": str(pid),
        "index": index,
        "title": str(raw.get("name") or raw.get("title") or "")[:120],
        "price": _num(price),
        "origin": _num(origin) or None,
        "spec": str(raw.get("spec") or raw.get("sku") or "")[:40],
        "image": raw.get("image_url") or raw.get("image") or raw.get("cover"),
        "url": raw.get("product_url") or "",
        "current": bool(current_id) and str(pid) == str(current_id),
    }



def _num(value: Any) -> float | int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else round(float(value), 2)
    try:
        text = str(value).strip().lstrip("¥￥")
        return int(float(text)) if float(text).is_integer() else round(float(text), 2)
    except (TypeError, ValueError):
        return 0


hub = Hub()


# ── 模块级快捷入口 ────────────────────────────────────────────────────
# 引擎侧只写一行 `hub.publish_chat(...)`，不必先取单例：
# 这样搬进来的旧文件里那两行钩子保持最短，回滚也最省事。
def publish_chat(rid: str, nickname: str, content: str,
                 sent_at: str | None = None, message_id: str | None = None) -> None:
    hub.publish_chat(rid, nickname, content, sent_at, message_id)


def publish_speech(rid: str, text: str, captured_at: str | None = None,
                   chunk_id: int | None = None) -> None:
    hub.publish_speech(rid, text, captured_at, chunk_id)


def publish_room(rid: str, room: dict | None, snapshot: dict | None) -> None:
    hub.publish_room(rid, room, snapshot)


def next_seq() -> int:
    return hub.next_seq()
