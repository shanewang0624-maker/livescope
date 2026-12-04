"""商品图片本地缓存。

动机
────
商品卡图片一直是抖音 CDN 直链，直播间下播或商品下架后链接就失效，
历史场次回看只剩一片裂图。这里把图片落一份到 `data/media/`，让归档可追溯。

为什么不改引擎
──────────────
`monitor.py` 只负责把商品写进 `live_products`，图片同步做成独立后台循环：
按「库里已有、本地没有」的差集取活，天然幂等，下载失败下一轮自动重试。
引擎代码一行不动，装配层加一个循环即可。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import aiohttp

LOG = logging.getLogger(__name__)

IDLE_SECONDS = 8                  # 空闲轮询间隔
BATCH = 60                        # 每轮最多补几张
CONCURRENCY = 6                   # 同时下载数，兼顾速度与采集带宽
MAX_BYTES = 6 * 1024 * 1024       # 单图上限，超过视为异常资源
TIMEOUT = 12
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,120}$")
# 抖音 CDN 用 URL 参数控制出图尺寸：`~tplv-resize:200:0` 是 200px 缩略图，
# 换成 `0:0` 才是原图（实测 2324×2324 / 230KB）。落盘一律存原图，
# 缩略图交给浏览器缩放即可，免得「想放大看一眼」时没料。
RESIZE_PARAM = re.compile(r"~tplv-resize:\d+:\d+")


def full_image_url(url: str) -> str:
    """把 CDN 的 resize 参数改成 0:0，取原图。没有该参数的原样返回。"""
    return RESIZE_PARAM.sub("~tplv-resize:0:0", url)

# 抖音的 CDN 卡片常把 WebP 标成 jpeg，这里按 Content-Type 落盘，
# 不信任 URL 后缀，也不做解码重编码（不引入 Pillow 依赖）。
MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}


def _slug(value: str) -> str:
    """把平台给的 ID 收敛成安全文件名；非白名单字符一律散列。"""
    text = str(value or "").strip()
    if SAFE_ID.match(text):
        return text
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:24]


class MediaCache:
    """商品图落盘器：后台循环补图，查询时给前端一个本地相对地址。"""

    def __init__(self, data_dir: Path, store) -> None:
        self.root = Path(data_dir) / "media"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = store
        self._task: asyncio.Task | None = None
        store.db.executescript("""
        CREATE TABLE IF NOT EXISTS product_media (
          broadcast_id TEXT NOT NULL, product_id TEXT NOT NULL,
          path TEXT NOT NULL, mime TEXT NOT NULL DEFAULT 'image/jpeg',
          bytes INTEGER NOT NULL DEFAULT 0, source_url TEXT NOT NULL DEFAULT '',
          fetched_at TEXT NOT NULL,
          PRIMARY KEY (broadcast_id, product_id)
        );
        CREATE INDEX IF NOT EXISTS product_media_broadcast ON product_media(broadcast_id);
        CREATE TABLE IF NOT EXISTS product_media_miss (
          broadcast_id TEXT NOT NULL, product_id TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0,
          last_error TEXT NOT NULL DEFAULT '', last_try TEXT NOT NULL,
          PRIMARY KEY (broadcast_id, product_id)
        );
        """)
        store.db.commit()

    # ── 生命周期 ────────────────────────────────────────────
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="media-cache")

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 — 关闭不抛
            pass

    # ── 查询 ────────────────────────────────────────────────
    def url_for(self, broadcast_id: str, product_id: str) -> str:
        """已缓存则返回 `/media/...` 相对地址，否则空串（前端回退远程 URL）。"""
        try:
            row = self.store.db.execute(
                "SELECT path FROM product_media WHERE broadcast_id=? AND product_id=?",
                (broadcast_id, product_id),
            ).fetchone()
        except Exception:  # noqa: BLE001
            return ""
        return f"/media/{row[0]}" if row and row[0] else ""

    def stats(self) -> dict:
        try:
            row = self.store.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(bytes),0) FROM product_media"
            ).fetchone()
            return {"count": int(row[0] or 0), "bytes": int(row[1] or 0)}
        except Exception:  # noqa: BLE001
            return {"count": 0, "bytes": 0}

    # ── 后台补图 ────────────────────────────────────────────
    def _pending(self, limit: int):
        # 失败 3 次以上的进冷却，24 小时后再试；否则失效链接会每轮重刷、
        # 把队列头堵死，后面的新商品永远排不上。
        return self.store.db.execute(
            """SELECT p.broadcast_id, p.product_id, p.image_url
                 FROM live_products p
                WHERE p.image_url <> ''
                  AND NOT EXISTS (SELECT 1 FROM product_media m
                                   WHERE m.broadcast_id = p.broadcast_id
                                     AND m.product_id = p.product_id)
                  AND NOT EXISTS (SELECT 1 FROM product_media_miss f
                                   WHERE f.broadcast_id = p.broadcast_id
                                     AND f.product_id = p.product_id
                                     AND f.attempts >= 3
                                     AND julianday(f.last_try) > julianday('now', '-1 day'))
                ORDER BY p.last_seen DESC
                LIMIT ?""",
            (limit,),
        ).fetchall()

    def _mark_miss(self, broadcast_id: str, product_id: str, reason: str) -> None:
        try:
            self.store.db.execute(
                """INSERT INTO product_media_miss(broadcast_id,product_id,attempts,last_error,last_try)
                   VALUES(?,?,1,?,?)
                   ON CONFLICT(broadcast_id,product_id) DO UPDATE SET
                     attempts=attempts+1, last_error=excluded.last_error, last_try=excluded.last_try""",
                (broadcast_id, product_id, str(reason)[:80],
                 datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            self.store.db.commit()
        except Exception:  # noqa: BLE001 — 记账失败不该影响主循环
            pass

    async def _loop(self) -> None:
        # 首轮稍等，避开启动时采集器抢带宽
        await asyncio.sleep(5)
        while True:
            try:
                rows = self._pending(BATCH)
                if rows:
                    await self._fetch(rows)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — 循环不允许因单次异常退出
                LOG.exception("商品图缓存轮次失败")
            await asyncio.sleep(IDLE_SECONDS)

    async def _fetch(self, rows) -> None:
        from products import safe_image_url  # 引擎内的 URL 白名单（协议 + 主机）

        done = 0
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(broadcast_id, product_id, image_url) -> None:
            nonlocal done
            async with sem:
                try:
                    if await self._one(session, broadcast_id, product_id, image_url, safe_image_url):
                        done += 1
                    else:
                        self._mark_miss(broadcast_id, product_id, "no_payload")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — 单张失败不中断批次
                    self._mark_miss(broadcast_id, product_id, type(exc).__name__)
                    LOG.debug("商品图下载失败 %s: %s", product_id, type(exc).__name__)

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT),
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://live.douyin.com/"},
        ) as session:
            await asyncio.gather(*(one(*row) for row in rows))
        if done:
            LOG.info("商品图缓存 +%d/%d 张（累计 %d 张 / %.1f MB）",
                     done, len(rows), self.stats()["count"], self.stats()["bytes"] / 1048576)

    async def _one(self, session, broadcast_id, product_id, image_url, validate) -> bool:
        url = full_image_url(image_url)      # 先升级成原图地址，再走重定向
        for _ in range(4):                        # 最多跟 4 跳重定向，逐跳校验
            url = validate(url)
            if not url:
                return False
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, resp.headers.get("Location", ""))
                    continue
                resp.raise_for_status()
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                payload = bytearray()
                async for chunk in resp.content.iter_chunked(65536):
                    payload.extend(chunk)
                    if len(payload) > MAX_BYTES:
                        raise ValueError("商品图超过 6MB")
                if not payload:
                    return False

                folder = self.root / _slug(broadcast_id)
                folder.mkdir(parents=True, exist_ok=True)
                name = f"{_slug(product_id)}{MIME_EXT.get(ctype, '.jpg')}"
                target = folder / name
                if not target.resolve().is_relative_to(self.root.resolve()):
                    raise ValueError("商品图路径越界")
                target.write_bytes(payload)

                rel = f"{_slug(broadcast_id)}/{name}"
                self.store.db.execute(
                    """INSERT INTO product_media(broadcast_id,product_id,path,mime,bytes,source_url,fetched_at)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(broadcast_id,product_id) DO UPDATE SET
                         path=excluded.path, mime=excluded.mime, bytes=excluded.bytes,
                         source_url=excluded.source_url, fetched_at=excluded.fetched_at""",
                    (broadcast_id, product_id, rel, ctype or "image/jpeg",
                     len(payload), image_url,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                self.store.db.commit()
                return True
        return False
