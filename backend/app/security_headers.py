"""
安全响应头（点击劫持 / MIME 嗅探 / Referrer 泄露 / 内联资源限制）。

【为什么需要】
之前管理端和 API 都没发任何安全头：后台页面可以被任意站点 `<iframe>` 套住做点击劫持，
浏览器也可能把 JSON 当 HTML 猜着执行。这里统一补上：

- `X-Frame-Options: SAMEORIGIN`（后台与 API 同款）+ CSP `frame-ancestors 'self'`
  —— 只允许同源页面嵌入，跨站 iframe 一律拒绝（点击劫持的真实场景就是跨站）；
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- `Content-Security-Policy`：
  * 运营后台是**纯服务端渲染、零 JS**，所以可以下狠手：`default-src 'none'`，
    只放行内联样式（页面里的 `<style>` 和 style 属性）与 `form-action 'self'`；
  * API / 成片静态文件不需要加载任何资源，同样 `default-src 'none'`。

【如实说明】
CSP 只作用于后端直出（`/admin/*`、`/api/*`、`/storage/*`）。用户端 Next.js 页面需要
inline/eval 才能跑（框架要求），那边只在 next.config.js 里加了 XFO / nosniff / Referrer-Policy，
没有硬上 CSP —— 上错了会把前端整体打挂，属于已知取舍。
"""
from __future__ import annotations

ADMIN_CSP = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "form-action 'self'; "
    "base-uri 'none'; "
    "frame-ancestors 'self'"
)

API_CSP = "default-src 'none'; frame-ancestors 'self'; base-uri 'none'"


def _headers_for(csp: str, frame_options: str) -> list[tuple[bytes, bytes]]:
    return [
        (b"content-security-policy", csp.encode("latin-1")),
        (b"x-frame-options", frame_options.encode("latin-1")),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
    ]


class SecurityHeadersMiddleware:
    """给流经该应用的响应补安全头（不覆盖已有同名头）"""

    def __init__(self, app, csp: str = API_CSP, frame_options: str = "SAMEORIGIN"):
        self.app = app
        self.extra = _headers_for(csp, frame_options)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {name.lower() for name, _ in headers}
                for name, value in self.extra:
                    if name not in existing:
                        headers.append((name, value))
                message = {**message, "headers": headers}
            await send(message)

        return await self.app(scope, receive, send_wrapper)
