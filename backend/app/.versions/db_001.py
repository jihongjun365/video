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
