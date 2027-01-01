"""中文字体解析与「豆腐块」检测。

背景（真实踩过的坑）：仓库里曾经放了一个名字叫 `NotoSansCJK-Bold.ttc`、实际只有 6,253 个
拉丁/IPA 字形的字体文件。它能被 Pillow 正常加载、能测出宽度、也能画出方块，所以旧的
「测量>0 + 画布被改动」测试全部通过 —— 但真实出片时中文全是 □□□。

现在改成两条硬标准：
1. 字体必须**真的**能画出中文（`font_renders_cjk` 把汉字与 U+E000 的渲染结果比对，
   完全相同说明用的是 .notdef 豆腐字形）；
2. 没有字体时给的是**可操作**的报错（装系统字体 / 设 CJK_FONT_PATH / 跑获取脚本），而不是含糊一句"未找到字体"。
"""
import os
import sys
import unittest
from unittest import mock

from PIL import Image, ImageDraw, ImageFont

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import renderer  # noqa: E402

DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _available_cjk_font() -> str | None:
    """找一个真的能画中文的字体；找不到就跳过需要它的用例（CI 里可能没装字体）"""
    candidates = [renderer._env_font_path()] + renderer.FONT_CANDIDATES
    for path in candidates:
        if path and os.path.exists(path) and renderer.font_renders_cjk(path):
            return path
    return None


CJK_FONT = _available_cjk_font()


class TofuDetectionTests(unittest.TestCase):
    def test_dejavu_is_not_accepted_as_chinese_font(self):
        """DejaVu 能加载、能测宽，但画不出中文 —— 必须被判为不合格"""
        if not os.path.exists(DEJAVU):
            self.skipTest("没有 DejaVu 字体")
        self.assertFalse(renderer.font_renders_cjk(DEJAVU))

    def test_missing_file_is_not_accepted(self):
        self.assertFalse(renderer.font_renders_cjk("/nonexistent/font.ttf"))

    @unittest.skipUnless(CJK_FONT, "本机没有可用的中文字体（生产镜像装 fonts-noto-cjk）")
    def test_real_chinese_font_is_accepted(self):
        self.assertTrue(renderer.font_renders_cjk(CJK_FONT))


class FontResolutionTests(unittest.TestCase):
    def test_env_override_wins(self):
        """CJK_FONT_PATH 优先级最高：部署方指定什么就用什么"""
        path = CJK_FONT or DEJAVU
        if not os.path.exists(path):
            self.skipTest("没有可用字体")
        with mock.patch.dict(os.environ, {"CJK_FONT_PATH": path}):
            self.assertEqual(renderer._resolve_font_path(), path)

    def test_error_message_is_actionable(self):
        """找不到字体时，报错要能直接照做（三条出路），而不是甩一句“未找到字体”"""
        with mock.patch.dict(os.environ, {"CJK_FONT_PATH": ""}), \
             mock.patch.object(renderer, "FONT_CANDIDATES", ["/nonexistent/font.ttf"]):
            with self.assertRaises(RuntimeError) as ctx:
                renderer._resolve_font_path()
        message = str(ctx.exception)
        for hint in ("fonts-noto-cjk", "CJK_FONT_PATH", "fetch_cjk_font.py"):
            self.assertIn(hint, message)

    def test_missing_bundled_candidates_do_not_crash(self):
        with mock.patch.object(renderer, "FONT_CANDIDATES", []), \
             mock.patch.dict(os.environ, {"CJK_FONT_PATH": ""}):
            with self.assertRaises(RuntimeError):
                renderer._resolve_font_path()

    def test_regular_weight_falls_back_to_bold(self):
        """只有一套字重时，正文/字幕退回标题字重，不能直接崩"""
        path = CJK_FONT or DEJAVU
        if not os.path.exists(path):
            self.skipTest("没有可用字体")
        with mock.patch.dict(os.environ, {"CJK_FONT_PATH": path}), \
             mock.patch.object(renderer, "_REGULAR_FONT_PATH", None), \
             mock.patch.object(renderer, "REGULAR_FONT_CANDIDATES", []):
            self.assertEqual(renderer.get_font_path("regular"), path)


@unittest.skipUnless(CJK_FONT, "本机没有可用的中文字体")
class ChineseRenderingTests(unittest.TestCase):
    def setUp(self):
        self._orig_bold = renderer._FONT_PATH
        self._orig_regular = renderer._REGULAR_FONT_PATH
        renderer._FONT_PATH = CJK_FONT
        renderer._REGULAR_FONT_PATH = CJK_FONT

    def tearDown(self):
        renderer._FONT_PATH = self._orig_bold
        renderer._REGULAR_FONT_PATH = self._orig_regular

    def test_measure_and_draw_chinese(self):
        from app.text_layout import measure_width

        font = ImageFont.truetype(CJK_FONT, 32)
        self.assertGreater(measure_width("中文排版宽度", font, 32), 0)

        img = Image.new("RGB", (480, 120), "white")
        ImageDraw.Draw(img).text((10, 10), "多行\n文案压平后", font=font, fill="black")
        self.assertNotEqual(img.convert("L").getextrema(), (255, 255))

    def test_rendered_frame_actually_contains_ink(self):
        """真渲染一帧，确认画面不是空白的（比"测量>0"更能说明问题）"""
        from app.renderer import render_scene_frame
        from app.styles import get_style

        style = get_style("card_host")
        scene = {"duration_ms": 3000,
                 "caption_card": {"title": "中文渲染测试", "highlight": "高亮"},
                 "subtitle_words": [{"text": "字幕", "start_ms": 0, "end_ms": 1000}]}
        frame = render_scene_frame(style, scene, 1500, 540, 960).convert("L")
        # 标题所在区域必须有明显的亮像素（文字是白色）
        top = frame.crop((0, int(960 * 0.30), 540, int(960 * 0.55)))
        self.assertGreater(top.getextrema()[1], 200, "标题区域没有亮像素，说明文字没画上去")


if __name__ == "__main__":
    unittest.main()
