#!/usr/bin/env python3
"""把旧版「抖音直播监控台」的历史场次与商品迁进 LiveScope 归档库。

只迁三张表，不动弹幕 / 话术 / 录像（那几张是大头，且新版格式不同）：
  broadcasts            351 场直播（含达人直播间）
  live_products         每场的商品明细
  product_capture_state 每次抓取的诊断结论

旧库全程只读（`mode=ro`），不写一个字节。
目标库写入是幂等的：主键冲突就跳过，可以反复跑。

用法：
    python tools/migrate_legacy_products.py --dry-run     # 先看会迁多少
    python tools/migrate_legacy_products.py               # 真跑
    python tools/migrate_legacy_products.py --since 2026-11-01
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
ENGINES = BACKEND / "engines"

DEFAULT_OLD = Path(r"D:\抖音直播监控台\data\monitor.sqlite3")

# 新版 live_products 没有的列（旧版的带货销量明细），迁移时丢弃
BROADCAST_COLS = (
    "id", "room_id", "platform_id", "platform_started", "name", "title",
    "first_seen", "last_seen", "ended_at", "state", "legacy", "stop_reason",
    "deleted_at", "ready_notified",
)
PRODUCT_COLS = (
    "broadcast_id", "room_id", "product_id", "name", "price", "original_price",
    "image_url", "product_url", "first_seen", "last_seen", "listed_at",
    "product_details_checked_at", "product_details_retry_after",
)
CAPTURE_COLS = ("room_id", "broadcast_id", "checked_at", "result", "diagnostics")


def default_new() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "LiveScope" / "data" / "livescope.db"


def connect_readonly(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def ensure_schema(db_file: Path) -> sqlite3.Connection:
    """用项目自身的 Store / Archive / ProductStore 建表，避免 DDL 漂移。"""
    sys.path.insert(0, str(BACKEND))
    sys.path.insert(0, str(ENGINES))
    from store import Store          # noqa: E402
    from archive import Archive      # noqa: E402
    from products import ProductStore  # noqa: E402

    store = Store(db_file.parent, db_file.name)   # 建表 + 存量迁移
    Archive(store)                                 # broadcasts / media_assets 等
    ProductStore(store)                            # live_products / 抓取状态
    return store


def backup(db_file: Path) -> Path | None:
    if not db_file.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = db_file.parent.parent / "backup" / f"livescope-{stamp}"
    target.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(db_file) + suffix)
        if src.is_file():
            shutil.copy2(src, target / (db_file.name + suffix))
    return target


def migrate(old: sqlite3.Connection, new: sqlite3.Connection, *, since: str = "",
            rooms: set[str] | None = None, dry: bool = False) -> dict:
    stats = {"broadcasts": [0, 0], "live_products": [0, 0], "capture_state": [0, 0]}

    where, params = [], []
    if since:
        where.append("first_seen >= ?")
        params.append(since)
    if rooms:
        where.append("room_id IN (%s)" % ",".join("?" for _ in rooms))
        params.extend(sorted(rooms))
    cond = (" WHERE " + " AND ".join(where)) if where else ""

    # 1. 场次
    rows = list(old.execute(f"SELECT {','.join(BROADCAST_COLS)} FROM broadcasts{cond}", params))
    keep_ids = {r["id"] for r in rows}
    insert = (f"INSERT OR IGNORE INTO broadcasts({','.join(BROADCAST_COLS)}) "
              f"VALUES({','.join('?' for _ in BROADCAST_COLS)})")
    for r in rows:
        if dry:
            stats["broadcasts"][0] += 1
            continue
        cur = new.execute(insert, tuple(r[c] for c in BROADCAST_COLS))
        stats["broadcasts"][0 if cur.rowcount else 1] += 1

    # 2. 商品（只取场次仍在范围内的，避免孤儿）
    prod_where = ["broadcast_id IN (%s)" % ",".join("?" for _ in keep_ids)] if keep_ids else ["0"]
    if not keep_ids:
        stats["live_products"] = [0, 0]
    else:
        rows = list(old.execute(
            f"SELECT {','.join(PRODUCT_COLS)} FROM live_products WHERE {prod_where[0]}", tuple(keep_ids)))
        insert = (f"INSERT INTO live_products({','.join(PRODUCT_COLS)}) "
                  f"VALUES({','.join('?' for _ in PRODUCT_COLS)}) "
                  "ON CONFLICT(broadcast_id,product_id) DO NOTHING")
        for r in rows:
            if dry:
                stats["live_products"][0] += 1
                continue
            cur = new.execute(insert, tuple(r[c] for c in PRODUCT_COLS))
            stats["live_products"][0 if cur.rowcount else 1] += 1

    # 3. 抓取诊断
    if keep_ids:
        rows = list(old.execute(
            f"SELECT {','.join(CAPTURE_COLS)} FROM product_capture_state "
            f"WHERE broadcast_id IN ({','.join('?' for _ in keep_ids)})", tuple(keep_ids)))
        insert = (f"INSERT INTO product_capture_state({','.join(CAPTURE_COLS)}) "
                  f"VALUES({','.join('?' for _ in CAPTURE_COLS)}) "
                  "ON CONFLICT(room_id,broadcast_id) DO NOTHING")
        for r in rows:
            if dry:
                stats["capture_state"][0] += 1
                continue
            cur = new.execute(insert, tuple(r[c] for c in CAPTURE_COLS))
            stats["capture_state"][0 if cur.rowcount else 1] += 1

    if not dry:
        new.commit()
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", default=str(DEFAULT_OLD))
    ap.add_argument("--new", default=str(default_new()))
    ap.add_argument("--since", default="", help="只迁 first_seen >= 该日期的场次，如 2026-11-01")
    ap.add_argument("--rooms", default="", help="只迁指定 room_id，逗号分隔")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    args = ap.parse_args()

    old_path, new_path = Path(args.old), Path(args.new)
    if not old_path.is_file():
        print(f"旧库不存在：{old_path}")
        return 1
    print(f"旧库：{old_path}（{old_path.stat().st_size / 1048576:.0f} MB，只读）")
    print(f"新库：{new_path}")

    rooms = {x.strip() for x in args.rooms.split(",") if x.strip()} or None

    old = connect_readonly(old_path)
    print("旧库场次:", old.execute("SELECT COUNT(*) FROM broadcasts").fetchone()[0],
          "| 商品:", old.execute("SELECT COUNT(*) FROM live_products").fetchone()[0])

    if args.dry_run:
        stats = migrate(old, None, since=args.since, rooms=rooms, dry=True)  # type: ignore[arg-type]
        print("\n[试运行] 将迁移：")
        print(f"  场次 {stats['broadcasts'][0]} 场")
        print(f"  商品 {stats['live_products'][0]} 条")
        print(f"  抓取诊断 {stats['capture_state'][0]} 条")
        return 0

    if not args.no_backup:
        made = backup(new_path)
        if made:
            print(f"已备份新库 → {made}")

    if new_path.exists():
        print("正在打开目标库并确保表结构…")
        store = ensure_schema(new_path)
        new = store.db
    else:
        store = ensure_schema(new_path)
        new = store.db

    print("开始迁移…")
    stats = migrate(old, new, since=args.since, rooms=rooms)

    total_b = new.execute("SELECT COUNT(*) FROM broadcasts").fetchone()[0]
    total_p = new.execute("SELECT COUNT(*) FROM live_products").fetchone()[0]
    print("\n迁移完成：")
    print(f"  场次  新增 {stats['broadcasts'][0]:>6} / 跳过 {stats['broadcasts'][1]:>4}  → 库内共 {total_b}")
    print(f"  商品  新增 {stats['live_products'][0]:>6} / 跳过 {stats['live_products'][1]:>4}  → 库内共 {total_p}")
    print(f"  诊断  新增 {stats['capture_state'][0]:>6} / 跳过 {stats['capture_state'][1]:>4}")
    print("\n提示：商品图会在后台按「最近场次优先」逐张补，无需手动处理。")
    try:
        store.close()
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
