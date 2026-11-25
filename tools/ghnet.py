"""GitHub 网络适配层：自动选用可用的代理出口（不再钉 IP）。

背景（2026-11-25 实测，本机）：
- 系统代理始终有出口，但出口落到的 GitHub 边缘节点会随机返回 503/502，
  切换边缘节点即恢复 —— 说明故障在 GitHub 侧边缘，不在本机；
- 实测结论：
    * 系统代理 127.0.0.1:7897  -> /login/device/code 稳定 200
    * 环境代理 127.0.0.1:53020 -> CONNECT 502（非通用出口，不能用）
    * 直连 + hosts 钉 IP       -> 该 IP 后来超时（节点会轮换），不可靠
- 因此策略改为：**优先系统代理**，失败再退回环境代理；不做 DNS 钉 IP。

用法：
    import ghnet
    ghnet.install()        # 打补丁：安装经过探测的 opener
    ghnet.probe()          # 体检：列出每条链路的可用性
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

PROBE_URL = "https://api.github.com/"
PROBE_URL_UPLOADS = "https://uploads.github.com/"  # 302/401/400 都算通
TIMEOUT = 15

_candidates: list[tuple[str, dict | None]] = []


def _reg_proxy() -> str:
    """读 HKCU 的 WinINET 代理设置（Chrome/系统共用）。读不到返回空。"""
    try:
        import winreg

        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        finally:
            key.Close()
        if enabled and server:
            return server if "://" in server else f"http://{server}"
    except Exception:
        pass
    return ""


def _env_proxy() -> str:
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(name, "").strip()
        if value and "127.0.0.1:53020" not in value:  # 这个是 WorkBuddy 内部通道，CONNECT 会 502
            return value
    return ""


def candidates() -> list[tuple[str, dict | None]]:
    """返回 [(说明, ProxyHandler 参数)]，按优先级排列；None 表示直连。"""
    global _candidates
    if _candidates:
        return _candidates
    override = os.environ.get("LIVESCOPE_GH_PROXY", "").strip()
    items: list[tuple[str, dict | None]] = []
    if override:
        items.append((f"指定代理 {override}", {"http": override, "https": override}))
    # 直连优先：实测系统代理 7897 会把 POST 请求体弄坏（建库 500/502），
    # 而直连 api.github.com / uploads.github.com 稳定 200/302。
    items.append(("直连", None))
    sysp = _reg_proxy()
    if sysp:
        items.append((f"系统代理 {sysp}", {"http": sysp, "https": sysp}))
    envp = _env_proxy()
    if envp and envp != sysp:
        items.append((f"环境代理 {envp}", {"http": envp, "https": envp}))
    _candidates = items
    return items


def _opener(proxies: dict | None) -> urllib.request.OpenerDirector:
    handler = urllib.request.ProxyHandler(proxies or {})
    return urllib.request.build_opener(handler)


def _check(proxies: dict | None) -> tuple[bool, str]:
    opener = _opener(proxies)
    for url in (PROBE_URL, PROBE_URL_UPLOADS):
        req = urllib.request.Request(url, headers={"User-Agent": "LiveScope-Net-Probe"})
        try:
            with opener.open(req, timeout=TIMEOUT) as resp:
                if resp.status >= 500:
                    return False, f"{url} -> {resp.status}"
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 400, 401, 403, 404):
                continue
            return False, f"{url} -> HTTP {exc.code}"
        except Exception as exc:
            return False, f"{url} -> {type(exc).__name__}"
    return True, "ok"


def install(prefer: str = "") -> dict | None:
    """探测并按优先级安装 opener；返回被选中的 ProxyHandler 参数。"""
    for label, proxies in candidates():
        if prefer and prefer not in label:
            continue
        ok, detail = _check(proxies)
        if ok:
            urllib.request.install_opener(_opener(proxies))
            print(f"[ghnet] 使用 {label}")
            return proxies
    urllib.request.install_opener(_opener(None))
    print("[ghnet] 所有链路探测失败，回落到直连")
    return None


def probe() -> list[tuple[str, bool, str]]:
    out = []
    for label, proxies in candidates():
        ok, detail = _check(proxies)
        out.append((label, ok, detail))
    return out


if __name__ == "__main__":
    print(json.dumps(
        [{"链路": l, "可用": ok, "详情": d} for l, ok, d in probe()],
        ensure_ascii=False, indent=2))
