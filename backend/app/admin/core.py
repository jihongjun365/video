"""
运营管理端 · 共享基础设施（admin_app、页面骨架、转义与格式化、CSV）

（第 17 轮从 admin_console.py 拆分而来：页面骨架、HTML 转义、金额/时间格式化这些公共件都在这里，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""
import csv
import html
import io
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import auth, csrf, db, rbac, totp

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
