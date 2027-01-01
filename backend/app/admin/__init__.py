"""
运营管理端 —— 独立的 Python 服务端渲染后台，和用户端前端（Next.js）完全分开。

【为什么独立做】
用户端是移动端优先的 C 端界面，运营需要的是「表格 + 数字 + 筛选」，
硬塞进同一个 Next.js 应用里既拖慢构建也不好维护。这里用 FastAPI 子应用 +
纯服务端渲染（无 Node 构建、无前端依赖），挂载在 `/admin`，改动只涉及 Python。

【第 17 轮拆分】
原来是 1643 行的单文件，现在按后台页面拆成 `app/admin/` 包：
`core.py`（admin_app、页面骨架、转义/格式化、CSV）、`pages_*.py`（各页面与表单路由）、
本文件（访问守卫中间件 + 挂载）。**URL 与行为未变**，路由表有快照测试守着。

【权限模型（如实说明）】
沿用项目现有的最小实现：邮箱在 `ADMIN_EMAILS` 白名单里即为管理员，角色见 `rbac.py`
（owner / ops / viewer），操作写入 `admin_actions` 审计表。登录凭证复用 `auth.create_token`
的 HMAC 令牌，放在 HttpOnly Cookie 里；表单用 SameSite=Lax + 成功后 303 重定向，
并叠加 `csrf.CsrfMiddleware`（GET 下发 token、写请求校验）。
"""
import html

from .. import auth, csrf, rbac, security_headers, totp
from . import (  # noqa: F401  导入即注册路由（装饰器在模块级执行）
    pages_auth,
    pages_orders,
    pages_overview,
    pages_quota,
    pages_redeem,
    pages_rules,
    pages_security,
    pages_tasks,
    pages_users,
)
from .core import COOKIE_NAME, PAGE_SIZE, admin_app, e  # noqa: F401  # 对外保留这些名字（测试与历史代码在用）


class AdminGuardMiddleware:
    """
    管理端访问守卫（在 CSRF 之前生效，顺序：Sys → 本中间件 → CSRF → 路由）：

    1. 只读角色（viewer）的任何写请求直接 403；
    2. 运营角色（ops）不能退款/删除/封禁/重跑/改用户余额（见 rbac.OWNER_ONLY_MARKERS）；
    3. `ADMIN_2FA_REQUIRED=1` 且管理员未绑定 2FA 时，除「安全设置页 / 退出 / 登录」外全部重定向过去，
       避免一刀切把人锁在门外。

    这里只做**路由前缀级**判断，资源级权限仍需要真正的 RBAC 系统。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path", "/")            # 已剥离 /admin 前缀，形如 /credits/default
        method = scope.get("method", "GET").upper()
        if path in ("/login", "/logout") or path.startswith("/login/"):
            return await self.app(scope, receive, send)

        email = _email_from_scope(scope)
        if not email:
            return await self.app(scope, receive, send)   # 未登录交给各路由自己跳登录页

        role = rbac.role_of(email)
        if method not in ("GET", "HEAD", "OPTIONS") and not rbac.can_write(role, path):
            return await _forbidden(send, f"当前角色（{rbac.role_label(role)}）无权执行该操作")

        if totp.required_by_policy() and not totp.is_enabled(email) and not path.startswith("/security"):
            return await _redirect_to(send, "/admin/security")

        return await self.app(scope, receive, send)

def _email_from_scope(scope) -> str:
    for key, value in scope.get("headers", []):
        if key == b"cookie":
            for part in value.decode("latin-1").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE_NAME:
                    payload = auth.decode_token(v)
                    return (payload or {}).get("email", "")
    return ""

async def _forbidden(send, reason: str) -> None:
    body_html = (
        '<!doctype html><meta charset="utf-8"><body style="background:#0b0f14;color:#f2f5f8;'
        'font-family:system-ui,sans-serif;padding:48px"><h2>权限不足</h2>'
        f'<p style="color:#98a5b3">{html.escape(reason)}</p>'
        '<p><a style="color:#f5c542" href="/admin/dashboard">返回后台首页</a></p></body>'
    ).encode("utf-8")
    await send({"type": "http.response.start", "status": 403,
                "headers": [(b"content-type", b"text/html; charset=utf-8")]})
    await send({"type": "http.response.body", "body": body_html, "more_body": False})

async def _redirect_to(send, location: str) -> None:
    await send({"type": "http.response.start", "status": 303,
                "headers": [(b"location", location.encode("latin-1")), (b"content-length", b"0")]})
    await send({"type": "http.response.body", "body": b"", "more_body": False})

admin_app.add_middleware(AdminGuardMiddleware)

# CSRF：GET 页面下发 token，写请求校验（见 app/csrf.py）。只作用于管理端，不影响用户端 Bearer 鉴权
admin_app.add_middleware(csrf.CsrfMiddleware)

# 安全响应头：后台禁止被 iframe 套页面（点击劫持），零 JS 所以 CSP 可以收紧
admin_app.add_middleware(
    security_headers.SecurityHeadersMiddleware,
    csp=security_headers.ADMIN_CSP,
    frame_options="SAMEORIGIN",
)


def mount(app) -> None:
    """在 main.py 里调用：把运营管理端挂到 /admin"""
    app.mount("/admin", admin_app)
