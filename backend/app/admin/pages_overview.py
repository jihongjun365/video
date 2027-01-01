"""
运营管理端 · 概览 / 系统状态 / 渠道统计 / CSV 导出

（第 17 轮从 admin_console.py 拆分而来：按后台页面分组，URL 与行为未变，路由仍挂在同一个 admin_app 上。）
"""
import os

from fastapi import Query, Request
from fastapi.responses import HTMLResponse

from .. import (
    content_moderation,
    db,
    expire_media,
    tts,
)
from .core import (
    _admin_emails,
    _audit,
    _csv,
    _current_admin,
    _page,
    _redirect,
    admin_app,
    e,
    fmt_money,
    fmt_time,
)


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
    media_retention = expire_media.retention()
    media_stats = expire_media.media_stats()
    expired_now = expire_media.stats()
    schema = db.schema_info()
    schema_rows = "".join([
        kv("数据库版本", f"{schema['version']} / 目标 {schema['target']}"),
        kv("待应用迁移", "、".join(f"#{m['version']} {m['description']}" for m in schema["pending"]) or "无"),
        kv("媒体保留期", (
            f"成片 {media_retention['output_days']} 天 / 源片 {media_retention['source_days']} 天"
            "（0 表示不自动清理，环境变量 OUTPUT_RETENTION_DAYS / SOURCE_RETENTION_DAYS 可调）"
        )),
        kv("媒体占用", (
            f"成片 {media_stats['output_files']} 个 {media_stats['output_bytes'] / 1048576:.1f} MB / "
            f"源片 {media_stats['source_files']} 个 {media_stats['source_bytes'] / 1048576:.1f} MB"
        )),
    ])
    media_note = (
        f'<div class="ok" style="margin-bottom:12px">上次清理：删除成片 {expired_now["outputs_removed"]} 个、'
        f'源片 {expired_now["sources_removed"]} 个，释放 {expired_now["bytes_freed"] / 1048576:.1f} MB</div>'
        if expired_now.get("ran_at") else
        '<div class="note" style="margin-bottom:12px">本进程还没跑过媒体清理（启动时会跑一次）</div>'
    )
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

<h2>数据库与存储</h2>
<table><tbody>{schema_rows}</tbody></table>
<div class="note" style="margin-top:8px">
迁移是编号的、幂等的，启动时自动补齐（<code>app/db/migrations.py</code>）；
版本号存在 SQLite 的 <code>PRAGMA user_version</code> 里，不是靠猜列存不存在。
</div>

<h2>媒体过期清理</h2>
{media_note}
<form class="inline" method="post" action="/admin/system/expire-media">
  <button class="primary" type="submit">按保留期清理源片/成片</button>
  <span class="note">只删媒体文件，任务记录与账单保留；清理过的任务在列表里标「已过期」</span>
</form>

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


@admin_app.post("/system/expire-media")
def expire_media_now(request: Request):
    """按保留期手动清理源片/成片（启动时也会自动跑一次；只删文件，记录与账单保留）"""
    admin = _current_admin(request)
    if not admin:
        return _redirect("/admin/login")
    result = expire_media.expire()
    _audit(admin, "expire_media", f"成片{result['outputs_removed']}/源片{result['sources_removed']}",
           f"释放 {result['bytes_freed'] / 1048576:.1f} MB；跳过活跃 {result['skipped_active']} 个；"
           f"保留期 成片{result['output_days']}天/源片{result['source_days']}天")
    return _redirect("/admin/system")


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
