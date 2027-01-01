"""
文本排版工具 —— 专门解决 Pillow 的 `can't measure length of multiline text`。

【这个报错的成因】
Pillow 的 `ImageDraw.textlength()` 最终调用 `FreeTypeFont.getlength()`，后者内部有：

    if "\\n" in text:
        raise ValueError("can't measure length of multiline text")

也就是说**只要字符串里有一个换行符就直接抛异常**（旧版 `font.getsize()` 同理）。
本项目的卡片标题 / 图解元素 / 字幕条都是「单行排版」，一旦用户文案是多行的
（一行一句、没有句号，或从别处粘贴带换行），换行符就会一路带到
`render_title()` / `render_caption_bar()`，整条任务渲染失败。

【处理策略：两道防线】
1. **入口归一化**：`script_builder` 切分文案时把换行也当作句子边界，并清洗控制字符，
   从源头上不让换行进入场景文本（治本）。
2. **排版兜底**：这里的 `measure_width()` 对多行文本按最长行取宽度、`single_line()`
   压成单行，渲染器全部改用它（治标且防未来新增元素再踩）。
"""
import re

# 会把 Pillow 测量/绘制搞坏、或在画面上显示成方块的一类字符：
# C0 控制符(\x00-\x1f)、DEL(\x7f)、C1 控制符(\x80-\x9f，含 NEL \u0085)、
# Unicode 行/段分隔符(\u2028 \u2029)、以及零宽字符(\u200b-\u200d \ufeff)
_CONTROL_RE = re.compile(r"[\r\n\u2028\u2029\t\v\f\x00-\x1f\x7f-\x9f\u200b-\u200d\ufeff]+")
_SPACES_RE = re.compile(r"[ ]{2,}")


def sanitize_text(text) -> str:
    """
    入场清洗：把控制字符/换行统一成空格并压掉多余空白。
    用于 API 入口（文案、卖点、CTA 等），保证任何下游渲染/测量都不会拿到换行。
    """
    if not text:
        return ""
    return _SPACES_RE.sub(" ", _CONTROL_RE.sub(" ", str(text))).strip()


def normalize_newlines(text: str) -> str:
    """统一换行符与控制字符：\r\n / \r / U+2028 / U+2029 / 制表 / C0C1 -> 空格"""
    return sanitize_text(text)


def single_line(text: str) -> str:
    """压成单行（用于卡片标题、字幕条这类单行排版元素）"""
    return normalize_newlines(text)


def split_lines(text: str) -> list[str]:
    """按换行切分并去掉空行（用于确实需要多行排版的场景）"""
    if not text:
        return []
    return [line.strip() for line in re.split(r"[\r\n\u2028\u2029]+", str(text)) if line.strip()]


def measure_width(draw, text: str, font) -> int:
    """
    安全测量文本宽度：多行文本取最长一行，永不抛 ValueError。
    返回整数像素宽度（Pillow textlength 返回 float）。
    """
    if not text:
        return 0
    lines = split_lines(text) or [""]
    widths = []
    for line in lines:
        try:
            widths.append(draw.textlength(line, font=font))
        except Exception:   # noqa: BLE001 —— 测量失败绝不能让整条渲染任务崩掉
            # 极端兜底：字体不支持/文本异常时按字数粗略估算，不让渲染链路中断
            widths.append(len(line) * max(8, getattr(font, "size", 24) * 0.9))
    return int(max(widths) if widths else 0)


def safe_text(text) -> str:
    """
    绘制前的最后一道关：单行排版元素一律压成单行。
    约定：卡片标题/字幕/标签/图解元素都是单行排版，想换行请自己拆成多个元素。
    """
    return single_line(text)
