"""订单与支付状态（下单、支付回调、运营退款/补单）。"""
import time

from .core import get_conn


def create_order(order_id: str, user_id: str, package_id: str, amount_cents: int, credits: int, provider: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO orders (id, user_id, package_id, amount_cents, credits, status, provider, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
            (order_id, user_id, package_id, amount_cents, credits, provider, time.time()),
        )


def get_order(order_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return dict(row) if row else None


def mark_order_paid(order_id: str, provider_transaction_id: str | None = None) -> bool:
    """
    标记订单已支付并加上对应额度。用 WHERE status='pending' 做原子性检查，
    避免同一笔订单被支付回调重复触发导致额度被加两次（支付网关的回调
    偶尔会重试，这是真实场景里很容易踩的坑）。
    """
    with get_conn() as conn:
        order_row = conn.execute("SELECT * FROM orders WHERE id = ? AND status = 'pending'", (order_id,)).fetchone()
        if not order_row:
            return False
        conn.execute(
            "UPDATE orders SET status = 'paid', provider_transaction_id = ?, paid_at = ? WHERE id = ?",
            (provider_transaction_id, time.time(), order_id),
        )
        conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (order_row["credits"], order_row["user_id"]))
        return True


def admin_refund_order(order_id: str) -> dict | None:
    """
    订单退款：状态 paid -> refunded，并扣回当初赠送的额度（不会扣成负数）。
    只允许从 paid 退款，pending/已退款订单再退直接返回 None，避免重复扣额度。
    """
    with get_conn() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ? AND status = 'paid'", (order_id,)).fetchone()
        if not order:
            return None
        user = conn.execute("SELECT credits FROM users WHERE id = ?", (order["user_id"],)).fetchone()
        credits_now = user["credits"] if user else 0
        deduct = min(credits_now, order["credits"])
        conn.execute(
            "UPDATE orders SET status = 'refunded', refunded_at = ?, refund_credits_deducted = ? WHERE id = ?",
            (time.time(), deduct, order_id),
        )
        if deduct:
            conn.execute("UPDATE users SET credits = credits - ? WHERE id = ?", (deduct, order["user_id"]))
    return {"order_id": order_id, "credits_deducted": deduct, "amount_cents": order["amount_cents"]}


def admin_mark_order_paid(order_id: str, note: str = "") -> dict | None:
    """
    人工补单：用户已付款但支付回调没到账时，运营手动把 pending 订单标记为已支付并加额度。
    走和真实回调同一套原子更新（WHERE status='pending'），不会重复加额度。
    """
    with get_conn() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = ? AND status = 'pending'", (order_id,)).fetchone()
        if not order:
            return None
        conn.execute(
            "UPDATE orders SET status = 'paid', provider = 'manual', paid_at = ?, admin_note = ? WHERE id = ?",
            (time.time(), note, order_id),
        )
        conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (order["credits"], order["user_id"]))
    return {"order_id": order_id, "credits": order["credits"]}
