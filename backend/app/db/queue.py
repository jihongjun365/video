"""渲染队列（worker 化）：入队、抢占、释放、队列统计。"""
import json
import sqlite3
import time

from .core import _db_path, get_conn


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
    conn = sqlite3.connect(_db_path(), timeout=15, isolation_level=None)  # 手动控制事务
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
