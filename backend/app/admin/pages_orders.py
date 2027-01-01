"""
运营管理端 · 订单 / 退款 / 补单

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""

from fastapi import Form, Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    db,
)
from .core import (
    PAGE_SIZE,
    _audit,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
    fmt_money,
    fmt_time,
)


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
