"""
数据层的连接与建表 —— 第 18 轮把 1005 行的 `app/db.py` 按领域拆成 `app/db/` 包之后的 `core`。

**库文件路径故意延迟取值**：测试里用 `patch.object(db, "DB_PATH", tmp)` 指向临时库，
所以 `DB_PATH` 留在包（`app/db/__init__.py`）上，这里每次调用都去包里现取，
否则一旦在导入时把值固定下来，patch 就会失效（全量测试会直接写脏开发库）。
"""
import os
import sqlite3
from contextlib import contextmanager


def _db_path() -> str:
    from . import DB_PATH  # 调用时取包属性，保证 patch.object(db, "DB_PATH") 生效
    return DB_PATH


@contextmanager
def get_conn():
    conn = sqlite3.connect(_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    os.makedirs(os.path.dirname(_db_path()), exist_ok=True)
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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_states (
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                video_path TEXT,
                error TEXT,
                qc_json TEXT,
                is_real_tts INTEGER,
                content_source TEXT,
                tts_provider TEXT,
                updated_at REAL NOT NULL,
                payload_json TEXT,
                claimed_by TEXT,
                stage TEXT,
                usage_json TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS admin_actions (
                id TEXT PRIMARY KEY,
                admin_email TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT,
                detail TEXT,
                created_at REAL NOT NULL
            )
        """)
        # 索引：history 列表按 (user_id, created_at) 查，队列计数/自愈按 (status, updated_at) 查。
        # 没有这两个索引时 SQLite 会 SCAN 全表 + 建临时 B 树排序，行数一多就是肉眼可见的慢。
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_generation_tasks_user_created "
            "ON generation_tasks(user_id, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_states_status_updated "
            "ON task_states(status, updated_at)"
        )

    # 建完基础表之后交给迁移：补列 / 以后的改表都走 app/db/migrations.py 的编号迁移，
    # 版本号存在 SQLite 自带的 PRAGMA user_version 里（老库版本号是 0，靠迁移的幂等性追上）。
    from .migrations import apply_migrations

    result = apply_migrations(verbose=False)
    if result["applied"]:
        print(
            f"[db] 数据库版本 {result['from']} → {result['to']}，应用 {len(result['applied'])} 条迁移",
            flush=True,
        )


def stale_task_seconds() -> int:
    """任务多久没有心跳就算卡死（秒）。可用 TASK_STALE_SECONDS 调整，默认 30 分钟"""
    try:
        value = int(os.environ.get("TASK_STALE_SECONDS", "1800"))
    except ValueError:
        value = 1800
    return max(120, value)
