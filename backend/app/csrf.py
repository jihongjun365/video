"""
运营管理端的 CSRF 防护（双提交 Cookie + 表单隐藏字段）。

【为什么需要】
`/admin/*` 的所有写操作都是普通 HTML 表单 POST，靠 `SameSite=Lax` Cookie 只能挡住
跨站表单提交的一部分场景，挡不住同站点的 XSS/子域伪造，也没法解释给安全评审听。
这里补一层标准做法：

1. 任意 GET 页面响应时，若没有 `admin_csrf` Cookie 就下发一个随机 token；
2. 页面里每个 `<form method="post">` 自动注入 `<input type="hidden" name="csrf" value="...">`；
3. 所有写请求必须让「表单里的 token」与「Cookie 里的 token」一致，否则 403。

【中间件放在哪】
只挂在运营管理端子应用（`admin_console.admin_app`）上，不影响用户端 `/api/*`
（那边是 Bearer Token 鉴权，本来就不吃 Cookie，天然免疫 CSRF）。

【如实说明】
- token 与登录态绑定在同一个浏览器，攻击者站点读不到 Cookie 也读不到页面，所以能挡住伪造提交；
- 但仍然**不做**点击劫持防护（X-Frame-Options 未加），也不替代 RBAC —— 后台若要公网暴露，
  建议再加反向代理的 IP 白名单 / mTLS。
"""
from __future__ import annotations

import contextvars
import hmac
import re
import secrets
from urllib.parse import parse_qs

COOKIE_NAME = "admin_csrf"
FORM_FIELD = "csrf"
HEADER_NAME = "x-csrf-token"

# 每个请求解析出来的当前 token（由中间件写入，模板渲染时读取）
_current_token: contextvars.ContextVar[str] = contextvars.ContextVar("csrf_token", default="")

_FORM_RE = re.compile(r"(<form\b[^>]*method=[\"']post[\"'][^>]*>)", re.IGNORECASE)
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def current_token() -> str:
    return _current_token.get()


def inject_forms(html: str) -> str:
    """给页面里所有 POST 表单塞隐藏 token 字段（集中处理，不用改 30 多个表单）"""
    token = current_token()
    if not token:
        return html
    hidden = f'<input type="hidden" name="{FORM_FIELD}" value="{token}">'
    return _FORM_RE.sub(lambda m: m.group(1) + hidden, html)


# ---------------- 中间件 ----------------

def _cookie_value(scope, name: str) -> str:
    for key, value in scope.get("headers", []):
        if key == b"cookie":
            for part in value.decode("latin-1").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
    return ""


def _header_value(scope, name: str) -> str:
    for key, value in scope.get("headers", []):
        if key == name.encode("latin-1"):
            return value.decode("latin-1")
    return ""


async def _read_body(receive) -> bytes:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            break
    return b"".join(chunks)


def _submitted_token(scope, body: bytes) -> str:
    """token 可以放在表单字段 csrf 里，也可以放在 X-CSRF-Token 头里"""
    header = _header_value(scope, HEADER_NAME)
    if header:
        return header
    content_type = _header_value(scope, "content-type")
    if body and ("application/x-www-form-urlencoded" in content_type or not content_type):
        try:
            values = parse_qs(body.decode("utf-8", "replace"))
        except Exception:
            return ""
        return (values.get(FORM_FIELD) or [""])[0]
    return ""


class CsrfMiddleware:
    """ASGI 中间件：GET 下发 token，写请求校验 token"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        cookie_token = _cookie_value(scope, COOKIE_NAME)
        issue_new = not cookie_token
        token = cookie_token or secrets.token_urlsafe(32)
        reset_token = _current_token.set(token)

        async def send_wrapper(message):
            if issue_new and message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((
                    b"set-cookie",
                    f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax".encode("latin-1"),
                ))
                message = {**message, "headers": headers}
            await send(message)

        try:
            if scope.get("method", "GET").upper() in _SAFE_METHODS:
                return await self.app(scope, receive, send_wrapper)

            body = await _read_body(receive)
            submitted = _submitted_token(scope, body)
            if not cookie_token or not submitted or not hmac.compare_digest(submitted, cookie_token):
                return await self._reject(send_wrapper)

            replayed = False

            async def replay():
                nonlocal replayed
                if replayed:
                    return {"type": "http.disconnect"}
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}

            return await self.app(scope, replay, send_wrapper)
        finally:
            _current_token.reset(reset_token)

    async def _reject(self, send):
        html = (
            '<!doctype html><meta charset="utf-8"><body style="background:#0b0f14;color:#f2f5f8;'
            'font-family:system-ui,sans-serif;padding:48px">'
            "<h2>表单已过期或校验失败（CSRF）</h2>"
            '<p style="color:#98a5b3">请回到后台页面刷新后重新提交；若反复出现，请清空本站 Cookie 再登录。</p>'
            '<p><a style="color:#f5c542" href="/admin/dashboard">返回后台首页</a></p></body>'
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"text/html; charset=utf-8")],
        })
        await send({"type": "http.response.body", "body": html, "more_body": False})
