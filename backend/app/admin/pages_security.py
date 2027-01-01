"""
运营管理端 · 安全设置（2FA）

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""
from urllib.parse import quote

from fastapi import Form, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    rbac,
    totp,
)
from .core import (
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
)


@admin_app.get("/security", response_class=HTMLResponse)
def security_page(request: Request, saved: str = Query(""), error: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    email = admin["email"]
    secret = totp.get_secret(email)
    role = rbac.role_of(email)
    required = totp.required_by_policy()

    if secret:
        status = (
            '<div class="ok">已启用两步验证（TOTP）。登录时需要额外输入 6 位动态码。</div>'
            '<form method="post" action="/admin/security/disable">'
            '<button class="ghost" type="submit">停用两步验证</button></form>'
        )
    else:
        new_secret = request.query_params.get("secret") or ""
        if new_secret:
            uri = totp.provisioning_uri(new_secret, email)
            status = f"""
<div class="warn">尚未启用。把下面的密钥添加到验证器 App（Google Authenticator / 1Password / 微软验证器），
再用 App 生成的 6 位码确认即可启用。</div>
<form method="post" action="/admin/security/enable">
  <input type="hidden" name="secret" value="{e(new_secret)}">
  <div class="row"><label class="note" style="flex:1">密钥（手动输入）
    <input type="text" value="{e(new_secret)}" readonly style="width:100%;font-family:monospace"></label></div>
  <div class="row"><label class="note" style="flex:1">otpauth URI（可粘到支持 URI 的 App）
    <input type="text" value="{e(uri)}" readonly style="width:100%;font-family:monospace"></label></div>
  <div class="row"><label class="note">App 上的 6 位动态码
    <input type="text" name="code" inputmode="numeric" maxlength="6" required></label>
    <button class="primary" type="submit">确认启用</button></div>
</form>
"""
        else:
            status = (
                '<div class="warn">尚未启用。建议立即绑定，避免密码泄露后被人进后台退款/改价。</div>'
                f'<form method="get" action="/admin/security">'
                f'<input type="hidden" name="secret" value="{e(totp.generate_secret())}">'
                f'<button class="primary" type="submit">生成密钥并开始绑定</button></form>'
            )

    body = f"""
<h1>安全设置</h1><div class="sub">账号：{e(email)} · 角色：{e(rbac.role_label(role))}</div>
{'<div class="ok">已保存</div>' if saved else ''}
{f'<div class="err">{e(error)}</div>' if error else ''}
{'<div class="warn">当前部署要求所有管理员启用两步验证（ADMIN_2FA_REQUIRED=1），未启用前只能停留在本页。</div>' if required else ''}
<div class="card">{status}</div>
<div class="note" style="margin-top:14px">
密钥丢失时在服务器执行 <code>python -m app.totp reset {e(email)}</code> 可清除绑定（需 shells 权限）。
两步验证是「软件令牌」级别：防密码泄露，不防中间人钓鱼；要更强的保障请接 WebAuthn 或企业 SSO。
</div>
"""
    return _page("安全设置", body, admin, "security")


@admin_app.post("/security/enable")
def enable_2fa(request: Request, secret: str = Form(""), code: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    if not totp.verify(secret, code):
        return _redirect("/admin/security?error=" + quote("动态码不正确，请核对手机时间后重试") + f"&secret={quote(secret)}")
    totp.set_secret(admin["email"], secret)
    _audit(admin, "enable_2fa", admin["email"])
    return _redirect("/admin/security?saved=1")


@admin_app.post("/security/disable")
def disable_2fa(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    if totp.required_by_policy():
        return _redirect("/admin/security?error=" + quote("当前部署强制启用 2FA，不能停用"))
    totp.clear_secret(admin["email"])
    _audit(admin, "disable_2fa", admin["email"])
    return _redirect("/admin/security?saved=1")
