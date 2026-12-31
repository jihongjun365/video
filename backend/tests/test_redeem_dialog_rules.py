"""
兑换码规则 + 对话规则 的端到端测试（沿用其它用例的共享 SQLite + 真实登录方式）。

覆盖：
- 兑换码规则默认值 / clamp / 前缀清洗 / 有效期换算
- 每人最多兑换上限（跨多个码累计）、0=不限、超额报错且不发放
- 管理端兑换码页展示规则与兑换记录、生成时套用规则默认值
- 对话规则：prompt 拼接、超长截断、CTA 补齐、表述规范词只提示不删
- 文案生成接口返回 rule_issues、管理端可保存对话规则并立即生效
"""
import os
import sys
import unittest
import uuid

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import admin_console, auth, db, dialog_rules, redeem_rules  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_EMAIL = "rules-test-admin@example.com"
USER_EMAIL = "rules-test-user@example.com"
PASSWORD = "test123456"

REDEEM_KEYS = ("redeem.default_credits", "redeem.default_max_uses", "redeem.default_valid_days",
               "redeem.code_prefix", "redeem.code_length", "redeem.per_user_limit")
DIALOG_KEYS = ("dialog.tone", "dialog.platform", "dialog.max_chars", "dialog.cta",
               "dialog.banned_phrases", "dialog.extra_instructions")


class _Base(unittest.TestCase):
    def setUp(self):
        db.init_db()
        for key in REDEEM_KEYS + DIALOG_KEYS:
            db.delete_setting(key)
        self.admin_email = ADMIN_EMAIL
        self.admin = (db.get_user_by_email(ADMIN_EMAIL)
                      or db.create_user(ADMIN_EMAIL, auth.hash_password(PASSWORD)))
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        self.user = (db.get_user_by_email(USER_EMAIL)
                     or db.create_user(USER_EMAIL, auth.hash_password(PASSWORD)))
        db.admin_set_credits(self.user["id"], 0)          # 余额归零，方便断言精确到账
        self.client = TestClient(app)
        self.client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": PASSWORD},
                         follow_redirects=False)

    def tearDown(self):
        for key in REDEEM_KEYS + DIALOG_KEYS:
            db.delete_setting(key)


class RedeemRulesTests(_Base):
    def _code(self, base: str) -> str:
        return f"{base}-{uuid.uuid4().hex[:6].upper()}"

    def _user(self, email: str, credits: int = 0) -> dict:
        # 共享库：每次用全新邮箱，避免历史兑换记录影响"每人上限"断言
        email = f"{email.split('@')[0]}+{uuid.uuid4().hex[:6]}@example.com"
        user = db.create_user(email, auth.hash_password(PASSWORD))
        db.admin_set_credits(user["id"], credits)
        return db.get_user_by_id(user["id"])

    def test_defaults(self):
        r = redeem_rules.get_rules()
        self.assertEqual(r["default_credits"], 50)
        self.assertEqual(r["default_max_uses"], 1)
        self.assertEqual(r["default_valid_days"], 0)
        self.assertEqual(r["code_length"], 8)
        self.assertEqual(r["per_user_limit"], 0)

    def test_clamp_and_prefix_clean(self):
        redeem_rules.save_rules(default_credits=999999, code_length=99,
                                code_prefix="vip-@2026", per_user_limit=-5,
                                default_max_uses=0)
        r = redeem_rules.get_rules()
        self.assertEqual(r["default_credits"], 100000)
        self.assertEqual(r["code_length"], 16)
        self.assertEqual(r["code_prefix"], "VIP2026")
        self.assertEqual(r["per_user_limit"], 0)
        self.assertEqual(r["default_max_uses"], 1)

    def test_expires_at(self):
        redeem_rules.save_rules(default_valid_days=0)
        self.assertIsNone(redeem_rules.expires_at_from())
        redeem_rules.save_rules(default_valid_days=7)
        self.assertIsNotNone(redeem_rules.expires_at_from())

    def test_per_user_limit_blocks_second_code(self):
        redeem_rules.save_rules(per_user_limit=1)
        user = self._user("redeem-limit@example.com")
        code_a, code_b = self._code("RULES-A"), self._code("RULES-B")
        db.create_redemption_code(code_a, 10)
        db.create_redemption_code(code_b, 10)
        db.redeem_code(code_a, user["id"])
        self.assertEqual(db.get_user_by_id(user["id"])["credits"], 10)
        with self.assertRaises(ValueError) as ctx:
            db.redeem_code(code_b, user["id"])
        self.assertIn("最多可兑换 1 个", str(ctx.exception))
        self.assertEqual(db.get_user_by_id(user["id"])["credits"], 10)  # 被拒后不发放

    def test_per_user_limit_zero_means_unlimited(self):
        redeem_rules.save_rules(per_user_limit=0)
        user = self._user("redeem-free@example.com")
        for code in (self._code("RULES-C1"), self._code("RULES-C2"), self._code("RULES-C3")):
            db.create_redemption_code(code, 5)
            db.redeem_code(code, user["id"])
        self.assertEqual(db.get_user_by_id(user["id"])["credits"], 15)
        self.assertEqual(db.count_user_redemptions(user["id"]), 3)

    def test_same_code_twice_still_blocked(self):
        user = self._user("redeem-dup@example.com")
        code = self._code("RULES-DUP")
        db.create_redemption_code(code, 10, max_uses=5)
        db.redeem_code(code, user["id"])
        with self.assertRaises(ValueError) as ctx:
            db.redeem_code(code, user["id"])
        self.assertIn("已经使用过", str(ctx.exception))

    def test_api_redeem_reports_rule_error_as_400(self):
        redeem_rules.save_rules(per_user_limit=1)
        user = self._user("redeem-api@example.com")
        code1, code2 = self._code("RULES-API1"), self._code("RULES-API2")
        db.create_redemption_code(code1, 10)
        db.create_redemption_code(code2, 10)
        token = auth.create_token(user["id"], user["email"])
        headers = {"Authorization": f"Bearer {token}"}
        first = self.client.post("/api/redeem", json={"code": code1.lower()}, headers=headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["credits_added"], 10)
        second = self.client.post("/api/redeem", json={"code": code2}, headers=headers)
        self.assertEqual(second.status_code, 400)
        self.assertIn("最多可兑换", second.json()["detail"])
        empty = self.client.post("/api/redeem", json={"code": "  "}, headers=headers)
        self.assertEqual(empty.status_code, 400)
        self.assertIn("请输入兑换码", empty.json()["detail"])

    def test_rules_endpoint_public(self):
        redeem_rules.save_rules(per_user_limit=2)
        resp = self.client.get("/api/redeem/rules")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["per_user_limit"], 2)
        self.assertIn("2 个兑换码", resp.json()["hint"])

    def test_admin_page_shows_rules_and_records(self):
        redeem_rules.save_rules(per_user_limit=3, default_valid_days=10)
        resp = self.client.get("/admin/redeem")
        self.assertEqual(resp.status_code, 200)
        for text in ("兑换规则", "默认有效天数", "每人最多兑换", "兑换记录"):
            self.assertIn(text, resp.text)

    def test_admin_create_uses_rule_defaults(self):
        redeem_rules.save_rules(default_credits=77, default_max_uses=4, code_length=10,
                                code_prefix="VIP", default_valid_days=30)
        resp = self.client.post("/admin/redeem", data={
            "credits": "0", "count": "1", "max_uses": "0", "valid_days": "-1", "prefix": "",
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        codes, _ = db.admin_list_redemption_codes(5, 0)
        created = next(c for c in codes if c["code"].startswith("VIP"))
        self.assertEqual(created["credits"], 77)
        self.assertEqual(created["max_uses"], 4)
        self.assertEqual(len(created["code"]), 13)          # 前缀 3 + 随机段 10
        self.assertIsNotNone(created["expires_at"])


class DialogRulesTests(_Base):
    def test_defaults(self):
        r = dialog_rules.get_rules()
        self.assertEqual(r["tone"], "professional")
        self.assertEqual(r["platform"], "generic")
        self.assertEqual(r["max_chars"], 600)  # 默认不额外收紧
        self.assertEqual(r["banned_phrases"], [])

    def test_invalid_enum_falls_back(self):
        dialog_rules.save_rules(tone="shouting", platform="tiktok")
        r = dialog_rules.get_rules()
        self.assertEqual(r["tone"], "professional")
        self.assertEqual(r["platform"], "generic")

    def test_prompt_suffix_contains_rules(self):
        dialog_rules.save_rules(tone="friendly", platform="douyin", max_chars=60,
                                cta="点我领取", banned_phrases=["最便宜", "绝对第一"],
                                extra_instructions="必须提到免费试用")
        suffix = dialog_rules.build_prompt_suffix()
        for text in ("语气要求", "抖音", "不超过 60 个字", "点我领取", "最便宜", "免费试用"):
            self.assertIn(text, suffix)

    def test_apply_trims_and_appends_cta(self):
        dialog_rules.save_rules(max_chars=20, cta="点我领取")
        res = dialog_rules.apply_to_script("这是一条很长的文案。" * 5)
        self.assertLessEqual(len(res["text"]), 21 + len("点我领取"))
        self.assertTrue(res["text"].endswith("点我领取"))
        self.assertTrue(res["changed"])

    def test_apply_flags_banned_phrase_without_deleting(self):
        dialog_rules.save_rules(max_chars=200, cta="", banned_phrases=["最便宜"])
        text = "我们家最便宜，欢迎来体验"
        res = dialog_rules.apply_to_script(text)
        self.assertEqual(res["text"], text)  # 只提示，不自动删改
        self.assertTrue(any("最便宜" in i for i in res["issues"]))

    def test_batch_generate_applies_rules(self):
        import asyncio

        from app import batch_factory

        dialog_rules.save_rules(max_chars=30, cta="点我领取")
        out = asyncio.run(batch_factory.generate_scripts({
            "engine": "template", "count": 3, "business": "少儿编程",
            "audience": "家长", "selling_points": ["免费试听"],
        }))
        self.assertEqual(len(out["scripts"]), 3)
        for script in out["scripts"]:
            self.assertIn("点我领取", script)
        self.assertIsInstance(out["rule_issues"], list)

    def test_scripts_api_returns_rule_issues(self):
        dialog_rules.save_rules(max_chars=40, cta="点我领取")
        token = auth.create_token(self.user["id"], self.user["email"])
        resp = self.client.post("/api/scripts/generate", json={
            "engine": "template", "count": 2, "business": "健身私教",
            "audience": "白领", "selling_points": ["一对一"],
        }, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("rule_issues", data)
        self.assertTrue(all("点我领取" in s for s in data["scripts"]))

    def test_admin_page_and_save(self):
        page = self.client.get("/admin/dialog")
        self.assertEqual(page.status_code, 200)
        self.assertIn("对话规则", page.text)
        self.assertIn("边界说明", page.text)          # 明确不是内容审核
        resp = self.client.post("/admin/dialog", data={
            "tone": "passionate", "platform": "xiaohongshu", "max_chars": "80",
            "cta": "评论区见", "banned_phrases": "最便宜，第一", "extra_instructions": "口语化",
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        r = dialog_rules.get_rules()
        self.assertEqual(r["tone"], "passionate")
        self.assertEqual(r["platform"], "xiaohongshu")
        self.assertEqual(r["max_chars"], 80)
        self.assertEqual(r["banned_phrases"], ["最便宜", "第一"])


if __name__ == "__main__":
    unittest.main()
