"""数据路径管理 —— 程序与用户数据绝对分离。

铁律：
- 所有可写数据都在 %LOCALAPPDATA%\\LiveScope\\ 下，绝不写进程序安装目录。
- 旧版数据只做「只读探测」，Phase 0 不移动、不删除、不写入。
"""

from __future__ import annotations

import json
import os
import platform
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "LiveScope"
APP_DIR_NAME = "LiveScope"

# 旧版（抖音直播监控台）可能的数据落点，按优先级排列
LEGACY_CANDIDATES = (
    Path(r"D:\抖音直播监控台\data"),
    Path(r"E:\AI项目\直播工作台\02_运行数据"),
)

# 旧版通过环境变量指定的数据目录
LEGACY_ENV_KEYS = ("LIVE_MONITOR_DATA",)


def local_appdata() -> Path:
    """Windows 取 %LOCALAPPDATA%，其他平台退化到 ~/.local/share。"""
    if platform.system() == "Windows":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base)
        return Path.home() / "AppData" / "Local"
    return Path.home() / ".local" / "share"


@dataclass
class DataPaths:
    root: Path
    data: Path
    chrome_profile: Path
    models: Path
    logs: Path

    @classmethod
    def resolve(cls, root: Path | None = None) -> "DataPaths":
        base = root or (local_appdata() / APP_DIR_NAME)
        paths = cls(
            root=base,
            data=base / "data",
            chrome_profile=base / "chrome-profile",
            models=base / "models",
            logs=base / "logs",
        )
        paths.ensure()
        return paths

    def ensure(self) -> None:
        for p in (self.root, self.data, self.chrome_profile, self.models, self.logs):
            p.mkdir(parents=True, exist_ok=True)

    def as_dict(self) -> dict:
        return {
            "root": str(self.root),
            "data": str(self.data),
            "chrome_profile": str(self.chrome_profile),
            "models": str(self.models),
            "logs": str(self.logs),
        }


@dataclass
class LegacyReport:
    detected: bool = False
    paths: list[str] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"detected": self.detected, "paths": self.paths, "details": self.details}


def probe_legacy_data(new_paths: DataPaths) -> LegacyReport:
    """只读探测旧版数据。

    检测顺序：显式环境变量 → 已知候选路径。
    只判断「是否存在且非空」，绝不读取业务内容、绝不修改。
    """
    report = LegacyReport()
    candidates: list[Path] = []

    for key in LEGACY_ENV_KEYS:
        raw = os.environ.get(key)
        if raw:
            candidates.append(Path(raw))

    candidates.extend(LEGACY_CANDIDATES)

    seen: set[str] = set()
    for path in candidates:
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not path.is_dir():
                continue
            # 非空判定：最多看 1 层，避免大目录遍历卡住启动
            non_empty = any(True for _ in path.iterdir())
        except (OSError, PermissionError):
            continue
        if not non_empty:
            continue

        db = path / "monitor.sqlite3"
        report.detected = True
        report.paths.append(str(path))
        report.details.append(
            {
                "path": str(path),
                "has_database": db.is_file(),
                "database_size": db.stat().st_size if db.is_file() else 0,
            }
        )

    # 新版目录若已存在业务数据，则提示「已迁移过」，但仍然只读汇报
    return report


def write_first_run_marker(paths: DataPaths, payload: dict) -> None:
    """首次运行留痕，便于后续升级判断。只写新版目录。"""
    marker = paths.root / "first-run.json"
    if marker.exists():
        return
    marker.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
