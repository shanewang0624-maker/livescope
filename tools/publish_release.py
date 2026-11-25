#!/usr/bin/env python
"""把发布产物推到 GitHub 公开 Release 仓库（只用 REST API，不依赖本地 git）。

用法：
    set GH_TOKEN=ghp_xxx
    python tools/publish_release.py --repo owner/livescope-releases --version 0.1.2 \
        --app dist_release/livescope-app-v0.1.2.zip \
        --manifest dist_release/manifest.json \
        --setup dist_release/LiveScope-Setup-v0.1.2.zip --docs

做的事：
    1. （--docs）把 tools/release_repo/README.md 与 LICENSE 写到仓库根目录
    2. 创建/复用 tag `vX.Y.Z` 的 Release
    3. 上传 app 包、manifest.json（--setup 时连首装包一起上传）

令牌只需 `repo`（私有）或 `public_repo`（公开）权限；用完请及时撤销。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
DOCS_DIR = ROOT / "tools" / "release_repo"


def token() -> str:
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "LIVESCOPE_GH_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    raise SystemExit("缺少令牌：请设置环境变量 GH_TOKEN（GitHub Personal Access Token）")


def call(method: str, path: str, *, data: dict | None = None, raw: bytes | None = None,
         content_type: str = "application/json", auth: str | None = None) -> dict:
    url = path if path.startswith("http") else API + path
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Bearer {auth or token()}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "LiveScope-Publisher")
    if body is not None:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload = resp.read().decode("utf-8", "replace")
            return json.loads(payload) if payload.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise SystemExit(f"GitHub API 失败 {exc.code} {method} {url}\n{detail}") from exc


def upload_docs(repo: str) -> None:
    """把 README/LICENSE 写到仓库根（已存在则更新，需要 sha）。"""
    for name in ("README.md", "LICENSE"):
        src = DOCS_DIR / name
        if not src.is_file():
            print(f"[skip] {name} 不存在")
            continue
        path = f"/repos/{repo}/contents/{name}"
        sha = ""
        try:
            existing = call("GET", path)
            sha = existing.get("sha", "")
        except SystemExit:
            sha = ""
        payload = {
            "message": f"docs: add {name}",
            "content": __import__("base64").b64encode(src.read_bytes()).decode(),
        }
        if sha:
            payload["sha"] = sha
        call("PUT", path, data=payload)
        print(f"[docs] {name} 已{'更新' if sha else '创建'}")


def ensure_release(repo: str, tag: str, notes: str) -> dict:
    try:
        return call("GET", f"/repos/{repo}/releases/tags/{tag}")
    except SystemExit:
        pass
    return call("POST", f"/repos/{repo}/releases", data={
        "tag_name": tag,
        "name": f"观播台 · LiveScope {tag}",
        "body": notes,
        "draft": False,
        "prerelease": False,
    })


def upload_asset(repo: str, release: dict, file: Path) -> None:
    upload_url = release.get("upload_url", "")
    if not upload_url:
        raise SystemExit("Release 缺少 upload_url")
    base = upload_url.split("{")[0]
    # 同名资产先删后传，保证可重复发布
    for asset in release.get("assets", []):
        if asset.get("name") == file.name:
            call("DELETE", f"/repos/{repo}/releases/assets/{asset['id']}")
    data = file.read_bytes()
    query = f"?name={urllib.parse.quote(file.name)}"
    call("POST", base + query, raw=data, content_type="application/octet-stream")
    print(f"[upload] {file.name}（{len(data) / 1048576:.2f} MB）")


def main() -> int:
    parser = argparse.ArgumentParser(description="发布到 GitHub Release")
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--version", required=True)
    parser.add_argument("--app", default="", help="livescope-app-vX.Y.Z.zip")
    parser.add_argument("--manifest", default="", help="manifest.json")
    parser.add_argument("--setup", default="", help="首装包（可选，公开给新用户下载）")
    parser.add_argument("--docs", action="store_true", help="同时写入 README.md / LICENSE")
    parser.add_argument("--tag", default="", help="默认 v<version>")
    parser.add_argument("--notes", default="", help="Release 说明，默认取 manifest.release_notes")
    args = parser.parse_args()

    repo = args.repo.strip("/")
    version = args.version.lstrip("v")
    tag = args.tag or f"v{version}"

    notes = args.notes
    manifest_path = Path(args.manifest) if args.manifest else ROOT / "dist_release" / "manifest.json"
    if not notes and manifest_path.is_file():
        notes = json.loads(manifest_path.read_text(encoding="utf-8")).get("release_notes", "")

    print(f"仓库 {repo} / 标签 {tag}")
    if args.docs:
        upload_docs(repo)

    release = ensure_release(repo, tag, notes or f"v{version}")
    print(f"[release] {release.get('html_url', '')}")

    files = []
    if args.app:
        files.append(Path(args.app))
    if manifest_path.is_file():
        files.append(manifest_path)
    if args.setup:
        files.append(Path(args.setup))
    for file in files:
        if not file.is_file():
            raise SystemExit(f"文件不存在：{file}")
        upload_asset(repo, release, file)

    print("\n完成。manifest 永久地址：")
    print(f"  https://github.com/{repo}/releases/latest/download/manifest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
