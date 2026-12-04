"""数据路径管理 —— 程序与用户数据绝对分离。

铁律：
- 默认所有可写数据在 %LOCALAPPDATA%\\LiveScope\\ 下，绝不写进程序安装目录。
- 但允许用 config.json 的 `data_root` 把数据目录整体指到别的盘（比如 F:），
  配置文件本身固定留在 %LOCALAPPDATA%\\LiveScope\\config.json —— 它必须先能被找到，
  才知道数据去了哪里。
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
CONFIG_NAME = "config.json"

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


# ── 配置文件（固定留在 %LOCALAPPDATA%，数据可以搬走）──────────────────
# config.json 必须待在固定位置：程序要先读到它，才知道数据被指到了哪个盘。
# 所以它永远只有几百字节，搬数据时不搬它。
#
# 搬数据时要整体带走的清单（config.json 故意不在其中）
DATA_DIRS = ("chrome-profile", "data", "models", "logs", "updates", "backup", "tmp", "engine")
DATA_FILES = ("first-run.json", "window.json", "license.key", "license.state.json")


def config_file() -> Path:
    return local_appdata() / APP_DIR_NAME / CONFIG_NAME


def read_config_raw() -> dict:
    file = config_file()
    try:
        if file.is_file():
            data = json.loads(file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return {}


def configured_root() -> Path | None:
    """`data_root` 指向的目录可用就返回它；盘不在 / 无权限则返回 None 静默回退。"""
    raw = str(read_config_raw().get("data_root") or "").strip()
    if not raw:
        return None
    try:
        target = Path(raw).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        return target
    except OSError:
        return None


@dataclass
class DataPaths:
    root: Path
    data: Path
    chrome_profile: Path
    models: Path
    logs: Path

    @classmethod
    def resolve(cls, root: Path | None = None) -> "DataPaths":
        # 优先级：显式参数 → config.json 的 data_root → 默认 %LOCALAPPDATA%
        base = root or configured_root() or (local_appdata() / APP_DIR_NAME)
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


# ── 用户配置（固定 %LOCALAPPDATA%\LiveScope\config.json）────────────
# 只放运维级开关，不放敏感信息；读不到/写坏了都必须降级到默认值，绝不阻断启动。
DEFAULT_CONFIG: dict = {
    # ASR 并发 worker。模型是 4.4GB fp16，每个 worker 一份显存；
    # 默认 1，与旧版 18765 双开时留足余量（用户拍板）。
    "asr_workers": 1,
    # GitHub 加速前缀，例如 https://ghfast.top/ ；留空则直连
    "mirror_prefix": "",
    # 更新源覆盖（owner/repo 或完整 manifest 地址），留空用内置默认
    "release_repo": "",
    # 数据根目录。留空 = %LOCALAPPDATA%\LiveScope；
    # 填 F:\LiveScopeData 则把 chrome-profile / data / updates 等整体搬过去，
    # C 盘只留这个几百字节的配置文件。
    "data_root": "",
}


def user_config(paths: "DataPaths" | None = None) -> dict:
    """读取用户配置：合并默认值，任何异常都退回默认。

    首次运行时把默认值落盘一份，用户才有东西可改（`asr_workers` /
    `mirror_prefix` / `release_repo` / `data_root`）。
    """
    cfg = dict(DEFAULT_CONFIG)
    file = config_file()
    try:
        if file.is_file():
            data = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if v not in (None, "")})
        else:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return cfg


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


# ── 登录态最小集初始化（Phase 3.1.2）─────────────────────────────────────
# 旧 profile 整包 1.6 GB（含缓存），但**纯登录态只有约 4 MB**：
#   Local State(360K) + Default/Network/Cookies(64K) + Default/Local Storage/
#   + Default/Preferences + Default/Login Data(40K)
# Cookies 在现代 Chrome 位于 Default/Network/Cookies，不是 Default/Cookies。
# DPAPI 绑定当前 Windows 用户 → 同机同用户只读复制即可解密，无需重新扫码登录。
PROFILE_MINIMAL_FILES = (
    "Local State",
    "Default/Network/Cookies",
    "Default/Preferences",
    "Default/Login Data",
)
PROFILE_MINIMAL_DIRS = ("Default/Local Storage",)

LEGACY_PROFILE_CANDIDATES = tuple(base / "chrome-profile" for base in LEGACY_CANDIDATES)


@dataclass
class ProfileBootstrap:
    """登录态初始化的结果（给前端/日志看的那一份）。"""

    action: str = "missing"          # kept / copied / skipped / missing
    source: str = ""
    copied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    message: str = ""

    def as_dict(self) -> dict:
        return {
            "action": self.action,
            "source": self.source,
            "copied": self.copied,
            "skipped": self.skipped,
            "message": self.message,
        }


def chrome_process_count() -> int:
    """数一下本机 chrome.exe 进程数（仅供提示，不做阻断依据）。

    沙箱禁用了 wmic / CIM，能用的只有 tasklist；它拿不到命令行参数，
    因此判断不了「哪个 profile 被占用」，所以这里只当提示用，
    真正的保护是「源目录只读复制 + PermissionError 即跳过」。
    """
    if platform.system() != "Windows":
        return 0
    try:
        import subprocess

        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
            capture_output=True, text=True, timeout=8,
        )
        return sum(1 for line in (out.stdout or "").splitlines() if "chrome.exe" in line.lower())
    except Exception:  # noqa: BLE001
        return 0


def _has_login_state(profile: Path) -> bool:
    cookies = profile / "Default" / "Network" / "Cookies"
    try:
        return cookies.is_file() and cookies.stat().st_size > 0
    except OSError:
        return False


def _cookie_mtime(profile: Path) -> float:
    try:
        return (profile / "Default" / "Network" / "Cookies").stat().st_mtime
    except OSError:
        return 0.0


def bootstrap_chrome_profile(paths: DataPaths, *, force: bool = False) -> ProfileBootstrap:
    """把旧 profile 的「登录态最小集」只读复制到新目录。

    三条纪律：
    1. **源目录全程只读**：只用 copy2 读，不在旧目录建文件、不改时间戳。
    2. **谁更新用谁的**：新目录的 Cookies 比旧目录新 → 说明用户在新版里扫码登录过，
       直接 kept，绝不用旧态覆盖新态。
    3. **占用即跳过**：Cookies 被 Chrome 独占（连备份语义都绕不过）时逐项容错，
       能拿几项拿几项，并把缺的项如实报给前端。
    """
    target = paths.chrome_profile
    source = next((p for p in LEGACY_PROFILE_CANDIDATES if _has_login_state(p)), None)

    if not force and _has_login_state(target):
        if source is None or _cookie_mtime(target) >= _cookie_mtime(source):
            return ProfileBootstrap(
                action="kept",
                source=str(target),
                message="新目录登录态不比旧版旧，未做复制",
            )
    if source is None:
        return ProfileBootstrap(
            action="missing",
            message="未找到可复用的旧版登录态，首次使用请点「打开直播间」在浏览器里扫码登录",
        )

    import shutil

    result = ProfileBootstrap(action="copied", source=str(source))
    running = chrome_process_count()
    locked: list[str] = []

    def _copy_file(rel: str) -> None:
        src = source / rel
        if not src.is_file():
            result.skipped.append(rel)
            return
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(src, dst)  # copy2 只读源文件，绝不写源目录
            result.copied.append(rel)
        except (PermissionError, OSError):
            # Chrome 对 Cookies 用的是独占共享模式：普通读取、备份语义
            # （FILE_FLAG_BACKUP_SEMANTICS）都绕不过去，只能等它松手。
            locked.append(rel)

    for rel in PROFILE_MINIMAL_FILES:
        _copy_file(rel)

    for rel in PROFILE_MINIMAL_DIRS:
        src = source / rel
        if not src.is_dir():
            result.skipped.append(rel + "/")
            continue
        dst = target / rel
        try:
            if dst.exists():
                shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
            result.copied.append(rel + "/")
        except (PermissionError, OSError):
            locked.append(rel + "/")

    if locked:
        result.action = "locked"
        result.skipped.extend(locked)
        result.message = (
            f"以下登录态文件正被旧版浏览器独占（{', '.join(locked)}）。"
            "请先关闭旧版里正在监控的浏览器窗口（旧版主程序可以继续开着），再刷新本页重试；"
            "本次对旧目录全程只读，未做任何写入。"
        )
        if _has_login_state(target) and result.action == "locked":
            result.message += " 已复制的部分文件仍可让采集正常工作。"
        return result

    if not _has_login_state(target):
        result.action = "skipped"
        result.message = "复制完成但未拿到 Cookies，可能是旧版没有登录抖音"
        return result

    result.message = (
        f"已从旧版只读复制 {len(result.copied)} 项登录态（约 4MB），无需重新扫码。"
        + (f" 提示：检测到本机有 {running} 个 chrome.exe 进程。" if running else "")
    )
    return result

