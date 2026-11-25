"""GitHub OAuth 设备码登录（钉可用节点 + 5xx 重试），成功后落地 token 供发布脚本使用。

用法：
    python tools/gh_device_login.py            # 打印设备码并轮询，成功后写 .gh_token
    python tools/gh_device_login.py --status    # 查看是否已有可用 token

相比 `gh auth login --web` 的改进：
- 走 ghnet 的钉 IP + 直连，绕开会返回 503 的 GitHub 边缘节点；
- 轮询遇到 5xx / 网络抖动继续重试，不会一次瞬时错误就整体失败；
- token 只写入本地文件与 gh 凭据，不打印到终端。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ghnet  # noqa: E402

CLIENT_ID = "178c6fc778ccc68e1d6a"  # GitHub CLI 官方 client_id
SCOPES = "repo"
DEVICE_CODE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / ".gh_token"


def _post(url: str, data: dict, timeout: int = 25) -> tuple[int, dict]:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Accept": "application/json",
                 "Content-Type": "application/x-www-form-urlencoded",
                 "User-Agent": "LiveScope-Release-Bot"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw or "{}")
        except json.JSONDecodeError:
            return exc.code, {"raw": raw[:200]}
    except Exception as exc:
        return 0, {"error": "network", "detail": str(exc)}


def masked(token: str) -> str:
    return f"{token[:4]}…{token[-4:]}（{len(token)} 位）" if len(token) > 12 else "(短)"


def probe_token(token: str) -> str | None:
    """校验 token 并返回账号名。"""
    req = urllib.request.Request(
        "https://api.github.com/user",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "User-Agent": "LiveScope-Release-Bot"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode()).get("login")
    except Exception:
        return None


def main() -> int:
    ghnet.install()

    if "--status" in sys.argv:
        if TOKEN_FILE.is_file():
            token = TOKEN_FILE.read_text(encoding="utf-8").strip()
            login = probe_token(token) if token else None
            print(f"token 存在：{masked(token)} / 账号：{login or '校验失败'}")
            return 0 if login else 1
        print("无 token 文件")
        return 1

    # 已有可用 token 就不再走授权
    if TOKEN_FILE.is_file():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        login = probe_token(token) if token else None
        if login:
            print(f"已有可用 token：{masked(token)} / 账号：{login}")
            return 0

    status, info = 0, {}
    for attempt_no in range(1, 9):
        status, info = _post(DEVICE_CODE_URL, {"client_id": CLIENT_ID, "scope": SCOPES})
        if status == 200 and "device_code" in info:
            break
        print(f"  申请设备码第 {attempt_no} 次失败（HTTP {status}），3s 后重试…", flush=True)
        time.sleep(3)
    if status != 200 or "device_code" not in info:
        print(f"申请设备码失败：HTTP {status} {str(info)[:200]}")
        return 1

    device_code = info["device_code"]
    user_code = info["user_code"]
    verify = info.get("verification_uri", "https://github.com/login/device")
    interval = max(5, int(info.get("interval", 5)))
    expires = int(info.get("expires_in", 900))

    print("=" * 56)
    print(f"  ONE_TIME_CODE {user_code}")
    print(f"  VERIFY_URL    {verify}")
    print(f"  EXPIRES_IN    {expires // 60} 分钟")
    print("=" * 56, flush=True)

    deadline = time.time() + expires
    attempt = 0
    while time.time() < deadline:
        time.sleep(interval)
        attempt += 1
        status, info = _post(TOKEN_URL, {
            "client_id": CLIENT_ID,
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        })

        if status == 200 and info.get("access_token"):
            token = info["access_token"]
            TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
            try:
                os.chmod(TOKEN_FILE, 0o600)
            except OSError:
                pass
            # 顺带写入 gh 凭据，方便后续 gh 命令
            try:
                proc = subprocess.run(["gh", "auth", "login", "--hostname", "github.com", "--with-token"],
                                      input=token, capture_output=True, text=True, timeout=30)
                if proc.returncode == 0:
                    subprocess.run(["gh", "config", "set", "git_protocol", "https"],
                                   capture_output=True, text=True, timeout=15)
            except Exception:
                pass
            login = probe_token(token) or "(未取到)"
            print(f"授权成功（第 {attempt} 次轮询）")
            print(f"  账号  {login}")
            print(f"  token {masked(token)}  已写入 {TOKEN_FILE.name}")
            return 0

        err = str(info.get("error", ""))
        if err == "authorization_pending":
            if attempt % 6 == 0:
                print(f"  …等待授权（第 {attempt} 次轮询，剩 {(deadline - time.time()) / 60:.0f} 分钟）", flush=True)
            continue
        if err == "slow_down":
            interval += 5
            continue
        if err == "expired_token":
            print("设备码已过期，请重新运行。")
            return 2
        if err == "access_denied":
            print("授权被拒绝。")
            return 3
        print(f"  轮询 {attempt} 次遇到临时错误（HTTP {status} / {err or 'unknown'}），继续…", flush=True)

    print("等待超时，请重新运行。")
    return 4


if __name__ == "__main__":
    raise SystemExit(main())
