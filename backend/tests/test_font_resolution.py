"""字体解析兜底测试。

渲染失败的常见原因之一是运行环境没有中文字体：Pillow 会抛
「未找到可用的中文字体」，用户侧表现为"点了生成但出不来片"。
仓库自带一份 CJK 字体作为最后一级兜底，这里验证它真的可用。
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import renderer  # noqa: E402


class BundledFontTests(unittest.TestCase):
    def test_bundled_font_present(self):
        self.assertTrue(
            os.path.exists(renderer.BUNDLED_FONT),
            f"仓库自带字体缺失: {renderer.BUNDLED_FONT}",
        )

    def test_bundled_font_is_last_candidate(self):
        self.assertEqual(renderer.FONT_CANDIDATES[-1], renderer.BUNDLED_FONT)

    def test_bundled_font_can_measure_and_draw_chinese(self):
        from PIL import Image, ImageDraw, ImageFont

        from app.text_layout import measure_width, safe_text

        # 直接按路径加载，绕过 renderer 的字体缓存，避免污染其他测试
        font = ImageFont.truetype(renderer.BUNDLED_FONT, 32)
        width = measure_width("中文排版宽度", font, 32)
        self.assertGreater(width, 0)

        img = Image.new("RGB", (480, 120), "white")
        draw = ImageDraw.Draw(img)
        draw.text((10, 10), safe_text("多行\n文案\n压平后"), font=font, fill="black")
        # 绘制后画布确实被改动（不是空白页）
        self.assertNotEqual(img.convert("L").getextrema(), (255, 255))

    def test_resolver_falls_back_to_bundled_when_system_fonts_missing(self):
        with mock.patch.object(renderer, "FONT_CANDIDATES", [renderer.BUNDLED_FONT]):
            self.assertEqual(renderer._resolve_font_path(), renderer.BUNDLED_FONT)

    def test_resolver_error_mentions_bundled_path(self):
        with mock.patch.object(renderer, "FONT_CANDIDATES", ["/nonexistent/font.ttc"]):
            with self.assertRaises(RuntimeError) as ctx:
                renderer._resolve_font_path()
        self.assertIn("NotoSansCJK-Bold.ttc", str(ctx.exception))

    def test_missing_bundled_font_falls_through_all_candidates(self):
        """自带字体被裁剪、系统也没字体时，必须给出可操作的报错而不是 UnicodeDecodeError。"""
        missing = os.path.join(tempfile.gettempdir(), "definitely-not-a-font.ttc")
        with mock.patch.object(renderer, "FONT_CANDIDATES", [missing]):
            with self.assertRaises(RuntimeError):
                renderer._resolve_font_path()


if __name__ == "__main__":
    unittest.main()
