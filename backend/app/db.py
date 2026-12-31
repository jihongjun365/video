"""
轻量用户系统的数据层 —— 用 SQLite（单文件数据库，无需额外部署数据库服务），
存用户账号（含生成额度）和生成任务记录（用于后续查历史/审计，不是实时状态源，
实时任务状态仍由 pipeline.TASKS 内存字典承担，见 pipeline.py 顶部注释）。

【如实说明，这是MVP级别的简化，不是生产级数据库方案】
SQLite 单文件数据库在写入并发量变大、多进程部署(多个uvicorn worker)时会有
锁等待问题。正式商业化上线、流量变大后，建议换成 PostgreSQL/MySQL，
这里的函数签名基本不用变，换底层连接方式即可。
"""
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage", "app.db")

DEFAULT_FREE_CREDITS = 5  # 新用户注册赠送的免费生成次数，可按需调整


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                credits INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS generation_tasks (
                task_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                text TEXT NOT NULL,
                style_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                package_id TEXT NOT NULL,
                amount_cents INTEGER NOT NULL,
                credits INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                provider TEXT NOT NULL DEFAULT 'mock',
                provider_transaction_id TEXT,
                created_at REAL NOT NULL,
                paid_at REAL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS redemption_codes (
                code TEXT PRIMARY KEY,
                credits INTEGER NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1,
                used_count INTEGER NOT NULL DEFAULT 0,
                expires_at REAL,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS redemption_records (
                id TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                user_id TEXT NOT NULL,
                redeemed_at REAL NOT NULL,
                UNIQUE(code, user_id)
            )
        """)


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


def deduct_credit(user_id: str) -> bool:
    """
    扣减1次生成额度。返回 False 表示额度不足（不会扣成负数）。
    用 SQL 的 WHERE credits > 0 做原子性检查，避免并发请求读到旧值导致超扣。
    """
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET credits = credits - 1 WHERE id = ? AND credits > 0", (user_id,)
        )
        return cur.rowcount > 0


def refund_credit(user_id: str) -> None:
    """生成任务失败时退回额度，避免用户因系统故障白白损失次数"""
    with get_conn() as conn:
        conn.execute("UPDATE users SET credits = credits + 1 WHERE id = ?", (user_id,))


def record_generation_task(task_id: str, user_id: str, text: str, style_id: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO generation_tasks (task_id, user_id, text, style_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (task_id, user_id, text, style_id, time.time()),
        )


def list_user_tasks(user_id: str, limit: int = 20) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM generation_tasks WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------- 订单与支付 ----------------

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


def admin_stats() -> dict:
    """管理后台统计：用户数、总营收、生成任务数、已支付订单数"""
    with get_conn() as conn:
        user_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        task_count = conn.execute("SELECT COUNT(*) AS c FROM generation_tasks").fetchone()["c"]
        paid_orders = conn.execute("SELECT COUNT(*) AS c, COALESCE(SUM(amount_cents), 0) AS total FROM orders WHERE status = 'paid'").fetchone()
        pending_orders = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'pending'").fetchone()["c"]
    return {
        "user_count": user_count,
        "generation_count": task_count,
        "paid_order_count": paid_orders["c"],
        "total_revenue_cents": paid_orders["total"],
        "pending_order_count": pending_orders,
    }


# ---------------- 兑换码 ----------------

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
