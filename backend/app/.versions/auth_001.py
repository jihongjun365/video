"""
轻量身份认证 —— 密码哈希(PBKDF2) + 自定义HMAC签名令牌，不引入额外的第三方认证框架，
符合"不需要太复杂"的MVP定位。全部用Python标准库实现(hashlib/hmac/secrets/base64)，
不依赖 passlib/PyJWT 等第三方包，减少部署时的依赖安装负担。

【如实说明】
令牌没有做"吊销"机制（比如用户改密码后旧令牌依然有效直到过期），
这是MVP简化；正式商业化产品如果需要强制登出/吊销能力，需要加一张
令牌黑名单表或者换成更完整的会话管理方案。
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

SECRET_KEY = os.environ.get("APP_SECRET_KEY", "dev-only-insecure-secret-change-me-in-production")
TOKEN_TTL_SECONDS = 7 * 24 * 3600  # 令牌有效期7天


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, digest_hex = stored_hash.split("$")
    except ValueError:
        return False
    expected = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return hmac.compare_digest(expected.hex(), digest_hex)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    padding = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + padding)


def create_token(user_id: str, email: str) -> str:
    payload = {"user_id": user_id, "email": email, "exp": time.time() + TOKEN_TTL_SECONDS}
    payload_bytes = json.dumps(payload).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signature = hmac.new(SECRET_KEY.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    signature_b64 = _b64url_encode(signature)
    return f"{payload_b64}.{signature_b64}"


def decode_token(token: str) -> dict | None:
    """校验签名和过期时间，合法则返回payload，否则返回None（调用方应视为未登录）"""
    try:
        payload_b64, signature_b64 = token.split(".")
    except ValueError:
        return None

    expected_signature = hmac.new(SECRET_KEY.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    expected_signature_b64 = _b64url_encode(expected_signature)
    if not hmac.compare_digest(expected_signature_b64, signature_b64):
        return None

    try:
        payload = json.loads(_b64url_decode(payload_b64))
    except Exception:
        return None

    if payload.get("exp", 0) < time.time():
        return None
    return payload
