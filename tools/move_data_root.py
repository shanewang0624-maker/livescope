#!/usr/bin/env python3
"""把 LiveScope 的数据目录整体搬到另一个盘。

背景：默认数据在 `%LOCALAPPDATA%\\LiveScope`（C 盘）。图片、Chrome 登录态
会持续变大，可以把数据整体指到空间更充裕的盘，C 盘只留一个几百字节的
`config.json`（程序要先读到它，才知道数据搬去了哪）。

做三件事：
  1) 把数据子目录复制到目标位置（不删源，先复制后验证）
  2) 校验文件数与总字节一致
  3) 把 `data_root` 写进 %LOCALAPPDATA%\\LiveScope\\config.json

用法：
    python tools/move_data_root.py --target F:\\LiveScopeData --dry-run
    python tools/move_data_root.py --target F:\\LiveScopeData
    python tools/move_data_root.py --target F:\\LiveScopeData --delete-old   # 验证通过后删源
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from paths import DATA_DIRS, DATA_FILES, config_file, local_appdata  # noqa: E402

SRC = local_appdata() / "LiveScope"


def measure(folder: Path) -> tuple[int, int]:
    """返回 (文件数, 总字节)。"""
    files = size = 0
    if not folder.is_dir():
        return 0, 0
    for p in folder.rglob("*"):
        try:
            if p.is_file():
                files += 1
                size += p.stat().st_size
        except OSError:
            pass
    return files, size


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} GB"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, help=r"目标根目录，如 F:\LiveScopeData")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--delete-old", action="store_true", help="复制校验通过后删除旧目录")
    args = ap.parse_args()

    target = Path(args.target).expanduser().resolve()
    if target == SRC.resolve():
        print("目标与源相同，无需迁移")
        return 1

    total_files = total_bytes = 0
    plan: list[tuple[Path, Path, int, int]] = []
    for name in (*DATA_DIRS, *DATA_FILES):
        src = SRC / name
        if not src.exists():
            continue
        if src.is_dir():
            files, size = measure(src)
        else:
            files, size = 1, src.stat().st_size
        plan.append((src, target / name, files, size))
        total_files += files
        total_bytes += size

    print(f"源目录：{SRC}")
    print(f"目标  ：{target}")
    print(f"待迁移：{len(plan)} 项 / {total_files} 个文件 / {human(total_bytes)}\n")
    for src, dst, files, size in plan:
        kind = "目录" if src.is_dir() else "文件"
        print(f"  {src.name:<18} {kind}  {files:>6} 个  {human(size):>10}")

    free = shutil.disk_usage(target.parent if target.parent.exists() else Path(target.anchor)).free
    print(f"\n目标盘可用：{human(free)}")
    if free < total_bytes * 1.15:
        print("空间不足（需要约 1.15 倍余量），已中止")
        return 1

    if args.dry_run:
        print("\n[试运行] 未做任何改动")
        return 0

    target.mkdir(parents=True, exist_ok=True)
    print("\n开始复制…")
    for src, dst, _, _ in plan:
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        print(f"  ✓ {src.name}")

    print("\n校验…")
    bad = 0
    for src, dst, files, size in plan:
        got_files, got_size = measure(dst) if dst.is_dir() else (1, dst.stat().st_size)
        ok = got_files == files and got_size == size
        if not ok:
            bad += 1
            print(f"  ✗ {src.name}: {got_files}/{files} 个, {human(got_size)}/{human(size)}")
        else:
            print(f"  ✓ {src.name}: {got_files} 个 / {human(got_size)}")
    if bad:
        print(f"\n{bad} 项校验不一致，未写入配置。请检查后重跑。")
        return 1

    cfg_path = config_file()
    cfg = {}
    try:
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cfg = {}
    cfg["data_root"] = str(target)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n已写入配置：{cfg_path}")
    print(f"  data_root = {target}")

    if args.delete_old:
        print("\n删除旧目录…")
        for src, _, _, _ in plan:
            if src.is_dir():
                shutil.rmtree(src, ignore_errors=True)
            else:
                src.unlink(missing_ok=True)
            print(f"  - {src.name}")
        print("旧数据已删除")
    else:
        print("\n旧目录保留（确认新版运行正常后，可加 --delete-old 重跑清理，或手动删除）：")
        print(f"  {SRC}")

    print("\n完成。下次启动 LiveScope 即从新位置读写。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
