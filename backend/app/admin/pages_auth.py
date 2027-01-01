"""
运营管理端 · 登录 / 登出

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""

from fastapi import Form, Request
from fastapi.responses import HTMLResponse

from .. import (
    auth,
    db,
    security,
    totp,
)
from .core import (
    COOKIE_NAME,
    _admin_emails,
    _current_admin,
    _login_page,
    _redirect,
    admin_app,
)


@admin_app.get("/", response_class=HTMLResponse)
def index(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    return _redirect("/admin/dashboard")


@admin_app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if _current_admin(request):
        return _redirect("/admin/dashboard")
    return _login_page()


@admin_app.post("/login")
def login_submit(request: Request, email: str = Form(""), password: str = Form(""),
                 totp_code: str = Form("")):
    email = email.strip().lower()
    limit_key = f"admin:{email}|{security.client_key(request, 'login')}"
    retry_after = security.login_limiter.retry_after(limit_key)
    if retry_after:
        return _login_page(f"登录失败次数过多，请 {retry_after} 秒后再试", email)
    user = db.get_user_by_email(email)
    if not user or not auth.verify_password(password, user["password_hash"]):
        security.login_limiter.record_failure(limit_key)
        return _login_page("邮箱或密码不正确", email)
    if db.is_user_banned(user):
        return _login_page("该账号已被封禁，无法登录", email)
    if email not in _admin_emails():
        return _login_page("该账号不是管理员（邮箱不在 ADMIN_EMAILS 白名单中）", email)

    # 两步验证：绑定过 TOTP 的账号必须再填 6 位动态码（ADMIN_2FA_REQUIRED 可通过策略强制）
    secret = totp.get_secret(email)
    if secret:
        if not totp_code.strip():
            return _login_page("请输入验证器 App 里的 6 位动态码", email, need_totp=True)
        if not totp.verify(secret, totp_code):
            security.login_limiter.record_failure(limit_key)
            return _login_page("动态码不正确或已过期，请重新输入", email, need_totp=True)

    security.login_limiter.reset(limit_key)
    token = auth.create_token(user["id"], user["email"])
    resp = _redirect("/admin/dashboard")
    forwarded = request.headers.get("x-forwarded-proto", request.url.scheme)
    resp.set_cookie(
        COOKIE_NAME, token, httponly=True, samesite="lax",
        secure=(forwarded == "https"), max_age=auth.TOKEN_TTL_SECONDS, path="/",
    )
    return resp


@admin_app.post("/logout")
def logout():
    resp = _redirect("/admin/login")
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp
