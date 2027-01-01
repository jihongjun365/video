"""
积分规则验证：模式 > 风格 > 默认 的优先级、扣费与退款按实际单价、用户余额精确设置、管理端配置页。

注意：这些用例验证的是**固定单价规则本身**，所以显式把计费模式切到 `credit`。
按实测成本动态定价（`pricing.mode=dynamic`，默认）见 tests/test_dynamic_pricing.py。
"""
import os
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.admin_helper import CsrfTestClient, login_admin

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import auth, credit_rules, db, pricing  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_EMAIL = "credit-test-admin@example.com"
USER_EMAIL = "credit-test-user@example.com"
PASSWORD = "test123456"


class CreditRuleTests(unittest.TestCase):
    def setUp(self):
        db.init_db()
        for key in list(db.get_settings("credit.")):
            db.delete_setting(key)
        self.admin = db.get_user_by_email(ADMIN_EMAIL) or db.create_user(ADMIN_EMAIL, auth.hash_password(PASSWORD))
        self.user = db.get_user_by_email(USER_EMAIL) or db.create_user(USER_EMAIL, auth.hash_password(PASSWORD))
        db.admin_set_credits(self.user["id"], 100)
        self.env = patch.dict(os.environ, {"ADMIN_EMAILS": ADMIN_EMAIL, "APP_ENV": "development",
                                          "CONTENT_MODERATION_API_URL": "", "CONTENT_MODERATION_API_KEY": ""},
                              clear=False)
        self.env.start()
        # 共享同一个 SQLite 库，其它用例可能留下排队任务，这里固定队列为空避免 429 干扰
        self.queue_patch = patch.object(db, "active_task_count", return_value=0)
        self.queue_patch.start()
        # 单用户公平配额同理：共享库里其它用例留下的任务不该影响这里的断言
        self.user_queue_patch = patch.object(db, "user_active_task_count", return_value=0)
        self.user_queue_patch.start()
        # 默认计费模式是 dynamic（按实测成本）；这里要测的是固定单价规则，显式切回 credit
        self._prev_mode = pricing.get_mode()
        pricing.set_mode("credit")
        self.client = CsrfTestClient(app)
        login_admin(self.client, ADMIN_EMAIL, PASSWORD)

    def tearDown(self):
        self.queue_patch.stop()
        self.user_queue_patch.stop()
        pricing.set_mode(self._prev_mode)
        for key in list(db.get_settings("credit.")):
            db.delete_setting(key)
        self.env.stop()

    # ---------------- 规则计算 ----------------

    def test_default_rule_is_one_credit(self):
        self.assertEqual(credit_rules.get_rules()["default"], 1)
        self.assertEqual(credit_rules.cost_for("card_host"), 1)

    def test_priority_mode_over_style_over_default(self):
        credit_rules.set_default(5)
        credit_rules.set_style_cost("card_host", 3)
        credit_rules.set_mode_cost("digital_human_narration", 8)
        self.assertEqual(credit_rules.cost_for("big_text_flash"), 5)                    # 默认
        self.assertEqual(credit_rules.cost_for("card_host"), 3)                        # 风格
        self.assertEqual(credit_rules.cost_for("card_host", "digital_human_narration"), 8)  # 模式优先
        self.assertEqual(credit_rules.cost_for("big_text_flash", "other_mode"), 5)     # 模式未配置->默认

    def test_values_are_clamped(self):
        self.assertEqual(credit_rules.set_default(-5), 0)
        self.assertEqual(credit_rules.set_default(99999), credit_rules.MAX_COST)
        self.assertEqual(credit_rules.cost_for("card_host"), credit_rules.MAX_COST)

    def test_clear_style_falls_back_to_default(self):
        credit_rules.set_style_cost("card_host", 4)
        self.assertEqual(credit_rules.cost_for("card_host"), 4)
        credit_rules.clear_style_cost("card_host")
        self.assertEqual(credit_rules.cost_for("card_host"), credit_rules.get_rules()["default"])

    # ---------------- 生成扣费 ----------------

    def _generate(self, style_id="card_host", mode_id=None, credits=100):
        db.admin_set_credits(self.user["id"], credits)
        token = auth.create_token(self.user["id"], self.user["email"])
        payload = {"text": "这是一条测试文案，用来验证积分扣减规则是否正确。", "style_id": style_id}
        if mode_id:
            payload["mode_id"] = mode_id
        with patch("app.pipeline.run_pipeline"):
            res = self.client.post("/api/generate", json=payload,
                                   headers={"Authorization": f"Bearer {token}"})
        return res

    def test_generate_charges_configured_price(self):
        credit_rules.set_style_cost("card_host", 3)
        res = self._generate(credits=100)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["credits_used"], 3)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 97)

    def test_generate_rejects_when_balance_below_price(self):
        credit_rules.set_style_cost("card_host", 5)
        res = self._generate(credits=3)
        self.assertEqual(res.status_code, 402)
        self.assertIn("5 积分", res.json()["detail"])
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 3)  # 没扣

    def test_zero_price_style_is_free(self):
        credit_rules.set_style_cost("card_host", 0)
        res = self._generate(credits=0)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["credits_used"], 0)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 0)

    def test_failure_refunds_actual_price_not_one(self):
        credit_rules.set_style_cost("card_host", 4)
        db.admin_set_credits(self.user["id"], 10)
        self.assertTrue(db.deduct_credit(self.user["id"], 4))  # 模拟提交时已按单价扣 4
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 6)
        task_id = "creditrefund01"
        db.create_task_state(task_id)

        async def boom(*a, **kw):
            raise RuntimeError("渲染失败")

        with patch("app.pipeline._run_simple_pipeline", boom):
            import asyncio

            from app import pipeline
            asyncio.run(pipeline.run_pipeline(
                task_id, "文案", "card_host", None, self.user["id"], None, 1.0, None, None, None, 4,
            ))
        # 扣了 4 又退 4，余额不变；若只退 1 会剩 7（说明没按实际单价退）
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 10)

    # ---------------- 用户余额精确设置 ----------------

    def test_admin_can_set_exact_balance(self):
        res = self.client.post(f"/admin/users/{self.user['id']}/credits/set",
                               data={"credits": "42", "note": "补偿"}, follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 42)
        self.assertTrue(any(a["action"] == "set_credits" for a in db.list_admin_actions(5)))

    def test_set_balance_never_negative(self):
        db.admin_set_credits(self.user["id"], -10)
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], 0)

    def test_set_balance_requires_login(self):
        """未登录写操作必须被拒绝：现在会先被 CSRF 拦(403)，拿不到 token 也不会落库"""
        anon = TestClient(app)
        res = anon.post(f"/admin/users/{self.user['id']}/credits/set", data={"credits": "999"},
                        follow_redirects=False)
        self.assertIn(res.status_code, (303, 403))
        if res.status_code == 303:
            self.assertEqual(res.headers["location"], "/admin/login")
        self.assertNotEqual(db.get_user_by_id(self.user["id"])["credits"], 999)

    # ---------------- 管理端配置页与对外暴露 ----------------

    def test_admin_credits_page_renders_and_saves(self):
        page = self.client.get("/admin/credits")
        self.assertEqual(page.status_code, 200)
        self.assertIn("积分规则", page.text)
        self.assertIn("card_host", page.text)

        self.client.post("/admin/credits/default", data={"cost": "2"}, follow_redirects=False)
        self.client.post("/admin/credits/style", data={"style_id": "card_host", "cost": "6"},
                         follow_redirects=False)
        rules = credit_rules.get_rules()
        self.assertEqual(rules["default"], 2)
        self.assertEqual(rules["by_style"]["card_host"], 6)

        self.client.post("/admin/credits/style/clear", data={"style_id": "card_host"}, follow_redirects=False)
        self.assertNotIn("card_host", credit_rules.get_rules()["by_style"])

    def test_styles_api_exposes_price(self):
        credit_rules.set_style_cost("card_host", 7)
        res = self.client.get("/api/styles")
        self.assertEqual(res.status_code, 200)
        styles = {s["style_id"]: s for s in res.json()["styles"]}
        self.assertEqual(styles["card_host"]["credits"], 7)
        self.assertEqual(res.json()["credit_rules"]["default"], credit_rules.get_rules()["default"])

    def test_system_status_exposes_rules(self):
        res = self.client.get("/api/system/status")
        self.assertIn("credit_rules", res.json())
        self.assertIn("by_style", res.json()["credit_rules"])


if __name__ == "__main__":
    unittest.main()
