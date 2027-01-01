"""
「can't measure length of multiline text」全域回归测试。

Pillow 的 `FreeTypeFont.getlength()` / `ImageDraw.textlength()` 只要字符串里出现 "\\n"
就抛 ValueError。用户文案是多行的（一行一句、粘贴带换行、含 \\r\\n / U+2028 / 制表符）时，
换行符会一路带到卡片标题 / 字幕 / 图解元素的测量与绘制环节，整条渲染任务直接失败。

本文件的做法比"逐条路径检查"更狠：**把 Pillow 的测量与绘制函数全部换成探针**，
只要有任何一次调用收到含换行/控制字符的文本就立刻报错，然后把所有风格、所有元素类型
都跑一遍。这样以后新增元素时如果忘了压成单行，测试会直接红。
"""
import os
import sys
import unittest

from PIL import Image, ImageDraw

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import hyperframes_renderer, renderer, script_builder, styles, text_layout  # noqa: E402


# 探针测试要的是"能跑通排版路径"，不要求字形完整：系统有中文字体就用，
# 没有就退回 DejaVu（字形是豆腐块也没关系，这里测的是"换行符会不会漏进 Pillow"）。
def _pick_test_font() -> str:
    for path in [renderer._env_font_path()] + renderer.FONT_CANDIDATES + [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    ]:
        if path and os.path.exists(path):
            return path
    return ""


TEST_FONT = _pick_test_font()
HAS_TEST_FONT = bool(TEST_FONT)

# 各种可能混进用户文案的换行/控制字符
NASTY_TEXT = "第一行\r\n第二行\n第三行\u2028第四行\u2029第五行\t缩进\x0b竖线\x00空字符"


class ProbeMixin:
    """把 Pillow 的 textlength / text 换成探针，遇到多行文本立刻 AssertionError"""

    def install_probes(self):
        original_textlength = ImageDraw.ImageDraw.textlength
        original_text = ImageDraw.ImageDraw.text
        hits: list[str] = []

        def probe_textlength(self, text, *args, **kwargs):
            if isinstance(text, str) and ("\n" in text or "\r" in text):
                hits.append(text)
                raise AssertionError(f"textlength 收到多行文本: {text!r}")
            return original_textlength(self, text, *args, **kwargs)

        def probe_text(self, xy, text, *args, **kwargs):
            if isinstance(text, str) and ("\n" in text or "\r" in text):
                hits.append(text)
                raise AssertionError(f"draw.text 收到多行文本: {text!r}")
            return original_text(self, xy, text, *args, **kwargs)

        ImageDraw.ImageDraw.textlength = probe_textlength
        ImageDraw.ImageDraw.text = probe_text
        return hits, original_textlength, original_text


class TextLayoutUnitTests(unittest.TestCase):
    def test_sanitize_removes_all_newline_like_chars(self):
        cleaned = text_layout.sanitize_text(NASTY_TEXT)
        for bad in ("\n", "\r", "\u2028", "\u2029", "\t", "\x00", "\x0b"):
            self.assertNotIn(bad, cleaned)
        self.assertTrue(cleaned.startswith("第一行 第二行 第三行"))

    def test_sanitize_handles_none_and_non_str(self):
        self.assertEqual(text_layout.sanitize_text(None), "")
        self.assertEqual(text_layout.sanitize_text(123), "123")

    def test_single_line_and_split_lines(self):
        self.assertEqual(text_layout.single_line(NASTY_TEXT).count("\n"), 0)
        self.assertEqual(text_layout.split_lines("a\nb\r\nc"), ["a", "b", "c"])
        self.assertEqual(text_layout.safe_text("x\ny"), "x y")

    def test_measure_width_never_raises_even_on_broken_font(self):
        class BrokenFont:
            size = 24

        draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))

        class BrokenDraw:
            def textlength(self, *args, **kwargs):
                raise ValueError("can't measure length of multiline text")

        self.assertGreater(text_layout.measure_width(BrokenDraw(), "任意文本", BrokenFont()), 0)
        self.assertEqual(text_layout.measure_width(draw, "", None), 0)


@unittest.skipUnless(HAS_TEST_FONT, "需要可用的 TrueType 字体做排版探针测试")
class RendererProbeTests(ProbeMixin, unittest.TestCase):
    """真正的"多行文本永不进入 Pillow"验证：跑遍所有风格 + 所有图解元素"""

    def setUp(self):
        self._orig_font_path = renderer._FONT_PATH
        renderer._FONT_PATH = TEST_FONT        # 固定字体，避免依赖宿主环境
        self.hits, self.orig_textlength, self.orig_text = self.install_probes()

    def tearDown(self):
        ImageDraw.ImageDraw.textlength = self.orig_textlength
        ImageDraw.ImageDraw.text = self.orig_text
        renderer._FONT_PATH = self._orig_font_path

    def test_all_simple_styles_render_multiline_text(self):
        scene_script = script_builder.build_scene_script(NASTY_TEXT, "big_text_flash")
        for style_id, style in styles.STYLE_REGISTRY.items():
            if style.engine == "hyperframes":
                continue
            with self.subTest(style=style_id):
                scene_script["style_id"] = style_id
                frame = renderer.render_scene_frame(style, scene_script["scenes"][0], 600, 1080, 1920)
                self.assertEqual(frame.size, (1080, 1920))
        self.assertEqual(self.hits, [], "有换行符漏到了 Pillow 的测量/绘制")

    def test_hyperframes_renders_multiline_text(self):
        import asyncio

        script = asyncio.run(script_builder.build_hyperframes_scene_script(NASTY_TEXT))
        style = styles.get_style("hyperframes_explainer")
        frame = hyperframes_renderer.render_hyperframes_frame(
            style, script["scenes"][0], 800, 1920, 1080
        )
        self.assertEqual(frame.size, (1920, 1080))
        self.assertEqual(self.hits, [])

    def test_raw_multiline_scene_still_safe(self):
        """
        绕过 script_builder，直接塞多行文本到卡片标题/字幕/图解元素：
        渲染层必须有兜底（这是最坏情况：上游没有清洗也该渲染成功）。
        """
        scene = {
            "duration_ms": 3000,
            "caption_card": {"title": "第一行\n第二行", "highlight": "重点\r\n强调"},
            "subtitle_words": [
                {"text": "换\n行", "start_ms": 0, "end_ms": 500},
                {"text": "字幕", "start_ms": 500, "end_ms": 1000},
            ],
        }
        for style_id, style in styles.STYLE_REGISTRY.items():
            if style.engine == "hyperframes":
                continue
            with self.subTest(style=style_id):
                renderer.render_scene_frame(style, scene, 900, 1080, 1920)

        hf_scene = {
            "duration_ms": 3000,
            "elements": [
                {"type": "headline", "text": "标题\n第二行", "pos": (100, 120), "enter_at_ms": 0},
                {"type": "info_card", "label": "标签\n二行", "title": "卡片\r\n标题",
                 "pos": (100, 220), "enter_at_ms": 0},
                {"type": "speech_bubble", "text": "气泡\n文案", "pos": (100, 380), "enter_at_ms": 0},
                {"type": "checklist", "items": ["第一项\n换行", "第二项"], "pos": (100, 500),
                 "enter_at_ms": 0},
                {"type": "caption_bar", "cn_text": "底栏\n文案", "en_text": "en\ntext",
                 "enter_at_ms": 0},
            ],
        }
        frame = hyperframes_renderer.render_hyperframes_frame(
            styles.get_style("hyperframes_explainer"), hf_scene, 1500, 1920, 1080
        )
        self.assertEqual(frame.size, (1920, 1080))
        self.assertEqual(self.hits, [], "有换行符漏到了 Pillow 的测量/绘制")


class ApiEntrySanitizeTests(unittest.TestCase):
    """API 入口清洗：多行文案提交后不应该在任务里留下换行"""

    def test_generate_task_text_has_no_newlines(self):
        from unittest.mock import patch

        from fastapi.testclient import TestClient

        from app import auth, db
        from app.main import app

        db.init_db()
        user = db.get_user_by_email("multiline-user@example.com") or db.create_user(
            "multiline-user@example.com", auth.hash_password("test123456")
        )
        db.admin_set_credits(user["id"], 50)
        headers = {"Authorization": f"Bearer {auth.create_token(user['id'], user['email'])}"}
        client = TestClient(app)
        with patch.object(db, "active_task_count", return_value=0), \
             patch.object(db, "user_active_task_count", return_value=0), \
             patch("app.pipeline.run_pipeline"):
            resp = client.post("/api/generate", json={
                "text": "第一行\n第二行\r\n第三行", "style_id": "big_text_flash",
            }, headers=headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        task_id = resp.json()["task_id"]
        stored = db.get_generation_task(task_id)["text"]
        self.assertNotIn("\n", stored)
        self.assertNotIn("\r", stored)
        db.update_task_state(task_id, status="failed", error="测试清理")


if __name__ == "__main__":
    unittest.main()
