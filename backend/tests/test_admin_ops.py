"""
运营操作验证：CSV 导出、订单退款/补单、任务重跑/删除、用户封禁、渠道统计、操作审计。
"""
import os
import sys
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.admin_helper import CsrfTestClient, login_admin

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import auth, db  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_EMAIL = "ops-test-admin@example.com"
USER_EMAIL = "ops-test-user@example.com"
PASSWORD = "test123456"


def _make_user(email: str) -> dict:
    user = db.get_user_by_email(email)
    if not user:
        user = db.create_user(email, auth.hash_password(PASSWORD))
    return user


class AdminOpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def setUp(self):
        self.env = patch.dict(os.environ, {"ADMIN_EMAILS": ADMIN_EMAIL}, clear=False)
        self.env.start()
        _make_user(ADMIN_EMAIL)
        self.user = _make_user(USER_EMAIL)
        db.set_user_banned(self.user["id"], False)
        self.client = CsrfTestClient(app)
        login_admin(self.client, ADMIN_EMAIL, PASSWORD)

    def tearDown(self):
        self.env.stop()

    # ---------------- 订单：退款 / 补单 ----------------

    def _create_order(self, credits=50, amount=3900, status="pending") -> str:
        order_id = uuid.uuid4().hex[:12]
        db.create_order(order_id, self.user["id"], "pkg_basic", amount, credits, "alipay")
        if status == "paid":
            db.mark_order_paid(order_id, "txn-test")
        return order_id

    def test_mark_paid_adds_credits_once(self):
        order_id = self._create_order()
        before = db.get_user_by_id(self.user["id"])["credits"]
        res = self.client.post(f"/admin/orders/{order_id}/mark-paid", data={"note": "线下转账"},
                               follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(db.get_order(order_id)["status"], "paid")
        self.assertEqual(db.get_order(order_id)["provider"], "manual")
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before + 50)

        # 重复补单不会再加额度（WHERE status='pending' 的原子保护）
        self.client.post(f"/admin/orders/{order_id}/mark-paid", data={}, follow_redirects=False)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before + 50)

    def test_refund_deducts_credits_and_is_idempotent(self):
        order_id = self._create_order(status="paid")
        before = db.get_user_by_id(self.user["id"])["credits"]
        res = self.client.post(f"/admin/orders/{order_id}/refund", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        order = db.get_order(order_id)
        self.assertEqual(order["status"], "refunded")
        self.assertTrue(order["refunded_at"])
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before - 50)

        # 二次退款不再扣额度
        self.client.post(f"/admin/orders/{order_id}/refund", follow_redirects=False)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before - 50)

    def test_refund_never_goes_negative(self):
        order_id = self._create_order(credits=9999, status="paid")
        db.admin_adjust_credits(self.user["id"], -db.get_user_by_id(self.user["id"])["credits"])  # 清零
        db.admin_refund_order(order_id)
        self.assertGreaterEqual(db.get_user_by_id(self.user["id"])["credits"], 0)

    def test_pending_order_cannot_be_refunded(self):
        order_id = self._create_order(status="pending")
        self.assertIsNone(db.admin_refund_order(order_id))
        self.assertEqual(db.get_order(order_id)["status"], "pending")

    # ---------------- 用户：封禁 / 解封 ----------------

    def test_ban_blocks_login_and_existing_token(self):
        token = auth.create_token(self.user["id"], self.user["email"])
        res = self.client.post(f"/admin/users/{self.user['id']}/ban", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertTrue(db.get_user_by_id(self.user["id"])["banned"])

        # 已签发的令牌立即失效
        r = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(r.status_code, 403)
        # 重新登录也被拒
        r = self.client.post("/api/auth/login", json={"email": USER_EMAIL, "password": PASSWORD})
        self.assertEqual(r.status_code, 403)

        # 解封后恢复
        self.client.post(f"/admin/users/{self.user['id']}/unban", follow_redirects=False)
        self.assertFalse(db.get_user_by_id(self.user["id"])["banned"])
        r = self.client.post("/api/auth/login", json={"email": USER_EMAIL, "password": PASSWORD})
        self.assertEqual(r.status_code, 200)

    def test_admin_cannot_ban_another_admin(self):
        other = _make_user(ADMIN_EMAIL)
        with patch.dict(os.environ, {"ADMIN_EMAILS": f"{ADMIN_EMAIL},{USER_EMAIL}"}, clear=False):
            self.client.post(f"/admin/users/{other['id']}/ban", follow_redirects=False)
        self.assertFalse(db.get_user_by_id(other["id"])["banned"])

    def test_banned_admin_cannot_enter_console(self):
        db.set_user_banned(_make_user(ADMIN_EMAIL)["id"], True)
        client = CsrfTestClient(app)
        res = login_admin(client, ADMIN_EMAIL, PASSWORD)
        self.assertEqual(res.status_code, 200)
        self.assertIn("已被封禁", res.text)
        db.set_user_banned(_make_user(ADMIN_EMAIL)["id"], False)

    # ---------------- 任务：删除 / 重跑 ----------------

    def _make_task(self, status="failed") -> str:
        task_id = uuid.uuid4().hex[:12]
        db.create_task_state(task_id)
        db.record_generation_task(task_id, self.user["id"], "测试文案", "card_host")
        db.update_task_state(task_id, status=status, error="boom")
        return task_id

    def test_delete_task_removes_records(self):
        task_id = self._make_task()
        res = self.client.post(f"/admin/tasks/{task_id}/delete", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertIsNone(db.get_task_state(task_id))
        self.assertIsNone(db.get_generation_task(task_id))

    def test_rerun_creates_new_task_without_charging_credits(self):
        task_id = self._make_task()
        before = db.get_user_by_id(self.user["id"])["credits"]
        with patch("app.pipeline.run_pipeline") as runner:
            res = self.client.post(f"/admin/tasks/{task_id}/rerun", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertTrue(runner.called)
        args = runner.call_args[0]
        self.assertIsNone(args[4], "重跑不应把 user_id 传进去，否则失败时会凭空退额度")
        self.assertNotEqual(args[0], task_id)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], before)
        # 原任务仍保留
        self.assertIsNotNone(db.get_task_state(task_id))

    def test_rerun_requires_login(self):
        """未登录写操作被拒绝：未带 CSRF token 时直接 403，绝不会真的重跑"""
        task_id = self._make_task()
        anon = TestClient(app)
        res = anon.post(f"/admin/tasks/{task_id}/rerun", follow_redirects=False)
        self.assertIn(res.status_code, (303, 403))
        if res.status_code == 303:
            self.assertEqual(res.headers["location"], "/admin/login")
        self.assertEqual(db.get_task_state(task_id)["status"], "failed")

    # ---------------- 渠道统计 ----------------

    def test_channel_stats_aggregates_by_provider_and_package(self):
        self._create_order(credits=10, amount=990, status="paid")
        self._create_order(credits=20, amount=3900, status="pending")
        stats = db.admin_channel_stats(30)
        providers = {r["name"]: r for r in stats["by_provider"]}
        self.assertIn("alipay", providers)
        self.assertGreaterEqual(providers["alipay"]["orders"], 2)
        self.assertGreaterEqual(providers["alipay"]["paid"], 1)
        packages = {r["name"]: r for r in stats["by_package"]}
        self.assertIn("pkg_basic", packages)
        res = self.client.get("/admin/channels")
        self.assertEqual(res.status_code, 200)
        self.assertIn("按支付渠道", res.text)

    # ---------------- CSV 导出 ----------------

    def test_csv_exports_are_downloadable_with_bom(self):
        self._create_order(status="paid")
        self._make_task()
        for path in ("/admin/export/users.csv", "/admin/export/orders.csv",
                     "/admin/export/tasks.csv", "/admin/export/codes.csv",
                     "/admin/export/channels.csv"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            self.assertIn("text/csv", res.headers["content-type"])
            self.assertIn("attachment", res.headers["content-disposition"])
            self.assertTrue(res.text.startswith("\ufeff"), f"{path} 缺少 UTF-8 BOM，Excel 会乱码")
            self.assertGreater(len(res.text.splitlines()), 1, f"{path} 只有表头")

    def test_csv_export_requires_login(self):
        anon = TestClient(app)
        res = anon.get("/admin/export/users.csv", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(res.headers["location"], "/admin/login")

    # ---------------- 审计 ----------------

    def test_every_write_action_is_audited(self):
        order_id = self._create_order(status="paid")
        self.client.post(f"/admin/orders/{order_id}/refund", follow_redirects=False)
        self.client.post(f"/admin/users/{self.user['id']}/ban", follow_redirects=False)
        self.client.post(f"/admin/users/{self.user['id']}/unban", follow_redirects=False)
        actions = {a["action"] for a in db.list_admin_actions(20)}
        self.assertIn("refund_order", actions)
        self.assertIn("ban_user", actions)
        self.assertIn("unban_user", actions)
        self.assertEqual(db.list_admin_actions(1)[0]["admin_email"], ADMIN_EMAIL)


class RerunGuardTests(unittest.TestCase):
    """真人口播任务不支持重跑：它的输入是用户原片，不是文案（以前会新建一条必失败的任务）"""

    def setUp(self):
        from tests.admin_helper import CsrfTestClient, login_admin
        self.admin_email = "rerun-guard-admin@example.com"
        self.user = db.get_user_by_email("rerun-guard@example.com") or db.create_user(
            "rerun-guard@example.com", auth.hash_password("test123456"))
        # 共享开发库：同一邮箱可能已被上一次运行创建过
        db.get_user_by_email(self.admin_email) or db.create_user(
            self.admin_email, auth.hash_password("test123456"))
        self.env = patch.dict(os.environ, {"ADMIN_EMAILS": self.admin_email}, clear=False)
        self.env.start()
        self.client = CsrfTestClient(app)
        login_admin(self.client, self.admin_email, "test123456")

    def tearDown(self):
        self.env.stop()

    def test_talking_head_task_is_not_rerun(self):
        task_id = f"th{uuid.uuid4().hex[:10]}"
        db.create_task_state(task_id)
        db.record_generation_task(task_id, self.user["id"], "[真人口播] a.mp4", "talking_head", credits_used=1)
        before = self._task_count()
        res = self.client.post(f"/admin/tasks/{task_id}/rerun", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertIn("notice=talking_head", res.headers["location"])
        self.assertEqual(self._task_count(), before, "不该为真人口播任务新建文案任务")

    def _task_count(self) -> int:
        with db.get_conn() as conn:
            return conn.execute("SELECT COUNT(*) AS c FROM task_states").fetchone()["c"]


if __name__ == "__main__":
    unittest.main()
