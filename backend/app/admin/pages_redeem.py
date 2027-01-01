"""
运营管理端 · 兑换码

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""
import html
import secrets

from fastapi import Form, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    db,
    redeem_rules,
)
from .core import (
    PAGE_SIZE,
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
    fmt_time,
)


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
