"""
运营管理端 CSRF 防护 + 单用户队列配额 的测试。

1) CSRF（app/csrf.py）
   - GET 页面下发 `admin_csrf` Cookie，并给每个 POST 表单注入隐藏 token；
   - 写请求必须让「表单 token」与「Cookie token」一致，否则 403，且不落库；
   - token 也支持通过 `X-CSRF-Token` 头提交（便于以后接 API 客户端）。

2) 单用户队列配额（config.MAX_ACTIVE_TASKS_PER_USER，默认 10）
   - 防止一个账号把全局队列占满，导致其他用户全部 429；
   - 报错信息要告诉用户"还能再提交几条"。
"""
import os
import re
import sys
import time
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import auth, config, db  # noqa: E402
from app.main import app  # noqa: E402
from tests.admin_helper import CsrfTestClient, login_admin  # noqa: E402

ADMIN_EMAIL = "csrf-admin@example.com"
USER_EMAIL = "quota-user@example.com"
OTHER_EMAIL = "quota-other@example.com"
PASSWORD = "test123456"

TOKEN_RE = re.compile(r'name="csrf" value="([^"]+)"')


def _user(email: str) -> dict:
    return db.get_user_by_email(email) or db.create_user(email, auth.hash_password(PASSWORD))


class CsrfTests(unittest.TestCase):
    def setUp(self):
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        self.admin = _user(ADMIN_EMAIL)
        self.client = CsrfTestClient(app)
        login_admin(self.client, ADMIN_EMAIL, PASSWORD)

    # ---------- token 下发与注入 ----------

    def test_login_page_sets_cookie_and_hidden_field(self):
        fresh = TestClient(app)
        page = fresh.get("/admin/login")
        self.assertEqual(page.status_code, 200)
        self.assertTrue(fresh.cookies.get("admin_csrf"))
        self.assertRegex(page.text, r'name="csrf" value="[^"]+"')

    def test_every_post_form_has_token(self):
        page = self.client.get("/admin/credits")
        self.assertEqual(page.status_code, 200)
        forms = re.findall(r"<form\b[^>]*method=[\"']post[\"']", page.text, re.IGNORECASE)
        tokens = re.findall(r'name="csrf" value="[^"]+"', page.text)
        self.assertGreater(len(forms), 0)
        self.assertEqual(len(forms), len(tokens))

    # ---------- 校验 ----------

    def test_post_without_token_rejected_and_not_applied(self):
        before = db.get_user_by_id(self.admin["id"])["credits"]
        resp = self.client.post("/admin/credits/default", data={"cost": "9", "csrf": ""},
                                follow_redirects=False)
        self.assertEqual(resp.status_code, 403)
        self.assertIn("CSRF", resp.text)
        self.assertNotEqual(db.get_settings("credit.").get("credit.default"), "9")
        # 被拒的写操作不能有任何副作用（余额也不能动）
        self.assertEqual(db.get_user_by_id(self.admin["id"])["credits"], before)

    def test_post_with_wrong_token_rejected(self):
        resp = self.client.post("/admin/credits/default", data={"cost": "9", "csrf": "forged"},
                                follow_redirects=False)
        self.assertEqual(resp.status_code, 403)

    def test_post_with_valid_token_applies(self):
        token = self.client.fetch_csrf_token("/admin/credits")
        resp = self.client.post("/admin/credits/default", data={"cost": "4", "csrf": token},
                                follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(db.get_settings("credit.").get("credit.default"), "4")
        db.delete_setting("credit.default")

    def test_token_via_header_also_accepted(self):
        token = self.client.fetch_csrf_token("/admin/dialog")
        resp = self.client.post("/admin/dialog",
                                data={"tone": "plain", "platform": "generic", "max_chars": "120",
                                      "cta": "", "banned_phrases": "", "extra_instructions": ""},
                                headers={"X-CSRF-Token": token}, follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        for key in list(db.get_settings("dialog.")):
            db.delete_setting(key)

    def test_logout_requires_token(self):
        """退出也是写操作，没有 token 不该生效"""
        fresh = CsrfTestClient(app)
        login_admin(fresh, ADMIN_EMAIL, PASSWORD)
        fresh.csrf_token = ""
        resp = fresh.post("/admin/logout", data={"csrf": "wrong"}, follow_redirects=False)
        self.assertEqual(resp.status_code, 403)

    def test_lost_token_recovers_by_refresh(self):
        """表单过期（Cookie 被清）时，重新取一次页面即可拿到新 token"""
        self.client.cookies.clear()
        self.client.csrf_token = ""
        token = self.client.fetch_csrf_token("/admin/login")
        self.assertTrue(token)
        resp = login_admin(self.client, ADMIN_EMAIL, PASSWORD)
        self.assertEqual(resp.status_code, 303)


class UserQuotaTests(unittest.TestCase):
    def setUp(self):
        self.user = _user(USER_EMAIL)
        self.other = _user(OTHER_EMAIL)
        for uid in (self.user["id"], self.other["id"]):
            with db.get_conn() as conn:
                conn.execute(
                    "UPDATE task_states SET status = 'failed' WHERE task_id IN "
                    "(SELECT task_id FROM generation_tasks WHERE user_id = ?) "
                    "AND status IN ('pending', 'running')",
                    (uid,),
                )
        db.admin_set_credits(self.user["id"], 200)
        db.admin_set_credits(self.other["id"], 200)
        self.headers = {"Authorization": f"Bearer {auth.create_token(self.user['id'], USER_EMAIL)}"}
        self.other_headers = {"Authorization": f"Bearer {auth.create_token(self.other['id'], OTHER_EMAIL)}"}
        self.client = TestClient(app)
        os.environ["APP_ENV"] = "development"

    def _make_active(self, user_id: str, count: int) -> list[str]:
        """造 count 条"正在跑"的任务（心跳新鲜）"""
        ids = []
        for _ in range(count):
            task_id = uuid.uuid4().hex[:12]
            db.create_task_state(task_id)
            db.record_generation_task(task_id, user_id, "占位文案", "big_text_flash", credits_used=0)
            db.update_task_state(task_id, status="running")
            ids.append(task_id)
        return ids

    def _generate(self, headers, text="测试文案"):
        return self.client.post("/api/generate", json={
            "text": text, "style_id": "big_text_flash",
        }, headers=headers)

    def test_global_queue_limit_still_first(self):
        """全局队列满了依旧 429（原有保护不变）"""
        with patch.object(db, "active_task_count", return_value=999), \
             patch.object(config, "get_max_queued_tasks", return_value=10):
            resp = self._generate(self.headers)
        self.assertEqual(resp.status_code, 429)
        self.assertIn("队列已满", resp.json()["detail"])

    def test_user_quota_blocks_when_reached(self):
        cap = config.get_max_active_tasks_per_user()
        self._make_active(self.user["id"], cap)
        with patch.object(db, "active_task_count", return_value=0):
            resp = self._generate(self.headers)
        self.assertEqual(resp.status_code, 429)
        self.assertIn(f"上限（{cap} 条", resp.json()["detail"])
        self.assertIn("可再提交 0 条", resp.json()["detail"])

    def test_quota_is_per_user_not_global(self):
        """别的用户占满配额，不影响我提交"""
        cap = config.get_max_active_tasks_per_user()
        self._make_active(self.other["id"], cap)
        with patch.object(db, "active_task_count", return_value=0), \
             patch.object(db, "user_active_task_count", side_effect=db.user_active_task_count), \
             patch("app.pipeline.run_pipeline"):
            resp = self._generate(self.headers)
        self.assertEqual(resp.status_code, 200, resp.text)

    def test_batch_respects_remaining_quota(self):
        cap = config.get_max_active_tasks_per_user()
        self._make_active(self.user["id"], cap - 2)      # 只剩 2 条额度
        with patch.object(db, "active_task_count", return_value=0):
            resp = self.client.post("/api/generate/batch", json={
                "texts": [f"批量文案{i}" for i in range(5)], "style_id": "big_text_flash",
            }, headers=self.headers)
        self.assertEqual(resp.status_code, 429)
        self.assertIn("可再提交 2 条", resp.json()["detail"])

    def test_stale_tasks_do_not_count_against_quota(self):
        """卡死任务（无心跳）不该长期占着用户配额"""
        ids = self._make_active(self.user["id"], 3)
        with db.get_conn() as conn:
            for task_id in ids:
                conn.execute("UPDATE task_states SET updated_at = ? WHERE task_id = ?",
                             (time.time() - 3600 * 6, task_id))
        self.assertEqual(db.user_active_task_count(self.user["id"]), 0)

    def test_system_status_exposes_quota(self):
        status = self.client.get("/api/system/status").json()
        self.assertEqual(status["max_active_tasks_per_user"], config.get_max_active_tasks_per_user())


if __name__ == "__main__":
    unittest.main()
