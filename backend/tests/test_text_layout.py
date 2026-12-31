"""
回归测试：多行文案导致 Pillow 抛 "can't measure length of multiline text"。

根因：Pillow 的 FreeTypeFont.getlength()/ImageDraw.textlength() 只要文本里含 "\n"
就直接 raise ValueError。卡片标题/图解元素/字幕条都是单行排版，多行用户文案
（一行一句、句末无标点）会把换行符一路带到测量环节，整条任务渲染失败。
"""
import os
import sys
import unittest
from unittest.mock import patch

from PIL import Image

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import hyperframes_renderer, script_builder, text_layout  # noqa: E402
from app.renderer import render_subtitle, render_title  # noqa: E402

TEST_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
HAS_TEST_FONT = os.path.exists(TEST_FONT)

MULTILINE = "第一行文案\n第二行文案\r\n第三行文案"


class TextLayoutTests(unittest.TestCase):
    def test_normalize_and_single_line(self):
        self.assertEqual(text_layout.single_line(MULTILINE), "第一行文案 第二行文案 第三行文案")
        self.assertEqual(text_layout.single_line("  a\t\tb  "), "a b")
        self.assertEqual(text_layout.split_lines(MULTILINE), ["第一行文案", "第二行文案", "第三行文案"])

    def test_measure_width_never_raises_on_multiline(self):
        from PIL import ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        width = text_layout.measure_width(draw, MULTILINE, None) if False else None
        # 用一个真实字体测量（不依赖中文字体，DejaVu 有拉丁字形）
        from PIL import ImageFont
        font = ImageFont.load_default()
        self.assertGreater(text_layout.measure_width(draw, MULTILINE, font), 0)
        self.assertEqual(text_layout.measure_width(draw, "", font), 0)

    def test_root_cause_still_reproducible(self):
        """确认这就是 Pillow 的行为（若未来 Pillow 改了行为，这条会提示更新文档）"""
        from PIL import ImageDraw, ImageFont
        draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        with self.assertRaises(ValueError) as ctx:
            draw.textlength(MULTILINE, font=ImageFont.load_default())
        self.assertIn("multiline", str(ctx.exception).lower())


class ScriptBuilderNewlineTests(unittest.TestCase):
    def test_split_treats_newline_as_sentence_boundary(self):
        parts = script_builder.split_into_scenes("第一句\n第二句\n第三句！第四句")
        self.assertEqual(parts, ["第一句", "第二句", "第三句！", "第四句"])
        self.assertTrue(all("\n" not in p for p in parts))

    def test_scene_titles_never_contain_newline(self):
        script = script_builder.build_scene_script(
            "完全没有句号的一行\n完全没有句号的二行\n完全没有句号的三行", "card_host"
        )
        self.assertGreaterEqual(len(script["scenes"]), 3)
        for scene in script["scenes"]:
            self.assertNotIn("\n", scene["caption_card"]["title"])
            self.assertNotIn("\n", scene["raw_text"])


@unittest.skipUnless(HAS_TEST_FONT, "缺少 DejaVu 测试字体")
class RendererMultilineTests(unittest.TestCase):
    """渲染器兜底：即使调用方直接塞了多行文本，也只能正常出图，不能抛异常"""

    def setUp(self):
        self.patch = patch("app.renderer._FONT_PATH", TEST_FONT)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_render_title_with_multiline_title_and_highlight(self):
        from app.styles import get_style
        img = Image.new("RGBA", (400, 700), (0, 0, 0, 255))
        render_title(img, get_style("card_host"), MULTILINE, "高亮\n词", 500, 400, 700)
        self.assertGreater(sum(1 for p in img.getdata() if p[:3] != (0, 0, 0)), 100)

    def test_render_subtitle_typewriter_with_newline_word(self):
        from app.styles import get_style
        img = Image.new("RGBA", (400, 700), (0, 0, 0, 255))
        words = [
            {"text": "多", "start_ms": 0, "end_ms": 100},
            {"text": "\n", "start_ms": 100, "end_ms": 200},
            {"text": "行", "start_ms": 200, "end_ms": 300},
        ]
        render_subtitle(img, get_style("icon_animation"), words, 250, 400, 700)  # typewriter 字幕
        self.assertGreater(sum(1 for p in img.getdata() if p[:3] != (0, 0, 0)), 50)

    def test_hyperframes_caption_bar_with_multiline(self):
        img = Image.new("RGBA", (700, 400), (0, 0, 0, 255))
        hyperframes_renderer.draw_caption_bar(img, MULTILINE, "line1\nline2", 700, 400, 600, 0)
        self.assertGreater(sum(1 for p in img.getdata() if p[:3] != (0, 0, 0)), 100)

    def test_full_simple_pipeline_render_with_multiline_script(self):
        """原始故障复现：多行文案走完整分镜 + 逐帧渲染，不再抛 ValueError"""
        import tempfile
        from app import renderer
        from app.styles import get_style

        text = "第一行没有句号\n第二行也没有句号\n第三行还是没有"
        script = script_builder.build_scene_script(text, "card_host", resolution=(180, 320), fps=2)
        self.assertEqual(len(script["scenes"]), 3)
        out_dir = tempfile.mkdtemp()
        renderer.render_video_frames(script, get_style("card_host"), out_dir)
        frames = [f for f in os.listdir(out_dir) if f.endswith(".png")]
        self.assertGreater(len(frames), 0)

    def test_hyperframes_frame_end_to_end_with_multiline_elements(self):
        from app.styles import get_style
        scene = {
            "elements": [
                {"type": "headline", "text": MULTILINE, "pos": (40, 40), "enter_at_ms": 0},
                {"type": "info_card", "label": "核心\n观点", "title": MULTILINE, "pos": (40, 100), "enter_at_ms": 0},
                {"type": "speech_bubble", "text": MULTILINE, "pos": (40, 220), "enter_at_ms": 0},
                {"type": "checklist", "items": [MULTILINE, "要点二"], "pos": (40, 300), "enter_at_ms": 0},
                {"type": "caption_bar", "cn_text": MULTILINE, "en_text": "", "enter_at_ms": 0},
            ]
        }
        frame = hyperframes_renderer.render_hyperframes_frame(get_style("hyperframes_explainer"), scene, 900, 700, 400)
        self.assertEqual(frame.size, (700, 400))


if __name__ == "__main__":
    unittest.main()
