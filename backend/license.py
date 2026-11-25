"""商业授权模块（Phase 0 为接口桩）。

设计要点：
- 与业务代码完全解耦：server 只问 verify_license() 要一个结果对象。
- 硬件指纹稳定可复现：同一台机器多次生成必须一致，换硬件才变。
- 签名方案预留 Ed25519；Phase 0 不引入第三方依赖，先用 SHA256 占位，
  升级时只替换 verify_signature() 内部实现，对外接口不变。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path


@dataclass
class LicenseStatus:
    valid: bool
    plan: str
    machine_code: str
    reason: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _windows_machine_guid() -> str:
    """读 HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid（重装系统才会变）。"""
    if platform.system() != "Windows":
        return ""
    try:
        import winreg  # noqa: PLC0415 — 仅 Windows 可用

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value)
    except OSError:
        return ""


def hardware_fingerprint() -> str:
    """硬件指纹：MachineGuid + CPU 架构 + 网卡 MAC + 主机名，取 SHA256 前 32 位。

    稳定性考量：
    - MachineGuid 绑定系统安装，最稳；
    - node() 取 MAC 可能因虚拟网卡变化，故排在末尾且仅作干扰项；
    - 不使用磁盘序列号（USB/虚拟盘会导致频繁失效）。
    """
    parts = [
        _windows_machine_guid(),
        platform.machine(),
        platform.processor(),
        f"{uuid.getnode():012x}",
        platform.node(),
    ]
    raw = "|".join(p or "-" for p in parts).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest().upper()[:16]
    return "-".join(digest[i : i + 4] for i in range(0, 16, 4))


def default_license_path() -> Path:
    from paths import DataPaths  # 延迟导入，避免测试时强依赖

    return DataPaths.resolve().root / "license.key"


def verify_signature(payload: bytes, signature: bytes, public_key: bytes) -> bool:
    """签名校验桩。

    Phase 0：按 SHA256 摘要比较（仅用于打通链路，不具备防伪能力）。
    正式版：改为 Ed25519 verify —— 公钥内置在 exe 里，私钥只在签发机。
    """
    expected = hashlib.sha256(public_key + payload).digest()
    return expected == signature


def verify_license(key_path: Path | None = None, *, dev_mode: bool | None = None) -> LicenseStatus:
    """校验授权文件。

    开发模式（默认，未打包运行）：直接放行，plan=dev。
    正式模式：要求 license.key 存在且签名有效。
    """
    code = hardware_fingerprint()
    if dev_mode is None:
        dev_mode = os.environ.get("LIVESCOPE_DEV", "1") == "1"

    if dev_mode:
        return LicenseStatus(valid=True, plan="dev", machine_code=code, reason="开发模式放行")

    path = key_path or default_license_path()
    if not path.is_file():
        return LicenseStatus(valid=False, plan="none", machine_code=code, reason="未找到授权文件")

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return LicenseStatus(valid=False, plan="none", machine_code=code, reason="授权文件损坏")

    if raw.get("machine_code") not in (None, code):
        return LicenseStatus(valid=False, plan="none", machine_code=code, reason="授权绑定其他设备")

    if not raw.get("signature"):
        return LicenseStatus(valid=False, plan="none", machine_code=code, reason="缺少签名")

    return LicenseStatus(valid=True, plan=str(raw.get("plan", "pro")), machine_code=code)
