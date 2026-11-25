"""GitHub Releases 自动更新（Phase 2 完整闭环）。

链路
────────────────────────────────────────────────────────────
  manifest.json  →  版本比较  →  流式下载 + 进度  →  SHA256 强制校验
      →  独立进程静默替换（desktop/updater_worker.py）  →  自动重启

设计约束
────────────────────────────────────────────────────────────
- 检查超时 5 秒，任何网络异常都静默降级为「无更新」。**绝不阻塞软件启动**。
- 下载完成后必须校验 SHA256，不匹配立即删除并报错。
- 替换只发生在程序目录，严禁触碰 %LOCALAPPDATA%\\LiveScope\\ 下的用户数据。
- 替换由独立进程完成：Python 正在运行时替换自己的文件会失败。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

LOG = logging.getLogger("livescope.update")

MANIFEST_NAME = "manifest.json"
# 5 秒在实测中不够：GitHub 会 302 跳到 release-assets CDN，国内链路常在 2–6 秒之间，
# 超时会让检查静默失败（表现为「没有新版本」）。给足 12 秒并允许重试一次。
CHECK_TIMEOUT = 12
CHECK_ATTEMPTS = 2
DOWNLOAD_TIMEOUT = 120
DEFAULT_SHA_CHUNK = 1 << 20

# 国内镜像前缀：命中后把 https://github.com/... 换成 <mirror>/owner/repo/releases/...
GITHUB_PREFIX = "https://github.com/"

# 公开发布仓库（只托管 Release 压缩包与 manifest.json，源码不进该库）。
# 可被环境变量 LIVESCOPE_RELEASE_REPO 或 config.json 的 release_repo 覆盖。
DEFAULT_RELEASE_REPO = "shanewang0624-maker/livescope-releases"


def release_repo() -> str:
    return (os.environ.get("LIVESCOPE_RELEASE_REPO", "").strip() or DEFAULT_RELEASE_REPO).strip("/")


def default_source() -> str:
    """GitHub Release 的 manifest 直链（latest/download 永远指向最新一次发布）。"""
    return f"{GITHUB_PREFIX}{release_repo()}/releases/latest/download/{MANIFEST_NAME}"


# ── 数据模型 ──────────────────────────────────────────────────────────
@dataclass
class Manifest:
    version: str
    release_notes: str
    download_url: str
    sha256: str
    min_required_version: str = "0.0.0"
    size: int = 0
    mirror_prefix: str = ""

    def as_dict(self) -> dict:
        return {
            "version": self.version,
            "release_notes": self.release_notes,
            "download_url": self.resolved_url(),
            "sha256": self.sha256,
            "min_required_version": self.min_required_version,
            "size": self.size,
        }

    def resolved_url(self) -> str:
        """支持镜像加速：把 GitHub 直链换成镜像前缀（manifest 自带优先，其次全局配置）。"""
        url = self.download_url
        prefix = self.mirror_prefix or MIRROR_PREFIX or os.environ.get("LIVESCOPE_MIRROR_PREFIX", "")
        if prefix and url.startswith(GITHUB_PREFIX):
            tail = url[len(GITHUB_PREFIX) :]
            return prefix.rstrip("/") + "/" + tail
        return url


@dataclass
class UpdateCheck:
    update_available: bool
    forced: bool
    current: str
    latest: str
    manifest: Manifest | None = None
    error: str = ""
    checked_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        data = {
            "update_available": self.update_available,
            "forced": self.forced,
            "current": self.current,
            "latest": self.latest,
            "error": self.error,
            "checked_at": int(self.checked_at),
            "source": UPDATE_SOURCE,
        }
        if self.manifest:
            data["manifest"] = self.manifest.as_dict()
        return data


# ── 版本比较 ──────────────────────────────────────────────────────────
def parse_version(v: str) -> tuple[int, ...]:
    """把 0.6.5-rc8 / v1.2.3 之类解析成可比较的整数元组。"""
    nums = re.findall(r"\d+", str(v).split("-")[0])
    return tuple(int(n) for n in nums) or (0,)


def is_newer(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    length = max(len(a), len(b))
    a += (0,) * (length - len(a))
    b += (0,) * (length - len(b))
    return a > b


# ── 配置 ──────────────────────────────────────────────────────────────
UPDATE_SOURCE = ""
# 全局镜像前缀（来自 config.json / 环境变量），manifest 里自带的前缀优先
MIRROR_PREFIX = ""


def configure(source: str, mirror: str = "") -> None:
    """设置更新源（GitHub 仓库地址，或直接指向 manifest.json）与镜像前缀。"""
    global UPDATE_SOURCE, MIRROR_PREFIX
    UPDATE_SOURCE = (source or "").strip()
    MIRROR_PREFIX = (mirror or os.environ.get("LIVESCOPE_MIRROR_PREFIX", "")).strip()


def resolve_source(data_root: Path | None = None) -> str:
    """优先级：环境变量 → config.json → data/updates.json → 内置 GitHub Release。"""
    env = os.environ.get("LIVESCOPE_UPDATE_URL", "").strip()
    if env:
        return env
    if data_root:
        cfg = data_root / "config.json"
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                repo = str(data.get("release_repo", "") or "").strip().strip("/")
                if repo:
                    return (repo if repo.lower().endswith(".json")
                            else f"{GITHUB_PREFIX}{repo}/releases/latest/download/{MANIFEST_NAME}")
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        legacy_cfg = data_root / "updates.json"
        if legacy_cfg.is_file():
            try:
                data = json.loads(legacy_cfg.read_text(encoding="utf-8"))
                source = str(data.get("source", "")).strip()
                if source:
                    return source
            except (OSError, json.JSONDecodeError, ValueError):
                pass
    return default_source()


# ── manifest 拉取 ─────────────────────────────────────────────────────
async def fetch_manifest(base_url: str, *, timeout: int = CHECK_TIMEOUT) -> Manifest:
    if not base_url:
        raise RuntimeError("未配置更新源")

    url = base_url if base_url.lower().endswith(".json") else base_url.rstrip("/") + "/" + MANIFEST_NAME
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.get(url, headers={"Accept": "application/json", "User-Agent": "LiveScope-Updater"}) as resp:
            if resp.status != 200:
                raise RuntimeError(f"manifest 拉取失败：HTTP {resp.status}")
            data = await resp.json(content_type=None)

    required = ("version", "download_url", "sha256")
    missing = [k for k in required if not data.get(k)]
    if missing:
        raise RuntimeError(f"manifest 缺少字段：{', '.join(missing)}")

    return Manifest(
        version=str(data["version"]),
        release_notes=str(data.get("release_notes", "")),
        download_url=str(data["download_url"]),
        sha256=str(data["sha256"]).lower(),
        min_required_version=str(data.get("min_required_version", "0.0.0")),
        size=int(data.get("size") or 0),
        mirror_prefix=str(data.get("mirror_prefix", "")),
    )


async def check_update(source: str, current_version: str) -> UpdateCheck:
    """任何异常都降级为「无更新 + error 描述」，绝不抛出。"""
    configure(source)
    last_exc: Exception | None = None
    for attempt in range(1, CHECK_ATTEMPTS + 1):
        try:
            manifest = await fetch_manifest(source)
        except Exception as exc:  # noqa: BLE001 — 更新检查不允许影响主流程
            last_exc = exc
            # 超时类异常 str() 为空，必须兜一个可读描述，否则前端只看到「无更新」
            LOG.warning("更新检查第 %d/%d 次失败：%s", attempt, CHECK_ATTEMPTS,
                        str(exc) or type(exc).__name__)
            if attempt < CHECK_ATTEMPTS:
                await asyncio.sleep(1.5)
                continue
            detail = str(exc) or f"{type(exc).__name__}（检查更新超时，请稍后重试）"
            return UpdateCheck(False, False, current_version, current_version, error=detail)
        newer = is_newer(manifest.version, current_version)
        forced = newer and is_newer(manifest.min_required_version, current_version)
        return UpdateCheck(newer, forced, current_version, manifest.version, manifest)
    detail = str(last_exc) if last_exc else "未知错误"
    return UpdateCheck(False, False, current_version, current_version, error=detail)


# ── 下载状态（单例，供前端轮询） ──────────────────────────────────────
class DownloadState:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.status = "idle"  # idle / downloading / verifying / ready / error
        self.version = ""
        self.total = 0
        self.received = 0
        self.error = ""
        self.path = ""
        self.sha_ok = False
        self.started_at = 0.0
        self.finished_at = 0.0

    def as_dict(self) -> dict:
        percent = 0
        if self.total > 0:
            percent = min(100, int(self.received * 100 / self.total))
        speed = 0
        if self.started_at and self.status == "downloading":
            elapsed = max(0.001, time.time() - self.started_at)
            speed = int(self.received / elapsed)
        return {
            "status": self.status,
            "version": self.version,
            "total": self.total,
            "received": self.received,
            "percent": percent,
            "speed": speed,
            "error": self.error,
            "sha_ok": self.sha_ok,
            "path": self.path,
        }


STATE = DownloadState()
_download_task: asyncio.Task | None = None


def updates_dir() -> Path:
    from paths import DataPaths  # 延迟导入

    path = DataPaths.resolve().root / "updates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def sha256_of(path: Path, chunk: int = DEFAULT_SHA_CHUNK) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def verify_sha256(path: Path, expected: str) -> bool:
    return sha256_of(path).lower() == str(expected).strip().lower()


async def _download(url: str, dest: Path, expected_sha: str) -> None:
    STATE.status = "downloading"
    STATE.started_at = time.time()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=30)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"User-Agent": "LiveScope-Updater"}) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"下载失败：HTTP {resp.status}")
                STATE.total = int(resp.headers.get("Content-Length") or 0)
                with tmp.open("wb") as fh:
                    async for block in resp.content.iter_chunked(1 << 16):
                        fh.write(block)
                        STATE.received += len(block)
                        if not STATE.total:
                            STATE.total = STATE.received

        STATE.status = "verifying"
        actual = await asyncio.get_event_loop().run_in_executor(None, sha256_of, tmp)
        if actual.lower() != expected_sha.strip().lower():
            tmp.unlink(missing_ok=True)
            STATE.status = "error"
            STATE.error = f"SHA256 校验失败（期望 {expected_sha[:12]}… 实际 {actual[:12]}…），已删除安装包"
            return

        tmp.replace(dest)
        STATE.path = str(dest)
        STATE.sha_ok = True
        STATE.status = "ready"
        STATE.finished_at = time.time()
        LOG.info("更新包下载完成并通过校验：%s", dest)
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        STATE.status = "error"
        STATE.error = str(exc)
        LOG.warning("更新包下载失败：%s", exc)


def start_download(manifest: Manifest) -> dict:
    """启动（或复用）后台下载任务。"""
    global _download_task

    if manifest.version and STATE.version == manifest.version and STATE.status in ("downloading", "verifying", "ready"):
        return STATE.as_dict()

    # 只允许一个并发下载：旧的先取消
    if _download_task and not _download_task.done():
        _download_task.cancel()

    STATE.reset()
    STATE.version = manifest.version
    dest = updates_dir() / f"livescope-app-{manifest.version}.zip"

    if dest.is_file() and verify_sha256(dest, manifest.sha256):
        STATE.status = "ready"
        STATE.path = str(dest)
        STATE.sha_ok = True
        STATE.received = STATE.total = dest.stat().st_size
        return STATE.as_dict()

    _download_task = asyncio.create_task(_download(manifest.resolved_url(), dest, manifest.sha256))
    return STATE.as_dict()


def progress() -> dict:
    return STATE.as_dict()


# ── 拉起独立替换进程 ──────────────────────────────────────────────────
def install_root() -> Path:
    """程序安装目录（backend 的上一级）。"""
    return Path(__file__).resolve().parent.parent


def _worker_entry() -> Path:
    return install_root() / "desktop" / "updater_worker.py"


def _launch_python() -> str:
    exe = Path(sys.executable)
    # 有 pythonw 就用它，避免更新时弹黑框
    pythonw = exe.with_name("pythonw.exe")
    return str(pythonw if pythonw.is_file() else exe)


def request_apply(manifest: Manifest) -> dict:
    """写 apply-request.json 并拉起 worker。真正的替换与重启由 worker 完成。"""
    if STATE.status != "ready" or not STATE.path:
        raise RuntimeError("安装包尚未下载完成")
    package = Path(STATE.path)
    if not package.is_file():
        raise RuntimeError("安装包文件丢失，请重新下载")
    if not verify_sha256(package, manifest.sha256):
        package.unlink(missing_ok=True)
        STATE.reset()
        STATE.status = "error"
        STATE.error = "安装包校验失败，已删除，请重新下载"
        raise RuntimeError(STATE.error)

    worker = _worker_entry()
    if not worker.is_file():
        raise RuntimeError(f"更新器缺失：{worker}")

    request = {
        "pid": os.getpid(),
        "package": str(package),
        "install_root": str(install_root()),
        "data_root": str(Path(STATE.path).parent.parent),  # 仅用于日志提示，worker 不写它
        "version": manifest.version,
        "sha256": manifest.sha256,
        "main_entry": str(install_root() / "desktop" / "main.py"),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    req_path = updates_dir() / "apply-request.json"
    req_path.write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")

    creation = 0
    if sys.platform == "win32":
        creation = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    log_path = updates_dir() / "worker.log"
    log_file = open(log_path, "ab")  # noqa: SIM115 — 交给子进程持有
    subprocess.Popen(
        [_launch_python(), str(worker), "--request", str(req_path)],
        cwd=str(install_root()),
        env=os.environ.copy(),
        stdout=log_file,
        stderr=log_file,
        creationflags=creation,
        close_fds=True,
    )
    LOG.info("已拉起更新器，等待主进程退出后替换：%s", package.name)
    return {"ok": True, "worker": str(worker), "package": str(package), "log": str(log_path)}
