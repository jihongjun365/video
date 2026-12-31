"""日产100条口播/获客视频工厂的后端验证（文案生成、导入清洗、批量排产与历史可见性）"""
import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import batch_factory, config, db, pipeline, pricing  # noqa: E402


class ScriptFactoryTests(unittest.TestCase):
    def test_generate_100_distinct_lead_scripts(self):
        data = asyncio.run(batch_factory.generate_scripts({
            "count": 100,
            "business": "企业内训课程",
            "audience": "中小企业HR负责人",
            "selling_points": ["按岗位定制课纲", "课后可落地工具包", "真实案例复盘"],
            "cta": "私信我【内训】",
            "engine": "template",
        }))
        scripts = data["scripts"]
        self.assertEqual(len(scripts), 100)
        self.assertEqual(len(set(scripts)), 100)
        self.assertFalse(data["ai_generated"])
        self.assertEqual(data["source"], "template_combo")
        self.assertIn("中小企业HR负责人", scripts[0])
        self.assertTrue(all(0 < len(s) <= 600 for s in scripts))
        # 不含绝对化用语
        self.assertFalse(any(w in "".join(scripts) for w in ("最好的", "第一", "保证成交")))

    def test_exclude_existing_and_import_cleaning(self):
        existing = batch_factory.generate_template_scripts(20, business="本地餐饮")
        generated = batch_factory.generate_template_scripts(10, business="本地餐饮", exclude=existing)
        self.assertEqual(len(generated), 10)
        self.assertTrue(set(generated).isdisjoint(set(existing)))

        raw = "\n".join([
            "文案,脚本",
            "1. 第一条口播文案",
            "2. 第一条口播文案",
            "3. 第二条口播文案",
            "",
            "x" * 601,
        ])
        parsed = batch_factory.parse_imported_scripts(raw)
        self.assertEqual(parsed["texts"], ["第一条口播文案", "第二条口播文案"])
        self.assertEqual(parsed["total"], 4)
        self.assertTrue(any("去重" in s["reason"] for s in parsed["skipped"]))
        self.assertTrue(any("600" in s["reason"] for s in parsed["skipped"]))

    def test_llm_engine_fails_honestly_without_key(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            with self.assertRaises(batch_factory.LLMUnavailable):
                asyncio.run(batch_factory.generate_scripts({"count": 3, "engine": "llm"}))

    def test_queue_cap_override(self):
        with patch.dict(os.environ, {"MAX_CONCURRENT_RENDERS": "2", "MAX_QUEUED_TASKS": "40"}, clear=False):
            self.assertEqual(config.get_max_queued_tasks(), 40)
        with patch.dict(os.environ, {"MAX_CONCURRENT_RENDERS": "3", "MAX_QUEUED_TASKS": ""}, clear=False):
            self.assertEqual(config.get_max_queued_tasks(), 15)


class FactoryApiFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()
        # 批量 10 条要断言「正好扣 10 积分」：这里固定单价，动态定价的用例见 test_dynamic_pricing.py
        pricing.set_mode("credit")

        async def fake_run_pipeline(task_id, *args, **kwargs):
            db.update_task_state(task_id, status="done", video_path=os.path.join(self.tmp, task_id, "output.mp4"),
                                 qc={"pass": True, "issues": []}, is_real_tts=False, tts_provider="silence_fallback")
        self.pipe_patch = patch.object(pipeline, "run_pipeline", side_effect=fake_run_pipeline)
        self.pipe_patch.start()

        from fastapi.testclient import TestClient

        from app import main
        self.client = TestClient(main.app)
        r = self.client.post("/api/auth/register", json={"email": "factory@test.com", "password": "123456"})
        self.headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
        with db.get_conn() as conn:
            conn.execute("UPDATE users SET credits = 200 WHERE email = ?", ("factory@test.com",))

    def tearDown(self):
        self.pipe_patch.stop()
        self.db_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_scripts_import_queue_and_100_history(self):
        gen = self.client.post("/api/scripts/generate", headers=self.headers, json={
            "count": 100, "business": "家政保洁", "audience": "双职工家庭",
            "selling_points": ["阿姨背景可查", "按次结算"], "engine": "template",
        })
        self.assertEqual(gen.status_code, 200)
        scripts = gen.json()["scripts"]
        self.assertEqual(len(scripts), 100)
        self.assertFalse(gen.json()["ai_generated"])

        imp = self.client.post("/api/scripts/import", headers=self.headers,
                               json={"raw": "1. 文案A\n2. 文案A\n3. 文案B"})
        self.assertEqual(imp.json()["texts"], ["文案A", "文案B"])

        q = self.client.get("/api/queue/status").json()
        self.assertEqual(q["batch_texts_limit"], 10)
        self.assertGreaterEqual(q["max_queued"], 10)

        # 模拟前端自动分批提交 100 条（10批×10条），并检查额度与历史完整可见
        for i in range(10):
            resp = self.client.post("/api/generate/batch", headers=self.headers,
                                    json={"texts": scripts[i * 10:(i + 1) * 10]})
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["credits_used"], 10)
        self.assertEqual(self.client.get("/api/usage", headers=self.headers).json()["credits"], 100)
        history = self.client.get("/api/history?limit=200", headers=self.headers).json()["history"]
        self.assertEqual(len(history), 100)
        self.assertTrue(all(t["status"] == "done" for t in history))

    def test_llm_engine_returns_503_without_key(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            r = self.client.post("/api/scripts/generate", headers=self.headers,
                                 json={"count": 3, "engine": "llm"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("模板组合", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
