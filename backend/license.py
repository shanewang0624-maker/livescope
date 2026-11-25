"""商业授权模块（Ed25519 非对称签名，离线可用）。

安全模型
────────────────────────────────────────────────────────────
- 客户端只硬编码 **公钥**（backend/license_pubkey.py）。公钥能验签、不能签发，
  所以即使被逆向拿走，也无法伪造授权码。
- 私钥只存在于发行方本机（tools/keygen.py 使用），永不进入仓库与发布包。
- 零服务器成本、断网可用、不可伪造。这也是为什么不用 HMAC：
  HMAC 是对称密钥，打进客户端等于把印钞机一起发出去。

授权码格式
────────────────────────────────────────────────────────────
    base64url(canonical_json_payload) + "." + base64url(ed25519_signature)

payload（规范化规则：键排序、无空格、UTF-8）：
    {
      "v": 1,
      "machine_id": "BB9B-BE91-AFFB-536E",
      "plan": "pro" | "trial" | "lifetime",
      "issued_to": "客户备注",
      "issued_at": "2026-11-25T00:00:00Z",
      "expire_at": "2027-11-25T23:59:59Z" | null,
      "key_id": "livescope-ed25519-v1"
    }

校验规则
────────────────────────────────────────────────────────────
1. 签名必须合法（Ed25519 verify）
2. machine_id 必须与本机硬件指纹完全一致
3. expire_at 未过期；同时做系统时间回拨检测
   （记录上次合法运行时刻，当前时间明显早于它则判定可疑）
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from license_pubkey import PUBLIC_KEY_B64

# 允许的时间回拨容差（秒）。超过则认为是人为改表。
CLOCK_ROLLBACK_TOLERANCE = 3600


# ── 硬件指纹 ──────────────────────────────────────────────────────────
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
    """硬件指纹：MachineGuid + CPU 架构 + 网卡 MAC + 主机名，取 SHA256 前 16 位。

    稳定性考量：
    - MachineGuid 绑定系统安装，最稳；
    - uuid.getnode() 取 MAC 可能因虚拟网卡变化，故排在末尾且仅作干扰项；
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


# ── 编解码 ────────────────────────────────────────────────────────────
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def canonical_payload(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


# ── 结果对象 ──────────────────────────────────────────────────────────
@dataclass
class LicenseStatus:
    valid: bool
    plan: str
    machine_code: str
    reason: str = ""
    issued_to: str = ""
    expire_at: str | None = None
    days_left: int | None = None
    dev_mode: bool = False
    clock_warning: str = ""
    source: str = ""

    def as_dict(self) -> dict:
        return {
            "valid": self.valid,
            "plan": self.plan,
            "machine_code": self.machine_code,
            "reason": self.reason,
            "issued_to": self.issued_to,
            "expire_at": self.expire_at,
            "days_left": self.days_left,
            "dev_mode": self.dev_mode,
            "clock_warning": self.clock_warning,
            "source": self.source,
        }


# ── 路径 ──────────────────────────────────────────────────────────────
def _root() -> Path:
    from paths import DataPaths  # 延迟导入，避免测试强依赖

    return DataPaths.resolve().root


def default_license_path() -> Path:
    return _root() / "license.key"


def state_path() -> Path:
    return _root() / "license.state.json"


# ── 验签 ──────────────────────────────────────────────────────────────
def verify_signature(payload_bytes: bytes, signature: bytes) -> bool:
    """Ed25519 验签。公钥内置，签名必须由发行方私钥生成。"""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:  # pragma: no cover
        return False

    try:
        public_key = Ed25519PublicKey.from_public_bytes(_b64d(PUBLIC_KEY_B64))
        public_key.verify(signature, payload_bytes)
        return True
    except (InvalidSignature, ValueError):
        return False


def parse_token(token: str) -> tuple[dict, bytes, bytes]:
    """拆解并验签，返回 (payload, payload_bytes, signature)。签名无效时抛 ValueError。"""
    raw = token.strip()
    if raw.startswith("{"):
        # 兼容 JSON 包裹：{"token": "..."}
        try:
            raw = str(json.loads(raw).get("token", "")).strip()
        except json.JSONDecodeError as exc:
            raise ValueError("授权文件内容损坏") from exc

    if raw.count(".") != 1:
        raise ValueError("授权码格式不正确（应为 payload.signature）")

    body_b64, sig_b64 = raw.split(".")
    try:
        payload_bytes = _b64d(body_b64)
        signature = _b64d(sig_b64)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("授权码无法解析") from exc

    if not isinstance(payload, dict):
        raise ValueError("授权码内容非法")

    if not verify_signature(payload_bytes, signature):
        raise ValueError("授权码签名无效（可能被篡改，或不是本产品签发的）")

    return payload, payload_bytes, signature


# ── 时间回拨防护 ──────────────────────────────────────────────────────
_state_lock = threading.Lock()


def _read_state() -> dict:
    path = state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(data: dict) -> None:
    try:
        path = state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _check_clock(now_ts: float) -> str:
    """返回非空的告警文案表示检测到时间回拨。同时把 last_seen 往前推。"""
    with _state_lock:
        state = _read_state()
        last_seen = float(state.get("last_seen_ts") or 0)
        warning = ""
        if last_seen and now_ts < last_seen - CLOCK_ROLLBACK_TOLERANCE:
            back = int(last_seen - now_ts)
            span = f"{max(1, round(back / 3600))} 小时" if back >= 3600 else f"{max(1, round(back / 60))} 分钟"
            warning = f"系统时间早于上次运行时间约 {span}，请校准系统时间"
        if now_ts > last_seen:
            state["last_seen_ts"] = now_ts
            state["last_seen_iso"] = datetime.fromtimestamp(now_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            _write_state(state)
        return warning


# ── 核心校验 ──────────────────────────────────────────────────────────
def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def dev_mode_enabled() -> bool:
    return os.environ.get("LIVESCOPE_DEV", "") == "1"


def verify_license(key_path: Path | None = None, *, dev_mode: bool | None = None) -> LicenseStatus:
    """校验授权文件。任何异常都降级为「无效 + 原因」，绝不抛出。"""
    code = hardware_fingerprint()
    now = datetime.now(timezone.utc)
    clock_warning = _check_clock(time.time())

    if dev_mode is None:
        dev_mode = dev_mode_enabled()

    if dev_mode:
        return LicenseStatus(
            valid=True,
            plan="dev",
            machine_code=code,
            reason="开发模式放行（LIVESCOPE_DEV=1）",
            dev_mode=True,
            clock_warning=clock_warning,
            source="dev",
        )

    path = key_path or default_license_path()
    if not path.is_file():
        return LicenseStatus(
            valid=False,
            plan="none",
            machine_code=code,
            reason="尚未激活：未找到授权文件",
            clock_warning=clock_warning,
            source="missing",
        )

    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return LicenseStatus(False, "none", code, "授权文件无法读取", clock_warning=clock_warning)

    try:
        payload, _, _ = parse_token(token)
    except ValueError as exc:
        return LicenseStatus(False, "none", code, str(exc), clock_warning=clock_warning, source="invalid")

    bound = str(payload.get("machine_id", "")).strip().upper()
    if bound != code:
        return LicenseStatus(
            valid=False,
            plan="none",
            machine_code=code,
            reason="该授权码绑定的是另一台设备",
            issued_to=str(payload.get("issued_to", "")),
            source="wrong_machine",
        )

    expire_at = payload.get("expire_at")
    days_left: int | None = None
    if expire_at:
        deadline = _parse_iso(str(expire_at))
        if deadline is None:
            return LicenseStatus(False, "none", code, "授权到期时间格式非法", source="invalid")
        if now > deadline:
            return LicenseStatus(
                valid=False,
                plan=str(payload.get("plan", "pro")),
                machine_code=code,
                reason=f"授权已于 {expire_at[:10]} 到期",
                issued_to=str(payload.get("issued_to", "")),
                expire_at=expire_at,
                days_left=0,
                source="expired",
            )
        days_left = max(0, (deadline - now).days)

    return LicenseStatus(
        valid=True,
        plan=str(payload.get("plan", "pro")),
        machine_code=code,
        reason="",
        issued_to=str(payload.get("issued_to", "")),
        expire_at=str(expire_at) if expire_at else None,
        days_left=days_left,
        clock_warning=clock_warning,
        source="file",
    )


def activate(token: str, key_path: Path | None = None) -> LicenseStatus:
    """写入并即时校验新授权码。只有校验通过才会落盘（避免把坏码写进去）。"""
    code = hardware_fingerprint()
    try:
        payload, payload_bytes, signature = parse_token(token)
    except ValueError as exc:
        return LicenseStatus(False, "none", code, str(exc), source="invalid")

    bound = str(payload.get("machine_id", "")).strip().upper()
    if bound != code:
        return LicenseStatus(
            valid=False,
            plan="none",
            machine_code=code,
            reason=f"此授权码绑定的机器码与本机不匹配（绑定 {bound}），请核对后重新获取",
            issued_to=str(payload.get("issued_to", "")),
            source="wrong_machine",
        )

    expire_at = payload.get("expire_at")
    if expire_at:
        deadline = _parse_iso(str(expire_at))
        if deadline is None:
            return LicenseStatus(False, "none", code, "授权到期时间格式非法", source="invalid")
        if datetime.now(timezone.utc) > deadline:
            return LicenseStatus(
                valid=False,
                plan=str(payload.get("plan", "pro")),
                machine_code=code,
                reason=f"该授权码已于 {expire_at[:10]} 到期，请续期后重新激活",
                expire_at=str(expire_at),
                days_left=0,
                source="expired",
            )

    path = key_path or default_license_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 规范化后写回：payload 重新序列化，签名原样保留，保证下次读取可复现
        normalized = canonical_payload(payload)
        path.write_text(f"{_b64e(normalized)}.{_b64e(signature)}", encoding="utf-8")
    except OSError as exc:
        return LicenseStatus(False, "none", code, f"授权文件写入失败：{exc}", source="io_error")

    return verify_license(path, dev_mode=False)


def deactivate(key_path: Path | None = None) -> bool:
    path = key_path or default_license_path()
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False
