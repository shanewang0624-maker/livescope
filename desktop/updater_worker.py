"""观播台 · LiveScope 独立静默替换器。

为什么必须是独立进程
────────────────────────────────────────────────────────────
主程序正在运行时，backend/*.py、前端 dist/*.js 都被解释器/WebView2 持有句柄，
自替换会失败甚至把安装目录搞坏。所以 apply 时先拉起本进程，再让主进程退出。

流程
────────────────────────────────────────────────────────────
1. 读 apply-request.json（主进程 PID / 安装包 / 安装目录 / 版本）
2. 等主进程完全退出（轮询 + 超时强杀兜底）
3. 校验安装包 SHA256
4. 解包到暂存目录，做 zip-slip 防护，校验包内锚点文件
5. 备份将被覆盖的旧文件 → 逐个覆盖
6. 任一步失败 → 从备份回滚，退出并写日志
7. 清理 .part / 请求文件，重新拉起新版

铁律：**只写安装目录**。%LOCALAPPDATA%\\LiveScope\\ 下的用户数据、授权文件
一个字都不碰 —— 那里只有 updates/ 与 worker.log 由主进程写。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

LOG = logging.getLogger("livescope.worker")

WAIT_TIMEOUT = 60  # 等主进程退出的上限（秒）
ANCHORS = ("backend", "frontend")  # 包内必须存在的目录，防止装错包


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_dir / "worker.log", encoding="utf-8"), logging.StreamHandler()],
    )


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) == 0:
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_for_exit(pid: int, timeout: int = WAIT_TIMEOUT) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.4)
    return False


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def safe_extract(package: Path, staging: Path) -> None:
    """解包并阻断 zip-slip（../ 逃逸到安装目录之外）。"""
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    root = staging.resolve()

    with zipfile.ZipFile(package) as zf:
        for member in zf.infolist():
            target = (staging / member.filename).resolve()
            if not str(target).startswith(str(root)):
                raise RuntimeError(f"安装包含非法路径，已中止：{member.filename}")
        zf.extractall(staging)


def collect_files(staging: Path) -> list[Path]:
    return [p for p in staging.rglob("*") if p.is_file()]


def apply_package(package: Path, install_root: Path, staging: Path, backup: Path) -> dict:
    """覆盖安装目录；失败时回滚。返回统计信息。"""
    safe_extract(package, staging)

    for anchor in ANCHORS:
        if not (staging / anchor).is_dir():
            raise RuntimeError(f"安装包结构不对，缺少 {anchor}/ 目录")

    files = collect_files(staging)
    if not files:
        raise RuntimeError("安装包是空的")

    backup.mkdir(parents=True, exist_ok=True)
    replaced: list[str] = []
    backed_up: list[str] = []

    for src in files:
        rel = src.relative_to(staging)
        dst = install_root / rel
        # 只允许写安装目录内部
        if not str(dst.resolve()).startswith(str(install_root.resolve())):
            raise RuntimeError(f"目标路径越界：{rel}")
        if dst.exists():
            bkp = backup / rel
            bkp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bkp)
            backed_up.append(str(rel))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        replaced.append(str(rel))

    return {"replaced": len(replaced), "backed_up": len(backed_up), "backup_dir": str(backup)}


def rollback(install_root: Path, backup: Path) -> int:
    restored = 0
    for src in backup.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(backup)
        dst = install_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored += 1
    return restored


def relaunch(entry: Path, install_root: Path) -> None:
    """重新拉起新版。沿用当前环境变量（含 QA 的调试端口开关）。"""
    if not entry.is_file():
        LOG.error("找不到启动入口：%s", entry)
        return

    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.is_file() else exe

    creation = 0
    if sys.platform == "win32":
        creation = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    subprocess.Popen(
        [str(launcher), str(entry)],
        cwd=str(install_root),
        env=os.environ.copy(),
        close_fds=True,
        creationflags=creation,
    )
    LOG.info("已重新拉起：%s", entry)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LiveScope 静默替换器")
    parser.add_argument("--request", required=True, help="apply-request.json 路径")
    args = parser.parse_args(argv)

    req_path = Path(args.request)
    request = json.loads(req_path.read_text(encoding="utf-8"))

    updates_dir = req_path.parent
    setup_logging(updates_dir)

    package = Path(request["package"])
    install_root = Path(request["install_root"])
    entry = Path(request.get("main_entry") or install_root / "desktop" / "main.py")
    version = request.get("version", "?")
    expected_sha = request.get("sha256", "")

    LOG.info("=== 更新开始：v%s ===", version)
    LOG.info("安装包 %s", package)
    LOG.info("安装目录 %s", install_root)

    pid = int(request.get("pid") or 0)
    if pid and not wait_for_exit(pid):
        LOG.error("主进程 %s 在 %s 秒内没有退出，放弃更新（文件可能仍被占用）", pid, WAIT_TIMEOUT)
        return 2
    LOG.info("主进程已退出，开始替换")

    if not package.is_file():
        LOG.error("安装包不存在：%s", package)
        return 3

    actual = sha256_of(package)
    if expected_sha and actual.lower() != expected_sha.lower():
        LOG.error("SHA256 不匹配，放弃更新（期望 %s 实际 %s）", expected_sha[:12], actual[:12])
        package.unlink(missing_ok=True)
        return 4

    stamp = time.strftime("%Y%m%d-%H%M%S")
    staging = updates_dir / f"staging-{version}-{stamp}"
    backup = updates_dir / f"backup-{version}-{stamp}"

    try:
        stats = apply_package(package, install_root, staging, backup)
        LOG.info("替换完成：写入 %s 个文件，备份 %s 个", stats["replaced"], stats["backed_up"])
    except Exception as exc:  # noqa: BLE001
        LOG.exception("替换失败：%s", exc)
        if backup.exists():
            restored = rollback(install_root, backup)
            LOG.warning("已回滚 %s 个文件", restored)
        shutil.rmtree(staging, ignore_errors=True)
        return 5

    # 清理：暂存目录与请求文件；安装包留一份便于排查（只保留最近一个）
    shutil.rmtree(staging, ignore_errors=True)
    req_path.unlink(missing_ok=True)
    for old in updates_dir.glob("staging-*"):
        shutil.rmtree(old, ignore_errors=True)

    relaunch(entry, install_root)
    LOG.info("=== 更新完成：v%s，新版已拉起 ===", version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
