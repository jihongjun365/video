"""兑换码：生成、核销、记录。"""
import sqlite3
import time
import uuid

from .core import get_conn


def create_redemption_code(code: str, credits: int, max_uses: int = 1, expires_at: float | None = None) -> None:
    with get_conn() as conn:
        try:
            conn.execute(
                "INSERT INTO redemption_codes (code, credits, max_uses, used_count, expires_at, created_at) "
                "VALUES (?, ?, ?, 0, ?, ?)",
                (code, credits, max_uses, expires_at, time.time()),
            )
        except sqlite3.IntegrityError:
            raise ValueError("该兑换码已存在")


def count_user_redemptions(user_id: str) -> int:
    """该用户累计成功兑换过的码数量（用于"每人最多兑换几个码"的规则校验）"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM redemption_records WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["c"] if row else 0


def list_redemption_records(limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """运营后台：兑换记录（谁在什么时候用了哪个码），便于排查纠纷"""
    with get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM redemption_records").fetchone()["c"]
        rows = conn.execute(
            """SELECT r.code, r.redeemed_at, r.user_id, u.email, c.credits
               FROM redemption_records r
               LEFT JOIN users u ON u.id = r.user_id
               LEFT JOIN redemption_codes c ON c.code = r.code
               ORDER BY r.redeemed_at DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
    return [dict(r) for r in rows], total


def redeem_code(code: str, user_id: str) -> dict:
    """
    核销兑换码并发放额度。做了3层检查：码是否存在、是否过期、是否超过使用上限，
    以及同一用户是否已经用过这个码（靠 redemption_records 的UNIQUE约束防重复）。
    返回 {"credits": 发放的额度数}，失败时抛 ValueError 带具体原因。
    """
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM redemption_codes WHERE code = ?", (code,)).fetchone()
        if not row:
            raise ValueError("兑换码不存在")
        if row["expires_at"] and row["expires_at"] < time.time():
            raise ValueError("兑换码已过期")
        if row["used_count"] >= row["max_uses"]:
            raise ValueError("兑换码已达使用上限")

        # 兑换规则：每个账号最多可兑换多少个码（0 表示不限）
        from .. import redeem_rules  # 拆分后 . 指 app.db，跨到 app.* 必须写 ..

        per_user_limit = redeem_rules.get_rules()["per_user_limit"]
        if per_user_limit > 0:
            used = conn.execute(
                "SELECT COUNT(*) AS c FROM redemption_records WHERE user_id = ?", (user_id,)
            ).fetchone()["c"]
            if used >= per_user_limit:
                raise ValueError(f"每个账号最多可兑换 {per_user_limit} 个兑换码，你已达到上限")

        try:
            conn.execute(
                "INSERT INTO redemption_records (id, code, user_id, redeemed_at) VALUES (?, ?, ?, ?)",
                (uuid.uuid4().hex[:16], code, user_id, time.time()),
            )
        except sqlite3.IntegrityError:
            raise ValueError("你已经使用过这个兑换码了")

        conn.execute("UPDATE redemption_codes SET used_count = used_count + 1 WHERE code = ?", (code,))
        conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (row["credits"], user_id))

    return {"credits": row["credits"]}
