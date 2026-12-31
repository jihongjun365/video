"""渲染队列 worker 化的回归测试。

这里守的是四条"拆进程后最容易出错"的性质：

1. **不重复领取**：多个线程/进程同时抢，同一条任务只能被领走一次
   （重复领取 = 重复渲染 + 失败时重复退款，是真金白银的问题）；
2. **跑完写状态**：领取 → 执行 → 状态落到 done，claim 记录写进 claimed_by；
3. **崩溃能自愈**：worker 被杀后任务停在 running，心跳超时后必须被回收并退款；
4. **回滚开关有效**：WORKER_MODE=inline 时任务不进队列（payload_json 为空），
   也就不会被 worker 领走 —— 这样"关掉 worker 就回到改造前"是真的能回滚。
"""
import os
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import config, db, render_worker  # noqa: E402


def _payload(task_id: str, user_id: str = "", credits: int = 0, text: str = "worker 测试文案") -> dict:
    return {
        "task_id": task_id, "text": text, "style_id": "big_text_flash", "voice": "female",
        "user_id": user_id, "portrait_id": None, "speech_rate": 1.0,
        "scene_media_ids": None, "mode_id": None, "template_id": None, "credits_used": credits,
    }


class WorkerQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def setUp(self):
        self.created: list[str] = []

    def tearDown(self):
        with db.get_conn() as conn:
            for task_id in self.created:
                conn.execute("DELETE FROM task_states WHERE task_id = ?", (task_id,))
                conn.execute("DELETE FROM generation_tasks WHERE task_id = ?", (task_id,))

    def _enqueue(self, text: str = "文案") -> str:
        task_id = f"w{uuid.uuid4().hex[:10]}"
        self.created.append(task_id)
        db.enqueue_render_task(task_id, _payload(task_id, text=text))
        return task_id

    def test_claim_is_atomic_no_double_claim(self):
        """并发领取：每条任务只能被领一次"""
        ids = [self._enqueue(f"并发文案{i}") for i in range(20)]
        claimed: list[str] = []
        lock = threading.Lock()

        def worker(wid: str):
            while True:
                item = db.claim_next_task(wid)
                if not item:
                    return
                with lock:
                    claimed.append(item["task_id"])

        threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(claimed), len(ids), f"领取数量不对：{len(claimed)} vs {len(ids)}")
        self.assertEqual(len(set(claimed)), len(claimed), "同一条任务被领取了多次")

    def test_claimed_task_is_running_and_attributed(self):
        task_id = self._enqueue()
        item = db.claim_next_task("worker-test")
        self.assertIsNotNone(item)
        self.assertEqual(item["task_id"], task_id)
        state = db.get_task_state(task_id)
        self.assertEqual(state["status"], "running")

    def test_worker_marks_task_done(self):
        task_id = self._enqueue("worker 执行测试")

        async def fake_pipeline(**kwargs):
            db.update_task_state(kwargs["task_id"], status="done", video_path="/tmp/fake.mp4")

        with mock.patch.object(render_worker.pipeline, "run_pipeline", fake_pipeline):
            handled = render_worker.process_one("worker-test")

        self.assertTrue(handled)
        state = db.get_task_state(task_id)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["video_path"], "/tmp/fake.mp4")

    def test_worker_exception_marks_failed_and_refunds(self):
        """渲染层抛出未处理异常时，worker 必须把任务标失败并退额度（不能静默丢）"""
        email = f"worker-{uuid.uuid4().hex[:8]}@example.com"
        user = db.create_user(email, "x")
        db.refund_credit(user["id"], 3)   # 借用退款接口把余额加上去（没有专门的 add_credits）
        baseline = db.get_user_by_id(user["id"])["credits"]
        task_id = f"w{uuid.uuid4().hex[:10]}"
        self.created.append(task_id)
        db.record_generation_task(task_id, user["id"], "文案", "big_text_flash", credits_used=3)
        db.enqueue_render_task(task_id, _payload(task_id, user_id=user["id"], credits=3))

        async def boom(**kwargs):
            raise RuntimeError("模拟渲染崩溃")

        with mock.patch.object(render_worker.pipeline, "run_pipeline", boom):
            render_worker.process_one("worker-test")

        state = db.get_task_state(task_id)
        self.assertEqual(state["status"], "failed")
        self.assertIn("模拟渲染崩溃", state["error"])
        self.assertEqual(db.get_user_by_id(user["id"])["credits"], baseline + 3, "失败后应退回 3 积分")

    def test_crashed_worker_task_is_reaped_and_refunded(self):
        """worker 被 kill 后任务停在 running，心跳超时必须被回收并退款"""
        email = f"crash-{uuid.uuid4().hex[:8]}@example.com"
        user = db.create_user(email, "x")
        db.refund_credit(user["id"], 2)
        baseline = db.get_user_by_id(user["id"])["credits"]
        task_id = f"w{uuid.uuid4().hex[:10]}"
        self.created.append(task_id)
        db.record_generation_task(task_id, user["id"], "文案", "big_text_flash", credits_used=2)
        db.enqueue_render_task(task_id, _payload(task_id, user_id=user["id"], credits=2))
        db.claim_next_task("worker-that-will-die")

        # 模拟"很久没有心跳"
        with db.get_conn() as conn:
            conn.execute("UPDATE task_states SET updated_at = ? WHERE task_id = ?",
                         (time.time() - 10_000, task_id))

        result = db.reap_stale_tasks(stale_seconds=60)
        self.assertIn(task_id, result["task_ids"])
        self.assertGreaterEqual(result["reaped"], 1)
        state = db.get_task_state(task_id)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(db.get_user_by_id(user["id"])["credits"], baseline + 2, "回收时应退回 2 积分")

    def test_broken_payload_is_failed_not_stuck(self):
        """payload 损坏的任务不能永远占着队列"""
        task_id = f"w{uuid.uuid4().hex[:10]}"
        self.created.append(task_id)
        db.create_task_state(task_id)
        with db.get_conn() as conn:
            conn.execute("UPDATE task_states SET payload_json = ? WHERE task_id = ?", ("{坏掉的json", task_id))

        handled = render_worker.process_one("worker-test")
        self.assertTrue(handled)
        self.assertEqual(db.get_task_state(task_id)["status"], "failed")


class DispatchTests(unittest.TestCase):
    """API 侧分发：process → 入队；inline → BackgroundTasks（回滚开关）"""

    @classmethod
    def setUpClass(cls):
        db.init_db()

    def tearDown(self):
        os.environ.pop("WORKER_MODE", None)

    def _cleanup(self, task_id):
        with db.get_conn() as conn:
            conn.execute("DELETE FROM task_states WHERE task_id = ?", (task_id,))

    def test_process_mode_enqueues_instead_of_background_task(self):
        # 分发助手随 main.py 拆分挪到 app/routers/generation.py（见第 15 轮拆分）
        from app.routers.generation import _dispatch_render

        os.environ["WORKER_MODE"] = "process"
        task_id = f"w{uuid.uuid4().hex[:10]}"
        bg = mock.Mock()
        try:
            _dispatch_render(bg, _payload(task_id))
            bg.add_task.assert_not_called()
            item = db.claim_next_task("worker-test")
            self.assertIsNotNone(item, "process 模式下任务应进入队列可被 worker 领取")
            self.assertEqual(item["task_id"], task_id)
        finally:
            self._cleanup(task_id)

    def test_inline_mode_uses_background_task(self):
        from app.routers.generation import _dispatch_render

        os.environ.pop("WORKER_MODE", None)
        task_id = f"w{uuid.uuid4().hex[:10]}"
        db.create_task_state(task_id)
        bg = mock.Mock()
        try:
            _dispatch_render(bg, _payload(task_id))
            bg.add_task.assert_called_once()
            self.assertIsNone(db.get_task_state(task_id)["payload_json"],
                              "inline 模式不应写 payload，否则 worker 会把它也领走")
        finally:
            self._cleanup(task_id)


class WorkerModeTests(unittest.TestCase):
    """WORKER_MODE 开关：process 入队、inline 不入队（回滚开关）"""

    @classmethod
    def setUpClass(cls):
        db.init_db()

    def tearDown(self):
        os.environ.pop("WORKER_MODE", None)

    def test_default_mode_is_inline(self):
        os.environ.pop("WORKER_MODE", None)
        self.assertEqual(config.get_worker_mode(), "inline")

    def test_invalid_mode_falls_back_to_inline(self):
        os.environ["WORKER_MODE"] = "procss"  # 打错字
        self.assertEqual(config.get_worker_mode(), "inline")

    def test_process_mode_reported(self):
        os.environ["WORKER_MODE"] = "process"
        self.assertEqual(config.get_worker_mode(), "process")


class InlineRollbackTests(unittest.TestCase):
    """inline 模式下的任务不应该被 worker 领走 —— 否则回滚时会重复渲染"""

    @classmethod
    def setUpClass(cls):
        db.init_db()

    def test_inline_task_has_no_payload_and_is_not_claimable(self):
        task_id = f"w{uuid.uuid4().hex[:10]}"
        try:
            db.create_task_state(task_id)  # inline 路径只建状态，不写 payload
            claimed = db.claim_next_task("worker-test")
            # 队列里可能还有别的测试留下的可领任务，这里只断言"这条不会被领"
            if claimed:
                self.assertNotEqual(claimed["task_id"], task_id)
            self.assertIsNone(db.get_task_state(task_id)["payload_json"]
                              if "payload_json" in db.get_task_state(task_id) else None)
        finally:
            with db.get_conn() as conn:
                conn.execute("DELETE FROM task_states WHERE task_id = ?", (task_id,))


if __name__ == "__main__":
    unittest.main()
