"""运营看板用的聚合查询（概览数字、趋势、各列表分页）。"""
import time

from .core import get_conn


def admin_stats() -> dict:
    """管理后台统计：用户数、总营收、生成任务数、已支付订单数、今日/失败任务数"""
    today_start = time.time() - (time.time() % 86400)
    with get_conn() as conn:
        user_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        task_count = conn.execute("SELECT COUNT(*) AS c FROM generation_tasks").fetchone()["c"]
        today_tasks = conn.execute(
            "SELECT COUNT(*) AS c FROM generation_tasks WHERE created_at >= ?", (today_start,)
        ).fetchone()["c"]
        failed_tasks = conn.execute(
            "SELECT COUNT(*) AS c FROM task_states WHERE status = 'failed'"
        ).fetchone()["c"]
        paid_orders = conn.execute("SELECT COUNT(*) AS c, COALESCE(SUM(amount_cents), 0) AS total FROM orders WHERE status = 'paid'").fetchone()
        pending_orders = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'pending'").fetchone()["c"]
    return {
        "user_count": user_count,
        "generation_count": task_count,
        "today_generation_count": today_tasks,
        "failed_task_count": failed_tasks,
        "paid_order_count": paid_orders["c"],
        "total_revenue_cents": paid_orders["total"],
        "pending_order_count": pending_orders,
    }


def admin_daily_series(days: int = 7) -> list[dict]:
    """运营后台：最近 N 天每日生成量与收入（用于趋势条）"""
    days = max(1, min(30, days))
    now = time.time()
    out = []
    for i in range(days - 1, -1, -1):
        start = now - (now % 86400) - i * 86400
        end = start + 86400
        with get_conn() as conn:
            tasks = conn.execute(
                "SELECT COUNT(*) AS c FROM generation_tasks WHERE created_at >= ? AND created_at < ?",
                (start, end),
            ).fetchone()["c"]
            revenue = conn.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) AS s FROM orders WHERE status = 'paid' AND paid_at >= ? AND paid_at < ?",
                (start, end),
            ).fetchone()["s"]
        out.append({"date": time.strftime("%m-%d", time.localtime(start)), "tasks": tasks, "revenue_cents": revenue})
    return out


def admin_list_users(limit: int = 30, offset: int = 0, query: str = "") -> tuple[list[dict], int]:
    """运营后台：用户列表（按注册时间倒序）+ 总数；query 支持按邮箱模糊搜索"""
    where, params = "", []
    if query:
        where = "WHERE email LIKE ?"
        params.append(f"%{query}%")
    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM users {where}", params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT id, email, credits, created_at FROM users {where}
                ORDER BY created_at DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        ).fetchall()
    return [dict(r) for r in rows], total


def admin_list_orders(limit: int = 30, offset: int = 0, status: str = "") -> tuple[list[dict], int]:
    """运营后台：订单列表（含下单用户邮箱）+ 总数"""
    where, params = "", []
    if status:
        where = "WHERE o.status = ?"
        params.append(status)
    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM orders o {where}", params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT o.id, o.package_id, o.amount_cents, o.credits, o.status, o.provider,
                       o.created_at, o.paid_at, u.email
                FROM orders o LEFT JOIN users u ON u.id = o.user_id
                {where} ORDER BY o.created_at DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        ).fetchall()
    return [dict(r) for r in rows], total


def admin_list_tasks(limit: int = 30, offset: int = 0, status: str = "") -> tuple[list[dict], int]:
    """运营后台：生成任务列表（含用户邮箱、风格、失败原因、配音渠道）"""
    where, params = "", []
    if status:
        where = "WHERE ts.status = ?"
        params.append(status)
    with get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM task_states ts {where}", params
        ).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT ts.task_id, ts.status, ts.error, ts.qc_json, ts.is_real_tts,
                       ts.tts_provider, ts.content_source, ts.updated_at,
                       gt.style_id, gt.mode_id, gt.text, u.email
                FROM task_states ts
                LEFT JOIN generation_tasks gt ON gt.task_id = ts.task_id
                LEFT JOIN users u ON u.id = gt.user_id
                {where} ORDER BY ts.updated_at DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        ).fetchall()
    return [dict(r) for r in rows], total


def admin_list_redemption_codes(limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """运营后台：兑换码列表"""
    with get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM redemption_codes").fetchone()["c"]
        rows = conn.execute(
            """SELECT code, credits, max_uses, used_count, expires_at, created_at
               FROM redemption_codes ORDER BY created_at DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
    return [dict(r) for r in rows], total
