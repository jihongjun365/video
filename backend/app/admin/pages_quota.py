"""
运营管理端 · 并发配额

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""

from fastapi import Form, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    db,
    quota_rules,
)
from .core import (
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
)


@admin_app.get("/quota", response_class=HTMLResponse)
def quota_page(request: Request, saved: str = Query(""), email: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    rules = quota_rules.get_rules()
    saved_note = '<div class="ok">已保存，下一次提交生成立即生效</div>' if saved else ""

    package_rows = "".join(
        f"<tr><td class='mono'>{e(pkg_id)}</td><td>{e(name)}</td>"
        f"<td class='mono'>{e(rules['by_package'].get(pkg_id, '—'))}</td>"
        f"<td><form class='inline' method='post' action='/admin/quota/package'>"
        f"<input type='hidden' name='package_id' value='{e(pkg_id)}'>"
        f"<input type='number' name='limit' min='1' max='200' placeholder='条数' style='width:90px'>"
        f"<button class='ghost' type='submit'>设置</button></form>"
        f"<form class='inline' method='post' action='/admin/quota/package/clear'>"
        f"<input type='hidden' name='package_id' value='{e(pkg_id)}'>"
        f"<button class='ghost' type='submit'>清除</button></form></td></tr>"
        for pkg_id, name in _package_options()
    ) or "<tr><td colspan='4' class='note'>没有可用套餐</td></tr>"

    user_rows = ""
    for user_id, limit in rules["by_user"].items():
        profile = db.get_user_by_id(user_id) or {}
        user_rows += (
            f"<tr><td class='mono'>{e(user_id)}</td><td>{e(profile.get('email') or '（已删除）')}</td>"
            f"<td class='mono'>{e(limit)}</td>"
            f"<td><form class='inline' method='post' action='/admin/quota/user/clear'>"
            f"<input type='hidden' name='user_id' value='{e(user_id)}'>"
            f"<button class='ghost' type='submit'>清除</button></form></td></tr>"
        )
    user_rows = user_rows or "<tr><td colspan='4' class='note'>还没有针对单个账号的特许配额</td></tr>"

    resolved_rows = ""
    if email.strip():
        target = db.get_user_by_email(email.strip().lower())
        if not target:
            resolved_rows = f"<div class='err'>没找到邮箱 {e(email)} 对应的账号</div>"
        else:
            resolved = quota_rules.quota_for(target["id"])
            pkg = db.get_user_latest_paid_package(target["id"]) or "（无已支付订单）"
            resolved_rows = (
                f"<div class='card'><div class='k'>生效配额</div>"
                f"<div class='v'>{e(resolved['limit'])} 条</div>"
                f"<div class='note'>来源：{e(resolved['source'])} · 最近已付套餐：{e(pkg)}</div></div>"
            )

    body = f"""
<h1>并发配额</h1>
<div class="sub">单个账号同时排队/渲染的任务上限，取值优先级：<b>用户特效 &gt; 套餐 &gt; 默认</b></div>
{saved_note}

<h2>默认配额（未命中的账号都用它）</h2>
<form class="inline" method="post" action="/admin/quota/default">
  <input type="number" name="limit" value="{e(rules['default'])}" min="1" max="200">
  <button class="primary" type="submit">保存默认</button>
  <span class="note">当前 {e(rules['default'])} 条；范围 1~200</span>
</form>

<h2>按套餐配额</h2>
<table><thead><tr><th>套餐 ID</th><th>名称</th><th>配额</th><th>操作</th></tr></thead>
<tbody>{package_rows}</tbody></table>
<div class="note">判定依据是该用户<b>最近一笔已支付订单</b>的套餐；没买过任何套餐则用默认值。</div>

<h2>单个账号特许</h2>
<form class="inline" method="post" action="/admin/quota/user">
  <input type="email" name="email" placeholder="账号邮箱" value="{e(email)}" required>
  <input type="number" name="limit" min="1" max="200" placeholder="条数" required>
  <button class="primary" type="submit">设置</button>
</form>
<form class="inline" method="get" action="/admin/quota">
  <input type="hidden" name="email" value="{e(email)}">
  <button class="ghost" type="submit">查看该项目前生效值</button>
</form>
{resolved_rows}
<table style="margin-top:12px"><thead><tr><th>用户 ID</th><th>邮箱</th><th>配额</th><th>操作</th></tr></thead>
<tbody>{user_rows}</tbody></table>

<div class="note" style="margin-top:14px">
超限时用户会收到 429「你同时排队的任务已达上限（N 条）…当前可再提交 M 条」。
配额只统计<b>有心跳</b>的任务，卡死任务既不占全局队列也不占个人配额。改动会记入审计。
</div>
"""
    return _page("并发配额", body, admin, "quota")


def _package_options() -> list[tuple[str, str]]:
    """可配额的套餐列表（与支付模块共用同一份定义，避免两处写死）"""
    try:
        from ..payment import CREDIT_PACKAGES

        return [
            (pkg_id, f"{pkg.get('name', pkg_id)}（{pkg.get('credits', 0)} 次 / ¥{pkg.get('amount_cents', 0) / 100:.0f}）")
            for pkg_id, pkg in CREDIT_PACKAGES.items()
        ]
    except Exception as e:
        # 以前这里静默 return []：拆分时相对导入层级写错（. payment → app.admin.payment）
        # 的后果就是"套餐列表空着"，页面上看不出来是代码坏了。现在至少把原因打出来。
        print(f"[admin] 读取套餐列表失败：{e}", flush=True)
        return []


@admin_app.post("/quota/default")
def save_quota_default(request: Request, limit: int = Form(10)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    quota_rules.set_default(limit)
    _audit(admin, "set_quota_default", "quota.default", f"{limit}")
    return _redirect("/admin/quota?saved=1")


@admin_app.post("/quota/package")
def save_quota_package(request: Request, package_id: str = Form(""), limit: int = Form(10)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    quota_rules.set_package_quota(package_id, limit)
    _audit(admin, "set_quota_package", package_id, f"{limit}")
    return _redirect("/admin/quota?saved=1")


@admin_app.post("/quota/package/clear")
def clear_quota_package(request: Request, package_id: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    quota_rules.clear_package_quota(package_id)
    _audit(admin, "clear_quota_package", package_id)
    return _redirect("/admin/quota?saved=1")


@admin_app.post("/quota/user")
def save_quota_user(request: Request, email: str = Form(""), limit: int = Form(10)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    target = db.get_user_by_email(email.strip().lower())
    if not target:
        return _redirect("/admin/quota?saved=0")
    quota_rules.set_user_quota(target["id"], limit)
    _audit(admin, "set_quota_user", target["email"], f"{limit}")
    return _redirect("/admin/quota?saved=1")


@admin_app.post("/quota/user/clear")
def clear_quota_user(request: Request, user_id: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    quota_rules.clear_user_quota(user_id)
    _audit(admin, "clear_quota_user", user_id)
    return _redirect("/admin/quota?saved=1")
