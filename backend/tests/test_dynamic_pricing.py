"""按实测成本动态定价（第 16 轮）的验证。

定价口径（2026-12-31 产品确认，可在管理端改）：
    机时 ¥0.8/小时 · 配音 ¥2/千字 · 存储 ¥0.12/GB·月 · 出网 ¥0.5/GB
    售价 = 成本 × 5 · 1 积分 = ¥1.00 · 积分 = ceil(售价 ÷ 汇率)，夹在 [1, 200]

这组用例分成四块：
1. **算式**：分项成本、倍率、取整、上下限 —— 手算的数字对不上就是钱算错了；
2. **预扣**：提交时按字数/源片时长估算，接口如实标注 `credits_estimated`；
3. **结算**：跑完按实测用量多退少补，退钱/补扣都不能出错，且必须幂等（worker 重试会重跑）；
4. **开关**：`pricing.mode=credit` 时行为必须和改造前的固定单价完全一致（回滚路径）。
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import auth, db, pipeline, pricing  # noqa: E402
from app.main import app  # noqa: E402

PASSWORD = "test123456"


class PricingMathTests(unittest.TestCase):
    def setUp(self):
        # 用默认口径算（不读数据库）：机时 0.8/h、配音 2/千字、存储 0.12/GB·月、出网 0.5/GB、×5、¥1/积分
        self.prices = {
            key[len("price."):]: value for key, value in pricing.DEFAULTS.items() if key.startswith("price.")
        }

    def test_breakdown_matches_hand_computation(self):
        """1 小时机时 + 1000 字 + 1GB 成片：0.8 + 2.0 + 0.12 + 0.5 = 3.42 元"""
        cost = pricing.cost_breakdown(
            {"machine_seconds": 3600, "tts_chars": 1000, "output_bytes": 1_000_000_000}, self.prices
        )
        self.assertAlmostEqual(cost["machine_yuan"], 0.8, places=4)
        self.assertAlmostEqual(cost["tts_yuan"], 2.0, places=4)
        self.assertAlmostEqual(cost["storage_yuan"], 0.12, places=4)
        self.assertAlmostEqual(cost["traffic_yuan"], 0.5, places=4)
        self.assertAlmostEqual(cost["cost_yuan"], 3.42, places=4)

    def test_price_multiplier_and_ceil(self):
        """3.42 × 5 = 17.1 元 → 17.1 积分 → 向上取整 18 积分"""
        priced = pricing.credits_for_cost(3.42, self.prices)
        self.assertAlmostEqual(priced["price_yuan"], 17.1, places=3)
        self.assertEqual(priced["credits"], 18)

    def test_exact_integer_credits_do_not_round_up(self):
        """成本 0.4 × 5 = 2.0 元 → 正好 2 积分（浮点误差不能变成 3）"""
        priced = pricing.credits_for_cost(0.4, self.prices)
        self.assertAlmostEqual(priced["price_yuan"], 2.0, places=6)
        self.assertEqual(priced["credits"], 2)

    def test_minimum_and_maximum_clamp(self):
        self.assertEqual(pricing.credits_for_cost(0.0, self.prices)["credits"], 1)      # 最低 1 积分
        huge = pricing.credits_for_cost(1000.0, self.prices)                          # 5000 元 → 5000 积分
        self.assertEqual(huge["credits"], 200)                                        # 上限 200，防止估错扣穿

    def test_zero_tts_when_silence_fallback(self):
        """静音回退时字数记 0：没花的配音钱不该算进成本"""
        cost = pricing.cost_breakdown({"machine_seconds": 0, "tts_chars": 0, "output_bytes": 0}, self.prices)
        self.assertEqual(cost["tts_yuan"], 0.0)
        self.assertEqual(cost["cost_yuan"], 0.0)

    def test_estimation_scales_with_text_length(self):
        short = pricing.estimate_credits("text", text="一二三四五" * 26)   # 130 字
        long = pricing.estimate_credits("text", text="一二三四五" * 52)    # 260 字
        self.assertLess(short["credits"], long["credits"])
        self.assertGreater(long["cost_yuan"], short["cost_yuan"])

    def test_talking_head_estimate_uses_duration(self):
        short = pricing.estimate_credits("talking_head", duration_ms=30_000, source_bytes=10_000_000)
        long = pricing.estimate_credits("talking_head", duration_ms=300_000, source_bytes=100_000_000)
        self.assertLess(short["usage"]["machine_seconds"], long["usage"]["machine_seconds"])
        self.assertLessEqual(short["credits"], long["credits"])

    def test_price_setting_validation(self):
        with self.assertRaises(ValueError):
            pricing.set_price("price.not_a_price", 1)
        with self.assertRaises(ValueError):
            pricing.set_price("price.machine_hour_yuan", -1)

    def test_describe_explains_formula(self):
        desc = pricing.describe()
        self.assertIn(desc["mode"], ("dynamic", "credit"))
        self.assertIn("multiplier", desc["items"])
        self.assertIn("倍率", desc["formula"])


class PricingSubmitTests(unittest.TestCase):
    """提交时预扣：走真实 HTTP，确认接口如实返回「这是估算」"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(cls.tmp, "test.db"))
        cls.db_patch.start()
        db.init_db()
        db.set_setting("pricing.mode", "dynamic")
        # 队列与配额清空，避免共享库里的残留任务导致 429
        cls.queue_patch = mock.patch.object(db, "active_task_count", return_value=0)
        cls.queue_patch.start()
        cls.user_queue_patch = mock.patch.object(db, "user_active_task_count", return_value=0)
        cls.user_queue_patch.start()
        # 不跑真渲染：只验证扣费与响应契约
        async def fake_run_pipeline(task_id, *args, **kwargs):
            db.update_task_state(task_id, status="done", video_path=os.path.join(cls.tmp, task_id, "output.mp4"))
        cls.pipe_patch = mock.patch.object(pipeline, "run_pipeline", side_effect=fake_run_pipeline)
        cls.pipe_patch.start()
        cls.client = TestClient(app)
        email = "dynamic-pricing@test.com"
        cls.user = db.get_user_by_email(email) or db.create_user(email, auth.hash_password(PASSWORD))
        db.admin_set_credits(cls.user["id"], 500)
        token = auth.create_token(cls.user["id"], email)
        cls.headers = {"Authorization": f"Bearer {token}"}

    @classmethod
    def tearDownClass(cls):
        cls.pipe_patch.stop()
        cls.queue_patch.stop()
        cls.user_queue_patch.stop()
        cls.db_patch.stop()
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _balance(self) -> int:
        return int(db.get_user_by_id(self.user["id"])["credits"])

    def test_generate_charges_estimate_and_flags_it(self):
        before = self._balance()
        res = self.client.post("/api/generate", headers=self.headers,
                               json={"text": "一二三四五" * 26, "style_id": "card_host"})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["credits_estimated"], "动态定价下必须告诉用户这是估算")
        self.assertIn("pricing", body)
        self.assertEqual(body["pricing"]["usage"]["tts_chars"], 130)
        self.assertEqual(before - self._balance(), body["credits_used"],
                         "扣掉的积分必须等于接口告诉用户的预估积分")

    def test_batch_charges_per_text_estimate(self):
        before = self._balance()
        res = self.client.post("/api/generate/batch", headers=self.headers, json={
            "texts": ["一二三四五" * 5, "一二三四五" * 26], "style_id": "card_host",
        })
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["credits_estimated"])
        per_task = body["pricing"]["per_task"]
        self.assertEqual(len(per_task), 2)
        self.assertEqual(sum(item["credits"] for item in per_task), body["credits_used"])
        self.assertEqual(body["credits_used"], before - self._balance())

    def test_insufficient_balance_says_estimate(self):
        poor = db.create_user("dynamic-poor@test.com", auth.hash_password(PASSWORD))
        db.admin_set_credits(poor["id"], 0)
        token = auth.create_token(poor["id"], "dynamic-poor@test.com")
        res = self.client.post("/api/generate", headers={"Authorization": f"Bearer {token}"},
                               json={"text": "一二三四五" * 26, "style_id": "card_host"})
        self.assertEqual(res.status_code, 402)
        self.assertIn("成本估算", res.json()["detail"])


class SettlementTests(unittest.TestCase):
    """跑完结算：多退少补 + 幂等 + 余额不足不能扣成负数"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()
        db.set_setting("pricing.mode", "dynamic")
        self.user = db.create_user("settle@test.com", auth.hash_password(PASSWORD))

    def tearDown(self):
        self.db_patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _task(self, credits_charged: int, balance_after_charge: int) -> str:
        task_id = pipeline.create_task()
        db.admin_set_credits(self.user["id"], balance_after_charge)   # 模拟"已经扣过预扣"
        db.record_generation_task(task_id, self.user["id"], "文案", "card_host", credits_used=credits_charged)
        return task_id

    def _balance(self) -> int:
        return int(db.get_user_by_id(self.user["id"])["credits"])

    def test_refund_when_actual_is_cheaper(self):
        # 预扣 5，实测只有 0.4 元成本 → 售价 2 元 → 2 积分，应退 3
        task_id = self._task(5, 95)
        settlement = pricing.settle_task(task_id, self.user["id"], 5,
                                        {"kind": "text", "machine_seconds": 0, "tts_chars": 200, "output_bytes": 0})
        self.assertEqual(settlement["credits"], 2)
        self.assertEqual(settlement["refunded"], 3)
        self.assertEqual(self._balance(), 98, "预扣 5 实际 2，余额应退回 3")

    def test_surcharge_when_actual_is_expensive(self):
        # 预扣 1，实测 3 积分 → 补扣 2
        task_id = self._task(1, 99)
        settlement = pricing.settle_task(
            task_id, self.user["id"], 1,
            {"kind": "text", "machine_seconds": 0, "tts_chars": 600, "output_bytes": 0},
        )
        self.assertEqual(settlement["credits"], 6)
        self.assertEqual(settlement["surcharged"], 5)
        self.assertEqual(self._balance(), 94)
        self.assertNotIn("surcharge_unpaid", settlement)

    def test_surcharge_cannot_make_balance_negative(self):
        task_id = self._task(1, 1)          # 预扣后只剩 1 积分
        settlement = pricing.settle_task(
            task_id, self.user["id"], 1,
            {"kind": "text", "machine_seconds": 0, "tts_chars": 600, "output_bytes": 0},
        )
        self.assertEqual(settlement["credits"], 6)
        self.assertEqual(settlement["surcharged"], 1, "只扣得起剩下那 1 个积分")
        self.assertEqual(self._balance(), 0, "余额不能被补扣成负数")
        self.assertIn("surcharge_unpaid", settlement)
        self.assertIn("余额不足", settlement.get("note", ""))

    def test_settlement_is_idempotent(self):
        """worker 重试/管理端重跑都会让同一任务再结算一次，不能重复退钱"""
        task_id = self._task(5, 95)
        usage = {"kind": "text", "machine_seconds": 0, "tts_chars": 200, "output_bytes": 0}
        first = pricing.settle_task(task_id, self.user["id"], 5, usage)
        balance_after_first = self._balance()
        second = pricing.settle_task(task_id, self.user["id"], 5, usage)
        self.assertEqual(first, second)
        self.assertEqual(self._balance(), balance_after_first, "第二次结算不该再动余额")
        self.assertEqual(balance_after_first, 98)

    def test_settlement_is_stored_on_task(self):
        task_id = self._task(5, 95)
        pricing.settle_task(task_id, self.user["id"], 5,
                           {"kind": "text", "machine_seconds": 12, "tts_chars": 200, "output_bytes": 1000})
        state = db.get_task_state(task_id)
        self.assertIn("settlement", state["usage"])
        self.assertEqual(state["usage"]["settlement"]["charged"], 5)

    def test_credit_mode_keeps_legacy_behaviour(self):
        """回滚开关：credit 模式下不结算、不退款，行为与改造前一致"""
        db.set_setting("pricing.mode", "credit")
        credits, estimate = pricing.credits_for_submit("text", 3, text="任意文案")
        self.assertEqual((credits, estimate), (3, None))
        self.assertIsNone(pipeline._settle(pipeline.create_task(), self.user["id"], 3,
                                          {"kind": "text", "machine_seconds": 1}))


class SettleReentryTests(unittest.TestCase):
    """流水线重入（worker 重试 / 管理端重跑）时，账单不能被覆盖掉再结算一次"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()
        db.set_setting("pricing.mode", "dynamic")
        self.user = db.create_user("reentry@test.com", auth.hash_password(PASSWORD))
        db.admin_set_credits(self.user["id"], 99)

    def tearDown(self):
        self.db_patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_settle_twice_only_refunds_once(self):
        task_id = pipeline.create_task()
        usage = {"kind": "text", "machine_seconds": 0, "tts_chars": 200, "output_bytes": 0}   # 实测 2 积分
        first = pipeline._settle(task_id, self.user["id"], 5, usage)
        balance_after_first = db.get_user_by_id(self.user["id"])["credits"]
        second = pipeline._settle(task_id, self.user["id"], 5, usage)
        self.assertEqual(first["refunded"], 3)
        self.assertEqual(second["refunded"], 3, "第二次应返回同一张账单")
        self.assertEqual(db.get_user_by_id(self.user["id"])["credits"], balance_after_first,
                         "重入时不能把 usage 覆盖掉导致再退一次")


class HistoryBillingTests(unittest.TestCase):
    """历史列表也要带账单：用户最常问「这条扣了几分」"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()
        db.set_setting("pricing.mode", "dynamic")
        self.user = db.create_user("history-billing@test.com", auth.hash_password(PASSWORD))
        db.admin_set_credits(self.user["id"], 95)
        self.client = TestClient(app)

    def tearDown(self):
        self.db_patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_history_exposes_billing_after_settlement(self):
        task_id = pipeline.create_task()
        db.record_generation_task(task_id, self.user["id"], "文案", "card_host", credits_used=5)
        pricing.settle_task(task_id, self.user["id"], 5,
                           {"kind": "text", "machine_seconds": 0, "tts_chars": 200, "output_bytes": 0})
        token = auth.create_token(self.user["id"], "history-billing@test.com")
        res = self.client.get("/api/history", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(res.status_code, 200, res.text)
        item = next(h for h in res.json()["history"] if h["task_id"] == task_id)
        self.assertEqual(item["billing"]["charged"], 5)
        self.assertEqual(item["billing"]["credits"], 2)
        self.assertEqual(item["billing"]["refunded"], 3)

    def test_history_billing_is_null_without_settlement(self):
        task_id = pipeline.create_task()
        db.record_generation_task(task_id, self.user["id"], "文案", "card_host", credits_used=1)
        token = auth.create_token(self.user["id"], "history-billing@test.com")
        item = next(h for h in self.client.get("/api/history", headers={"Authorization": f"Bearer {token}"}).json()["history"]
                    if h["task_id"] == task_id)
        self.assertIsNone(item["billing"])


class PipelineUsageTests(unittest.TestCase):
    """用量记录本身：机时、字数、体积都要是实测值"""

    def test_build_usage_reads_real_file_size(self):
        import time as _time
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fh:
            fh.write(b"x" * 2048)
            path = fh.name
        try:
            started = _time.monotonic() - 2.5
            usage = pipeline._build_usage("text", started, output_path=path, tts_chars=123, output_duration_ms=5000)
            self.assertEqual(usage["output_bytes"], 2048)
            self.assertEqual(usage["tts_chars"], 123)
            self.assertGreaterEqual(usage["machine_seconds"], 2.4)
            self.assertEqual(usage["kind"], "text")
        finally:
            os.unlink(path)

    def test_missing_output_file_records_zero_bytes(self):
        usage = pipeline._build_usage("talking_head", 0.0, output_path="/nonexistent/x.mp4")
        self.assertEqual(usage["output_bytes"], 0)


class ObservedCostTests(unittest.TestCase):
    """管理端对账：平均成本 / 积分，以及渲染比例校准（只认真实配音成功的样本）"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()

    def tearDown(self):
        self.db_patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _task_with_usage(self, kind: str, machine_seconds: float, tts_chars: int, output_duration_ms: int):
        task_id = pipeline.create_task()
        usage = {
            "kind": kind, "machine_seconds": machine_seconds, "tts_chars": tts_chars,
            "output_bytes": 0, "output_duration_ms": output_duration_ms,
            "settlement": {"charged": 2, "credits": 2, "refunded": 0, "surcharged": 0, "cost_yuan": 0.4},
        }
        db.update_task_state(task_id, usage=usage)
        return task_id

    def test_average_cost_and_credits(self):
        self._task_with_usage("text", 10, 200, 40_000)
        self._task_with_usage("text", 30, 400, 80_000)
        observed = pricing.observed()
        self.assertEqual(observed["settled_tasks"], 2)
        self.assertAlmostEqual(observed["by_kind"]["text"]["avg_cost_yuan"], 0.4, places=4)
        self.assertEqual(observed["by_kind"]["text"]["avg_credits"], 2.0)

    def test_render_ratio_ignores_silence_fallback_samples(self):
        """静音回退的任务墙钟被 TTS 重试撑大（沙盒实测 7.5 倍），不能用来校准渲染比例"""
        self._task_with_usage("text", 180, 0, 24_000)      # 静音回退：不算样本
        self._task_with_usage("text", 48, 200, 30_000)     # 真实配音：48/30 = 1.6
        observed = pricing.observed()
        self.assertEqual(observed["ratio_samples"], 1)
        self.assertAlmostEqual(observed["observed_render_ratio"], 1.6, places=2)

    def test_no_samples_reports_none(self):
        self._task_with_usage("text", 180, 0, 24_000)
        self.assertIsNone(pricing.observed()["observed_render_ratio"])


class AdminPricingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()
        self.admin = db.create_user("pricing-admin@test.com", auth.hash_password(PASSWORD))
        # 管理员白名单是 deps 模块的导入期常量，改环境变量已无效，直接 patch 常量
        self.env = mock.patch.object(__import__("app.deps", fromlist=["ADMIN_EMAILS"]), "ADMIN_EMAILS",
                                     {"pricing-admin@test.com"})
        self.env.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.env.stop()
        self.db_patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_admin_stats_exposes_pricing_and_observed_cost(self):
        token = auth.create_token(self.admin["id"], "pricing-admin@test.com")
        res = self.client.get("/api/admin/stats", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertIn("pricing", body)
        self.assertIn("cost_observed", body)
        self.assertEqual(body["cost_observed"]["settled_tasks"], 0)

    def test_pricing_not_exposed_to_regular_users(self):
        """单价与倍率涉及毛利，不能出现在匿名/普通用户可读的接口里"""
        self.assertNotIn("pricing", self.client.get("/api/system/status").json())


class AdminConsolePricingPageTests(unittest.TestCase):
    """管理端「成本定价」页：能看口径、能切模式、能改单价（改完立即生效）"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()
        self.email = "pricing-console-admin@test.com"
        db.create_user(self.email, auth.hash_password(PASSWORD))
        # 管理端登录读的是 os.environ 里的 ADMIN_EMAILS（admin_console._admin_emails），不是 deps 的常量
        self.admins = mock.patch.dict(os.environ, {"ADMIN_EMAILS": self.email}, clear=False)
        self.admins.start()
        from tests.admin_helper import CsrfTestClient, login_admin
        self._login = login_admin
        self.client = CsrfTestClient(app)
        self._login(self.client, self.email, PASSWORD)

    def tearDown(self):
        self.admins.stop()
        self.db_patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_page_shows_policy_and_examples(self):
        res = self.client.get("/admin/pricing")
        self.assertEqual(res.status_code, 200)
        for text in ("成本定价", "机时", "配音", "售价 = 成本", "改价前后对比", "实测对账"):
            self.assertIn(text, res.text)

    def test_switch_mode_roundtrip(self):
        self.client.post("/admin/pricing/mode", data={"mode": "credit"})
        self.assertEqual(pricing.get_mode(), "credit")
        self.client.post("/admin/pricing/mode", data={"mode": "dynamic"})
        self.assertEqual(pricing.get_mode(), "dynamic")

    def test_save_prices_takes_effect_immediately(self):
        self.client.post("/admin/pricing/save", data={"tts_1k_chars_yuan": "4"})
        self.assertEqual(pricing.get_prices()["tts_1k_chars_yuan"], 4.0)
        # 配音单价翻倍 → 同样字数估出来的积分应该更高
        quote = pricing.estimate_credits("text", text="一二三四五" * 26)
        self.assertEqual(quote["usage"]["tts_yuan"], 0.52)   # 130 字 × 4 元/千字

    def test_bad_price_is_rejected(self):
        self.client.post("/admin/pricing/save", data={"machine_hour_yuan": "-5"})
        self.assertEqual(pricing.get_prices()["machine_hour_yuan"], 0.8, "非法值不能写进去")


if __name__ == "__main__":
    unittest.main()
