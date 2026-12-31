"""
P0/P1/P2 改造的可执行验证（标准 unittest，无需 pytest）。

运行：
  cd backend && python -m unittest discover -s tests -v
"""
import asyncio
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from PIL import Image

from app import (
    ai_disclosure,
    config,
    content_moderation,
    creation_modes,
    db,
    ffmpeg_export,
    pipeline,
    templates,
    tts,
    video_extract,
)
from app.hyperframes_renderer import render_ai_disclosure_label as hf_label
from app.hyperframes_renderer import render_hyperframes_frame
from app.renderer import render_ai_disclosure_label as simple_label

TEST_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


class DisclosureTests(unittest.TestCase):
    def setUp(self):
        self.font_patcher = patch("app.renderer._FONT_PATH", TEST_FONT)
        self.font_patcher.start()

    def tearDown(self):
        self.font_patcher.stop()

    def test_both_renderers_draw_visible_ai_label(self):
        # 简单风格：右下角区域应出现非背景像素
        blank = Image.new("RGBA", (400, 700), (0, 0, 0, 255))
        simple_label(blank, 400, 700)
        corner = blank.crop((200, 640, 400, 700))
        self.assertGreater(sum(1 for p in corner.getdata() if p[:3] != (0, 0, 0)), 50)

        # 知识图解风：右上角区域应出现独立绘制的标识（不复用 renderer.py 函数）
        from app.styles import get_style
        frame = render_hyperframes_frame(get_style("hyperframes_explainer"), {"elements": []}, 0, 400, 700)
        bg = tuple(get_style("hyperframes_explainer").bg_color_top)
        top_right = frame.crop((200, 0, 400, 80))
        self.assertGreater(sum(1 for p in top_right.getdata() if p[:3] != bg), 50)
        self.assertIsNot(hf_label, simple_label)

    def test_metadata_builder_and_ffmpeg_args(self):
        meta = ai_disclosure.build_video_metadata("task123", "card_host")
        self.assertEqual(meta["ai_generated"], "true")
        self.assertEqual(meta["ai_content_id"], "task123")
        payload = json.loads(meta["comment"])
        self.assertTrue(payload["ai_generated"])
        self.assertEqual(payload["content_id"], "task123")
        self.assertEqual(payload["disclosure_text"], ai_disclosure.DISCLOSURE_TEXT)

        spec = ffmpeg_export.ffmpeg.output(
            ffmpeg_export.ffmpeg.input("frame_%06d.png", framerate=24).video, "out.mp4", vcodec="libx264"
        ).overwrite_output()
        args = ffmpeg_export._build_export_args(spec, "out.mp4", meta)
        self.assertIn("-metadata", args)
        self.assertIn("ai_generated=true", args)
        self.assertLess(args.index("ai_generated=true"), args.index("out.mp4"))

    def test_probe_detects_ai_metadata(self):
        fake = {"streams": [{"codec_type": "video", "width": 720, "height": 1280, "bit_rate": 3000000}],
                "format": {"duration": "5.0", "tags": {"ai_generated": "true"}}}
        with patch("app.ffmpeg_export.ffmpeg.probe", return_value=fake):
            self.assertTrue(ffmpeg_export.probe_video("x.mp4")["ai_disclosure_in_metadata"])


class ModerationTests(unittest.TestCase):
    def test_gateway_pass_reject_and_degrade(self):
        with patch.object(content_moderation, "GATEWAY_URL", "https://gateway.test/moderate"), \
             patch.object(content_moderation, "GATEWAY_KEY", "k"), \
             patch("app.content_moderation.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"pass": False, "reason": "违规样例"}
            res = asyncio.run(content_moderation.moderate_text("测试文本"))
            self.assertFalse(res["pass"])
            self.assertEqual(res["provider"], "professional_gateway")

            post.side_effect = RuntimeError("network down")
            with self.assertRaises(content_moderation.ModerationUnavailable):
                asyncio.run(content_moderation.moderate_text("测试文本"))

    def test_non_json_gateway_error_is_actionable_and_still_fails_closed(self):
        """网关返回 HTML/空响应时给出状态码与响应片段，但仍保持 fail-closed，不放行"""
        with patch.object(content_moderation, "GATEWAY_URL", "https://gateway.test/moderate"), \
             patch.object(content_moderation, "GATEWAY_KEY", "k"), \
             patch("app.content_moderation.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.headers = {"Content-Type": "text/html"}
            post.return_value.text = "<html>502 Bad Gateway</html>"
            post.return_value.json.side_effect = ValueError("Expecting value: line 1 column 1 (char 0)")
            with self.assertRaises(content_moderation.ModerationUnavailable) as ctx:
                asyncio.run(content_moderation.moderate_text("测试文本"))
            self.assertIn("text/html", str(ctx.exception))
            self.assertIn("502 Bad Gateway", str(ctx.exception))

    def test_dev_fallback_explicit_warning_and_prod_fail_closed(self):
        with patch.object(content_moderation, "GATEWAY_URL", ""), \
             patch.object(content_moderation, "GATEWAY_KEY", ""), \
             patch.object(config, "IS_PRODUCTION", False):
            res = asyncio.run(content_moderation.moderate_text("正常文案"))
            self.assertTrue(res["pass"])
            self.assertIn("未启用专业内容审核", res["warning"])

        with patch.object(content_moderation, "GATEWAY_URL", ""), \
             patch.object(content_moderation, "GATEWAY_KEY", ""), \
             patch.object(config, "IS_PRODUCTION", True):
            with self.assertRaises(content_moderation.ModerationUnavailable):
                asyncio.run(content_moderation.moderate_text("正常文案"))


class TtsTests(unittest.TestCase):
    def test_rate_conversion(self):
        self.assertEqual(tts._speech_rate_to_edge_tts_param(1.0), "+0%")
        self.assertEqual(tts._speech_rate_to_edge_tts_param(1.2), "+20%")
        self.assertEqual(tts._speech_rate_to_edge_tts_param(0.8), "-20%")
        self.assertEqual(tts._speech_rate_to_edge_tts_param(9.0), "+100%")

    def test_http_tts_success_and_fallback(self):
        with patch.object(tts, "TTS_API_URL", "https://tts.test/synth"), \
             patch.object(tts, "TTS_API_KEY", "k"), \
             patch.object(tts, "TTS_PROVIDER", "auto"), \
             patch.object(tts, "_probe_audio_duration_ms", return_value=3200), \
             patch("app.tts.requests.post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.headers = {"Content-Type": "audio/mpeg"}
            post.return_value.content = b"ID3 FAKE AUDIO"
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, "a.mp3")
                res = asyncio.run(tts.synthesize_speech("你好世界", out))
                self.assertTrue(res["is_real_tts"])
                self.assertEqual(res["provider"], "http_tts")
                self.assertEqual(res["duration_ms"], 3200)
                self.assertTrue(os.path.exists(out))

                post.side_effect = RuntimeError("timeout")
                with patch.object(tts, "_EDGE_TTS_AVAILABLE", False):
                    res2 = asyncio.run(tts.synthesize_speech("你好世界", out))
                    self.assertFalse(res2["is_real_tts"])
                    self.assertEqual(res2["provider"], "silence_fallback")



class StateAndRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()

    def tearDown(self):
        self.db_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_persistent_task_state_survives_reload(self):
        task_id = pipeline.create_task()
        self.assertEqual(pipeline.get_task(task_id)["status"], "pending")
        db.update_task_state(task_id, status="done", qc={"pass": True, "issues": []}, is_real_tts=True)
        # 重新读取模拟服务重启
        state = pipeline.get_task(task_id)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["qc"], {"pass": True, "issues": []})
        self.assertIs(state["is_real_tts"], True)

    def test_atomic_batch_credits(self):
        user = db.create_user("batch@test.com", "hash")
        uid = user["id"]
        self.assertTrue(db.deduct_credit(uid, 5))
        self.assertEqual(db.get_user_by_id(uid)["credits"], 0)
        self.assertFalse(db.deduct_credit(uid, 1))
        db.refund_credit(uid, 3)
        self.assertEqual(db.get_user_by_id(uid)["credits"], 3)

    def test_registries_and_caption_structure(self):
        self.assertTrue(all(m["billing_unit"] == "per_generation" for m in creation_modes.list_modes()))
        dh = creation_modes.get_mode("digital_human_narration")
        self.assertIn("静态贴图", dh.name)
        self.assertTrue(dh.accepts_portrait)
        self.assertFalse(creation_modes.get_mode("knowledge_animation").implementation_status == "live")
        self.assertGreaterEqual(len(templates.list_templates()), 8)
        self.assertEqual(templates.get_template("knowledge_explainer").style_id, "hyperframes_explainer")

        text = "很多人以为拍视频要买设备。其实一部手机就够。第一步先写脚本，第二步固定机位。觉得有用记得收藏关注！"
        st = video_extract.analyze_caption_structure(text)
        self.assertTrue(st["is_heuristic"])
        self.assertIn("手机", st["hook"] + "".join(st["points"]))
        self.assertIn("收藏", st["cta"])
        self.assertIn("原创", st["originality_notice"])


class ApiFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_patch = patch.object(db, "DB_PATH", os.path.join(self.tmp, "test.db"))
        self.db_patch.start()
        db.init_db()

        from app import main
        self.main = main
        # 避免 API 测试触发真实 FFmpeg；只验证状态与计费闭环
        async def fake_run_pipeline(task_id, *args, **kwargs):
            db.update_task_state(task_id, status="done", video_path=os.path.join(self.tmp, task_id, "output.mp4"),
                                 qc={"pass": True, "issues": []}, is_real_tts=False, tts_provider="silence_fallback")
        self.pipe_patch = patch.object(pipeline, "run_pipeline", side_effect=fake_run_pipeline)
        self.pipe_patch.start()

        from fastapi.testclient import TestClient
        self.client = TestClient(main.app)
        r = self.client.post("/api/auth/register", json={"email": "api@test.com", "password": "123456"})
        self.token = r.json()["access_token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        self.pipe_patch.stop()
        self.db_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_catalog_endpoints(self):
        self.assertTrue(self.client.get("/api/health").json()["ok"])
        self.assertEqual(len(self.client.get("/api/styles").json()["styles"]), 4)
        self.assertGreaterEqual(len(self.client.get("/api/templates").json()["templates"]), 8)
        self.assertGreaterEqual(len(self.client.get("/api/voices").json()["voices"]), 8)
        status = self.client.get("/api/system/status").json()
        self.assertEqual(status["ai_disclosure_text"], "AI生成")
        self.assertFalse(status["moderation_professional"])

    def test_single_and_batch_generate_persisted_state(self):
        bad = self.client.post("/api/generate", headers=self.headers,
                               json={"text": "测试文案", "mode_id": "image_to_video"})
        self.assertEqual(bad.status_code, 400)

        ok = self.client.post("/api/generate", headers=self.headers,
                              json={"text": "这是一条单条测试文案", "style_id": "hyperframes_explainer",
                                    "mode_id": "motion_explainer", "template_id": "knowledge_explainer"})
        self.assertEqual(ok.status_code, 200)
        tid = ok.json()["task_id"]
        task = self.client.get(f"/api/tasks/{tid}", headers=self.headers).json()
        self.assertEqual(task["status"], "done")
        self.assertTrue(task["ai_disclosure"])
        self.assertEqual(task["mode_id"], "motion_explainer")
        self.assertEqual(task["template_id"], "knowledge_explainer")

        batch = self.client.post("/api/generate/batch", headers=self.headers, json={"texts": [
            "第一条批量文案", "  ", "第二条批量文案", "第三条批量文案"]})
        self.assertEqual(batch.status_code, 200)
        data = batch.json()
        self.assertEqual(len(data["task_ids"]), 3)
        self.assertEqual(data["credits_used"], 3)
        self.assertEqual(len(data["rejected"]), 1)
        self.assertEqual(self.client.get("/api/usage", headers=self.headers).json()["total_generations"], 4)
        history = self.client.get("/api/history", headers=self.headers).json()["history"]
        self.assertEqual(len(history), 4)
        self.assertEqual(history[0]["status"], "done")

    def test_upload_portrait_returns_valid_response(self):
        import io
        img = Image.new("RGB", (60, 80), (200, 120, 90))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        self.main.PORTRAIT_DIR = self.tmp
        with patch("app.portrait_matting.matte_portrait", return_value=None):
            resp = self.client.post("/api/upload_portrait", headers=self.headers,
                                    files={"file": ("p.png", buf.getvalue(), "image/png")})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["matting_applied"])
        self.assertTrue(resp.json()["portrait_id"])



    def test_bootstrap_and_template_defaults(self):
        boot = self.client.get("/api/bootstrap", headers=self.headers).json()
        for key in ("styles", "templates", "skills", "modes", "voices", "system", "user", "usage", "packages"):
            self.assertIn(key, boot)
        self.assertEqual(boot["user"]["email"], "api@test.com")
        self.assertTrue(all(m["implementation_status"] in ("live", "partial") for m in boot["modes"]))

        # 只传 template_id，后端应自动套用该模板推荐的风格与模式
        r = self.client.post("/api/generate", headers=self.headers,
                             json={"text": "模板默认参数测试", "template_id": "knowledge_explainer"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["credits_used"], 1)
        task = self.client.get(f"/api/tasks/{r.json()['task_id']}", headers=self.headers).json()
        self.assertEqual(task["task_id"], r.json()["task_id"])
        gen = db.get_generation_task(r.json()["task_id"])
        self.assertEqual(gen["style_id"], "hyperframes_explainer")
        self.assertEqual(gen["mode_id"], "motion_explainer")

class MigrationAndErrorFormatTests(unittest.TestCase):
    """旧版数据库升级 + 500 响应必须是 JSON（避免前端 res.json() 崩溃）"""

    def test_old_db_migration_and_json_error_response(self):
        tmp = tempfile.mkdtemp()
        old_db = os.path.join(tmp, "legacy.db")
        conn = sqlite3.connect(old_db)
        conn.executescript("""
            CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, credits INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
            CREATE TABLE generation_tasks (task_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                text TEXT NOT NULL, style_id TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE orders (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, package_id TEXT NOT NULL,
                amount_cents INTEGER NOT NULL, credits INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                provider TEXT NOT NULL DEFAULT 'mock', provider_transaction_id TEXT, created_at REAL NOT NULL, paid_at REAL);
            CREATE TABLE redemption_codes (code TEXT PRIMARY KEY, credits INTEGER NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1, used_count INTEGER NOT NULL DEFAULT 0,
                expires_at REAL, created_at REAL NOT NULL);
            CREATE TABLE redemption_records (id TEXT PRIMARY KEY, code TEXT NOT NULL,
                user_id TEXT NOT NULL, redeemed_at REAL NOT NULL, UNIQUE(code, user_id));
            INSERT INTO users VALUES ('u1','legacy@test.com','hash',5,0);
            INSERT INTO generation_tasks VALUES ('t1','u1','旧记录','card_host',0);
        """)
        conn.commit()
        conn.close()

        with patch.object(db, "DB_PATH", old_db):
            db.init_db()
            from fastapi.testclient import TestClient

            from app import auth, main
            client = TestClient(main.app, raise_server_exceptions=False)
            headers = {"Authorization": f"Bearer {auth.create_token('u1', 'legacy@test.com')}"}
            for path in ("/api/health", "/api/styles", "/api/templates", "/api/voices",
                         "/api/system/status", "/api/history", "/api/usage"):
                resp = client.get(path, headers=headers)
                self.assertEqual(resp.status_code, 200, f"{path}: {resp.text}")
                resp.json()  # 全部必须是合法 JSON

            # 注入一个必然抛异常的路由，验证全局异常处理器返回 JSON 而不是纯文本
            def _boom():
                raise RuntimeError("forced failure")

            main.app.add_api_route("/_test_500", _boom)
            try:
                resp = client.get("/_test_500")
                self.assertEqual(resp.status_code, 500)
                self.assertEqual(resp.json()["detail"], "服务器内部错误，请查看后端日志")
            finally:
                # 必须撤销注入：main.app 是模块级单例，留着会污染后面的路由表断言
                # （tests/test_routes_split.py 按 39 条路由对快照）
                main.app.router.routes[:] = [
                    r for r in main.app.router.routes if getattr(r, "path", None) != "/_test_500"
                ]
        shutil.rmtree(tmp, ignore_errors=True)

    def test_production_rejects_placeholder_secret(self):
        """生产环境必须拒绝 .env.example 里的 change-me-... 占位符，而不是只比对默认值"""
        from app import config
        base = {
            "APP_SECRET_KEY": "a" * 64,
            "ADMIN_EMAILS": "admin@example.com",
            "CORS_ALLOWED_ORIGINS": "https://example.com",
            "CONTENT_MODERATION_API_URL": "https://mod.example.com/check",
            "CONTENT_MODERATION_API_KEY": "k",
        }
        with patch.dict(os.environ, base, clear=False), patch.object(config, "IS_PRODUCTION", True):
            with patch.object(sys, "exit") as exit_mock:
                config.validate_production_config()
                exit_mock.assert_not_called()

        for bad in ("change-me-to-a-random-secret-in-production", "short", config.INSECURE_DEFAULT_SECRET):
            with patch.dict(os.environ, {**base, "APP_SECRET_KEY": bad}, clear=False), \
                 patch.object(config, "IS_PRODUCTION", True), \
                 patch.object(sys, "exit") as exit_mock:
                config.validate_production_config()
                exit_mock.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
