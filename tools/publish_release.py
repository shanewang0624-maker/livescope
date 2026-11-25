#!/usr/bin/env python
"""把发布产物推到 GitHub 公开 Release 仓库（只用 REST API，不依赖本地 git）。

用法（推荐先跑 tools/gh_device_login.py 拿 token，会落到 .gh_token）：
    python tools/gh_device_login.py
    python tools/publish_release.py --repo owner/livescope-releases --version 0.1.2 \
        --create-repo --docs \
        --app dist_release/for-upload/livescope-app-v0.1.2.zip \
        --manifest dist_release/for-upload/manifest.json \
        --setup dist_release/for-upload/LiveScope-Setup-v0.1.2.zip

做的事：
    1. （--create-repo）公开仓库不存在则创建
    2. （--docs）把 tools/release_repo/README.md 与 LICENSE 写到仓库根目录
    3. 创建/复用 tag `vX.Y.Z` 的 Release
    4. 上传 app 包、manifest.json（--setup 时连首装包一起上传）

令牌只需 `repo`（私有）或 `public_repo`（公开）权限；用完请及时撤销。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ghnet  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
DOCS_DIR = ROOT / "tools" / "release_repo"
TOKEN_FILE = ROOT / ".gh_token"


def token() -> str:
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "LIVESCOPE_GH_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    if TOKEN_FILE.is_file():
        value = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if value:
            return value
    raise SystemExit("缺少令牌：先跑 tools/gh_device_login.py，或设置环境变量 GH_TOKEN")


def call(method: str, path: str, *, data: dict | None = None, raw: bytes | None = None,
         content_type: str = "application/json", auth: str | None = None,
         retries: int = 5) -> dict:
    url = path if path.startswith("http") else API + path
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    last = ""
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Authorization", f"Bearer {auth or token()}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "LiveScope-Publisher")
        if body is not None:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                payload = resp.read().decode("utf-8", "replace")
                return json.loads(payload) if payload.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:600]
            # GitHub 边缘偶发 500/502/503：退避重试，别把整条发布流程打断
            if exc.code >= 500 and attempt < retries:
                wait = min(2 * attempt, 10)
                print(f"[retry] {method} {url} -> {exc.code}，{wait}s 后第 {attempt + 1} 次重试")
                time.sleep(wait)
                last = f"{exc.code} {detail}"
                continue
            raise SystemExit(f"GitHub API 失败 {exc.code} {method} {url}\n{detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < retries:
                wait = min(2 * attempt, 10)
                print(f"[retry] {method} {url} -> {type(exc).__name__}，{wait}s 后第 {attempt + 1} 次重试")
                time.sleep(wait)
                last = str(exc)
                continue
            raise SystemExit(f"网络失败 {method} {url}\n{exc}") from exc
    raise SystemExit(f"重试耗尽 {method} {url}\n{last}")


def upload_docs(repo: str) -> None:
    """把 README/LICENSE 写到仓库根（已存在则更新，需要 sha）。"""
    for name in ("README.md", "LICENSE", "RELEASE_NOTES.md"):
        src = DOCS_DIR / name
        if not src.is_file():
            print(f"[skip] {name} 不存在")
            continue
        if name == "RELEASE_NOTES.md":
            continue  # 仅作为 Release 正文，不进仓库根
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


def ensure_repo(repo: str, description: str = "") -> None:
    """仓库不存在则创建为 public（已存在则跳过）。"""
    try:
        info = call("GET", f"/repos/{repo}")
        print(f"[repo] 已存在 {repo}（visibility={info.get('visibility')}）")
        return
    except SystemExit:
        pass
    name = repo.split("/", 1)[1]
    created = call("POST", "/user/repos", data={
        "name": name,
        "description": description or "观播台 · LiveScope 发布仓库 —— 仅供个人学习与内部测试，严禁商业用途",
        "private": False,
        "has_issues": True,
        "has_wiki": False,
        "auto_init": False,
    })
    print(f"[repo] 已创建 {created.get('full_name')} -> {created.get('html_url')}")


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


def _remote_assets(repo: str, release_id: int) -> dict[str, int]:
    data = call("GET", f"/repos/{repo}/releases/{release_id}/assets")
    return {a.get("name", ""): int(a.get("size") or 0) for a in data if isinstance(a, dict)}


def upload_asset(repo: str, release: dict, file: Path) -> None:
    """上传附件（幂等）。

    GitHub 偶发「其实写成功了却返回 500」，直接重试会撞 already_exists 422。
    因此每轮失败后都回查远端附件列表：若同名附件大小一致即视为成功。
    """
    upload_url = release.get("upload_url", "")
    release_id = int(release.get("id") or 0)
    if not upload_url or not release_id:
        raise SystemExit("Release 缺少 upload_url / id")
    base = upload_url.split("{")[0]
    size = file.stat().st_size

    # 同名资产先删后传，保证可重复发布
    for asset in release.get("assets", []):
        if asset.get("name") == file.name:
            call("DELETE", f"/repos/{repo}/releases/assets/{asset['id']}")
            print(f"[upload] 删除同名旧附件 {file.name}")

    data = file.read_bytes()
    query = f"?name={urllib.parse.quote(file.name)}"
    attempts = 4
    for attempt in range(1, attempts + 1):
        try:
            call("POST", base + query, raw=data, content_type="application/octet-stream", retries=1)
            print(f"[upload] {file.name}（{size / 1048576:.2f} MB）✓")
            return
        except SystemExit as exc:
            message = str(exc)
            # 422 already_exists / 5xx：先回查，可能已经写成功
            remote = _remote_assets(repo, release_id)
            got = remote.get(file.name)
            if got == size:
                print(f"[upload] {file.name}（{size / 1048576:.2f} MB）✓（服务端报错但实际已写入）")
                return
            if got is not None and got != size:
                print(f"[upload] 远端大小不符 {got} != {size}，删除后重传")
                for asset in call("GET", f"/repos/{repo}/releases/{release_id}/assets"):
                    if asset.get("name") == file.name:
                        call("DELETE", f"/repos/{repo}/releases/assets/{asset['id']}")
            if attempt == attempts:
                raise SystemExit(message) from None
            wait = 5 * attempt
            print(f"[upload] 第 {attempt} 次失败，{wait}s 后重传 {file.name}")
            time.sleep(wait)


def main() -> int:
    parser = argparse.ArgumentParser(description="发布到 GitHub Release")
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--version", required=True)
    parser.add_argument("--app", default="", help="livescope-app-vX.Y.Z.zip")
    parser.add_argument("--manifest", default="", help="manifest.json")
    parser.add_argument("--setup", default="", help="首装包（可选，公开给新用户下载）")
    parser.add_argument("--docs", action="store_true", help="同时写入 README.md / LICENSE")
    parser.add_argument("--create-repo", action="store_true", help="仓库不存在则创建为 public")
    parser.add_argument("--tag", default="", help="默认 v<version>")
    parser.add_argument("--notes", default="", help="Release 说明，默认取 manifest.release_notes")
    parser.add_argument("--notes-file", default="", help="Release 说明 Markdown（优先于 --notes）")
    args = parser.parse_args()

    ghnet.install()

    repo = args.repo.strip("/")
    version = args.version.lstrip("v")
    tag = args.tag or f"v{version}"

    notes = args.notes
    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8")
    manifest_path = Path(args.manifest) if args.manifest else ROOT / "dist_release" / "manifest.json"
    if not notes and manifest_path.is_file():
        notes = json.loads(manifest_path.read_text(encoding="utf-8")).get("release_notes", "")

    print(f"仓库 {repo} / 标签 {tag}")
    if args.create_repo:
        ensure_repo(repo)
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
