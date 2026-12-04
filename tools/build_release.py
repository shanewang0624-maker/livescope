#!/usr/bin/env python
"""观播台 · LiveScope —— 一键商业发布打包。

产出两个产物（都在 `dist_release/`）：

    LiveScope-Setup-vX.Y.Z.zip   首装全量包：runtime（Python Embedded）+ 内置 ffmpeg + app + 启动器
    livescope-app-vX.Y.Z.zip     在线更新包：仅 app/ 与 VERSION，几 MB，更新器直接替换
    manifest.json                SHA256 / 体积 / 更新日志，上传到公开 Release 仓库

用法：
    python tools/build_release.py                     # 版本号取 VERSION
    python tools/build_release.py --notes "修复xxx"    # 自定义更新日志
    python tools/build_release.py --skip-runtime       # 复用 build/runtime 缓存（快速迭代）
    python tools/build_release.py --with-browser       # 额外内置 Chromium（+400MB，无本机 Chrome 也能跑）

红线：只按白名单拷贝，`tools/`（含 keygen.py）、私钥、`.git/`、`node_modules/`、
`__pycache__/`、任何测试脚本与个人数据一律不进包。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DIST = ROOT / "dist_release"
APP_VERSION_FILE = ROOT / "VERSION"

APP_NAME = "LiveScope"
RUNNER_NAME = "观播台"
GITHUB_PREFIX = "https://github.com/"

# 运行时必须的第三方依赖（都是纯 wheel，不需要编译器）
RUNTIME_REQUIREMENTS = [
    "aiohttp>=3.9,<4",
    "pywebview>=5.0,<6",
    "cryptography>=42",
    "playwright>=1.44,<2",
    # 商品归档：导出 Excel 时把商品图嵌进单元格（product_export）
    "Pillow>=10,<14",
    "xlsxwriter>=3.1,<4",
]

# 打包白名单：app/ 下只拷这些
APP_INCLUDE = ["backend", "desktop", "frontend/dist", "VERSION"]

# 名字命中即排除（大小写不敏感）
EXCLUDE_NAMES = {"__pycache__", ".git", "node_modules", ".pytest_cache", ".mypy_cache",
                 ".venv", "venv", "tools", "tests", "test", "*.pdb", "*.pyo"}
EXCLUDE_SUFFIX = {".pyc", ".pdb", ".pyo", ".log", ".tmp"}
EXCLUDE_FILES = {"config.json", "updates.json", "license.state.json", "license.key",
                 "private_key.pem", "keygen.py", "id_ed25519", "id_ed25519.pub"}

# 解释器运行必需（拷自当前 Python）
RUNTIME_CORE_FILES = ("python.exe", "pythonw.exe", "python3.dll", "python313.dll",
                      "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")
RUNTIME_LIB_EXCLUDE = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip",
                       "lib2to3", "pydoc_data", "site-packages", "distutils"}


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def read_version() -> str:
    return APP_VERSION_FILE.read_text(encoding="utf-8").strip()


def _skip(name: str, path: Path) -> bool:
    low = name.lower()
    if low in EXCLUDE_NAMES or name in EXCLUDE_FILES:
        return True
    if path.suffix.lower() in EXCLUDE_SUFFIX:
        return True
    return False


def copy_tree(src: Path, dst: Path, *, whitelist: tuple[str, ...] | None = None) -> int:
    """按黑名单深拷贝目录，返回拷贝的文件数。"""
    count = 0
    if whitelist:
        items = [src / item for item in whitelist]
        files: list[Path] = []
        for item in items:
            if item.is_file():
                files.append(item)
            elif item.is_dir():
                files.extend(p for p in item.rglob("*") if p.is_file())
    else:
        files = [p for p in src.rglob("*") if p.is_file()]

    for file in files:
        if _skip(file.name, file):
            continue
        rel = file.relative_to(src)
        if any(part.lower() in EXCLUDE_NAMES for part in rel.parts[:-1]):
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, target)
        count += 1
    return count


# ── Runtime ───────────────────────────────────────────────────────────
def build_runtime(runtime_dir: Path, *, with_browser: bool) -> None:
    """构造 Python Embedded Runtime：解释器核心 + DLLs + Lib + 依赖 wheel。"""
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True)

    base = Path(sys.base_prefix)
    log(f"解释器来源：{base}")
    for name in RUNTIME_CORE_FILES:
        src = base / name
        if src.is_file():
            shutil.copy2(src, runtime_dir / name)

    # 标准库：跳过 test/idlelib/tkinter 等无关大件，去掉 __pycache__ 压体积
    lib_src = base / "Lib"
    lib_dst = runtime_dir / "Lib"
    lib_dst.mkdir()
    copied = 0
    for entry in lib_src.iterdir():
        if entry.name in RUNTIME_LIB_EXCLUDE or entry.name == "__pycache__":
            continue
        if entry.is_file():
            if entry.suffix in {".pyc", ".pdb"}:
                continue
            shutil.copy2(entry, lib_dst / entry.name)
            copied += 1
        elif entry.is_dir():
            n = copy_tree(entry, lib_dst / entry.name)
            copied += n
    log(f"标准库：{copied} 个文件")

    # DLLs（_ssl / _socket / sqlite3 等 C 扩展必须逐个带上）
    dll_src = base / "DLLs"
    if dll_src.is_dir():
        n = copy_tree(dll_src, runtime_dir / "DLLs")
        log(f"C 扩展：{n} 个文件")

    # 第三方依赖：全新安装，不拷贝本机 650MB 的 site-packages
    site_dir = runtime_dir / "Lib" / "site-packages"
    site_dir.mkdir(parents=True, exist_ok=True)
    pip_cmd = [sys.executable, "-m", "pip", "install", "--no-warn-script-location",
               "--disable-pip-version-check", "--no-cache-dir", "--target", str(site_dir),
               *RUNTIME_REQUIREMENTS]
    log("安装第三方依赖（首次较慢，约 1–3 分钟）…")
    started = time.time()
    proc = subprocess.run(pip_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        log("pip 安装失败，改用清华镜像重试…")
        proc = subprocess.run(pip_cmd + ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"依赖安装失败：\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    log(f"依赖安装完成，用时 {time.time() - started:.0f}s")

    # 内置 ffmpeg：必须是带网络的 build（本机踩过 --disable-network 的坑）
    ffmpeg = pick_network_ffmpeg()
    if not ffmpeg:
        raise SystemExit("未找到支持 http/https 的 ffmpeg，拒绝产出残血包")
    bin_dir = runtime_dir / "bin"
    bin_dir.mkdir(exist_ok=True)
    shutil.copy2(ffmpeg, bin_dir / "ffmpeg.exe")
    log(f"内置 ffmpeg：{ffmpeg} → runtime/bin/ffmpeg.exe（{ffmpeg.stat().st_size / 1048576:.1f} MB）")

    if with_browser:
        copy_browser(runtime_dir)


def pick_network_ffmpeg() -> Path | None:
    """挑一个 `-protocols` 里带 http/https 的 ffmpeg。"""
    candidates = []
    for folder in (Path(r"D:\Tools\ffmpeg"), Path(r"C:\ffmpeg\bin"), ROOT / "runtime" / "bin"):
        exe = folder / "ffmpeg.exe"
        if exe.is_file():
            candidates.append(exe)
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(Path(which))
    for exe in candidates:
        try:
            out = subprocess.run([str(exe), "-hide_banner", "-protocols"], capture_output=True,
                                 text=True, timeout=10, encoding="utf-8", errors="replace").stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if "https" in out and "http" in out:
            return exe
    return None


def copy_browser(runtime_dir: Path) -> None:
    """可选：内置 Playwright 的 Chromium（无本机 Chrome 的客户才不会瞎眼）。"""
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    found = sorted(cache.glob("chromium-*/chrome-win/chrome.exe")) if cache.is_dir() else []
    if not found:
        log("未找到本地 Chromium，跳过内置浏览器（客户机需自装 Chrome）")
        return
    src = found[-1].parent
    dst = runtime_dir / "browser" / "chrome-win64"
    dst.mkdir(parents=True, exist_ok=True)
    total = 0
    for file in src.rglob("*"):
        if file.is_file():
            target = dst / file.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            total += file.stat().st_size
    log(f"内置 Chromium：{found[-1]} → runtime/browser/chrome-win64（{total / 1048576:.0f} MB）")


# ── 启动器 ────────────────────────────────────────────────────────────
LAUNCHER_VBS = r'''REM 观播台 · LiveScope 启动器（零黑框）
Dim fso, shell, base, exe, script
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
base = fso.GetParentFolderName(WScript.ScriptFullName)
exe = base & "\runtime\pythonw.exe"
script = base & "\app\desktop\main.py"
If Not fso.FileExists(exe) Then
  MsgBox "未找到 runtime\pythonw.exe，请重新解压完整安装包。", 16, "观播台 · LiveScope"
  WScript.Quit 1
End If
shell.CurrentDirectory = base
shell.Run """" & exe & """ """ & script & """", 0, False
'''

LAUNCHER_CMD = r'''@echo off
rem 观播台 · LiveScope 启动器（控制台兜底，双击会有一瞬间黑框）
setlocal
cd /d "%~dp0"
start "" "%~dp0runtime\pythonw.exe" "%~dp0app\desktop\main.py"
'''


def write_launchers(stage: Path) -> None:
    (stage / f"{RUNNER_NAME}.vbs").write_text(LAUNCHER_VBS, encoding="utf-8-sig")
    (stage / f"{RUNNER_NAME}.cmd").write_text(LAUNCHER_CMD, encoding="gbk", errors="replace")
    readme = stage / "首次使用.txt"
    readme.write_text(
        "观播台 · LiveScope\n"
        "==================\n\n"
        "启动方式（任选其一，都无需安装）：\n"
        "  1. 双击「观播台.vbs」—— 完全无黑框，推荐\n"
        "  2. 双击「观播台.cmd」—— 兜底方式（会闪过一次黑框）\n\n"
        "首次启动会弹出授权窗口：复制机器码 → 换取授权码 → 粘贴激活（一机一码）。\n"
        "授权与登录态都保存在 %LOCALAPPDATA%\\LiveScope\\，升级或重装安装包都不会丢失。\n\n"
        "常见问题\n"
        "  · 若杀毒软件拦截 .vbs，请改用 观播台.cmd\n"
        "  · 请勿把安装包解压到含特殊符号的路径\n"
        "  · 需要抖音登录：界面右上「打开直播间」后在弹出的浏览器里扫码\n",
        encoding="utf-8-sig",
    )


# ── 打包 ──────────────────────────────────────────────────────────────
def zip_dir(src: Path, out_zip: Path, *, prefix: str = "") -> None:
    """把 src 目录压成 out_zip；prefix 为压缩包内的顶层目录名。

    `__pycache__` 与 .pyc 在压缩阶段跳过（不删文件、不改源目录，避免误删风险）。
    """
    if out_zip.exists():
        out_zip.unlink()
    files = sorted(p for p in src.rglob("*") if p.is_file() and not _skip(p.name, p)
                   and "__pycache__" not in p.parts)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file in files:
            arc = Path(prefix) / file.relative_to(src) if prefix else file.relative_to(src)
            zf.write(file, str(arc).replace("\\", "/"))
    log(f"{out_zip.name}：{len(files)} 个文件，{out_zip.stat().st_size / 1048576:.1f} MB")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="观播台 · LiveScope 发布打包")
    parser.add_argument("--version", default="", help="版本号，默认读 VERSION")
    parser.add_argument("--notes", default="", help="更新日志")
    parser.add_argument("--skip-runtime", action="store_true", help="复用 build/runtime 缓存")
    parser.add_argument("--with-browser", action="store_true", help="额外内置 Chromium")
    parser.add_argument("--repo", default="", help="owner/repo，用于写 manifest 下载地址")
    args = parser.parse_args()

    version = (args.version or read_version()).lstrip("v")
    notes = args.notes or f"观播台 · LiveScope v{version}"
    repo = (args.repo or os.environ.get("LIVESCOPE_RELEASE_REPO", "shanewang0624-maker/livescope-releases")).strip("/")

    dist_src = ROOT / "frontend" / "dist"
    if not (dist_src / "index.html").is_file():
        log("frontend/dist 缺失，先构建前端…")
        proc = subprocess.run(["npm", "run", "build"], cwd=ROOT / "frontend", shell=True)
        if proc.returncode != 0:
            raise SystemExit("前端构建失败")

    start = time.time()
    # 每次构建用独立暂存目录：避免 shutil.rmtree 清理上千文件触发安全拦截，
    # 也保证不会把上一次构建的残留文件带进包里。
    stamp = time.strftime("%H%M%S")
    setup_stage = BUILD / f"setup-{version}-{stamp}"
    app_stage = BUILD / f"app-{version}-{stamp}"
    for folder in (setup_stage, app_stage):
        folder.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)

    # 1) app/：后端 + 桌面壳 + 前端产物 + VERSION
    log("拷贝 app/ …")
    app_dst = app_stage / "app"
    app_dst.mkdir()
    total = 0
    for item in APP_INCLUDE:
        src = ROOT / item
        if src.is_file():
            shutil.copy2(src, app_dst / item)
            total += 1
        elif src.is_dir():
            total += copy_tree(src, app_dst / item)
    log(f"app/ 共 {total} 个文件")
    # VERSION 必须写目标版本号：更新器替换后用 app/VERSION 判定当前版本，
    # 若沿用仓库里的旧值，升完级顶栏还显示老版本号。
    (app_dst / "VERSION").write_text(version + "\n", encoding="utf-8")

    # 2) runtime/
    runtime_dir = BUILD / "runtime_cache"
    if args.skip_runtime and (runtime_dir / "pythonw.exe").is_file():
        log(f"复用 runtime 缓存：{runtime_dir}")
    else:
        log("构建 Embedded Runtime …")
        build_runtime(runtime_dir, with_browser=args.with_browser)

    # 3) 首装包 = app + runtime + 启动器
    shutil.copytree(app_dst, setup_stage / "app")
    shutil.copytree(runtime_dir, setup_stage / "runtime")
    write_launchers(setup_stage)
    setup_zip = DIST / f"LiveScope-Setup-v{version}.zip"
    zip_dir(setup_stage, setup_zip)

    # 4) 更新包 = 仅 app/ 内容（backend/ desktop/ frontend/ VERSION 直接在包根）
    #    更新器把包内文件覆盖到安装目录的 app/ 下，因此不能带 app/ 前缀。
    app_zip = DIST / f"livescope-app-v{version}.zip"
    zip_dir(app_dst, app_zip)

    # 5) manifest.json
    digest = sha256_of(app_zip)
    manifest = {
        "version": version,
        "release_notes": notes,
        "download_url": f"{GITHUB_PREFIX}{repo}/releases/download/v{version}/{app_zip.name}",
        "sha256": digest,
        "size": app_zip.stat().st_size,
        "min_required_version": version if "强制" in notes else "0.0.0",
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    manifest_path = DIST / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "version": version,
        "setup_zip": {"name": setup_zip.name, "mb": round(setup_zip.stat().st_size / 1048576, 1)},
        "app_zip": {"name": app_zip.name, "mb": round(app_zip.stat().st_size / 1048576, 2), "sha256": digest},
        "manifest": str(manifest_path),
        "repo": repo,
        "elapsed_s": round(time.time() - start, 1),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
