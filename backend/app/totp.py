"""
运营管理端两步验证（TOTP，RFC 6238）—— 只用标准库实现，不引入第三方依赖。

【为什么需要】
管理端账号之前只有密码：一旦 `ADMIN_EMAILS` 里某个邮箱的密码泄露（复用密码、钓鱼），
别人就能进后台退款、改单价、封禁用户。TOTP 是目前成本最低的有效补救：
管理员用 Google Authenticator / 1Password / 微信小程序「验证器」等扫码或手输密钥，
之后每次登录多填一个 6 位动态码。

【实现要点】
- 密钥 `base32`（16 字节 = 26 个字符，去掉填充），保存在 `app_settings` 的 `admin_totp.<email>`；
- 校验窗口 ±1 个步长（30 秒），容忍时钟漂移不到 1 分钟；
- 校验用 `hmac.compare_digest`，避免时序侧信道；
- `ADMIN_2FA_REQUIRED=1` 时，未绑定 2FA 的管理员登录后只能进入「安全设置」页，
  必须先绑定才能操作其它页面（避免把自己锁在门外）。

【如实说明】
- 这是「软件令牌」级别，不防中间人钓鱼（那要 WebAuthn/硬件密钥）；
- 未做恢复码：密钥丢了需要运维在服务器上执行 `python -m app.totp reset <email>`；
- 密钥以明文存在应用库里，能读数据库的人也能算动态码 —— 真高要求请接企业 SSO。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import sys
import time
from urllib.parse import quote

from . import db

KEY_PREFIX = "admin_totp."
STEP_SECONDS = 30
DIGITS = 6


# ---------------- 密钥与 URI ----------------

def generate_secret() -> str:
    """生成 base32 密钥（16 字节 → 26 个 base32 字符，无填充）"""
    return base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")


def _normalize_secret(secret: str) -> bytes:
    padded = (secret or "").strip().replace(" ", "").upper()
    padded += "=" * (-len(padded) % 8)
    return base64.b32decode(padded, casefold=True)


def provisioning_uri(secret: str, email: str, issuer: str = "VideoOps") -> str:
    """otpauth:// URI：可直接粘进验证器 App，或渲染成二维码"""
    label = quote(f"{issuer}:{email}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


# ---------------- 动态码 ----------------

def code_at(secret: str, timestamp: float | None = None) -> str:
    """算出某一时刻的 6 位动态码（测试与自检用）"""
    key = _normalize_secret(secret)
    counter = int((time.time() if timestamp is None else timestamp) // STEP_SECONDS)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10 ** DIGITS)).zfill(DIGITS)


def verify(secret: str, submitted: str, window: int = 1) -> bool:
    """校验动态码：允许前后各 window 个步长，容忍时钟漂移"""
    candidate = (submitted or "").strip().replace(" ", "")
    if not secret or not candidate.isdigit() or len(candidate) != DIGITS:
        return False
    now = time.time()
    for offset in range(-window, window + 1):
        expected = code_at(secret, now + offset * STEP_SECONDS)
        if hmac.compare_digest(expected, candidate):
            return True
    return False


# ---------------- 存储 ----------------

def get_secret(email: str) -> str:
    if not email:
        return ""
    return db.get_settings(KEY_PREFIX).get(KEY_PREFIX + email.strip().lower(), "")


def is_enabled(email: str) -> bool:
    return bool(get_secret(email))


def set_secret(email: str, secret: str) -> None:
    db.set_setting(KEY_PREFIX + email.strip().lower(), secret)


def clear_secret(email: str) -> None:
    db.delete_setting(KEY_PREFIX + email.strip().lower())


def required_by_policy() -> bool:
    """ADMIN_2FA_REQUIRED=1 时强制所有管理员绑定"""
    return os.environ.get("ADMIN_2FA_REQUIRED", "").strip() in {"1", "true", "True", "yes"}


def _main(argv: list[str]) -> int:
    """运维小工具：查看/重置某管理员的 2FA"""
    if len(argv) < 3 or argv[1] not in {"show", "reset", "verify"}:
        print("用法: python -m app.totp show|reset|verify <email> [code]")
        return 2
    action, email = argv[1], argv[2].strip().lower()
    db.init_db()
    if action == "show":
        secret = get_secret(email)
        print(f"{email}: {'已绑定 ' + secret if secret else '未绑定 2FA'}")
    elif action == "reset":
        clear_secret(email)
        print(f"已清除 {email} 的 2FA，下次登录只需密码（或重新绑定）")
    elif action == "verify":
        code = argv[3] if len(argv) > 3 else ""
        print("通过" if verify(get_secret(email), code) else "不通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
