"""用户账号与额度（注册、查询、扣/退积分、封禁、改额度）。"""
import sqlite3
import time
import uuid

from . import DEFAULT_FREE_CREDITS
from .core import get_conn


def create_user(email: str, password_hash: str) -> dict:
    user_id = uuid.uuid4().hex[:16]
    with get_conn() as conn:
        try:
            conn.execute(
                "INSERT INTO users (id, email, password_hash, credits, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, email, password_hash, DEFAULT_FREE_CREDITS, time.time()),
            )
        except sqlite3.IntegrityError:
            raise ValueError("该邮箱已被注册")
    return {"id": user_id, "email": email, "credits": DEFAULT_FREE_CREDITS}


def get_user_by_email(email: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    return dict(row) if row else None


def get_user_by_id(user_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def deduct_credit(user_id: str, count: int = 1) -> bool:
    """
    原子扣减生成额度（默认1次，批量生成可一次扣 N 次）。
    用 SQL 的 WHERE credits >= ? 做原子性检查，避免并发请求读到旧值导致超扣。
    """
    if count <= 0:
        return True
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET credits = credits - ? WHERE id = ? AND credits >= ?", (count, user_id, count)
        )
        return cur.rowcount > 0


def refund_credit(user_id: str, count: int = 1) -> None:
    """生成任务失败时退回额度，避免用户因系统故障白白损失次数"""
    if count <= 0:
        return
    with get_conn() as conn:
        conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (count, user_id))


def set_user_banned(user_id: str, banned: bool) -> dict | None:
    """封禁/解封账号：被封禁后登录与已签发的令牌都会被拒（见 deps.get_current_user）"""
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE users SET banned = ? WHERE id = ?", (1 if banned else 0, user_id))
    return get_user_by_id(user_id)


def is_user_banned(user: dict | None) -> bool:
    return bool(user and user.get("banned"))


def admin_set_credits(user_id: str, credits: int) -> dict | None:
    """直接把余额设置为指定值（区别于 admin_adjust_credits 的相对增减）"""
    credits = max(0, int(credits))
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE users SET credits = ? WHERE id = ?", (credits, user_id))
    return get_user_by_id(user_id)


def admin_adjust_credits(user_id: str, delta: int) -> dict | None:
    """
    运营后台：人工补/扣额度（客服补偿场景）。
    【如实说明】当前没有独立的操作审计表，谁在什么时候改的只记录在容器日志里；
    正式运营如果需要追责，应补一张 admin_actions 审计表。
    """
    if delta == 0:
        return get_user_by_id(user_id)
    with get_conn() as conn:
        row = conn.execute("SELECT credits FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        new_credits = max(0, row["credits"] + delta)
        conn.execute("UPDATE users SET credits = ? WHERE id = ?", (new_credits, user_id))
    return get_user_by_id(user_id)


def get_user_latest_paid_package(user_id: str) -> str | None:
    """该用户最近一笔已支付订单的套餐 ID（用于按套餐分级配额），没有则 None"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT package_id FROM orders WHERE user_id = ? AND status = 'paid' "
            "ORDER BY COALESCE(paid_at, created_at) DESC LIMIT 1",
            (user_id,),
        ).fetchone()
    return row["package_id"] if row else None
