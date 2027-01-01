"""历史记录保留策略与查询索引的护栏测试。

两个问题都不是"功能 bug"，是**跑久了才会疼**的类型：
1. task_states/generation_tasks 只增不减，失败行会一直堆着（作者沙盒里 1299 行有 1253 行是
   测试残留的 failed），列表查询与队列计数都得扫全表；
2. 没有索引时 SQLite 会 `SCAN` 全表再建临时 B 树排序 —— 数据量小时看不出，量大就是肉眼可见的慢。

这里用结构化断言把两件事钉住：该删的删、不该删的不动、查询确实走索引。
"""
import os
import sys
import time
import unittest
import uuid

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import db  # noqa: E402


def _make_task(user_id: str, status: str, age_days: float) -> str:
    task_id = f"prune{uuid.uuid4().hex[:8]}"
    db.create_task_state(task_id)
    db.update_task_state(task_id, status=status)
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE task_states SET updated_at = ? WHERE task_id = ?",
            (time.time() - age_days * 86400, task_id),
        )
    db.record_generation_task(task_id, user_id, "测试文案", "card_host")
    return task_id


class PruneHistoryTests(unittest.TestCase):
    def setUp(self):
        self.uid = f"prune_{uuid.uuid4().hex[:8]}"

    def tearDown(self):
        # 清掉本用例造的数据，避免污染共享 SQLite
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT task_id FROM generation_tasks WHERE user_id = ?", (self.uid,)
            ).fetchall()
            for row in rows:
                conn.execute("DELETE FROM generation_tasks WHERE task_id = ?", (row["task_id"],))
                conn.execute("DELETE FROM task_states WHERE task_id = ?", (row["task_id"],))

    def test_only_old_failed_rows_are_removed(self):
        old_failed = _make_task(self.uid, "failed", 40)
        new_failed = _make_task(self.uid, "failed", 1)
        old_done = _make_task(self.uid, "done", 40)

        result = db.prune_history(days=30)
        self.assertGreaterEqual(result["task_rows"], 1)
        self.assertGreaterEqual(result["generation_rows"], 1)

        self.assertIsNone(db.get_task_state(old_failed))
        self.assertIsNotNone(db.get_task_state(new_failed))
        # 成功任务带着成片，是用户的历史资产，无论多老都不删
        self.assertIsNotNone(db.get_task_state(old_done))

        remaining = {row["task_id"] for row in db.list_user_tasks(self.uid, 20)}
        self.assertEqual(remaining, {new_failed, old_done})

    def test_dry_run_counts_without_deleting(self):
        old_failed = _make_task(self.uid, "failed", 45)
        result = db.prune_history(days=30, dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertGreaterEqual(result["task_rows"], 1)
        self.assertEqual(result["generation_rows"], 0)  # dry-run 不动 generation_tasks
        self.assertIsNotNone(db.get_task_state(old_failed))

    def test_zero_days_is_a_noop(self):
        """0 = 不清理：保留期配成 0 不能变成"删光所有失败任务"这种灾难行为"""
        old_failed = _make_task(self.uid, "failed", 400)
        result = db.prune_history(days=0)
        self.assertIsNone(result["cutoff"])
        self.assertEqual(result["task_rows"], 0)
        self.assertIsNotNone(db.get_task_state(old_failed))


class QueryPlanTests(unittest.TestCase):
    """索引不能只是"加了"，要确认查询计划真的用上了它"""

    @classmethod
    def setUpClass(cls):
        db.init_db()

    def test_indexes_exist(self):
        with db.get_conn() as conn:
            names = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
        self.assertIn("idx_generation_tasks_user_created", names)
        self.assertIn("idx_task_states_status_updated", names)

    def test_history_query_uses_index_without_temp_sort(self):
        sql = (
            "EXPLAIN QUERY PLAN SELECT g.*, s.status FROM generation_tasks g "
            "LEFT JOIN task_states s ON g.task_id = s.task_id "
            "WHERE g.user_id = ? ORDER BY g.created_at DESC LIMIT 20"
        )
        with db.get_conn() as conn:
            plan = " | ".join(str(r["detail"]) for r in conn.execute(sql, ("someone",)).fetchall())
        self.assertIn("idx_generation_tasks_user_created", plan)
        # 没有索引时这里是 SCAN g + USE TEMP B-TREE FOR ORDER BY
        self.assertNotIn("TEMP B-TREE", plan)

    def test_active_count_uses_index(self):
        sql = (
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM task_states "
            "WHERE status IN ('pending', 'running') AND updated_at >= ?"
        )
        with db.get_conn() as conn:
            plan = " | ".join(str(r["detail"]) for r in conn.execute(sql, (0,)).fetchall())
        self.assertIn("idx_task_states_status_updated", plan)
        self.assertNotIn("SCAN task_states", plan)


if __name__ == "__main__":
    unittest.main()
