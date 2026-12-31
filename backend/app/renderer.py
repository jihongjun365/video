"""
统一渲染器 —— 数据驱动逐帧渲染（Pillow 逐帧 + FFmpeg 编码）。

renderer.py 本身不感知具体风格的视觉细节，只读 StylePack 里的参数
（配色 / 字号 / 圆角 / 缓动曲线 / 字幕模式）来决定怎么画。新增风格不需要改这个文件。

## 排版系统（2026-12 重构）

之前的问题很具体：标题被压成**一行**、字号固定、没有换行与自适应，
文案稍长就直接冲出画面；字幕是裸文字贴在画面上，遇到浅色背景或复杂素材完全看不清；
背景只有渐变，画面扁平；卡片是纯色块，没有层级。

现在统一成一套排版规则：

1. **安全区**：左右各留 8% 宽度，底部留 11% 高度（给字幕与 AI 标识）；
2. **标题块**：自动换行（最多 `title_lines_max` 行）+ 自适应字号（放不下就缩），
   多行时行距 1.26，卡片有柔和投影，无卡片风格加暗角与描边保证对比度；
3. **高亮词**：单独成行做成胶囊，而不是把一行撑到爆；
4. **字幕**：圆角胶囊底 + 逐词高亮，最多两行，宽度不超过安全区；
5. **背景**：渐变 + 径向暗角 + 中心柔光，并**按 (style, 分辨率) 缓存**，避免每帧重算。

注意（如实说明，不回避）：
这是 Pillow 逐帧绘制的轻量实现。如果需要更强的动画表达力（矢量图形、滤镜、复杂缓动），
建议按 PRD 第八章把这一层替换为 Remotion，数据结构与风格注册机制可以完全复用。
"""
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .styles import StylePack
from .text_layout import measure_width, safe_text, single_line

# ---------------------------------------------------------------- 字体解析

FONT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts"
)

# 系统字体（Debian 装 fonts-noto-cjk 后就是第 2/3 条）
SYSTEM_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/cjkuni-uming/uming.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]

# 常规字重（正文/字幕用），找不到时退回标题字重
SYSTEM_REGULAR_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]


def _scan_font_dir(keywords: tuple[str, ...]) -> list[str]:
    """扫描 backend/assets/fonts（不入库，用 scripts/fetch_cjk_font.py 获取）"""
    if not os.path.isdir(FONT_DIR):
        return []
    found = []
    for name in sorted(os.listdir(FONT_DIR)):
        if not name.lower().endswith((".ttf", ".ttc", ".otf")):
            continue
        if any(k in name.lower() for k in keywords):
            found.append(os.path.join(FONT_DIR, name))
    return found


def _env_font_path() -> str | None:
    path = os.environ.get("CJK_FONT_PATH")
    if path and os.path.exists(path):
        return path
    return None


FONT_CANDIDATES = SYSTEM_FONT_CANDIDATES + _scan_font_dir(("bold", "700", "heavy", "black"))
REGULAR_FONT_CANDIDATES = SYSTEM_REGULAR_CANDIDATES + _scan_font_dir(("regular", "400", "medium", "500"))

def font_renders_cjk(path: str, sample: str = "中文测试视频") -> bool:
    """判断字体是否真的能画出中文（而不是画一排豆腐方块）。

    做法：把每个汉字与一个几乎不可能被任何字体收录的私用区码位（U+E000）的渲染结果比较，
    位图完全一致说明用的是 .notdef 字形（豆腐块）。这样不依赖 fontTools，只用 Pillow。
    """
    def render(ch: str) -> bytes:
        canvas = Image.new("L", (72, 72), 0)
        ImageDraw.Draw(canvas).text((4, 4), ch, font=font, fill=255)
        return canvas.tobytes()

    try:
        font = ImageFont.truetype(path, 56)
        notdef = render("\ue000")
        return all(render(ch) != notdef for ch in sample)
    except Exception:
        return False


_MISSING_FONT_HINT = (
    "未找到可用的中文字体。三种解决办法（任选一种）：\n"
    "  1. 装系统字体：apt-get install -y fonts-noto-cjk（生产镜像已默认安装）；\n"
    "  2. 设置环境变量 CJK_FONT_PATH=/绝对路径/中文字体.ttf；\n"
    "  3. 运行 python scripts/fetch_cjk_font.py，把 Noto Sans SC 下载到 backend/assets/fonts/（不入库）。"
)


def _resolve_font_path(candidates: list[str] | None = None) -> str:
    candidates = FONT_CANDIDATES if candidates is None else candidates
    env = _env_font_path()
    if env:
        return env
    for path in candidates:
        if os.path.exists(path):
            return path
    raise RuntimeError(_MISSING_FONT_HINT)


_FONT_PATH: str | None = None
_REGULAR_FONT_PATH: str | None = None


def get_font_path(weight: str = "bold") -> str:
    """返回字体文件路径。weight="regular" 找不到常规字重时退回标题字重。"""
    global _FONT_PATH, _REGULAR_FONT_PATH
    if weight == "regular":
        if _REGULAR_FONT_PATH is None:
            try:
                _REGULAR_FONT_PATH = _resolve_font_path(REGULAR_FONT_CANDIDATES or FONT_CANDIDATES)
            except RuntimeError:
                _REGULAR_FONT_PATH = get_font_path("bold")
        return _REGULAR_FONT_PATH
    if _FONT_PATH is None:
        _FONT_PATH = _resolve_font_path()
    return _FONT_PATH


def get_font(size: int, weight: str = "bold") -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(get_font_path(weight), max(size, 1))


# ---------------------------------------------------------------- 缓动

def ease_spring(t: float) -> float:
    c1, c3 = 1.70158, 2.70158
    t = min(max(t, 0), 1)
    return 1 + c3 * pow(t - 1, 3) + c1 * pow(t - 1, 2)


def ease_fast_snap(t: float) -> float:
    t = min(max(t, 0), 1)
    return 1 - pow(1 - t, 6)


def ease_linear(t: float) -> float:
    return min(max(t, 0), 1)


def ease_out_cubic(t: float) -> float:
    t = min(max(t, 0), 1)
    return 1 - pow(1 - t, 3)


EASE_FN = {"spring": ease_spring, "fast_snap": ease_fast_snap, "linear": ease_linear}


# ---------------------------------------------------------------- 排版工具

LINE_HEIGHT_RATIO = 1.26


def wrap_lines(draw, text: str, font, max_width: int, max_lines: int = 3) -> list[str]:
    """按像素宽度折行。中文没有空格，逐字累加；放不下就换行，超出上限用省略号收尾。"""
    text = single_line(text).strip()
    if not text:
        return []
    lines: list[str] = []
    current = ""
    for ch in text:
        trial = current + ch
        if not current or measure_width(draw, trial, font) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = ch
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        kept = lines[:max_lines]
        overflow = "".join(lines[max_lines - 1:])
        while overflow and measure_width(draw, overflow + "…", font) > max_width:
            overflow = overflow[:-1]
        kept[-1] = overflow + "…"
        lines = kept
    return lines


def fit_text_block(
    draw, text: str, base_size: int, max_width: int, max_lines: int = 3, min_ratio: float = 0.62,
) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """自适应字号：从 base_size 往下试，直到能在 max_lines 行内排进 max_width。"""
    size = base_size
    min_size = max(int(base_size * min_ratio), 18)
    while size >= min_size:
        font = get_font(size)
        lines = wrap_lines(draw, text, font, max_width, max_lines)
        if lines and all(measure_width(draw, ln, font) <= max_width for ln in lines) and len(lines) <= max_lines:
            return font, lines
        size -= 4
    font = get_font(min_size)
    return font, wrap_lines(draw, text, font, max_width, max_lines)


def _is_light(color: tuple) -> bool:
    r, g, b = color[:3]
    return (0.299 * r + 0.587 * g + 0.114 * b) > 150


def draw_text_shadow(draw, xy, text, font, fill, shadow=(0, 0, 0, 130), offset=(0, 3)) -> None:
    """先画一层偏移阴影再画正文：浅色素材/渐变背景上都能读清"""
    draw.text((xy[0] + offset[0], xy[1] + offset[1]), safe_text(text), font=font, fill=shadow)
    draw.text(xy, safe_text(text), font=font, fill=fill)


# ---------------------------------------------------------------- 背景

_BG_CACHE: dict = {}


def _build_background(style: StylePack, W: int, H: int) -> Image.Image:
    """渐变 + 径向暗角 + 中心柔光。结果按 (style, 分辨率) 缓存，逐帧只做 crop。"""
    top = np.array(style.bg_color_top[:3], dtype=np.float32)
    bottom = np.array(style.bg_color_bottom[:3], dtype=np.float32)
    ys = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None, None]
    grad = top[None, None, :] * (1 - ys) + bottom[None, None, :] * ys  # (H,1,3)
    grad = np.repeat(grad, W, axis=1)

    # 中心柔光：让标题区域比四周略亮，避免"一整块死板渐变"
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    cx, cy = W * 0.5, H * 0.36
    dist = np.sqrt(((xx - cx) / (W * 0.85)) ** 2 + ((yy - cy) / (H * 0.6)) ** 2)
    glow = np.clip(1.0 - dist, 0.0, 1.0) ** 2 * 16.0
    # 暗角：四周压暗，把视线收回中间
    vignette = 1.0 - 0.28 * np.clip(dist - 0.35, 0.0, 1.0) ** 1.5
    grad = np.clip((grad + glow[..., None]) * vignette[..., None], 0, 255)

    return Image.fromarray(grad.astype(np.uint8), "RGB")


def render_background(
    style: StylePack, scene: dict, local_ms: float, duration_ms: int, W: int, H: int,
    scene_media_image: Image.Image | None = None,
) -> Image.Image:
    """背景渲染：有用户素材时走 Ken Burns 运镜，没有则用缓存好的渐变底图。"""
    if scene_media_image is not None:
        img = scene_media_image.convert("RGB")
        src_ratio = img.width / img.height
        target_ratio = W / H
        if src_ratio > target_ratio:
            new_h = img.height
            new_w = int(new_h * target_ratio)
        else:
            new_w = img.width
            new_h = int(new_w / target_ratio)
        left = (img.width - new_w) // 2
        top_ = (img.height - new_h) // 2
        img = img.crop((left, top_, left + new_w, top_ + new_h)).resize((W, H))
        # 素材上压一层同色系渐变遮罩，保证叠加文字后依然可读
        overlay = Image.new("RGBA", (W, H), tuple(style.bg_color_bottom[:3]) + (110,))
        img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    else:
        key = (style.style_id, W, H)
        if key not in _BG_CACHE:
            _BG_CACHE[key] = _build_background(style, W, H)
        img = _BG_CACHE[key]

    mode = style.kenburns_mode
    if mode == "none":
        return img
    t = ease_out_cubic(local_ms / max(duration_ms, 1))
    scale = 1.0 + 0.1 * t if mode == "zoom_in" else 1.15
    new_w, new_h = int(W * scale), int(H * scale)
    img = img.resize((new_w, new_h))
    if mode == "zoom_in":
        left, top_ = (new_w - W) // 2, (new_h - H) // 2
    else:  # pan_right
        left = int((new_w - W) * t)
        top_ = (new_h - H) // 2
    return img.crop((left, top_, left + W, top_ + H))


# ---------------------------------------------------------------- 标题块

def _draw_card_with_shadow(draw_img: Image.Image, box, radius: int, fill: tuple,
                           shadow_alpha: int = 110, blur: int = 26, offset: int = 20) -> None:
    """柔和投影：单独一层画阴影再高斯模糊。之前的"多层扩散"在浅色底上会叠出一圈硬黑边。"""
    from PIL import ImageFilter

    x0, y0, x1, y1 = box
    layer = Image.new("RGBA", draw_img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        [x0, y0 + offset, x1, y1 + offset], radius=radius, fill=(0, 0, 0, shadow_alpha)
    )
    draw_img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(blur)))
    ImageDraw.Draw(draw_img, "RGBA").rounded_rectangle(box, radius=radius, fill=fill)


def render_title(draw_img: Image.Image, style: StylePack, title: str, highlight: str | None, local_ms: float, W: int, H: int) -> None:
    """标题/卡片：自动换行 + 自适应字号 + 高亮胶囊 + 柔和投影"""
    draw = ImageDraw.Draw(draw_img, "RGBA")
    ease_fn = EASE_FN[style.card_ease]
    enter = style.card_enter_duration_ms
    t = min(local_ms / enter, 1.0) if enter else 1.0
    scale = ease_fn(t)
    alpha = int(255 * min(local_ms / 160, 1.0)) if enter else 255
    if alpha <= 0:
        return

    title = single_line(title)
    highlight = single_line(highlight) if highlight else None

    has_card = len(style.card_color) >= 4 and style.card_color[3] > 0 or (
        len(style.card_color) == 3 and tuple(style.card_color[:3]) != (0, 0, 0)
    )
    pad_x = max(int(style.title_font_size * 0.95), 36)
    pad_y = max(int(style.title_font_size * 0.78), 30)
    safe_w = int(W * 0.84)
    text_max_w = safe_w - 2 * pad_x if has_card else int(W * 0.88)

    font, lines = fit_text_block(draw, title, style.title_font_size, text_max_w,
                                 max_lines=getattr(style, "title_lines_max", 3))
    line_h = int(font.size * LINE_HEIGHT_RATIO)

    pill_font = get_font(max(int(font.size * 0.92), 18))
    pill_text_w = measure_width(draw, highlight, pill_font) if highlight else 0
    pill_h = int(pill_font.size * 1.85)
    pill_w = pill_text_w + int(pill_font.size * 1.5)

    block_h = line_h * len(lines) + ((pill_h + int(line_h * 0.52)) if highlight else 0)
    anchor_y = int(H * (0.435 if has_card else 0.45))
    top = anchor_y - block_h // 2

    if has_card:
        content_w = max(
            max((measure_width(draw, ln, font) for ln in lines), default=0),
            pill_w if highlight else 0,
        )
        card_w = min(max(content_w + 2 * pad_x, int(safe_w * 0.62)), safe_w)
        card_h = block_h + 2 * pad_y
        cx, cy = W // 2, top + block_h // 2
        card_w, card_h = int(card_w * scale), int(card_h * scale)
        box = [cx - card_w // 2, cy - card_h // 2, cx + card_w // 2, cy + card_h // 2]
        fill = tuple(style.card_color[:3]) + (alpha,)
        if scale < 0.45:
            return
        _draw_card_with_shadow(draw_img, box, style.card_radius, fill,
                               shadow_alpha=int(alpha * (0.20 if _is_light(style.bg_color_top) else 0.42)))
        if scale < 0.6:
            return
        # 卡片顶部一条 4px 高亮条，给卡片一个"设计感"锚点
        if getattr(style, "accent_bar", True):
            bar_w = min(int(card_w * 0.28), 160)
            bx0 = cx - bar_w // 2
            draw.rounded_rectangle(
                [bx0, box[1] + 20, bx0 + bar_w, box[1] + 25],
                radius=3, fill=tuple(style.highlight_color[:3]) + (alpha,),
            )

    # ---- 正文 ----
    ty = top
    text_fill = tuple(style.text_color[:3]) + (alpha,)
    if not has_card:
        # 无卡片风格：加暗角式描边阴影，纯黑/深色背景上一样锐利
        for ln in lines:
            w = measure_width(draw, ln, font)
            x = (W - w) // 2
            draw.text((x, ty + 4), safe_text(ln), font=font, fill=(0, 0, 0, int(alpha * 0.5)))
            draw.text((x, ty), safe_text(ln), font=font, fill=text_fill,
                      stroke_width=max(int(font.size * 0.045), 2), stroke_fill=(0, 0, 0, int(alpha * 0.55)))
            ty += line_h
    else:
        for ln in lines:
            w = measure_width(draw, ln, font)
            draw.text(((W - w) // 2, ty), safe_text(ln), font=font, fill=text_fill)
            ty += line_h

    if highlight:
        # 高亮词单独一行做成胶囊：一行里塞不下时不再硬挤
        py = ty + int(line_h * 0.34)
        px0 = W // 2 - pill_w // 2
        h_rgb = tuple(style.highlight_color[:3])
        if has_card:
            draw.rounded_rectangle([px0, py, px0 + pill_w, py + pill_h], radius=pill_h // 2,
                                   fill=h_rgb + (alpha,))
            hl_color = (18, 18, 18, alpha)
        else:
            draw.rounded_rectangle([px0, py, px0 + pill_w, py + pill_h], radius=pill_h // 2,
                                   fill=(255, 255, 255, int(alpha * 0.10)))
            hl_color = h_rgb + (alpha,)
        draw.text((px0 + (pill_w - pill_text_w) // 2, py + (pill_h - pill_font.size) // 2 - 2),
                  safe_text(highlight), font=pill_font, fill=hl_color)


# ---------------------------------------------------------------- 字幕

def render_subtitle(draw_img: Image.Image, style: StylePack, words: list[dict], local_ms: float, W: int, H: int) -> None:
    """字幕：圆角胶囊底 + 逐词高亮 / 打字机 / 不显示"""
    if style.subtitle_mode == "static" or style.subtitle_font_size == 0 or not words:
        return
    draw = ImageDraw.Draw(draw_img, "RGBA")
    font_normal = get_font(style.subtitle_font_size, "regular")
    font_active = get_font(int(style.subtitle_font_size * 1.06), "bold")

    if style.subtitle_mode == "typewriter":
        visible = [w["text"] for w in words if local_ms >= w["start_ms"]]
        text = single_line("".join(visible))
        if not text:
            return
        _draw_subtitle_pill(draw, style, [(text, font_normal, tuple(style.text_color[:3]) + (255,))], W, H)
        return

    safe_w = int(W * 0.86)
    # 一行放不下就折成两行（按词边界折叠，不切断词）
    entries = []
    for w in words:
        is_active = w["start_ms"] <= local_ms <= w["end_ms"]
        appeared = local_ms >= w["start_ms"]
        font = font_active if is_active else font_normal
        if is_active:
            color = tuple(style.highlight_color[:3]) + (255,)
        elif appeared:
            color = tuple(style.text_color[:3]) + (255,)
        else:
            color = tuple(style.text_color[:3]) + (110,)
        entries.append((w["text"], font, color))

    gap = 12
    total = sum(measure_width(draw, t, f) for t, f, _ in entries) + gap * (len(entries) - 1)
    if total <= safe_w:
        _draw_subtitle_pill(draw, style, entries, W, H, gap=gap)
        return

    # 折两行：按累计宽度对半切
    half, acc, split_at = total / 2, 0, len(entries)
    for i, (t, f, _c) in enumerate(entries):
        acc += measure_width(draw, t, f) + gap
        if acc >= half:
            split_at = i + 1
            break
    row1, row2 = entries[:split_at], entries[split_at:]
    lh = int(style.subtitle_font_size * LINE_HEIGHT_RATIO)
    h1 = max((measure_width(draw, t, f) for t, f, _ in row1), default=0)
    h2 = max((measure_width(draw, t, f) for t, f, _ in row2), default=0)
    _draw_subtitle_pill(draw, style, row1, W, H, gap=gap, extra_rows=[row2] if row2 else None,
                        row_extra_h=lh if row2 else 0, widest=max(h1, h2))


def _draw_subtitle_pill(draw, style: StylePack, entries, W: int, H: int, gap: int = 12,
                        extra_rows=None, row_extra_h: int = 0, widest: int | None = None) -> None:
    """把一组（文本, 字体, 颜色）画进一个居中胶囊里"""
    if not entries:
        return
    row_w = sum(measure_width(draw, t, f) for t, f, _ in entries) + gap * (len(entries) - 1)
    content_w = widest if widest is not None else row_w
    pad_x = 30
    pad_y = 18
    pill_w = min(content_w + 2 * pad_x, int(W * 0.92))
    pill_h = int(style.subtitle_font_size * 1.4) + 2 * pad_y + row_extra_h

    cx = W // 2
    pill_cy = int(H * 0.78)
    x0, y0 = cx - pill_w // 2, pill_cy - pill_h // 2
    dark_bg = not _is_light(style.bg_color_top)
    bg = (0, 0, 0, 150) if dark_bg else (255, 255, 255, 225)
    outline = (0, 0, 0, 30) if not dark_bg else None
    draw.rounded_rectangle([x0, y0, x0 + pill_w, y0 + pill_h], radius=min(pill_h // 2, 34),
                           fill=bg, outline=outline, width=1)

    lh = int(style.subtitle_font_size * LINE_HEIGHT_RATIO)
    text_top = y0 + pad_y - 2
    x = cx - row_w // 2
    for t, f, color in entries:
        draw.text((x, text_top), safe_text(t), font=f, fill=color)
        x += measure_width(draw, t, f) + gap

    if extra_rows:
        for row in extra_rows:
            rw = sum(measure_width(draw, t, f) for t, f, _ in row) + gap * (len(row) - 1)
            x = cx - rw // 2
            for t, f, color in row:
                draw.text((x, text_top + lh), safe_text(t), font=f, fill=color)
                x += measure_width(draw, t, f) + gap


# ---------------------------------------------------------------- 合规标识与人像

def render_ai_disclosure_label(draw_img: Image.Image, W: int, H: int) -> None:
    """
    AI生成内容标识 —— 《人工智能生成合成内容标识办法》的强制要求，不是美化项。
    固定显示在画面角落，不受风格切换影响（所有风格都必须有，任何风格设计都不能覆盖掉）。

    【如实说明】标识的具体呈现（文字/图标/位置/显著度）该办法有更细的规范要求，
    这里实现的是最基础的"视觉水印文字"。正式上线前请找合规顾问/法务核对实现是否满足细则，
    这不是能单靠写代码自证合规的事情。
    """
    from .ai_disclosure import DISCLOSURE_TEXT

    draw = ImageDraw.Draw(draw_img, "RGBA")
    font = get_font(22)
    text_w = measure_width(draw, DISCLOSURE_TEXT, font)
    box_w, box_h = int(text_w) + 26, 40
    x, y = W - box_w - 18, H - box_h - 18
    draw.rounded_rectangle([x, y, x + box_w, y + box_h], radius=10, fill=(0, 0, 0, 150))
    draw.text((x + 13, y + 6), safe_text(DISCLOSURE_TEXT), font=font, fill=(255, 255, 255, 240))


def render_portrait_layer(frame: Image.Image, portrait_rgba: Image.Image, W: int, H: int) -> None:
    """
    人像立牌：抠好图、做过色调匹配的人像贴到画面右下，避开标题与字幕区。

    之前是 (0.5W, 0.22H) 贴上去会压住标题，现在改成右侧对齐、底部对齐，
    并降低高度占比（0.62H）给字幕留出空间。
    """
    target_h = int(H * 0.62)
    scale = target_h / portrait_rgba.height
    target_w = int(portrait_rgba.width * scale)
    resized = portrait_rgba.resize((target_w, target_h))
    x = W - target_w - int(W * 0.02)
    y = H - target_h - int(H * 0.06)
    frame.alpha_composite(resized, (max(x, 0), max(y, 0)))


# ---------------------------------------------------------------- 入口

def render_scene_frame(
    style: StylePack, scene: dict, local_ms: float, W: int, H: int,
    portrait_rgba: Image.Image | None = None,
    scene_media_image: Image.Image | None = None,
) -> Image.Image:
    """单帧渲染入口：主流程只调这一个函数，不关心风格内部实现"""
    duration_ms = scene["duration_ms"]
    frame = render_background(
        style, scene, local_ms, duration_ms, W, H, scene_media_image=scene_media_image
    ).convert("RGBA")
    if portrait_rgba is not None:
        render_portrait_layer(frame, portrait_rgba, W, H)
    card = scene["caption_card"]
    render_title(frame, style, card["title"], card.get("highlight"), local_ms, W, H)
    render_subtitle(frame, style, scene.get("subtitle_words", []), local_ms, W, H)
    render_ai_disclosure_label(frame, W, H)
    return frame


def render_video_frames(
    scene_script: dict, style: StylePack, out_dir: str,
    portrait_rgba: Image.Image | None = None,
    scene_media_images: list[Image.Image] | None = None,
) -> int:
    """批量渲染整条视频的所有帧，返回渲染的帧数"""
    os.makedirs(out_dir, exist_ok=True)
    for f in os.listdir(out_dir):
        os.remove(os.path.join(out_dir, f))
    W, H = scene_script["resolution"]
    fps = scene_script["fps"]
    frame_idx = 0
    for scene_idx, scene in enumerate(scene_script["scenes"]):
        scene_media = None
        if scene_media_images:
            scene_media = scene_media_images[scene_idx % len(scene_media_images)]
        n_frames = max(1, int(scene["duration_ms"] / 1000 * fps))
        for i in range(n_frames):
            local_ms = i / fps * 1000
            frame = render_scene_frame(style, scene, local_ms, W, H,
                                       portrait_rgba=portrait_rgba, scene_media_image=scene_media)
            frame.convert("RGB").save(f"{out_dir}/frame_{frame_idx:06d}.png")
            frame_idx += 1
    return frame_idx
