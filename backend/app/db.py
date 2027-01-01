"""
轻量用户系统的数据层 —— 用 SQLite（单文件数据库，无需额外部署数据库服务），
存用户账号（含生成额度）、生成任务记录、订单/兑换码，以及**持久化任务状态**
（task_states 表，取代原先的 pipeline.TASKS 内存字典，避免服务重启或多进程部署时
任务状态丢失/不一致）。

【如实说明，这仍是单机方案】
SQLite 单文件数据库在写入并发量变大、多机部署时会有锁等待问题；
这里通过 WAL 模式 + 连接超时缓解，正式商业化高并发时仍建议换成 PostgreSQL/MySQL，
函数签名基本不用变，换底层连接方式即可。
"""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage", "app.db")

DEFAULT_FREE_CREDITS = 5  # 新用户注册赠送的免费生成次数，可按需调整


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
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

        # 兼容已有数据库：按需补充新列
        existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(generation_tasks)").fetchall()}
        for col, col_def in (("mode_id", "TEXT"), ("template_id", "TEXT"), ("credits_used", "INTEGER DEFAULT 1")):
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE generation_tasks ADD COLUMN {col} {col_def}")

        state_cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_states)").fetchall()}
        for col, col_def in (
            ("payload_json", "TEXT"), ("claimed_by", "TEXT"), ("stage", "TEXT"), ("usage_json", "TEXT"),
        ):
            if col not in state_cols:
                conn.execute(f"ALTER TABLE task_states ADD COLUMN {col} {col_def}")

        user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "banned" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN banned INTEGER NOT NULL DEFAULT 0")

        order_cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
        for col, col_def in (("refunded_at", "REAL"), ("admin_note", "TEXT"), ("refund_credits_deducted", "INTEGER DEFAULT 0")):
            if col not in order_cols:
                conn.execute(f"ALTER TABLE orders ADD COLUMN {col} {col_def}")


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


def record_generation_task(
    task_id: str, user_id: str, text: str, style_id: str,
    mode_id: str | None = None, template_id: str | None = None, credits_used: int = 1,
) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO generation_tasks (task_id, user_id, text, style_id, created_at, mode_id, template_id, credits_used) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (task_id, user_id, text, style_id, time.time(), mode_id, template_id, credits_used),
        )


def get_generation_task(task_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM generation_tasks WHERE task_id = ?", (task_id,)).fetchone()
    return dict(row) if row else None


def list_user_tasks(user_id: str, limit: int = 20) -> list[dict]:
    """
    历史记录联查持久化任务状态，重启后仍能知道 done/failed。

    顺带把动态定价的账单（`usage_json.settlement`）一起带出来：用户在历史列表里
    最常问的就是"这条到底扣了几分"，不该还要点进任务详情才看得到。
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT g.*, s.status, s.error, s.usage_json FROM generation_tasks g "
            "LEFT JOIN task_states s ON g.task_id = s.task_id "
            "WHERE g.user_id = ? ORDER BY g.created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    out = []
    for row in rows:
        data = dict(row)
        raw = data.pop("usage_json", None)
        billing = None
        if raw:
            try:
                billing = (json.loads(raw) or {}).get("settlement")
            except ValueError:
                billing = None
        data["billing"] = billing if isinstance(billing, dict) else None
        out.append(data)
    return out


# ---------------- 持久化任务状态（取代内存字典） ----------------

def create_task_state(task_id: str) -> dict:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO task_states (task_id, status, updated_at) VALUES (?, 'pending', ?)",
            (task_id, time.time()),
        )
    return {"task_id": task_id, "status": "pending"}


def update_task_state(task_id: str, **fields) -> None:
    """只更新允许的字段，qc 字典序列化为 JSON"""
    # stage：给用户看的"现在做到哪一步"（检测气口 / 识别字幕 / 裁剪合成 / 质检），
    # 长视频一剪就是几十秒，只给 pending/running 两个状态等于让人盯着一动不动
    allowed = {
        "status", "video_path", "error", "qc", "is_real_tts", "content_source", "tts_provider", "stage", "usage",
    }
    items = {("qc_json" if k == "qc" else "usage_json" if k == "usage" else k): v for k, v in fields.items() if k in allowed}
    if not items:
        return
    for json_col in ("qc_json", "usage_json"):
        if json_col in items and isinstance(items[json_col], dict):
            items[json_col] = json.dumps(items[json_col], ensure_ascii=False)
    if "is_real_tts" in items and isinstance(items["is_real_tts"], bool):
        items["is_real_tts"] = int(items["is_real_tts"])
    items["updated_at"] = time.time()
    set_clause = ", ".join(f"{k} = ?" for k in items)
    with get_conn() as conn:
        conn.execute(f"UPDATE task_states SET {set_clause} WHERE task_id = ?", (*items.values(), task_id))


def get_task_state(task_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM task_states WHERE task_id = ?", (task_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data.pop("updated_at", None)
    if data.get("usage_json"):
        try:
            data["usage"] = json.loads(data["usage_json"])
        except ValueError:
            data["usage"] = None
    data.pop("usage_json", None)
    if "qc_json" in data:
        raw_qc = data.pop("qc_json")
        try:
            data["qc"] = json.loads(raw_qc) if raw_qc else None
        except ValueError:
            data["qc"] = None
    if data.get("is_real_tts") is not None:
        data["is_real_tts"] = bool(data["is_real_tts"])
    return data


def stale_task_seconds() -> int:
    """任务多久没有心跳就算卡死（秒）。可用 TASK_STALE_SECONDS 调整，默认 30 分钟"""
    try:
        value = int(os.environ.get("TASK_STALE_SECONDS", "1800"))
    except ValueError:
        value = 1800
    return max(120, value)


def prune_history(days: int = 30, dry_run: bool = False) -> dict:
    """
    清理超过保留期的**失败**任务记录（成功任务不动：它们带着成片，是用户的历史资产）。

    只删 failed 是刻意的：失败行没有任何产物，用户点进去也只会看到一条报错；
    而它们会一直堆在 task_states 里拖慢列表查询、队列计数和自愈扫描。
    同一 task_id 的 generation_tasks 行一并删除（否则历史列表会留下"有记录无状态"的空条目）。

    返回 {"cutoff", "task_rows", "generation_rows", "dry_run"}；dry_run=True 时只统计不删。
    """
    if days <= 0:
        return {"cutoff": None, "task_rows": 0, "generation_rows": 0, "dry_run": dry_run}
    cutoff = time.time() - days * 86400
    with get_conn() as conn:
        stale_ids = [
            r["task_id"]
            for r in conn.execute(
                "SELECT task_id FROM task_states WHERE status = 'failed' AND updated_at < ?",
                (cutoff,),
            ).fetchall()
        ]
        if not stale_ids or dry_run:
            return {"cutoff": cutoff, "task_rows": len(stale_ids), "generation_rows": 0, "dry_run": dry_run}

        # 分批删，避免一条 SQL 里塞几千个占位符撞上 SQLite 的参数上限
        task_rows = generation_rows = 0
        for start in range(0, len(stale_ids), 500):
            chunk = stale_ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            task_rows += conn.execute(
                f"DELETE FROM task_states WHERE task_id IN ({placeholders})", chunk
            ).rowcount
            generation_rows += conn.execute(
                f"DELETE FROM generation_tasks WHERE task_id IN ({placeholders})", chunk
            ).rowcount
    return {"cutoff": cutoff, "task_rows": task_rows, "generation_rows": generation_rows, "dry_run": dry_run}


def has_active_task_for_source(source_id: str) -> bool:
    """
    是否还有排队/进行中的任务在用这条原片（用于拒绝删除原片）。

    payload_json 里就存着 source_id，直接 LIKE 匹配即可；只查 pending/running 两种状态，
    量很小（队列本来就不该长），不需要为它单独建表或索引。
    """
    if not source_id:
        return False
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM task_states "
            "WHERE status IN ('pending', 'running') AND payload_json LIKE ?",
            (f'%{source_id}%',),
        ).fetchone()
    return bool(row and row["c"])


def active_task_count(stale_seconds: int | None = None) -> int:
    """
    当前 pending/running 的任务数，用于保护单机渲染并发。

    只统计**近期还有心跳**的任务：进程崩溃/被重启后残留的 pending 行不该永久占满队列，
    否则所有人都会一直收到 429（这是真实踩过的坑：卡住的任务既拦住新提交，积分也不退）。
    卡死任务的清理与退款见 reap_stale_tasks()。
    """
    cutoff = time.time() - (stale_seconds or stale_task_seconds())
    with get_conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM task_states "
            "WHERE status IN ('pending', 'running') AND updated_at >= ?",
            (cutoff,),
        ).fetchone()["c"]


def user_active_task_count(user_id: str, stale_seconds: int | None = None) -> int:
    """
    该用户名下仍在跑（有心跳）的任务数，用于**单用户公平配额**：
    没有这个限制时，一个账号提交几十条就能把全局队列占满，其他用户全部 429。
    """
    cutoff = time.time() - (stale_seconds or stale_task_seconds())
    with get_conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM task_states s "
            "JOIN generation_tasks g ON g.task_id = s.task_id "
            "WHERE g.user_id = ? AND s.status IN ('pending', 'running') AND s.updated_at >= ?",
            (user_id, cutoff),
        ).fetchone()["c"]


def touch_task_state(task_id: str) -> None:
    """渲染过程中的心跳：只刷新 updated_at，让等得久的正常任务不被误判为卡死"""
    with get_conn() as conn:
        conn.execute(
            "UPDATE task_states SET updated_at = ? WHERE task_id = ?", (time.time(), task_id)
        )


# ---------------- 渲染队列（worker 化） ----------------
#
# 背景：渲染原来跑在 API 进程的 BackgroundTasks 里，一条视频就把整个事件循环与进程
# 的 CPU 占住，无法水平扩展。现在把"排队/领取"做成数据库里的一次原子操作：
#   API 只负责 enqueue（写 payload + status='pending'），
#   独立进程（python -m app.render_worker）用 claim_next_task() 原子领取后执行。
#
# 之所以用 SQLite 实现而不是 Redis：项目已经有 SQLite 这一份持久化状态，
# 多加一个中间件就多一处故障点与运维成本。claim 用 BEGIN IMMEDIATE 拿写锁，
# 多个 worker 并发领取不会拿到同一条（tests/test_render_worker.py 有并发验证）。
# 真要横向扩到多机 / 上万任务时再换 Redis/RQ，接口形状可以保持不变。

def enqueue_render_task(task_id: str, payload: dict) -> None:
    """把一条渲染任务写进队列（status=pending，payload 为 run_pipeline 的完整参数）"""
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO task_states (task_id, status, updated_at, payload_json, claimed_by) "
            "VALUES (?, 'pending', ?, ?, NULL)",
            (task_id, time.time(), json.dumps(payload, ensure_ascii=False)),
        )


def claim_next_task(worker_id: str) -> dict | None:
    """
    原子领取一条待渲染任务：先 SELECT，再在同一个写事务里 UPDATE 成 running。

    必须用 BEGIN IMMEDIATE：SQLite 默认的延迟事务在"读到之后、写之前"可能被别的
    worker 抢先写入，导致同一条任务被领两次（重复渲染 + 重复退款）。IMMEDIATE 在
    事务开始时就拿写锁，多个 worker 会自然串行化。

    返回 {"task_id", "payload"}，没有可领的任务时返回 None。
    """
    conn = sqlite3.connect(DB_PATH, timeout=15, isolation_level=None)  # 手动控制事务
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT task_id, payload_json FROM task_states "
            "WHERE status = 'pending' AND payload_json IS NOT NULL "
            "ORDER BY updated_at ASC LIMIT 1"
        ).fetchone()
        if not row:
            conn.execute("COMMIT")
            return None
        updated = conn.execute(
            "UPDATE task_states SET status = 'running', updated_at = ?, claimed_by = ? "
            "WHERE task_id = ? AND status = 'pending'",
            (time.time(), worker_id, row["task_id"]),
        ).rowcount
        conn.execute("COMMIT")
        if not updated:
            # 理论上不会发生（已经持有写锁），保险起见当作没领到
            return None
        try:
            payload = json.loads(row["payload_json"])
        except ValueError:
            payload = None
        return {"task_id": row["task_id"], "payload": payload}
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def release_task(task_id: str, reason: str = "") -> None:
    """把领取失败/进程优雅退出时没跑完的任务放回队列，交由其他 worker 重试"""
    with get_conn() as conn:
        conn.execute(
            "UPDATE task_states SET status = 'pending', claimed_by = NULL, updated_at = ?, error = ? "
            "WHERE task_id = ? AND status = 'running'",
            (time.time(), reason or None, task_id),
        )


def queue_stats() -> dict:
    """队列概况（管理端 / 状态接口展示用）"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM task_states WHERE payload_json IS NOT NULL GROUP BY status"
        ).fetchall()
    by_status = {r["status"]: r["c"] for r in rows}
    return {
        "pending": by_status.get("pending", 0),
        "running": by_status.get("running", 0),
        "done": by_status.get("done", 0),
        "failed": by_status.get("failed", 0),
    }


def count_stale_tasks(stale_seconds: int | None = None) -> int:
    """卡死任务数（超过心跳时限仍是 pending/running），管理端展示用"""
    cutoff = time.time() - (stale_seconds or stale_task_seconds())
    with get_conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM task_states "
            "WHERE status IN ('pending', 'running') AND updated_at < ?",
            (cutoff,),
        ).fetchone()["c"]


def reap_stale_tasks(stale_seconds: int | None = None) -> dict:
    """
    把卡死的任务标记为 failed 并**按实际单价退款**，返回处理结果。

    典型场景：渲染进程 OOM 被杀、容器重启、开发环境热重载——任务停在 pending/running，
    用户既拿不到视频，额度也退不回来。这里做一次自愈：
    - 只处理超过心跳时限的 pending/running；
    - 退款金额取 generation_tasks.credits_used（管理端重跑的任务为 0，不会误退）；
    - 用 SQL 的 updated_at 条件做二次确认，避免把刚心跳过的任务误杀。
    """
    cutoff = time.time() - (stale_seconds or stale_task_seconds())
    reaped: list[str] = []
    refunded = 0
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT s.task_id, g.user_id, COALESCE(g.credits_used, 1) AS credits_used
               FROM task_states s LEFT JOIN generation_tasks g ON g.task_id = s.task_id
               WHERE s.status IN ('pending', 'running') AND s.updated_at < ?""",
            (cutoff,),
        ).fetchall()
        for row in rows:
            cursor = conn.execute(
                "UPDATE task_states SET status = 'failed', error = ?, updated_at = ? "
                "WHERE task_id = ? AND status IN ('pending', 'running') AND updated_at < ?",
                (
                    "任务超时未完成（进程中断或长时间无响应），系统已自动清理并退还额度",
                    time.time(),
                    row["task_id"],
                    cutoff,
                ),
            )
            if cursor.rowcount == 0:      # 并发下已被别处更新，跳过退款
                continue
            credits_used = int(row["credits_used"] or 0)
            if row["user_id"] and credits_used > 0:
                conn.execute(
                    "UPDATE users SET credits = credits + ? WHERE id = ?",
                    (credits_used, row["user_id"]),
                )
                refunded += credits_used
            reaped.append(row["task_id"])
    return {"reaped": len(reaped), "refunded_credits": refunded, "task_ids": reaped}


def get_user_usage_stats(user_id: str) -> dict:
    """用户自身的用量统计（今日/累计生成数，P2 团队与用量基础）"""
    today_start = time.time() - (time.time() % 86400)
    with get_conn() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM generation_tasks WHERE user_id = ?", (user_id,)
        ).fetchone()["c"]
        today = conn.execute(
            "SELECT COUNT(*) AS c FROM generation_tasks WHERE user_id = ? AND created_at >= ?",
            (user_id, today_start),
        ).fetchone()["c"]
    return {"total_generations": total, "today_generations": today}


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


# ---------------- 运营操作（退款/补单/封禁/删除/审计） ----------------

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


# ---------------- 应用设置（积分规则等运行期可改的配置） ----------------

def get_settings(prefix: str = "") -> dict[str, str]:
    with get_conn() as conn:
        if prefix:
            rows = conn.execute(
                "SELECT key, value FROM app_settings WHERE key LIKE ?", (f"{prefix}%",)
            ).fetchall()
        else:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, str(value), time.time()),
        )


def delete_setting(key: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))


def admin_set_credits(user_id: str, credits: int) -> dict | None:
    """直接把余额设置为指定值（区别于 admin_adjust_credits 的相对增减）"""
    credits = max(0, int(credits))
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE users SET credits = ? WHERE id = ?", (credits, user_id))
    return get_user_by_id(user_id)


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


def recent_usage(limit: int = 500) -> list[dict]:
    """最近 N 条带用量记录的任务（动态定价对账/成本统计用）"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT task_id, usage_json FROM task_states WHERE usage_json IS NOT NULL "
            "ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for row in rows:
        try:
            usage = json.loads(row["usage_json"] or "{}")
        except ValueError:
            continue
        if isinstance(usage, dict):
            out.append({"task_id": row["task_id"], **usage})
    return out


def get_user_latest_paid_package(user_id: str) -> str | None:
    """该用户最近一笔已支付订单的套餐 ID（用于按套餐分级配额），没有则 None"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT package_id FROM orders WHERE user_id = ? AND status = 'paid' "
            "ORDER BY COALESCE(paid_at, created_at) DESC LIMIT 1",
            (user_id,),
        ).fetchone()
    return row["package_id"] if row else None


# ---------------- 兑换码 ----------------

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
        from . import redeem_rules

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
