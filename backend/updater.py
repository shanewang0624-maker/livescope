"""GitHub Releases 自动更新（Phase 0 为协议桩）。

Phase 0 只实现三件可以独立验证的事：
1. 拉取并解析 manifest.json
2. 版本号比较（含 min_required_version 强制升级判定）
3. 下载后 SHA256 校验

不实现：替换 app/ 目录、拉起 Updater 进程、重启 —— 这些放到 Phase 2，
且必须由独立进程完成（Python 自身文件在运行时被替换会失败）。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path

import aiohttp

MANIFEST_NAME = "manifest.json"
DEFAULT_TIMEOUT = 12


@dataclass
class Manifest:
    version: str
    release_notes: str
    download_url: str
    sha256: str
    min_required_version: str = "0.0.0"

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class UpdateCheck:
    update_available: bool
    forced: bool
    current: str
    latest: str
    manifest: Manifest | None = None
    error: str = ""

    def as_dict(self) -> dict:
        data = {
            "update_available": self.update_available,
            "forced": self.forced,
            "current": self.current,
            "latest": self.latest,
            "error": self.error,
        }
        if self.manifest:
            data["manifest"] = self.manifest.as_dict()
        return data


def parse_version(v: str) -> tuple[int, ...]:
    """把 0.6.5-rc8 / v1.2.3 之类解析成可比较的整数元组。"""
    nums = re.findall(r"\d+", v.split("-")[0])
    return tuple(int(n) for n in nums) or (0,)


def is_newer(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    length = max(len(a), len(b))
    a += (0,) * (length - len(a))
    b += (0,) * (length - len(b))
    return a > b


async def fetch_manifest(repo_url: str, *, timeout: int = DEFAULT_TIMEOUT) -> Manifest:
    """从 <repo_url>/releases/latest/download/manifest.json 拉清单。

    repo_url 形如 https://github.com/<owner>/<repo>
    公开 Release 仓库无需 Token。
    """
    url = repo_url.rstrip("/") + "/releases/latest/download/" + MANIFEST_NAME
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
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
    )


async def check_update(repo_url: str, current_version: str) -> UpdateCheck:
    """返回更新判定结果。任何网络异常都降级为「无更新 + error 描述」，绝不阻塞启动。"""
    try:
        manifest = await fetch_manifest(repo_url)
    except Exception as exc:  # noqa: BLE001 — 更新检查不允许影响主流程
        return UpdateCheck(False, False, current_version, current_version, error=str(exc))

    newer = is_newer(manifest.version, current_version)
    forced = newer and is_newer(manifest.min_required_version, current_version)
    return UpdateCheck(newer, forced, current_version, manifest.version, manifest)


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def verify_sha256(path: Path, expected: str) -> bool:
    return sha256_of(path).lower() == expected.strip().lower()


def load_local_manifest(path: Path) -> Manifest | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Manifest(
            version=data["version"],
            release_notes=data.get("release_notes", ""),
            download_url=data.get("download_url", ""),
            sha256=data.get("sha256", ""),
            min_required_version=data.get("min_required_version", "0.0.0"),
        )
    except (OSError, KeyError, json.JSONDecodeError):
        return None
