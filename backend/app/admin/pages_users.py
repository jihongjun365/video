"""
运营管理端 · 用户列表与积分调整

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""

from fastapi import Form, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    db,
)
from .core import (
    PAGE_SIZE,
    _admin_emails,
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
    fmt_time,
)


@admin_app.get("/users", response_class=HTMLResponse)
def users_page(request: Request, q: str = Query(""), page: int = Query(1, ge=1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    offset = (page - 1) * PAGE_SIZE
    rows, total = db.admin_list_users(PAGE_SIZE, offset, q.strip())
    def user_row(u):
        banned = bool(u.get("banned"))
        state = "<span class='pill failed'>已封禁</span>" if banned else "<span class='pill done'>正常</span>"
        act = "unban" if banned else "ban"
        label = "解封" if banned else "封禁"
        confirm = "确认解封该账号？" if banned else "确认封禁该账号？登录与已签发令牌都会失效"
        btn_class = "ghost" if banned else "danger"
        return (
            f"<tr><td>{e(u['email'])}</td><td class='mono'>{e(u['id'])}</td>"
            f"<td>{e(u['credits'])}</td><td>{state}</td><td>{fmt_time(u['created_at'])}</td>"
            f"<td class='actions'>"
            f"<form method='post' action='/admin/users/{e(u['id'])}/credits'>"
            f"<input type='number' name='delta' value='10' step='1'>"
            f"<button class='primary small' type='submit'>增减</button></form>"
            f"<form method='post' action='/admin/users/{e(u['id'])}/credits/set'>"
            f"<input type='number' name='credits' value='{e(u['credits'])}' min='0' step='1' style='width:80px'>"
            f"<button class='ghost small' type='submit'>设为</button></form>"
            f"<form method='post' action='/admin/users/{e(u['id'])}/{act}' "
            f"onsubmit='return confirm(\"{confirm}\")'>"
            f"<button class='{btn_class} small' type='submit'>{label}</button></form>"
            f"</td></tr>"
        )

    body_rows = "".join(user_row(u) for u in rows) or (
        "<tr><td colspan='6' class='note'>没有匹配的用户</td></tr>"
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>用户</h1><div class="sub">共 {total} 个账号，按注册时间倒序</div>
<div class="row"><form class="inline" method="get" action="/admin/users">
<input type="text" name="q" placeholder="按邮箱搜索" value="{e(q)}">
<button type="submit">搜索</button></form>
<a class="export" href="/admin/export/users.csv?q={e(q)}">导出 CSV</a></div>
<table><thead><tr><th>邮箱</th><th>用户ID</th><th>额度</th><th>状态</th><th>注册时间</th><th>操作</th></tr></thead>
<tbody>{body_rows}</tbody></table>
<div class="pager">第 {page}/{pages} 页
{f'<a href="/admin/users?q={e(q)}&page={page-1}">上一页</a>' if page > 1 else ''}
{f'<a href="/admin/users?q={e(q)}&page={page+1}">下一页</a>' if page < pages else ''}</div>
<div class="note">调整额度用于客服补偿（如生成失败补偿）。当前没有独立审计表，操作仅记录在容器日志。</div>
"""
    return _page("用户", body, admin, "users")


@admin_app.post("/users/{user_id}/credits")
def adjust_credits(request: Request, user_id: str, delta: int = Form(0), note: str = Form("")):
    """人工补/扣额度。每个写操作都必须重新校验管理员身份，不能只靠页面隐藏按钮。"""
    if not _current_admin(request):
        return _redirect("/admin/login")
    delta = max(-100000, min(100000, int(delta)))
    updated = db.admin_adjust_credits(user_id, delta)
    print(
        f"[admin] 调整额度 by={_current_admin(request)['email']} user={user_id} delta={delta} "
        f"note={note!r} -> {updated['credits'] if updated else 'not-found'}",
        flush=True,
    )
    return _redirect("/admin/users")


@admin_app.post("/users/{user_id}/credits/set")
def set_user_credits(request: Request, user_id: str, credits: int = Form(0), note: str = Form("")):
    """把用户余额直接设置为指定值（运营发放/纠正用），区别于相对增减"""
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    before = db.get_user_by_id(user_id)
    updated = db.admin_set_credits(user_id, max(0, int(credits)))
    if updated:
        _audit(admin, "set_credits", user_id,
               f"{updated['email']} {before['credits'] if before else '?'} -> {updated['credits']} {note}".strip())
    return _redirect("/admin/users")


@admin_app.post("/users/{user_id}/ban")
def ban_user(request: Request, user_id: str):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    target = db.get_user_by_id(user_id)
    if target and target["email"] in _admin_emails():
        print(f"[admin] 拒绝封禁管理员账号 {target['email']}", flush=True)
        return _redirect("/admin/users")
    updated = db.set_user_banned(user_id, True)
    if updated:
        _audit(admin, "ban_user", user_id, updated["email"])
    return _redirect("/admin/users")


@admin_app.post("/users/{user_id}/unban")
def unban_user(request: Request, user_id: str):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    updated = db.set_user_banned(user_id, False)
    if updated:
        _audit(admin, "unban_user", user_id, updated["email"])
    return _redirect("/admin/users")
