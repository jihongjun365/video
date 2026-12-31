"""
运营管理端 —— 独立的 Python 服务端渲染后台，和用户端前端（Next.js）完全分开。

【为什么独立做】
用户端是移动端优先的 C 端界面，运营需要的是「表格 + 数字 + 筛选」，
硬塞进同一个 Next.js 应用里既拖慢构建也不好维护。这里用 FastAPI 子应用 +
纯服务端渲染（无 Node 构建、无前端依赖），挂载在 `/admin`，改动只涉及 Python。

访问方式：`http://<服务器>:8000/admin/`（也可通过前端的 /admin 反向代理进入）。

【权限模型（如实说明）】
沿用项目现有的最小实现：邮箱在 `ADMIN_EMAILS` 白名单里即为管理员，没有 RBAC、
没有操作审计表。登录凭证复用 `auth.create_token` 的 HMAC 令牌，放在 HttpOnly Cookie 里；
表单改用 SameSite=Lax + 成功后 303 重定向，能挡住跨站表单提交，但**没有独立 CSRF token**。
正式商业化、团队多人运维时，建议补审计表和角色权限。
"""
import csv
import html
import io
import os
import secrets
import time
from urllib.parse import quote

from fastapi import BackgroundTasks, FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import (
    auth,
    content_moderation,
    creation_modes,
    credit_rules,
    csrf,
    db,
    dialog_rules,
    pricing,
    quota_rules,
    rbac,
    redeem_rules,
    security,
    security_headers,
    totp,
    tts,
)
from .styles import list_styles

admin_app = FastAPI(title="运营管理端", docs_url=None, redoc_url=None, openapi_url=None)
COOKIE_NAME = "admin_session"
PAGE_SIZE = 30


def _admin_emails() -> set[str]:
    return {e.strip() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()}


def e(value) -> str:
    """所有来自数据库/用户的内容都必须过这里再进 HTML（防 XSS）"""
    return html.escape("" if value is None else str(value))


def fmt_time(ts) -> str:
    if not ts:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (ValueError, TypeError, OSError):
        return "-"


def fmt_money(cents) -> str:
    try:
        return f"¥{int(cents) / 100:.2f}"
    except (ValueError, TypeError):
        return "¥0.00"


def _current_admin(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    payload = auth.decode_token(token)
    if not payload:
        return None
    if payload.get("email") not in _admin_emails():
        return None
    user = db.get_user_by_id(payload.get("user_id", ""))
    if not user or user["email"] not in _admin_emails():
        return None
    return user


CSS = """
:root{--bg:#0b0f14;--card:#141b24;--card2:#1a2330;--line:#263241;--text:#f2f5f8;
--muted:#98a5b3;--accent:#f5c542;--ink:#1a1a1a;--teal:#40d9a5;--danger:#ff7b72;--radius:14px}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;font-size:14px}
a{color:var(--accent);text-decoration:none}
header{position:sticky;top:0;z-index:9;background:rgba(11,15,20,.92);backdrop-filter:blur(10px);
border-bottom:1px solid var(--line)}
.wrap{max-width:1180px;margin:0 auto;padding:0 18px}
.topbar{display:flex;align-items:center;gap:18px;height:58px;flex-wrap:wrap}
.brand{font-weight:700;letter-spacing:.5px}
.brand span{color:var(--accent)}
nav{display:flex;gap:6px;flex-wrap:wrap}
nav a{padding:7px 12px;border-radius:10px;color:var(--muted);font-size:13px}
nav a:hover{background:var(--card2);color:var(--text)}
nav a.on{background:var(--card2);color:var(--accent)}
.spacer{flex:1}
.who{color:var(--muted);font-size:12px}
.tag{font-size:11px;color:var(--accent);border:1px solid rgba(245,197,66,.35);border-radius:999px;padding:2px 8px}
main{padding:22px 0 60px}
h1{font-size:20px;margin:0 0 4px}
h2{font-size:15px;margin:26px 0 10px;color:var(--muted);font-weight:600}
.sub{color:var(--muted);font-size:12px;margin-bottom:18px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px}
.card .k{color:var(--muted);font-size:12px;margin-bottom:8px}
.card .v{font-size:24px;font-weight:700}
.card .v.teal{color:var(--teal)} .card .v.warn{color:var(--accent)} .card .v.bad{color:var(--danger)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:var(--radius);overflow:hidden}
th,td{padding:10px 12px;text-align:left;font-size:13px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px;background:var(--card2)}
tr:last-child td{border-bottom:none}
td.mono,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.pill{display:inline-block;padding:2px 8px;border-radius:99px;font-size:11px;border:1px solid var(--line);color:var(--muted)}
.pill.done{color:var(--teal);border-color:rgba(64,217,165,.35)}
.pill.failed{color:var(--danger);border-color:rgba(255,123,114,.35)}
.pill.pending{color:var(--accent);border-color:rgba(245,197,66,.35)}
form.inline{display:flex;gap:6px;align-items:center;margin:0}
input,select,button{background:var(--card2);border:1px solid var(--line);color:var(--text);
padding:8px 10px;border-radius:10px;font-size:13px;font-family:inherit}
input[type=number]{width:74px}
button{cursor:pointer}
button.primary{background:var(--accent);color:var(--ink);border-color:var(--accent);font-weight:600}
button.ghost{background:transparent}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.err{background:rgba(255,123,114,.12);border:1px solid rgba(255,123,114,.35);color:#ffb3ad;
padding:10px 12px;border-radius:10px;margin-bottom:14px;font-size:13px}
.ok{background:rgba(64,217,165,.12);border:1px solid rgba(64,217,165,.35);color:#8ff0cd;
padding:10px 12px;border-radius:10px;margin-bottom:14px;font-size:13px}
.note{color:var(--muted);font-size:12px;line-height:1.7}
.bars{display:flex;gap:6px;align-items:flex-end;height:90px;padding:10px 0}
.bars div{flex:1;background:linear-gradient(180deg,var(--accent),rgba(245,197,66,.2));
border-radius:6px 6px 0 0;min-height:3px}
.bars-label{display:flex;gap:6px;font-size:10px;color:var(--muted)}
.bars-label div{flex:1;text-align:center}
.login{max-width:380px;margin:8vh auto;background:var(--card);border:1px solid var(--line);
border-radius:18px;padding:26px}
.login h1{margin-bottom:6px}
.login input{width:100%;margin-bottom:12px}
.login button{width:100%;padding:11px}
.pager{display:flex;gap:10px;margin-top:14px;color:var(--muted);font-size:12px;align-items:center}
button.danger{background:transparent;border-color:rgba(255,123,114,.5);color:var(--danger)}
button.small{padding:5px 9px;font-size:12px;border-radius:8px}
td.actions{white-space:nowrap}
td.actions form{display:inline-block;margin-right:6px}
.export{font-size:12px;color:var(--muted);margin-left:auto}
"""


def _csv(filename: str, header: list[str], rows: list[list]) -> Response:
    """导出 CSV：带 UTF-8 BOM，Excel 直接打开不乱码"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _audit(admin: dict, action: str, target: str, detail: str = "") -> None:
    db.log_admin_action(admin["email"], action, target, detail)


def _page(title: str, body: str, admin: dict | None = None, active: str = "") -> HTMLResponse:
    nav = ""
    if admin:
        items = [("", "概览"), ("users", "用户"), ("orders", "订单"), ("tasks", "任务"),
                 ("channels", "渠道"), ("redeem", "兑换码"), ("credits", "积分规则"), ("pricing", "成本定价"),
                 ("quota", "并发配额"), ("dialog", "对话规则"), ("security", "安全"),
                 ("system", "系统状态")]
        links = "".join(
            f'<a href="/admin/{path}" class="{"on" if active == path else ""}">{label}</a>'
            for path, label in items
        )
        role = rbac.role_of(admin["email"])
        twofa = "已启用2FA" if totp.is_enabled(admin["email"]) else "未启用2FA"
        nav = (f'<nav>{links}</nav><div class="spacer"></div>'
               f'<span class="who">{e(admin["email"])}</span>'
               f'<span class="tag">{e(rbac.role_label(role))} · {twofa}</span>'
               f'<form class="inline" method="post" action="/admin/logout">'
               f'<button class="ghost" type="submit">退出</button></form>')
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · 运营管理端</title><style>{CSS}</style></head><body>
<header><div class="wrap"><div class="topbar">
<div class="brand">运营管理<span>端</span></div>{nav}
</div></div></header>
<main><div class="wrap">{body}</div></main></body></html>"""
    return HTMLResponse(csrf.inject_forms(page))


def _login_page(error: str = "", email: str = "", need_totp: bool = False) -> HTMLResponse:
    totp_field = (
        '<input type="text" name="totp_code" placeholder="6 位动态验证码" inputmode="numeric" '
        'autocomplete="one-time-code" maxlength="6" required>'
        if need_totp else ""
    )
    body = f"""<div class="login">
<h1>运营管理端</h1>
<div class="sub">仅限 ADMIN_EMAILS 白名单中的邮箱登录</div>
{f'<div class="err">{e(error)}</div>' if error else ''}
<form method="post" action="/admin/login">
<input type="email" name="email" placeholder="管理员邮箱" value="{e(email)}" required>
<input type="password" name="password" placeholder="密码" required>
{totp_field}
<button class="primary" type="submit">登录</button>
</form>
<div class="note" style="margin-top:14px">账号与用户端一致：先用该邮箱在用户端注册，再登录这里。</div>
</div>"""
    return _page("登录", body)


def _redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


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


@admin_app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    stats = db.admin_stats()
    series = db.admin_daily_series(7)
    recent_tasks, _ = db.admin_list_tasks(limit=8)
    recent_orders, _ = db.admin_list_orders(limit=6)
    tts_info = tts.diagnose()
    peak = max([d["tasks"] for d in series] + [1])

    def card(label, value, tone=""):
        return f'<div class="card"><div class="k">{e(label)}</div><div class="v {tone}">{e(value)}</div></div>'

    cards = "".join([
        card("注册用户", stats["user_count"]),
        card("累计生成", stats["generation_count"]),
        card("今日生成", stats["today_generation_count"], "teal"),
        card("失败任务", stats["failed_task_count"], "bad" if stats["failed_task_count"] else ""),
        card("已支付订单", stats["paid_order_count"]),
        card("总收入", fmt_money(stats["total_revenue_cents"]), "teal"),
        card("待支付订单", stats["pending_order_count"], "warn" if stats["pending_order_count"] else ""),
    ])

    bars = "".join(f'<div style="height:{max(3, int(d["tasks"] / peak * 100))}%"></div>' for d in series)
    bars_label = "".join(f'<div>{e(d["date"])}</div>' for d in series)

    task_rows = "".join(
        f"<tr><td class='mono'>{e(t['task_id'])}</td>"
        f"<td>{e(t.get('email') or '-')}</td>"
        f"<td><span class='pill {e(t['status'])}'>{e(t['status'])}</span></td>"
        f"<td>{e(t.get('tts_provider') or '-')}</td>"
        f"<td>{e((t.get('error') or '')[:60])}</td>"
        f"<td>{fmt_time(t.get('updated_at'))}</td></tr>"
        for t in recent_tasks
    ) or "<tr><td colspan='6' class='note'>暂无任务</td></tr>"

    order_rows = "".join(
        f"<tr><td class='mono'>{e(o['id'])}</td><td>{e(o.get('email') or '-')}</td>"
        f"<td>{e(o['package_id'])}</td><td>{fmt_money(o['amount_cents'])}</td>"
        f"<td><span class='pill {e(o['status'])}'>{e(o['status'])}</span></td>"
        f"<td>{fmt_time(o['created_at'])}</td></tr>"
        for o in recent_orders
    ) or "<tr><td colspan='6' class='note'>暂无订单</td></tr>"

    tts_state = ("已就绪" if tts_info["http_gateway"]["configured"] or tts_info["edge_tts"]["installed"] else "不可用")
    body = f"""
<h1>概览</h1><div class="sub">数据实时来自 SQLite，与用户端同库</div>
<div class="cards">{cards}</div>

<h2>最近 7 天生成量</h2>
<div class="card"><div class="bars">{bars}</div><div class="bars-label">{bars_label}</div></div>

<h2>配音 / 审核状态</h2>
<div class="card note">
配音渠道：<b>{e(tts_state)}</b> · edge-tts {e(tts_info['edge_tts']['version'])} ·
Piper 模型{'已就位' if tts_info['piper']['model_present'] else '未就位'} ·
审核：{e(content_moderation.get_provider_name())}
</div>

<h2>最近任务</h2>
<table><thead><tr><th>任务</th><th>用户</th><th>状态</th><th>配音</th><th>错误</th><th>更新时间</th></tr></thead>
<tbody>{task_rows}</tbody></table>

<h2>最近订单</h2>
<table><thead><tr><th>订单</th><th>用户</th><th>套餐</th><th>金额</th><th>状态</th><th>创建时间</th></tr></thead>
<tbody>{order_rows}</tbody></table>
"""
    return _page("概览", body, admin, "")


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


@admin_app.get("/orders", response_class=HTMLResponse)
def orders_page(request: Request, status: str = Query(""), page: int = Query(1, ge=1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    offset = (page - 1) * PAGE_SIZE
    rows, total = db.admin_list_orders(PAGE_SIZE, offset, status.strip())
    def order_actions(o):
        oid = e(o["id"])
        if o["status"] == "pending":
            return (f"<form method='post' action='/admin/orders/{oid}/mark-paid' "
                    f"onsubmit='return confirm(\"确认该笔订单已线下到账，人工补单？\")'>"
                    f"<button class='primary small' type='submit'>补单</button></form>")
        if o["status"] == "paid":
            return (f"<form method='post' action='/admin/orders/{oid}/refund' "
                    f"onsubmit='return confirm(\"确认退款？会扣回赠送额度（不会扣成负数）\")'>"
                    f"<button class='danger small' type='submit'>退款</button></form>")
        return "<span class='note'>—</span>"

    body_rows = "".join(
        f"<tr><td class='mono'>{e(o['id'])}</td><td>{e(o.get('email') or '-')}</td>"
        f"<td>{e(o['package_id'])}</td><td>{fmt_money(o['amount_cents'])}</td>"
        f"<td>{e(o['credits'])}</td>"
        f"<td><span class='pill {e(o['status'])}'>{e(o['status'])}</span></td>"
        f"<td>{e(o['provider'])}</td><td>{fmt_time(o['created_at'])}</td>"
        f"<td class='actions'>{order_actions(o)}</td></tr>"
        for o in rows
    ) or "<tr><td colspan='9' class='note'>暂无订单</td></tr>"
    options = "".join(
        f'<option value="{v}" {"selected" if status == v else ""}>{v or "全部"}</option>'
        for v in ("", "pending", "paid", "refunded", "failed")
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>订单</h1><div class="sub">共 {total} 条 · 补单用于「已线下付款但回调没到账」，退款会扣回赠送额度</div>
<div class="row"><form class="inline" method="get" action="/admin/orders">
<select name="status">{options}</select><button type="submit">筛选</button></form>
<a class="export" href="/admin/export/orders.csv?status={e(status)}">导出 CSV</a></div>
<table><thead><tr><th>订单号</th><th>用户</th><th>套餐</th><th>金额</th><th>额度</th><th>状态</th><th>渠道</th><th>创建时间</th><th>操作</th></tr></thead>
<tbody>{body_rows}</tbody></table>
<div class="pager">第 {page}/{pages} 页</div>
"""
    return _page("订单", body, admin, "orders")


@admin_app.get("/tasks", response_class=HTMLResponse)
def tasks_page(request: Request, status: str = Query(""), page: int = Query(1, ge=1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    offset = (page - 1) * PAGE_SIZE
    rows, total = db.admin_list_tasks(PAGE_SIZE, offset, status.strip())
    def task_row(t):
        tid = e(t["task_id"])
        can_rerun = bool(t.get("text") and t.get("style_id"))
        rerun = (
            f"<form method='post' action='/admin/tasks/{tid}/rerun'>"
            f"<button class='ghost small' type='submit'>重跑</button></form>"
            if can_rerun else "<span class='note'>不可重跑</span>"
        )
        delete = (
            f"<form method='post' action='/admin/tasks/{tid}/delete' "
            f"onsubmit='return confirm(\"确认删除该任务记录及其视频文件？不可恢复\")'>"
            f"<button class='danger small' type='submit'>删除</button></form>"
        )
        return (
            f"<tr><td class='mono'>{tid}</td><td>{e(t.get('email') or '-')}</td>"
            f"<td>{e(t.get('style_id') or '-')}</td>"
            f"<td><span class='pill {e(t['status'])}'>{e(t['status'])}</span></td>"
            f"<td>{e(t.get('tts_provider') or '-')}</td>"
            f"<td class='mono'>{e((t.get('error') or '')[:70])}</td>"
            f"<td>{fmt_time(t.get('updated_at'))}</td>"
            f"<td class='actions'>{rerun}{delete}</td></tr>"
        )

    body_rows = "".join(task_row(t) for t in rows) or (
        "<tr><td colspan='8' class='note'>暂无任务</td></tr>"
    )
    options = "".join(
        f'<option value="{v}" {"selected" if status == v else ""}>{v or "全部"}</option>'
        for v in ("", "queued", "running", "done", "failed")
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>生成任务</h1><div class="sub">共 {total} 条，按更新时间倒序</div>
<div class="row"><form class="inline" method="get" action="/admin/tasks">
<select name="status">{options}</select><button type="submit">筛选</button></form>
<a class="export" href="/admin/export/tasks.csv?status={e(status)}">导出 CSV</a></div>
<table><thead><tr><th>任务</th><th>用户</th><th>风格</th><th>状态</th><th>配音</th><th>错误</th><th>更新时间</th><th>操作</th></tr></thead>
<tbody>{body_rows}</tbody></table>
<div class="pager">第 {page}/{pages} 页</div>
"""
    return _page("任务", body, admin, "tasks")


@admin_app.get("/redeem", response_class=HTMLResponse)
def redeem_page(request: Request, created: str = Query(""), page: int = Query(1, ge=1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    offset = (page - 1) * PAGE_SIZE
    rows, total = db.admin_list_redemption_codes(PAGE_SIZE, offset)
    rules = redeem_rules.get_rules()
    records, records_total = db.list_redemption_records(20, 0)
    record_rows = "".join(
        f"<tr><td class='mono'>{e(r['code'])}</td><td>{e(r.get('email') or '-')}</td>"
        f"<td>{e(r.get('credits') or 0)}</td><td>{fmt_time(r['redeemed_at'])}</td></tr>"
        for r in records
    ) or "<tr><td colspan='4' class='note'>还没有兑换记录</td></tr>"
    body_rows = "".join(
        f"<tr><td class='mono'>{e(c['code'])}</td><td>{e(c['credits'])}</td>"
        f"<td>{e(c['used_count'])}/{e(c['max_uses'])}</td>"
        f"<td>{fmt_time(c['expires_at']) if c['expires_at'] else '长期'}</td>"
        f"<td>{fmt_time(c['created_at'])}</td></tr>"
        for c in rows
    ) or "<tr><td colspan='5' class='note'>还没有兑换码</td></tr>"
    created_note = ""
    if created:
        codes = "、".join(html.escape(c) for c in created.split(",") if c)
        created_note = f'<div class="ok">已生成：{codes}</div>'
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>兑换码</h1><div class="sub">共 {total} 个 <a class="export" href="/admin/export/codes.csv">导出 CSV</a></div>
{created_note}
<div class="card" style="margin-bottom:16px">
<form class="inline" method="post" action="/admin/redeem">
<input type="number" name="credits" value="{e(rules['default_credits'])}" min="1" placeholder="额度">
<input type="number" name="count" value="1" min="1" max="50" placeholder="生成数量">
<input type="number" name="max_uses" value="{e(rules['default_max_uses'])}" min="1" placeholder="每码可用次数">
<input type="number" name="valid_days" value="{e(rules['default_valid_days'])}" min="0" max="3650" placeholder="有效天数">
<input type="text" name="prefix" value="{e(rules['code_prefix'])}" placeholder="前缀" style="width:90px">
<button class="primary" type="submit">生成兑换码</button></form>
<div class="note" style="margin-top:10px">
默认值来自下方「兑换规则」；有效天数填 0 表示长期有效。生成后发给渠道/客服，用户在用户端输入即可到账。
</div>
</div>

<h2>兑换规则</h2>
<div class="card" style="margin-bottom:16px">
<form method="post" action="/admin/redeem/rules">
<div class="row">
  <label class="note">默认额度 <input type="number" name="default_credits" value="{e(rules['default_credits'])}" min="1" max="100000"></label>
  <label class="note">默认可用次数 <input type="number" name="default_max_uses" value="{e(rules['default_max_uses'])}" min="1" max="10000"></label>
  <label class="note">默认有效天数(0=长期) <input type="number" name="default_valid_days" value="{e(rules['default_valid_days'])}" min="0" max="3650"></label>
</div>
<div class="row">
  <label class="note">码前缀 <input type="text" name="code_prefix" value="{e(rules['code_prefix'])}" style="width:100px"></label>
  <label class="note">随机段长度(6-16) <input type="number" name="code_length" value="{e(rules['code_length'])}" min="6" max="16"></label>
  <label class="note">每人最多兑换(0=不限) <input type="number" name="per_user_limit" value="{e(rules['per_user_limit'])}" min="0" max="1000"></label>
  <button class="primary" type="submit">保存规则</button>
</div>
</form>
<div class="note" style="margin-top:10px">
规则只作用于新建的码与兑换时的账号上限，不会追溯修改已发出的码；改动立即生效。保存会记入审计。
</div>
</div>

<h2>兑换记录</h2>
<table><thead><tr><th>兑换码</th><th>用户</th><th>额度</th><th>兑换时间</th></tr></thead>
<tbody>{record_rows}</tbody></table>
<table><thead><tr><th>兑换码</th><th>额度</th><th>已用/上限</th><th>过期</th><th>创建时间</th></tr></thead>
<tbody>{body_rows}</tbody></table>
<div class="pager">第 {page}/{pages} 页</div>
"""
    return _page("兑换码", body, admin, "redeem")


@admin_app.post("/redeem")
def create_redeem(
    request: Request,
    credits: int = Form(0),
    count: int = Form(1),
    max_uses: int = Form(0),
    valid_days: int = Form(-1),
    prefix: str = Form(""),
):
    """
    生成兑换码。表单留空/传 0 时使用「兑换规则」里的默认额度与次数，
    valid_days=-1 表示用规则默认，0 表示长期有效。
    """
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    rules = redeem_rules.get_rules()
    count = max(1, min(50, int(count)))
    credits = int(credits) if int(credits) > 0 else rules["default_credits"]
    max_uses = int(max_uses) if int(max_uses) > 0 else rules["default_max_uses"]
    days = rules["default_valid_days"] if int(valid_days) < 0 else max(0, int(valid_days))
    prefix_clean = "".join(ch for ch in (prefix or rules["code_prefix"]).upper() if ch.isalnum())[:8]
    length = rules["code_length"]
    expires_at = redeem_rules.expires_at_from(days)

    codes = []
    for _ in range(count):
        code = prefix_clean + secrets.token_hex((length + 1) // 2).upper()[:length]
        try:
            db.create_redemption_code(code, credits, max_uses, expires_at)
            codes.append(code)
        except Exception as exc:  # 重复码等极端情况跳过，不中断整批
            print(f"[admin] 兑换码生成失败 {code}: {exc}", flush=True)
    _audit(admin, "create_redeem_codes", f"{len(codes)}个",
           f"额度{credits} 次数{max_uses} 有效{days or '长期'}天 码:{','.join(codes)[:120]}")
    return _redirect("/admin/redeem?created=" + ",".join(codes))


@admin_app.post("/redeem/rules")
def save_redeem_rules(
    request: Request,
    default_credits: int = Form(50),
    default_max_uses: int = Form(1),
    default_valid_days: int = Form(0),
    code_prefix: str = Form(""),
    code_length: int = Form(8),
    per_user_limit: int = Form(0),
):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    saved = redeem_rules.save_rules(
        default_credits=default_credits,
        default_max_uses=default_max_uses,
        default_valid_days=default_valid_days,
        code_prefix=code_prefix,
        code_length=code_length,
        per_user_limit=per_user_limit,
    )
    _audit(admin, "save_redeem_rules", "redeem.*", str(saved["rules"]))
    return _redirect("/admin/redeem")


@admin_app.get("/system", response_class=HTMLResponse)
def system_page(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    tts_info = tts.diagnose()
    moderation_ready = content_moderation.is_professional_moderation_configured()

    def kv(k, v):
        return f"<tr><td>{e(k)}</td><td class='mono'>{e(v)}</td></tr>"

    audit_rows = "".join(
        f"<tr><td>{fmt_time(a['created_at'])}</td><td>{e(a['admin_email'])}</td>"
        f"<td class='mono'>{e(a['action'])}</td><td class='mono'>{e(a['target'])}</td>"
        f"<td>{e(a['detail'])}</td></tr>"
        for a in db.list_admin_actions(20)
    ) or "<tr><td colspan='5' class='note'>还没有运营操作记录</td></tr>"

    tts_rows = "".join([
        kv("provider_mode", tts_info["provider_mode"]),
        kv("require_real", tts_info["require_real"]),
        kv("商业网关已配置", tts_info["http_gateway"]["configured"]),
        kv("edge-tts 版本", tts_info["edge_tts"]["version"]),
        kv("edge-tts 代理", tts_info["edge_tts"]["proxy_set"]),
        kv("Piper 已安装", tts_info["piper"]["installed"]),
        kv("Piper 模型", f"{tts_info['piper']['voice']} @ {tts_info['piper']['voice_dir']}"),
        kv("Piper 模型存在", tts_info["piper"]["model_present"]),
        kv("专业审核已启用", moderation_ready),
        kv("审核渠道", content_moderation.get_provider_name()),
        kv("APP_ENV", os.environ.get("APP_ENV", "development")),
        kv("管理员白名单", ", ".join(sorted(_admin_emails())) or "（空）"),
    ])
    stale_count = db.count_stale_tasks()
    stale_note = (
        f'<div class="err" style="margin-bottom:12px">发现 {stale_count} 个卡死任务（超过 '
        f'{db.stale_task_seconds() // 60} 分钟无心跳）。它们不会永久占满队列，但建议点下方按钮立即清理并退款。</div>'
        if stale_count else
        '<div class="ok" style="margin-bottom:12px">没有卡死任务</div>'
    )
    body = f"""
<h1>系统状态</h1><div class="sub">用于快速判断「为什么没声音 / 为什么审核不过 / 谁能进后台」</div>
<h2>任务队列自愈</h2>
{stale_note}
<form class="inline" method="post" action="/admin/system/reap-tasks">
  <button class="primary" type="submit">清理卡死任务并退款</button>
  <span class="note">超时任务标记为失败，按实际扣除单价退回积分</span>
</form>
<div class="note" style="margin-top:8px">
心跳时限 {db.stale_task_seconds() // 60} 分钟（环境变量 <code>TASK_STALE_SECONDS</code> 可调）；
渲染中的任务每 60 秒写一次心跳，正常的慢任务不会被误杀。
</div>

<h2>TTS / 审核配置</h2>
<table><tbody>{tts_rows}</tbody></table>

<h2>最近运营操作（审计）</h2>
<table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>详情</th></tr></thead>
<tbody>{audit_rows}</tbody></table>
<div class="note">所有退款/补单/封禁/删除/重跑都会写进 admin_actions 表，可追溯。</div>
<div class="note" style="margin-top:14px">
配音全链路失败时的排查：<code>docker compose exec backend python -c "from app import tts; print(tts.diagnose())"</code>；
详细步骤见 DEPLOYMENT.md「生成的视频没有声音」一节。
</div>
"""
    return _page("系统状态", body, admin, "system")


@admin_app.post("/system/reap-tasks")
def reap_tasks(request: Request):
    """手动清理卡死任务并退款（启动时与每次提交前也会自动跑一次）"""
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    result = db.reap_stale_tasks()
    _audit(admin, "reap_stale_tasks", f"{result['reaped']}个",
           f"退还积分 {result['refunded_credits']}；任务 {','.join(result['task_ids'][:10])}")
    return _redirect("/admin/system")


# ================= 并发配额（用户 > 套餐 > 默认） =================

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
        from .payment import CREDIT_PACKAGES

        return [
            (pkg_id, f"{pkg.get('name', pkg_id)}（{pkg.get('credits', 0)} 次 / ¥{pkg.get('amount_cents', 0) / 100:.0f}）")
            for pkg_id, pkg in CREDIT_PACKAGES.items()
        ]
    except Exception:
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


# ================= 安全设置（2FA） =================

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



# ================= 对话规则（AI 文案生成） =================

@admin_app.get("/dialog", response_class=HTMLResponse)
def dialog_page(request: Request, saved: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    rules = dialog_rules.get_rules()
    tone_opts = "".join(
        f"<option value='{k}' {'selected' if rules['tone'] == k else ''}>{k} — {e(v)}</option>"
        for k, v in dialog_rules.TONE_PRESETS.items()
    )
    platform_opts = "".join(
        f"<option value='{k}' {'selected' if rules['platform'] == k else ''}>{k} — {e(v)}</option>"
        for k, v in dialog_rules.PLATFORM_PRESETS.items()
    )
    preview = dialog_rules.apply_to_script("这是一条示例文案，用来演示规则会怎么处理生成的文案")
    prompt_preview = dialog_rules.build_prompt_suffix()
    saved_note = '<div class="ok">已保存，下一次生成文案立即生效</div>' if saved else ""

    body = f"""
<h1>对话规则</h1>
<div class="sub">约束 AI 生成口播文案时遵守的话术规范（语气/平台/长度/CTA/表述规范）</div>
{saved_note}
<div class="card" style="margin-bottom:18px">
<form method="post" action="/admin/dialog">
<div class="row">
  <label class="note">口播语气<select name="tone" style="max-width:420px">{tone_opts}</select></label>
</div>
<div class="row">
  <label class="note">投放平台<select name="platform" style="max-width:480px">{platform_opts}</select></label>
</div>
<div class="row">
  <label class="note">单条字数上限 <input type="number" name="max_chars" value="{e(rules['max_chars'])}" min="20" max="600"></label>
  <label class="note">结尾行动号召 <input type="text" name="cta" value="{e(rules['cta'])}" placeholder="如：点击下方链接领取" style="width:220px"></label>
</div>
<div class="row">
  <label class="note" style="flex:1">表述规范词（逗号分隔，命中只提示不自动删）
  <input type="text" name="banned_phrases" value="{e(','.join(rules['banned_phrases']))}" placeholder="如：最便宜,绝对第一" style="width:100%"></label>
</div>
<div class="row">
  <label class="note" style="flex:1">附加要求（原样拼进 prompt）
  <input type="text" name="extra_instructions" value="{e(rules['extra_instructions'])}" placeholder="如：必须提到免费试用7天" style="width:100%"></label>
</div>
<button class="primary" type="submit">保存对话规则</button>
</form>
</div>

<h2>会拼进 AI 提示词的内容</h2>
<pre class="card note" style="white-space:pre-wrap">{e(prompt_preview)}</pre>

<h2>规则处理示例</h2>
<div class="card note">
输入：{e('这是一条示例文案，用来演示规则会怎么处理生成的文案')}<br>
输出：{e(preview['text'])}<br>
提示：{e('；'.join(preview['issues']) if preview['issues'] else '无（符合规则）')}
</div>

<div class="note" style="margin-top:14px">
<b>边界说明</b>：这里配置的是<b>业务话术规范</b>，不是内容安全审核。
"表述规范词"用于规避广告法极限词、竞品名等业务风险；政治/色情/违法违规等内容仍必须由
专业审核服务（阿里云内容安全 / 腾讯云天御）判定，系统不会用这份词表冒充审核结果。
</div>
"""
    return _page("对话规则", body, admin, "dialog")


@admin_app.post("/dialog")
def save_dialog_rules(
    request: Request,
    tone: str = Form("professional"),
    platform: str = Form("generic"),
    max_chars: int = Form(100),
    cta: str = Form(""),
    banned_phrases: str = Form(""),
    extra_instructions: str = Form(""),
):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    saved = dialog_rules.save_rules(
        tone=tone, platform=platform, max_chars=max_chars, cta=cta,
        banned_phrases=banned_phrases, extra_instructions=extra_instructions,
    )
    _audit(admin, "save_dialog_rules", "dialog.*",
           f"tone={saved['tone']} platform={saved['platform']} max_chars={saved['max_chars']}")
    return _redirect("/admin/dialog?saved=1")



# ================= 积分规则 =================

@admin_app.get("/credits", response_class=HTMLResponse)
def credits_page(request: Request, saved: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    rules = credit_rules.get_rules()
    styles = list_styles()
    try:
        modes = creation_modes.list_modes()
    except Exception:  # 注册表异常不该拖垮整个页面
        modes = []

    style_rows = "".join(
        f"<tr><td>{e(st['name'])}</td><td class='mono'>{e(st['style_id'])}</td>"
        f"<td>{e(credit_rules.cost_for(st['style_id'], None))}</td>"
        f"<td><form class='inline' method='post' action='/admin/credits/style'>"
        f"<input type='hidden' name='style_id' value='{e(st['style_id'])}'>"
        f"<input type='number' name='cost' min='0' max='1000' "
        f"value='{e(rules['by_style'].get(st['style_id'], rules['default']))}'>"
        f"<button class='primary small' type='submit'>保存</button></form>"
        f"{'<form method=post action=/admin/credits/style/clear><input type=hidden name=style_id value=' + e(st['style_id']) + '><button class=ghost small type=submit>恢复默认</button></form>' if st['style_id'] in rules['by_style'] else ''}"
        f"</td></tr>"
        for st in styles
    )
    mode_rows = "".join(
        f"<tr><td>{e(m.get('name') or m.get('mode_id'))}</td><td class='mono'>{e(m.get('mode_id'))}</td>"
        f"<td>{e(credit_rules.cost_for(None, m.get('mode_id')))}</td>"
        f"<td><form class='inline' method='post' action='/admin/credits/mode'>"
        f"<input type='hidden' name='mode_id' value='{e(m.get('mode_id'))}'>"
        f"<input type='number' name='cost' min='0' max='1000' "
        f"value='{e(rules['by_mode'].get(m.get('mode_id'), rules['default']))}'>"
        f"<button class='primary small' type='submit'>保存</button></form>"
        f"{'<form method=post action=/admin/credits/mode/clear><input type=hidden name=mode_id value=' + e(m.get('mode_id')) + '><button class=ghost small type=submit>恢复默认</button></form>' if m.get('mode_id') in rules['by_mode'] else ''}"
        f"</td></tr>"
        for m in modes
    ) or "<tr><td colspan='4' class='note'>没有可配置的创作模式</td></tr>"

    saved_note = '<div class="ok">已保存，立即生效（无需重启服务）</div>' if saved else ""
    body = f"""
<h1>积分规则</h1>
<div class="sub">决定每条视频扣多少积分：<b>创作模式单价 &gt; 风格单价 &gt; 全局默认</b></div>
{saved_note}

<div class="card" style="margin-bottom:18px">
<form class="inline" method="post" action="/admin/credits/default">
<span class="note" style="margin-right:6px">全局默认单价（积分/条）</span>
<input type="number" name="cost" min="0" max="1000" value="{e(rules['default'])}">
<button class="primary" type="submit">保存默认价</button></form>
<div class="note" style="margin-top:10px">填 0 表示该风格/模式免费；批量生成按「条数 × 单价」一次性扣减；规则存在 app_settings 表。</div>
</div>

<h2>按风格定价</h2>
<table><thead><tr><th>风格</th><th>style_id</th><th>当前单价</th><th>修改</th></tr></thead>
<tbody>{style_rows}</tbody></table>

<h2>按创作模式定价</h2>
<table><thead><tr><th>模式</th><th>mode_id</th><th>当前单价</th><th>修改</th></tr></thead>
<tbody>{mode_rows}</tbody></table>

<h2>生效示例</h2>
<div class="card note">
用户当前余额 10 积分，选择「{e(styles[0]['name'] if styles else '卡片口播风')}」生成 1 条 →
扣 {e(credit_rules.cost_for(styles[0]['style_id'] if styles else 'card_host', None))} 积分；
批量提交 10 条则扣 {e(credit_rules.cost_for(styles[0]['style_id'] if styles else 'card_host', None) * 10)} 积分。
积分不足时接口返回 402 并说明需要多少。
</div>
"""
    return _page("积分规则", body, admin, "credits")


@admin_app.post("/credits/default")
def save_default_cost(request: Request, cost: int = Form(1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    value = credit_rules.set_default(cost)
    _audit(admin, "set_credit_default", "credit.default", str(value))
    return _redirect("/admin/credits?saved=1")


@admin_app.post("/credits/style")
def save_style_cost(request: Request, style_id: str = Form(""), cost: int = Form(1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    value = credit_rules.set_style_cost(style_id, cost)
    _audit(admin, "set_credit_style", style_id, str(value))
    return _redirect("/admin/credits?saved=1")


@admin_app.post("/credits/style/clear")
def clear_style_cost(request: Request, style_id: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    credit_rules.clear_style_cost(style_id)
    _audit(admin, "clear_credit_style", style_id)
    return _redirect("/admin/credits?saved=1")


# ================= 成本定价（动态定价，第 16 轮） =================

_PRICE_LABELS = {
    "machine_hour_yuan": "机时（元/小时）",
    "tts_1k_chars_yuan": "配音（元/千字）",
    "storage_gb_month_yuan": "存储（元/GB·月）",
    "traffic_gb_yuan": "出网（元/GB）",
    "storage_months": "存储折算月数",
    "multiplier": "售价倍率（成本 × N）",
    "yuan_per_credit": "1 积分 = 多少元",
    "min_credits": "单条最低积分",
    "max_credits": "单条最高积分",
    "estimate_chars_per_second": "估算：口播语速（字/秒）",
    "estimate_render_ratio": "估算：文案机时 ÷ 成片时长",
    "estimate_edit_ratio": "估算：剪辑机时 ÷ 源片时长",
    "estimate_overhead_seconds": "估算：每次固定开销（秒）",
}


@admin_app.get("/pricing", response_class=HTMLResponse)
def pricing_page(request: Request, saved: str = Query("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    desc = pricing.describe()
    prices = desc["prices"]
    mode = desc["mode"]
    observed = pricing.observed()
    rows = "".join(
        f"<tr><td>{e(_PRICE_LABELS.get(key, key))}</td>"
        f"<td class='mono'>{e(key)}</td>"
        f"<td>{e(prices[key])}</td>"
        f"<td><input form='price-form' type='number' step='0.01' min='0' name='{e(key)}' value='{e(prices[key])}'></td></tr>"
        for key in _PRICE_LABELS
    )
    examples = pricing.examples()
    example_rows = "".join(
        f"<tr><td>{e(row['label'])}</td>"
        f"<td>{e(row['estimate_credits'])} 积分</td>"
        f"<td>{e(round(row['estimate_cost_yuan'], 3))} 元 → 售 {e(round(row['estimate_price_yuan'], 2))} 元</td>"
        f"<td>{e(row['fixed_credits'])} 积分</td></tr>"
        for row in examples
    )
    kind_rows = "".join(
        f"<tr><td>{e(kind)}</td><td>{e(stat['count'])}</td>"
        f"<td>{e(stat.get('avg_cost_yuan', 0))} 元</td>"
        f"<td>{e(stat.get('avg_credits', 0))}</td>"
        f"<td>{e(stat.get('avg_machine_seconds', 0))} 秒</td>"
        f"<td>{e(stat['refunded'])} / {e(stat['surcharged'])}</td></tr>"
        for kind, stat in (observed["by_kind"] or {}).items()
    ) or "<tr><td colspan='6' class='note'>还没有已结算的任务</td></tr>"

    mode_note = (
        "<div class='ok'>当前：按实测成本动态定价（提交时预扣，跑完多退少补）</div>"
        if mode == "dynamic" else
        "<div class='err'>当前：固定单价（按「积分规则」页里配置的单价扣费，与改造前一致）</div>"
    )
    saved_note = '<div class="ok">已保存，立即生效（无需重启服务）</div>' if saved else ""
    body = f"""
<h1>成本定价</h1>
<div class="sub">售价 = 实测成本 × 倍率；1 积分 = ¥{e(prices['yuan_per_credit'])}；积分向上取整并夹在
[{e(prices['min_credits'])}, {e(prices['max_credits'])}] 之间</div>
{saved_note}{mode_note}

<div class="card" style="margin-bottom:18px">
<div class="note" style="margin-bottom:10px">计费口径：{' '.join(e(v) for v in desc['items'].values())}</div>
<div class="row">
<form class="inline" method="post" action="/admin/pricing/mode">
<select name="mode">
<option value="dynamic" {'selected' if mode == 'dynamic' else ''}>按实测成本动态定价（推荐）</option>
<option value="credit" {'selected' if mode == 'credit' else ''}>固定单价（回滚用，等同改造前）</option>
</select><button class="primary" type="submit">切换计费模式</button></form>
</div>
<div class="note">{e(desc['note'])}</div>
</div>

<h2>单价与口径</h2>
<form id="price-form" method="post" action="/admin/pricing/save">
<table><thead><tr><th>项目</th><th>配置键</th><th>当前值</th><th>修改</th></tr></thead>
<tbody>{rows}</tbody></table>
<div class="row" style="margin-top:12px"><button class="primary" type="submit">保存全部单价</button>
<a class="note" href="/admin/pricing">放弃修改</a></div>
</form>

<h2>改价前后对比（估算值）</h2>
<table><thead><tr><th>典型任务</th><th>动态定价（估算）</th><th>其中成本</th><th>原固定单价</th></tr></thead>
<tbody>{example_rows}</tbody></table>
<div class="note">固定单价取自「积分规则」页的默认单价；动态定价是按字数/片长的估算，实际以结算为准。</div>

<h2>实测对账（最近 {e(observed['settled_tasks'])} 条已结算任务）</h2>
<table><thead><tr><th>类型</th><th>任务数</th><th>平均成本</th><th>平均积分</th><th>平均机时</th><th>退 / 补（积分）</th></tr></thead>
<tbody>{kind_rows}</tbody></table>
<div class="note">实测机时 ÷ 成片时长 = {e(observed['observed_render_ratio'] if observed['observed_render_ratio'] is not None else '—')}
（当前估算配置 {e(observed['configured_render_ratio'])}）——差得远就说明估算要重新校准。</div>
"""
    return _page("成本定价", body, admin, "pricing")


@admin_app.post("/pricing/mode")
def save_pricing_mode(request: Request, mode: str = Form("dynamic")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    try:
        value = pricing.set_mode(mode)
    except ValueError as e:
        return _redirect(f"/admin/pricing?error={quote(str(e))}")
    _audit(admin, "set_pricing_mode", pricing.SETTING_MODE, value)
    return _redirect("/admin/pricing?saved=1")


@admin_app.post("/pricing/save")
async def save_prices(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    form = await request.form()
    changed = []
    for key in _PRICE_LABELS:
        if key not in form:
            continue
        raw = str(form.get(key) or "").strip()
        if raw == "":
            continue
        try:
            value = pricing.set_price(key, raw)
        except ValueError as e:
            return _redirect(f"/admin/pricing?error={quote(str(e))}")
        changed.append(f"{key}={value}")
    _audit(admin, "set_prices", "price.*", ", ".join(changed) or "no change")
    return _redirect("/admin/pricing?saved=1")


@admin_app.post("/credits/mode")
def save_mode_cost(request: Request, mode_id: str = Form(""), cost: int = Form(1)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    value = credit_rules.set_mode_cost(mode_id, cost)
    _audit(admin, "set_credit_mode", mode_id, str(value))
    return _redirect("/admin/credits?saved=1")


@admin_app.post("/credits/mode/clear")
def clear_mode_cost(request: Request, mode_id: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    credit_rules.clear_mode_cost(mode_id)
    _audit(admin, "clear_credit_mode", mode_id)
    return _redirect("/admin/credits?saved=1")



# ================= 运营操作：封禁 / 退款 / 补单 / 重跑 / 删除 =================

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


@admin_app.post("/orders/{order_id}/refund")
def refund_order(request: Request, order_id: str):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    result = db.admin_refund_order(order_id)
    if result:
        _audit(admin, "refund_order", order_id,
               f"金额{fmt_money(result['amount_cents'])} 扣回额度{result['credits_deducted']}")
    return _redirect("/admin/orders")


@admin_app.post("/orders/{order_id}/mark-paid")
def mark_paid_order(request: Request, order_id: str, note: str = Form("")):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    result = db.admin_mark_order_paid(order_id, note)
    if result:
        _audit(admin, "mark_order_paid", order_id, f"补额度{result['credits']} {note}".strip())
    return _redirect("/admin/orders")


@admin_app.post("/tasks/{task_id}/rerun")
async def rerun_task(request: Request, task_id: str, background: BackgroundTasks):
    """
    重跑任务：用原任务的文案/风格/模式新建一条任务并异步执行。
    不扣用户额度（运营操作），因此 run_pipeline 的 user_id 传 None ——
    否则失败时会触发退款，反而凭空给用户加额度。
    """
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")

    import uuid as _uuid

    from . import pipeline  # 延迟导入，避免与 main 的导入顺序耦合

    source = db.get_generation_task(task_id) or {}
    if not source.get("text") or not source.get("style_id"):
        print(f"[admin] 重跑失败：任务 {task_id} 缺少文案/风格", flush=True)
        return _redirect("/admin/tasks")

    new_id = _uuid.uuid4().hex[:12]
    db.create_task_state(new_id)
    db.record_generation_task(
        new_id, source.get("user_id"), source["text"], source["style_id"],
        mode_id=source.get("mode_id"), template_id=source.get("template_id"), credits_used=0,
    )
    background.add_task(
        pipeline.run_pipeline,
        new_id, source["text"], source["style_id"], None,
        None, None, 1.0, None, source.get("mode_id"), source.get("template_id"),
    )
    _audit(admin, "rerun_task", task_id, f"新任务 {new_id}")
    print(f"[admin] 重跑任务 {task_id} -> {new_id}", flush=True)
    return _redirect("/admin/tasks")


@admin_app.post("/tasks/{task_id}/delete")
def delete_task(request: Request, task_id: str):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    removed = db.delete_task(task_id)
    if removed:
        video_path = removed.get("video_path")
        if video_path:
            try:
                if os.path.isdir(video_path):
                    import shutil

                    shutil.rmtree(video_path, ignore_errors=True)
                elif os.path.exists(video_path):
                    os.remove(video_path)
            except OSError as exc:
                print(f"[admin] 删除视频文件失败 {video_path}: {exc}", flush=True)
        _audit(admin, "delete_task", task_id, video_path or "")
    return _redirect("/admin/tasks")


# ================= 渠道统计 =================

@admin_app.get("/channels", response_class=HTMLResponse)
def channels_page(request: Request, days: int = Query(30, ge=1, le=365)):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    stats = db.admin_channel_stats(days)

    def table(rows, label):
        trs = "".join(
            f"<tr><td>{e(r['name'])}</td><td>{e(r['orders'])}</td><td>{e(r['paid'])}</td>"
            f"<td>{e(r['pending'])}</td><td>{e(r['refunded'])}</td>"
            f"<td>{fmt_money(r['revenue_cents'])}</td></tr>"
            for r in rows
        ) or "<tr><td colspan='6' class='note'>该区间没有订单数据</td></tr>"
        return (
            f"<h2>{e(label)}</h2><table><thead><tr><th>名称</th><th>订单数</th><th>已支付</th>"
            f"<th>待支付</th><th>退款</th><th>收入</th></tr></thead><tbody>{trs}</tbody></table>"
        )

    body = f"""
<h1>渠道统计</h1><div class="sub">最近 {days} 天的支付渠道与套餐分布
<a class="export" href="/admin/export/channels.csv?days={days}">导出 CSV</a></div>
<div class="row"><form class="inline" method="get" action="/admin/channels">
<select name="days">
{''.join(f"<option value='{d}' {'selected' if d == days else ''}>最近 {d} 天</option>" for d in (7, 30, 90, 365))}
</select><button type="submit">切换</button></form></div>
{table(stats["by_provider"], "按支付渠道")}
{table(stats["by_package"], "按套餐")}
<div class="note">收入只统计 status=paid 的订单；refunded 单独计数，不计入收入。</div>
"""
    return _page("渠道统计", body, admin, "channels")


# ================= CSV 导出 =================

@admin_app.get("/export/users.csv")
def export_users(request: Request, q: str = Query("")):
    if not _current_admin(request):
        return _redirect("/admin/login")
    rows, _total = db.admin_list_users(limit=100000, offset=0, query=q.strip())
    return _csv(
        "users.csv",
        ["邮箱", "用户ID", "额度", "状态", "注册时间"],
        [[u["email"], u["id"], u["credits"], "已封禁" if u.get("banned") else "正常", fmt_time(u["created_at"])]
         for u in rows],
    )


@admin_app.get("/export/orders.csv")
def export_orders(request: Request, status: str = Query("")):
    if not _current_admin(request):
        return _redirect("/admin/login")
    rows, _total = db.admin_list_orders(limit=100000, offset=0, status=status.strip())
    return _csv(
        "orders.csv",
        ["订单号", "用户", "套餐", "金额(元)", "额度", "状态", "渠道", "创建时间", "支付时间"],
        [[o["id"], o.get("email") or "", o["package_id"], f"{o['amount_cents'] / 100:.2f}", o["credits"],
          o["status"], o["provider"], fmt_time(o["created_at"]), fmt_time(o.get("paid_at"))]
         for o in rows],
    )


@admin_app.get("/export/tasks.csv")
def export_tasks(request: Request, status: str = Query("")):
    if not _current_admin(request):
        return _redirect("/admin/login")
    rows, _total = db.admin_list_tasks(limit=100000, offset=0, status=status.strip())
    return _csv(
        "tasks.csv",
        ["任务ID", "用户", "风格", "模式", "状态", "配音渠道", "是否真实配音", "错误", "更新时间"],
        [[t["task_id"], t.get("email") or "", t.get("style_id") or "", t.get("mode_id") or "", t["status"],
          t.get("tts_provider") or "",
          "" if t.get("is_real_tts") is None else ("是" if t["is_real_tts"] else "否"),
          (t.get("error") or "").replace("\n", " "), fmt_time(t.get("updated_at"))]
         for t in rows],
    )


@admin_app.get("/export/codes.csv")
def export_codes(request: Request):
    if not _current_admin(request):
        return _redirect("/admin/login")
    rows, _total = db.admin_list_redemption_codes(limit=100000, offset=0)
    return _csv(
        "redemption_codes.csv",
        ["兑换码", "额度", "已用", "上限", "过期时间", "创建时间"],
        [[c["code"], c["credits"], c["used_count"], c["max_uses"],
          fmt_time(c["expires_at"]) if c["expires_at"] else "长期", fmt_time(c["created_at"])]
         for c in rows],
    )


@admin_app.get("/export/channels.csv")
def export_channels(request: Request, days: int = Query(30, ge=1, le=365)):
    if not _current_admin(request):
        return _redirect("/admin/login")
    stats = db.admin_channel_stats(days)
    rows = []
    for dim, key in (("支付渠道", "by_provider"), ("套餐", "by_package")):
        for r in stats[key]:
            rows.append([dim, r["name"], r["orders"], r["paid"], r["pending"], r["refunded"],
                         f"{r['revenue_cents'] / 100:.2f}"])
    return _csv(
        f"channels_{days}d.csv",
        ["维度", "名称", "订单数", "已支付", "待支付", "退款", "收入(元)"],
        rows,
    )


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
