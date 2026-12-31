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
import html
import os
import secrets
import time

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import auth, content_moderation, db, tts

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
"""


def _page(title: str, body: str, admin: dict | None = None, active: str = "") -> HTMLResponse:
    nav = ""
    if admin:
        items = [("", "概览"), ("users", "用户"), ("orders", "订单"), ("tasks", "任务"),
                 ("redeem", "兑换码"), ("system", "系统状态")]
        links = "".join(
            f'<a href="/admin/{path}" class="{"on" if active == path else ""}">{label}</a>'
            for path, label in items
        )
        nav = (f'<nav>{links}</nav><div class="spacer"></div>'
               f'<span class="who">{e(admin["email"])}</span>'
               f'<form class="inline" method="post" action="/admin/logout">'
               f'<button class="ghost" type="submit">退出</button></form>')
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · 运营管理端</title><style>{CSS}</style></head><body>
<header><div class="wrap"><div class="topbar">
<div class="brand">运营管理<span>端</span></div>{nav}
</div></div></header>
<main><div class="wrap">{body}</div></main></body></html>"""
    return HTMLResponse(page)


def _login_page(error: str = "", email: str = "") -> HTMLResponse:
    body = f"""<div class="login">
<h1>运营管理端</h1>
<div class="sub">仅限 ADMIN_EMAILS 白名单中的邮箱登录</div>
{f'<div class="err">{e(error)}</div>' if error else ''}
<form method="post" action="/admin/login">
<input type="email" name="email" placeholder="管理员邮箱" value="{e(email)}" required>
<input type="password" name="password" placeholder="密码" required>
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
def login_submit(request: Request, email: str = Form(""), password: str = Form("")):
    email = email.strip().lower()
    user = db.get_user_by_email(email)
    if not user or not auth.verify_password(password, user["password_hash"]):
        return _login_page("邮箱或密码不正确", email)
    if email not in _admin_emails():
        return _login_page("该账号不是管理员（邮箱不在 ADMIN_EMAILS 白名单中）", email)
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
    body_rows = "".join(
        f"<tr><td>{e(u['email'])}</td><td class='mono'>{e(u['id'])}</td>"
        f"<td>{e(u['credits'])}</td><td>{fmt_time(u['created_at'])}</td>"
        f"<td><form class='inline' method='post' action='/admin/users/{e(u['id'])}/credits'>"
        f"<input type='number' name='delta' value='10' step='1'>"
        f"<input type='text' name='note' placeholder='备注(选填)' style='width:120px'>"
        f"<button class='primary' type='submit'>调整额度</button></form></td></tr>"
        for u in rows
    ) or "<tr><td colspan='5' class='note'>没有匹配的用户</td></tr>"
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>用户</h1><div class="sub">共 {total} 个账号，按注册时间倒序</div>
<div class="row"><form class="inline" method="get" action="/admin/users">
<input type="text" name="q" placeholder="按邮箱搜索" value="{e(q)}">
<button type="submit">搜索</button></form></div>
<table><thead><tr><th>邮箱</th><th>用户ID</th><th>额度</th><th>注册时间</th><th>人工调整</th></tr></thead>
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
    body_rows = "".join(
        f"<tr><td class='mono'>{e(o['id'])}</td><td>{e(o.get('email') or '-')}</td>"
        f"<td>{e(o['package_id'])}</td><td>{fmt_money(o['amount_cents'])}</td>"
        f"<td>{e(o['credits'])}</td>"
        f"<td><span class='pill {e(o['status'])}'>{e(o['status'])}</span></td>"
        f"<td>{e(o['provider'])}</td><td>{fmt_time(o['created_at'])}</td></tr>"
        for o in rows
    ) or "<tr><td colspan='8' class='note'>暂无订单</td></tr>"
    options = "".join(
        f'<option value="{v}" {"selected" if status == v else ""}>{v or "全部"}</option>'
        for v in ("", "pending", "paid", "failed")
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>订单</h1><div class="sub">共 {total} 条</div>
<div class="row"><form class="inline" method="get" action="/admin/orders">
<select name="status">{options}</select><button type="submit">筛选</button></form></div>
<table><thead><tr><th>订单号</th><th>用户</th><th>套餐</th><th>金额</th><th>额度</th><th>状态</th><th>渠道</th><th>创建时间</th></tr></thead>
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
    body_rows = "".join(
        f"<tr><td class='mono'>{e(t['task_id'])}</td><td>{e(t.get('email') or '-')}</td>"
        f"<td>{e(t.get('style_id') or '-')}</td>"
        f"<td><span class='pill {e(t['status'])}'>{e(t['status'])}</span></td>"
        f"<td>{e(t.get('tts_provider') or '-')}</td>"
        f"<td class='mono'>{e((t.get('error') or '')[:80])}</td>"
        f"<td>{fmt_time(t.get('updated_at'))}</td></tr>"
        for t in rows
    ) or "<tr><td colspan='7' class='note'>暂无任务</td></tr>"
    options = "".join(
        f'<option value="{v}" {"selected" if status == v else ""}>{v or "全部"}</option>'
        for v in ("", "queued", "running", "done", "failed")
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    body = f"""
<h1>生成任务</h1><div class="sub">共 {total} 条，按更新时间倒序</div>
<div class="row"><form class="inline" method="get" action="/admin/tasks">
<select name="status">{options}</select><button type="submit">筛选</button></form></div>
<table><thead><tr><th>任务</th><th>用户</th><th>风格</th><th>状态</th><th>配音</th><th>错误</th><th>更新时间</th></tr></thead>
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
<h1>兑换码</h1><div class="sub">共 {total} 个</div>
{created_note}
<div class="card" style="margin-bottom:16px">
<form class="inline" method="post" action="/admin/redeem">
<input type="number" name="credits" value="50" min="1" placeholder="额度">
<input type="number" name="count" value="1" min="1" max="50" placeholder="生成数量">
<input type="number" name="max_uses" value="1" min="1" placeholder="每码可用次数">
<input type="text" name="prefix" placeholder="前缀(选填)" style="width:110px">
<button class="primary" type="submit">生成兑换码</button></form>
<div class="note" style="margin-top:10px">生成后可发给渠道/客服；用户在用户端「兑换码」处输入即可到账。</div>
</div>
<table><thead><tr><th>兑换码</th><th>额度</th><th>已用/上限</th><th>过期</th><th>创建时间</th></tr></thead>
<tbody>{body_rows}</tbody></table>
<div class="pager">第 {page}/{pages} 页</div>
"""
    return _page("兑换码", body, admin, "redeem")


@admin_app.post("/redeem")
def create_redeem(
    request: Request,
    credits: int = Form(50),
    count: int = Form(1),
    max_uses: int = Form(1),
    prefix: str = Form(""),
):
    if not _current_admin(request):
        return _redirect("/admin/login")
    count = max(1, min(50, int(count)))
    max_uses = max(1, int(max_uses))
    credits = max(1, int(credits))
    prefix = "".join(ch for ch in prefix.upper() if ch.isalnum())[:8]
    codes = []
    for _ in range(count):
        code = prefix + secrets.token_hex(4).upper()
        try:
            db.create_redemption_code(code, credits, max_uses)
            codes.append(code)
        except Exception as exc:  # 重复码等极端情况跳过，不中断整批
            print(f"[admin] 兑换码生成失败 {code}: {exc}", flush=True)
    return _redirect("/admin/redeem?created=" + ",".join(codes))


@admin_app.get("/system", response_class=HTMLResponse)
def system_page(request: Request):
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    tts_info = tts.diagnose()
    moderation_ready = content_moderation.is_professional_moderation_configured()

    def kv(k, v):
        return f"<tr><td>{e(k)}</td><td class='mono'>{e(v)}</td></tr>"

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
    body = f"""
<h1>系统状态</h1><div class="sub">用于快速判断「为什么没声音 / 为什么审核不过 / 谁能进后台」</div>
<table><tbody>{tts_rows}</tbody></table>
<div class="note" style="margin-top:14px">
配音全链路失败时的排查：<code>docker compose exec backend python -c "from app import tts; print(tts.diagnose())"</code>；
详细步骤见 DEPLOYMENT.md「生成的视频没有声音」一节。
</div>
"""
    return _page("系统状态", body, admin, "system")


def mount(app) -> None:
    """在 main.py 里调用：把运营管理端挂到 /admin"""
    app.mount("/admin", admin_app)
