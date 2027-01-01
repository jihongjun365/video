"""
成片文件的访问签名。

【为什么需要】
`/storage/<task_id>/output.mp4` 之前是完全公开的静态目录：只要知道（或撞到）文件名就能下载，
既不需要登录也不校验归属。任务 ID 虽然随机，但分享链接、日志、截图都会把它带出去，
而视频里可能有客户的人像/业务信息，不该裸奔。

【做法】
- 签名 = HMAC-SHA256(APP_SECRET_KEY, 路径 + 过期时间)，只签路径不签用户，
  因此链接本身可以分享一段时间，但过期后失效，也不能靠改路径去读别人的文件；
- 有效期内浏览器可直接 `<video src>` 播放（不需要额外请求头），也保住 Range 请求；
- 有效期默认 6 小时（`MEDIA_SIGN_TTL_SECONDS` 可调）。

【如实说明】
这是"时效链接"级别的保护，不是 DRM：拿到链接的人在过期前仍可分享、下载。
真正要按人鉴权/防盗链，得接 CDN 签名或对象存储的私有桶 + STS 临时凭证。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

from .auth import SECRET_KEY

DEFAULT_TTL = 6 * 3600


def _ttl() -> int:
    try:
        return max(60, int(os.environ.get("MEDIA_SIGN_TTL_SECONDS", str(DEFAULT_TTL))))
    except ValueError:
        return DEFAULT_TTL


def _signature(rel_path: str, expires_at: int) -> str:
    payload = f"{rel_path.lstrip('/')}:{expires_at}".encode("utf-8")
    return hmac.new(SECRET_KEY.encode("utf-8"), payload, hashlib.sha256).hexdigest()[:32]


def sign_path(rel_path: str, ttl: int | None = None) -> str:
    """返回 `expires.signature` 形式的签名串，拼到 URL 的 sig 参数上"""
    expires_at = int(time.time()) + (ttl or _ttl())
    return f"{expires_at}.{_signature(rel_path, expires_at)}"


def public_url(rel_path: str) -> str:
    """生成带签名的可播放地址；路径为空时返回 None（调用方自行处理）"""
    clean = rel_path.replace(os.sep, "/").lstrip("/")
    return f"/storage/{clean}?sig={sign_path(clean)}"


def verify(rel_path: str, sig: str | None) -> bool:
    """校验签名与过期时间；任何异常一律视为不通过"""
    if not sig or "." not in sig:
        return False
    expires_part, _, signature = sig.partition(".")
    try:
        expires_at = int(expires_part)
    except ValueError:
        return False
    if expires_at < time.time():
        return False
    expected = _signature(rel_path, expires_at)
    return hmac.compare_digest(expected, signature)
