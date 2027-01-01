"""运营操作：审计日志、删除任务、渠道统计。"""
import time
import uuid

from .core import get_conn


def log_admin_action(admin_email: str, action: str, target: str, detail: str = "") -> None:
    """运营操作审计：所有写操作都留痕，便于事后追责"""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO admin_actions (id, admin_email, action, target, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (uuid.uuid4().hex[:12], admin_email, action, target, detail, time.time()),
        )


def list_admin_actions(limit: int = 30) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM admin_actions ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def delete_task(task_id: str) -> dict | None:
    """删除任务记录（含失败/历史）。返回被删除任务的视频路径，供调用方删文件。"""
    with get_conn() as conn:
        state = conn.execute("SELECT video_path FROM task_states WHERE task_id = ?", (task_id,)).fetchone()
        generation = conn.execute("SELECT task_id FROM generation_tasks WHERE task_id = ?", (task_id,)).fetchone()
        if not state and not generation:
            return None
        conn.execute("DELETE FROM task_states WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM generation_tasks WHERE task_id = ?", (task_id,))
    return {"task_id": task_id, "video_path": state["video_path"] if state else None}


def admin_channel_stats(days: int = 30) -> dict:
    """
    渠道统计：按支付渠道(provider)与套餐(package_id)聚合最近 N 天的订单数/已付/退款/收入。
    这里的"渠道"指支付渠道；套餐维度可看作价格带分布。
    """
    days = max(1, min(365, days))
    since = time.time() - days * 86400
    with get_conn() as conn:
        by_provider = conn.execute(
            """SELECT COALESCE(provider, 'unknown') AS name,
                      COUNT(*) AS orders,
                      SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END) AS paid,
                      SUM(CASE WHEN status = 'refunded' THEN 1 ELSE 0 END) AS refunded,
                      SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                      COALESCE(SUM(CASE WHEN status = 'paid' THEN amount_cents ELSE 0 END), 0) AS revenue_cents
               FROM orders WHERE created_at >= ? GROUP BY name ORDER BY revenue_cents DESC""",
            (since,),
        ).fetchall()
        by_package = conn.execute(
            """SELECT COALESCE(package_id, 'unknown') AS name,
                      COUNT(*) AS orders,
                      SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END) AS paid,
                      SUM(CASE WHEN status = 'refunded' THEN 1 ELSE 0 END) AS refunded,
                      SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                      COALESCE(SUM(CASE WHEN status = 'paid' THEN amount_cents ELSE 0 END), 0) AS revenue_cents
               FROM orders WHERE created_at >= ? GROUP BY name ORDER BY revenue_cents DESC""",
            (since,),
        ).fetchall()
    return {
        "days": days,
        "by_provider": [dict(r) for r in by_provider],
        "by_package": [dict(r) for r in by_package],
    }
