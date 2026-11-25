"""调度器（Monitor）—— 从旧版 `app/server.py` 原样剥离。

它做的事：每 250ms 扫一遍房间表，按硬件算出的并发槽位把到期的房间丢进
`collector.collect()`，把观测写库、驱动录音与转写。

Phase 3.1 的两处最小改动（其余逐字未动）：
1. 默认无录像器 → 用 NoopRecorder 顶替（录像属 Phase 4，本次不接 media.py）。
2. 观测落库后多一行 `hub.publish_room()`，商品随快照进 hub（给小黄车用）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from urllib.parse import urlsplit

import hub
from archive import Archive
from store import normalize_url, utcnow

LOG = logging.getLogger("livescope.engine")

COLLECT_TIMEOUT_SECONDS = 40
MEDIA_SYNC_TIMEOUT_SECONDS = 25


class NoopRecorder:
    """录像未启用时的空实现：状态恒为 idle，sync() 直接返回。"""

    segmented = True

    async def sync(self, room, snapshot):
        return {"state": "idle"}

    def status(self, rid):
        return {"state": "idle"}

    async def close(self):
        return None


class Monitor:
    def __init__(self, store, collector, recorder, speech=None):
        self.store, self.collector, self.recorder = store, collector, recorder
        self.speech = speech
        self.forced = set()
        self.next_due = {}
        self.busy = None
        self.task = None
        self.wake = asyncio.Event()
        self.product_details_waiting = False
        self.record_states = {}
        self.archive = Archive(store)
        self.product_store = None
        self.inflight = {}
        self.started = {}
        self.failures = {}
        self.recent_streams = {}
        self.avatar_refresh = set()
        self.avatar_due = {}
        self.heartbeat = time.monotonic()

    def available_collection_slots(self):
        capacity = self.store.capacity_status()['collection_workers']
        reserved = 1 if self.product_details_waiting else 0
        return max(0, capacity - len(self.inflight) - reserved)

    def queue(self, rid, force_avatar=False):
        self.forced.add(rid)
        if force_avatar:
            self.avatar_refresh.add(rid)
        self.wake.set()

    async def run(self):
        try:
            while True:
                self.heartbeat = time.monotonic()
                for rid, task in list(self.inflight.items()):
                    if task.done():
                        await asyncio.gather(task, return_exceptions=True)
                        self.inflight.pop(rid, None)
                        self.started.pop(rid, None)
                rooms = self.store.rooms()
                active_ids = {room['id'] for room in rooms}
                for mapping in (self.next_due, self.failures, self.recent_streams, self.avatar_due):
                    for rid in set(mapping) - active_ids:
                        mapping.pop(rid, None)
                available = self.available_collection_slots()
                missing_avatars = {room['id'] for room in rooms
                                   if not (room.get('latest') or {}).get('avatar_url')
                                   and self.heartbeat >= self.avatar_due.get(room['id'], 0)}
                due = [room for room in rooms if room['id'] not in self.inflight and
                       (room['id'] in self.forced or room['id'] in missing_avatars or (room['enabled'] and self.heartbeat >= self.next_due.get(room['id'], 0)))]
                due.sort(key=lambda room: (room['id'] not in self.forced, room['id'] not in missing_avatars, self.next_due.get(room['id'], 0)))
                for room in due[:max(0, available)]:
                    rid = room['id']
                    if rid in missing_avatars:
                        self.avatar_refresh.add(rid)
                        self.avatar_due[rid] = self.heartbeat + 900
                    self.forced.discard(rid)
                    self.started[rid] = time.monotonic()
                    self.inflight[rid] = asyncio.create_task(self._poll(room))
                self.busy = next(iter(self.inflight), None)
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), .25)
                except asyncio.TimeoutError:
                    pass
        finally:
            tasks = list(self.inflight.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.inflight.clear()
            self.started.clear()
            self.busy = None

    def responsive(self):
        now = time.monotonic()
        return now - self.heartbeat < 15 and all(now - began < 130 for began in self.started.values())

    async def _poll(self, room):
        rid = room['id']
        force_avatar = rid in self.avatar_refresh
        self.avatar_refresh.discard(rid)
        snapshot = {'status': 'error'}
        try:
            await self._collect_room(rid, force_avatar=force_avatar)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.exception('Room pipeline failed (%s)', type(exc).__name__)
            try:
                self.store.event(rid, 'collection_error', '本账号本轮处理未完成，稍后自动重试；其他账号继续。')
            except Exception:
                LOG.exception('Could not persist room failure')
            self.failures[rid] = self.failures.get(rid, 0) + 1
        finally:
            current = self.store.get(rid)
            failures = self.failures.get(rid, 0)
            if current:
                # Transient loading/network failures should not create a long
                # blind spot while the platform is returning an empty page. Keep
                # retries at the configured interval, with a 60-second ceiling;
                # platform challenges still use the longer backoff below.
                if current['status'] != 'blocked':
                    delay = min(60, max(15, current['interval_seconds'])) if failures else 0
                else:
                    delay = min(300, 30 * 2 ** min(failures, 4)) if failures else 0
                base = int(current['interval_seconds'] or 90)
                if current['status'] == 'offline':
                    # An offline room only needs to notice the next broadcast
                    # start. Checking it every few minutes frees the worker
                    # slots so live rooms keep their configured cadence.
                    base = max(base, 240)
                self.next_due[rid] = time.monotonic() + max(base, delay)
            self.wake.set()

    async def _collect_room(self, rid, force_avatar=False):
        current = self.store.get(rid)
        if not current:
            return
        self.store.attempt(rid)
        try:
            target_url = current["url"]
            resolved = (current.get("latest") or {}).get("url")
            if urlsplit(target_url).hostname == "v.douyin.com" and resolved:
                try:
                    target_url = normalize_url(resolved)
                except ValueError:
                    pass
            snapshot = await asyncio.wait_for(self.collector.collect(target_url), timeout=COLLECT_TIMEOUT_SECONDS)
            if not isinstance(snapshot, dict):
                raise ValueError("采集器返回格式异常")
        except asyncio.TimeoutError:
            snapshot = {"status": "error", "error": "页面响应超时，将在下一轮重试", "observed_at": utcnow()}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.warning("Collector failed: %s", type(exc).__name__)
            snapshot = {"status": "error", "error": "采集暂时失败，请稍后重试或打开登录窗口", "observed_at": utcnow()}
        current = self.store.get(rid)
        if current:
            broadcast_id=self.archive.on_observation(current,snapshot)
            snapshot['broadcast_id']=broadcast_id
            current['broadcast_id']=broadcast_id
            self.store.observe(rid, snapshot, force_avatar=force_avatar)
            hub.publish_room(rid, current, snapshot)  # LiveScope：房间状态 + 小黄车推送
            if self.product_store and snapshot.get('status') == 'live' and broadcast_id:
                try:
                    self.product_store.capture(rid, broadcast_id, snapshot.get('products') or [], snapshot.get('observed_at') or utcnow(), snapshot.get('product_diagnostics'))
                except Exception:
                    LOG.exception('Product capture failed')
            media_snapshot = snapshot
            if snapshot.get('status') == 'offline' or not current['enabled']:
                self.recent_streams.pop(rid, None)
            elif snapshot.get('status') == 'live' and snapshot.get('stream_url'):
                self.recent_streams[rid] = (time.monotonic(), dict(snapshot))
            elif snapshot.get('status') in {'error', 'unknown'}:
                cached = self.recent_streams.get(rid)
                if cached and time.monotonic() - cached[0] < 120 and not getattr(self.collector, '_login_active', False):
                    # Memory-only signed URL, freshly revalidated by the recorder.
                    # Observation remains unknown/error; never fabricate online data.
                    media_snapshot = cached[1]
            try:
                rec = await asyncio.wait_for(self.recorder.sync(current, media_snapshot), MEDIA_SYNC_TIMEOUT_SECONDS)
                state = rec.get("state")
                if self.record_states.get(rid) != state:
                    self.record_states[rid] = state
                    if state == "recording" and not getattr(self.recorder, 'segmented', False):
                        self.store.event(rid, "recording", f"{current['name'] or '直播间'}：已开始录制")
                    elif state == "error" and not getattr(self.recorder, 'segmented', False):
                        self.store.event(rid, "record_error", rec.get("error") or "录制未能启动")
            except Exception:
                LOG.exception("Recorder failure")
                self.store.event(rid, "record_error", "录制发生异常，监控数据继续采集")
            if self.speech:
                try:
                    # Re-read after any asynchronous recording startup; a
                    # pause/delete must also stop pending speech capture.
                    fresh = self.store.get(rid)
                    if fresh:
                        await asyncio.wait_for(self.speech.sync(fresh | {"broadcast_id":broadcast_id}, media_snapshot), MEDIA_SYNC_TIMEOUT_SECONDS)
                except Exception:
                    LOG.exception("Speech capture failure")
        failures = snapshot.get('status') not in {'live', 'offline'}
        self.failures[rid] = self.failures.get(rid, 0) + 1 if failures else 0

    async def close(self):
        try:
            if self.task:
                self.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.task
        finally:
            try:
                if self.speech:
                    await self.speech.close()
            finally:
                try:
                    await self.recorder.close()
                finally:
                    await self.collector.close()


def stale(room):
    if room["status"] not in {"live", "offline"} or not room["last_success"]:
        return True
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(room["last_success"])).total_seconds()
        return age > max(90, room["interval_seconds"] * 3)
    except (ValueError, TypeError):
        return True
