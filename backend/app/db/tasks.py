"""生成任务记录 + 任务状态机（task_states 表，取代过内存字典）。"""
import json
import time

from .core import get_conn, stale_task_seconds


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
            "SELECT g.*, s.status, s.error, s.usage_json, s.media_expired_at FROM generation_tasks g "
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


def media_task_index() -> dict[str, dict]:
    """
    给媒体过期清理用：task_id → {status, video_path, payload_json, media_expired_at}。

    只读一次全表比"每个目录查一次库"快得多（沙盒里 storage 下有两百个任务目录）。
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT task_id, status, video_path, payload_json, media_expired_at FROM task_states"
        ).fetchall()
    return {row["task_id"]: dict(row) for row in rows}


def active_source_ids() -> set[str]:
    """仍被排队/渲染中任务占用的源片 ID（过期清理要跳过它们，否则正在跑的任务会读不到文件）"""
    ids: set[str] = set()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT payload_json FROM task_states WHERE status IN ('pending', 'running')"
        ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except ValueError:
            continue
        source_id = payload.get("source_id")
        if source_id:
            ids.add(str(source_id))
    return ids


def mark_media_expired(task_id: str, cleared_video_path: str | None = None) -> None:
    """
    标记某个任务/源片的媒体已被清理：记时间戳，成片的 video_path 一并置空。

    记录本身一行都不删 —— 用户的历史列表要能看到"这条跑过、花了多少钱"，只是没有视频文件了。
    """
    with get_conn() as conn:
        if cleared_video_path is None:
            conn.execute(
                "UPDATE task_states SET media_expired_at = ? WHERE task_id = ?",
                (time.time(), task_id),
            )
        else:
            conn.execute(
                "UPDATE task_states SET media_expired_at = ?, video_path = NULL "
                "WHERE task_id = ? AND video_path = ?",
                (time.time(), task_id, cleared_video_path),
            )
