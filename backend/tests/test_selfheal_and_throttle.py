"""
卡死任务自愈 + 登录/兑换限速 的测试。

背景（真实踩过的坑）：
- 渲染进程被杀死/容器重启后，task_states 里会残留 pending/running 行，
  既让 active_task_count 永久虚高（所有人 429），又让用户拿不回已扣的额度；
- /api/auth/login、/admin/login、/api/redeem 之前没有限速，可被字典暴力尝试。
"""
import os
import sys
import time
import unittest
import uuid

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import admin_console, auth, db, security  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_EMAIL = "selfheal-admin@example.com"
USER_EMAIL = "selfheal-user@example.com"
PASSWORD = "test123456"


def _uid() -> str:
    return uuid.uuid4().hex[:10]


class SelfHealTests(unittest.TestCase):
    def setUp(self):
        db.init_db()
        self.user = (db.get_user_by_email(USER_EMAIL)
                     or db.create_user(USER_EMAIL, auth.hash_password(PASSWORD)))
        db.admin_set_credits(self.user["id"], 0)

    def _make_task(self, credits_used: int, age_seconds: int, status: str = "pending") -> str:
        """造一条"看起来卡死"的任务：先建 state + generation_task，再把 updated_at 调到过去"""
        task_id = _uid()
        db.create_task_state(task_id)
        db.record_generation_task(task_id, self.user["id"], "测试文案", "big_text_flash",
                                  credits_used=credits_used)
        db.update_task_state(task_id, status=status)
        with db.get_conn() as conn:
            conn.execute("UPDATE task_states SET updated_at = ? WHERE task_id = ?",
                         (time.time() - age_seconds, task_id))
        return task_id

    def test_stale_task_not_counted_in_active_queue(self):
        """超过心跳时限的任务不再占用队列额度（否则用户永远 429）"""
        baseline = db.active_task_count()
        self._make_task(credits_used=3, age_seconds=3600 * 3)
        self.assertEqual(db.active_task_count(), baseline)

    def test_fresh_task_still_counts(self):
        baseline = db.active_task_count()
        self._make_task(credits_used=3, age_seconds=5)
        self.assertEqual(db.active_task_count(), baseline + 1)

    def test_reap_marks_failed_and_refunds_actual_price(self):
        task_id = self._make_task(credits_used=7, age_seconds=3600 * 3)
        before = db.get_user_by_id(self.user["id"])["credits"]
        result = db.reap_stale_tasks()
        self.assertGreaterEqual(result["reaped"], 1)
        self.assertIn(task_id, result["task_ids"])
        self.assertEqual(db.get_task_state(task_id)["status"], "failed")
        self.assertIn("自动清理", db.get_task_state(task_id)["error"])
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before + 7)

    def test_reap_ignores_running_task_with_heartbeat(self):
        self._make_task(credits_used=5, age_seconds=10, status="running")
        result = db.reap_stale_tasks()
        self.assertNotIn(self.db_ok_running_id(), result["task_ids"])

    def db_ok_running_id(self) -> str:
        with db.get_conn() as conn:
            row = conn.execute(
                "SELECT task_id FROM task_states WHERE status = 'running' ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        return row["task_id"] if row else ""

    def test_reap_does_not_double_refund(self):
        task_id = self._make_task(credits_used=4, age_seconds=3600 * 3)
        db.reap_stale_tasks()
        after_first = db.get_user_by_id(self.user["id"])["credits"]
        db.reap_stale_tasks()          # 第二次不应该再退
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], after_first)
        self.assertEqual(db.get_task_state(task_id)["status"], "failed")

    def test_retry_task_with_zero_credits_not_refunded(self):
        """管理端重跑的任务 credits_used=0，不该退款"""
        self._make_task(credits_used=0, age_seconds=3600 * 3)
        before = db.get_user_by_id(self.user["id"])["credits"]
        db.reap_stale_tasks()
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before)

    def test_touch_task_state_resets_clock(self):
        baseline = db.active_task_count()
        task_id = self._make_task(credits_used=2, age_seconds=3600 * 3)
        self.assertEqual(db.active_task_count(), baseline)
        db.touch_task_state(task_id)
        self.assertEqual(db.active_task_count(), baseline + 1)

    def test_admin_system_page_and_manual_reap(self):
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        admin = (db.get_user_by_email(ADMIN_EMAIL)
                 or db.create_user(ADMIN_EMAIL, auth.hash_password(PASSWORD)))
        client = TestClient(app)
        client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": PASSWORD},
                    follow_redirects=False)
        page = client.get("/admin/system")
        self.assertEqual(page.status_code, 200)
        self.assertIn("任务队列自愈", page.text)
        self.assertIn("清理卡死任务并退款", page.text)
        resp = client.post("/admin/system/reap-tasks", follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(resp.headers["location"], "/admin/system")


class ThrottleTests(unittest.TestCase):
    def setUp(self):
        db.init_db()
        self.client = TestClient(app)
        security.login_limiter.clear_all()
        security.redeem_limiter.clear_all()
        for key in list(db.get_settings("redeem.")) + list(db.get_settings("dialog.")):
            db.delete_setting(key)
        self.user = (db.get_user_by_email(USER_EMAIL)
                     or db.create_user(USER_EMAIL, auth.hash_password(PASSWORD)))

    def tearDown(self):
        security.login_limiter.clear_all()
        security.redeem_limiter.clear_all()

    def test_login_locked_after_max_failures(self):
        limit = security.login_limiter.max_attempts
        for _ in range(limit):
            resp = self.client.post("/api/auth/login",
                                    json={"email": USER_EMAIL, "password": "wrong-password"})
            self.assertEqual(resp.status_code, 401)
        blocked = self.client.post("/api/auth/login",
                                   json={"email": USER_EMAIL, "password": PASSWORD})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("失败次数过多", blocked.json()["detail"])
        self.assertIn("Retry-After", blocked.headers)

    def test_successful_login_resets_counter(self):
        for _ in range(security.login_limiter.max_attempts - 1):
            self.client.post("/api/auth/login", json={"email": USER_EMAIL, "password": "wrong"})
        ok = self.client.post("/api/auth/login", json={"email": USER_EMAIL, "password": PASSWORD})
        self.assertEqual(ok.status_code, 200)
        # 计数被清零：再错一次不会立刻被锁
        again = self.client.post("/api/auth/login", json={"email": USER_EMAIL, "password": "wrong"})
        self.assertEqual(again.status_code, 401)

    def test_admin_login_throttled(self):
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        limit = security.login_limiter.max_attempts
        resp = None
        for _ in range(limit):
            resp = self.client.post("/admin/login",
                                    data={"email": ADMIN_EMAIL, "password": "wrong"})
        resp = self.client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": "wrong"})
        self.assertEqual(resp.status_code, 200)      # 表单页就地提示，不跳转
        self.assertIn("失败次数过多", resp.text)

    def test_redeem_wrong_codes_throttled(self):
        token = auth.create_token(self.user["id"], self.user["email"])
        headers = {"Authorization": f"Bearer {token}"}
        limit = security.redeem_limiter.max_attempts
        for _ in range(limit):
            resp = self.client.post("/api/redeem", json={"code": f"NOPE{_uid()}"}, headers=headers)
            self.assertEqual(resp.status_code, 400)
        blocked = self.client.post("/api/redeem", json={"code": "ANYCODE"}, headers=headers)
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("尝试次数过多", blocked.json()["detail"])

    def test_redeem_valid_code_resets_counter(self):
        token = auth.create_token(self.user["id"], self.user["email"])
        headers = {"Authorization": f"Bearer {token}"}
        # 错几次但没到上限
        for _ in range(security.redeem_limiter.max_attempts - 1):
            self.client.post("/api/redeem", json={"code": f"BAD{_uid()}"}, headers=headers)
        code = f"OK{_uid().upper()}"
        db.create_redemption_code(code, 5)
        ok = self.client.post("/api/redeem", json={"code": code}, headers=headers)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["credits_added"], 5)
        # 重置后还能继续试（不会立刻被锁）
        after = self.client.post("/api/redeem", json={"code": f"BAD{_uid()}"}, headers=headers)
        self.assertEqual(after.status_code, 400)


if __name__ == "__main__":
    unittest.main()
