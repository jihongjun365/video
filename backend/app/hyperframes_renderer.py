"""
HyperFrames 风格元素渲染器 —— 对应 PRD 第九章验证过的"知识图解类"渲染逻辑。

和 renderer.py（标题卡片+字幕的简单结构）不同，这里一个场景由多个独立元素组成
（强调标题/信息卡片/对话气泡/清单/仪表盘/手机边框人像位/双语字幕条），
每个元素有自己的出场时间戳，互不干扰地叠加在同一张画布上。

【如实说明】
- 手机边框里的"人像位"用纯色块+文字标注代替真实人脸，不生成任何逼真人像——
  正式产品这个位置应该放用户自己上传的真实照片，或者完全移除这个元素，
  不建议用AI生成逼真人脸填充（涉及人像生成的合规和伦理风险，也是本项目主动
  不做的部分）。
- 仪表盘(gauge_meter)目前只是装饰性图形，没有真实数据支撑，value是写死的，
  正式产品如果要让它有意义，需要从文案里提取真实的数字/程度描述，这需要接入
  LLM做结构化抽取，不是这版MVP的范围。
- 双语字幕条的英文翻译是空的（没有接入翻译API），如实留空，不伪造翻译内容。
"""
import math
import os

from PIL import Image, ImageDraw, ImageFont

from .ai_disclosure import DISCLOSURE_TEXT
from .renderer import get_font as _get_cn_font  # 复用 renderer.py 已解析好的中文字体路径（仅字体路径）
from .text_layout import measure_width, safe_text, single_line


def ease_out(t: float) -> float:
    t = min(max(t, 0), 1)
    return 1 - pow(1 - t, 3)


def fade_scale(local_ms: float, enter_at_ms: float, duration: float = 300) -> tuple[float, float]:
    """统一的"淡入+轻微放大"入场效果，所有元素共用"""
    t = (local_ms - enter_at_ms) / duration
    if t < 0:
        return 0.0, 0.0
    t = min(t, 1.0)
    opacity = ease_out(t)
    scale = 0.85 + 0.15 * ease_out(t)
    return opacity, scale


def _soft_shadow(img, box, radius, alpha=90, blur=22, offset=16):
    """本引擎自己的柔光投影：单独一层画完再模糊，避免在米色底上出现硬边"""
    from PIL import ImageFilter

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    x0, y0, x1, y1 = box
    ImageDraw.Draw(layer).rounded_rectangle(
        [x0, y0 + offset, x1, y1 + offset], radius=radius, fill=(0, 0, 0, alpha)
    )
    img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(blur)))


def draw_headline(img, text, pos, local_ms, enter_at_ms, color=(230, 90, 60), size=40):
    opacity, scale = fade_scale(local_ms, enter_at_ms)
    if opacity <= 0:
        return
    draw = ImageDraw.Draw(img, "RGBA")
    f = _get_cn_font(int(size * scale))
    alpha = int(255 * opacity)
    # 描边用底色，米色/浅色背景上一样清晰
    draw.text((pos[0], pos[1] + 3), safe_text(text), font=f, fill=(0, 0, 0, int(alpha * 0.10)))
    draw.text(pos, safe_text(text), font=f, fill=color + (alpha,))


def draw_info_card(img, label, title, pos, local_ms, enter_at_ms, card_color=(255, 255, 255)):
    opacity, scale = fade_scale(local_ms, enter_at_ms)
    if opacity <= 0:
        return
    draw = ImageDraw.Draw(img, "RGBA")
    w, h = int(320 * scale), int(132 * scale)
    x, y = pos
    box = [x, y, x + w, y + h]
    alpha = int(255 * opacity)
    _soft_shadow(img, box, 20, alpha=int(alpha * 0.28))
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rounded_rectangle(box, radius=20, fill=card_color + (alpha,))
    if scale > 0.9:
        f_label = _get_cn_font(17)
        f_title = _get_cn_font(34)
        # 左侧一条竖向高亮，代替"完全空白"的卡片
        draw.rounded_rectangle([x + 20, y + 30, x + 24, y + h - 30], radius=2, fill=(230, 90, 60, int(alpha * 0.9)))
        draw.text((x + 38, y + 22), safe_text(label), font=f_label, fill=(146, 140, 130, alpha))
        draw.text((x + 38, y + 52), safe_text(title), font=f_title, fill=(24, 24, 24, alpha))


def draw_speech_bubble(img, text, pos, local_ms, enter_at_ms):
    opacity, scale = fade_scale(local_ms, enter_at_ms)
    if opacity <= 0:
        return
    draw = ImageDraw.Draw(img, "RGBA")
    f = _get_cn_font(28)
    text = single_line(text)
    text_w = measure_width(draw, text, f)
    w, h = int((text_w + 56) * scale), int(66 * scale)
    x, y = pos
    box = [x, y, x + w, y + h]
    alpha = int(255 * opacity)
    _soft_shadow(img, box, 18, alpha=int(alpha * 0.22), blur=18, offset=12)
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rounded_rectangle(box, radius=18, fill=(255, 255, 255, alpha))
    draw.polygon([(x + 30, y + h), (x + 50, y + h), (x + 20, y + h + 14)], fill=(255, 255, 255, alpha))
    if scale > 0.9:
        draw.text((x + 28, y + 16), safe_text(text), font=f, fill=(24, 24, 24, alpha))


def draw_checklist(img, items, pos, local_ms, enter_at_ms, stagger_ms=250):
    draw = ImageDraw.Draw(img, "RGBA")
    x, y = pos
    f = _get_cn_font(30)
    for i, item in enumerate(items):
        item_enter = enter_at_ms + i * stagger_ms
        opacity, _ = fade_scale(local_ms, item_enter, duration=200)
        if opacity <= 0:
            continue
        alpha = int(255 * opacity)
        yy = y + i * 62
        # 已打勾的圆角方块 + 对勾，比空方框更像"已完成事项"
        draw.rounded_rectangle([x, yy, x + 30, yy + 30], radius=9, outline=(60, 96, 80, alpha), width=2)
        draw.line([(x + 8, yy + 16), (x + 14, yy + 22), (x + 23, yy + 9)], fill=(60, 150, 110, alpha), width=3)
        draw.text((x + 46, yy + 1), safe_text(item), font=f, fill=(24, 24, 24, alpha))


def draw_gauge_meter(img, value, pos, local_ms, enter_at_ms, label="参考指标"):
    """装饰性仪表盘，value是写死的演示值，不代表真实数据（见文件顶部说明）"""
    opacity, _ = fade_scale(local_ms, enter_at_ms)
    if opacity <= 0:
        return
    draw = ImageDraw.Draw(img, "RGBA")
    cx, cy, r = pos[0], pos[1], 80
    alpha = int(255 * opacity)
    draw.arc([cx - r, cy - r, cx + r, cy + r], start=180, end=360, fill=(30, 30, 30, alpha), width=4)
    anim_t = min(max((local_ms - enter_at_ms - 100) / 500, 0), 1)
    cur_value = value * ease_out(anim_t)
    angle = math.radians(180 + 180 * cur_value)
    needle_len = r - 10
    nx = cx + needle_len * math.cos(angle)
    ny = cy + needle_len * math.sin(angle)
    draw.line([cx, cy, nx, ny], fill=(230, 90, 60, alpha), width=5)
    draw.ellipse([cx - 7, cy - 7, cx + 7, cy + 7], fill=(20, 20, 20, alpha))
    f = _get_cn_font(16)
    draw.text((cx - r - 8, cy + 8), "低", font=f, fill=(120, 120, 120, alpha))
    draw.text((cx + r - 16, cy + 8), "高", font=f, fill=(120, 120, 120, alpha))
    draw.text((cx - 45, cy + 38), safe_text(label), font=_get_cn_font(14), fill=(120, 120, 120, alpha))


def draw_phone_frame_portrait(img, pos, size, local_ms, enter_at_ms, badge_text="本期讲述者"):
    """手机边框人像位：占位屏幕 + 状态条 + 底部 dock，不生成逼真人脸（见文件顶部说明）"""
    opacity, _ = fade_scale(local_ms, enter_at_ms)
    if opacity <= 0:
        return
    x, y = pos
    w, h = size
    alpha = int(255 * opacity)
    _soft_shadow(img, [x, y, x + w, y + h], 40, alpha=int(alpha * 0.22), blur=30, offset=18)
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rounded_rectangle([x, y, x + w, y + h], radius=40, fill=(248, 248, 244, alpha))
    draw.rounded_rectangle([x, y, x + w, y + h], radius=40, outline=(70, 70, 66, alpha), width=3)

    # 状态条
    draw.rounded_rectangle([x + 16, y + 16, x + w - 16, y + 58], radius=16, fill=(28, 38, 33, alpha))
    draw.ellipse([x + 28, y + 30, x + 40, y + 42], fill=(70, 220, 160, alpha))
    draw.text((x + 50, y + 26), safe_text(badge_text), font=_get_cn_font(16), fill=(255, 255, 255, alpha))

    # 占位屏幕：浅色渐变 + 居中说明，明确"这里是人像位"而不是假装有画面
    screen = [x + 16, y + 66, x + w - 16, y + h - 96]
    sh = screen[3] - screen[1]
    for i in range(sh):
        tt = i / max(sh - 1, 1)
        base = (214 - int(10 * tt), 214 - int(8 * tt), 208 - int(6 * tt))
        draw.line([(screen[0], screen[1] + i), (screen[2], screen[1] + i)], fill=base + (alpha,))
    cx, cy = (screen[0] + screen[2]) // 2, (screen[1] + screen[3]) // 2
    f_icon = _get_cn_font(26)
    label = "人像位"
    tw = measure_width(draw, label, f_icon)
    pill_w, pill_h = tw + 44, 56
    draw.rounded_rectangle([cx - pill_w // 2, cy - pill_h // 2, cx + pill_w // 2, cy + pill_h // 2],
                           radius=pill_h // 2, fill=(255, 255, 255, int(alpha * 0.75)))
    draw.text((cx - tw / 2, cy - 16), safe_text(label), font=f_icon, fill=(126, 122, 116, alpha))

    # 底部操作区
    dock_y = y + h - 78
    for i in range(3):
        bx = x + 24 + i * ((w - 48) // 3)
        draw.rounded_rectangle([bx, dock_y, bx + (w - 72) // 3, dock_y + 44], radius=14,
                               fill=(232, 234, 228, alpha))
    draw.rounded_rectangle([cx - 46, y + h - 20, cx + 46, y + h - 14], radius=3, fill=(180, 180, 174, alpha))


def draw_caption_bar(img, cn_text, en_text, W, H, local_ms, enter_at_ms):
    """底部深色圆角字幕条；en_text 为空时只显示中文（不伪造翻译，见文件顶部说明）"""
    opacity, _ = fade_scale(local_ms, enter_at_ms, duration=150)
    if opacity <= 0:
        return
    draw = ImageDraw.Draw(img, "RGBA")
    alpha = int(255 * opacity)
    bar_w, bar_h = int(W * 0.86), (108 if en_text else 78)
    x = (W - bar_w) // 2
    y = H - 168
    _soft_shadow(img, [x, y, x + bar_w, y + bar_h], 18, alpha=int(alpha * 0.30), blur=18, offset=10)
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rounded_rectangle([x, y, x + bar_w, y + bar_h], radius=18, fill=(28, 38, 33, alpha))
    draw.rounded_rectangle([x + 22, y + 18, x + 26, y + bar_h - 18], radius=2, fill=(230, 90, 60, alpha))
    f_cn = _get_cn_font(32)
    cn_text = single_line(cn_text)
    en_text = single_line(en_text) if en_text else ""
    cn_y = y + (bar_h - f_cn.size) // 2 - (14 if en_text else 2)
    draw.text((x + 44, cn_y), safe_text(cn_text), font=f_cn, fill=(255, 255, 255, alpha))
    if en_text:
        f_en = _get_en_font(20)
        draw.text((x + 44, cn_y + f_cn.size + 6), safe_text(en_text), font=f_en,
                  fill=(214, 220, 216, int(alpha * 0.85)))


ELEMENT_RENDERERS = {
    "headline": lambda img, el, ms, W, H: draw_headline(img, el["text"], tuple(el["pos"]), ms, el["enter_at_ms"]),
    "info_card": lambda img, el, ms, W, H: draw_info_card(img, el["label"], el["title"], tuple(el["pos"]), ms, el["enter_at_ms"]),
    "speech_bubble": lambda img, el, ms, W, H: draw_speech_bubble(img, el["text"], tuple(el["pos"]), ms, el["enter_at_ms"]),
    "checklist": lambda img, el, ms, W, H: draw_checklist(img, el["items"], tuple(el["pos"]), ms, el["enter_at_ms"]),
    "gauge_meter": lambda img, el, ms, W, H: draw_gauge_meter(img, el["value"], tuple(el["pos"]), ms, el["enter_at_ms"]),
    "phone_frame_portrait": lambda img, el, ms, W, H: draw_phone_frame_portrait(img, tuple(el["pos"]), tuple(el["size"]), ms, el["enter_at_ms"]),
    "caption_bar": lambda img, el, ms, W, H: draw_caption_bar(img, el["cn_text"], el.get("en_text", ""), W, H, ms, el["enter_at_ms"]),
}


def render_ai_disclosure_label(img: Image.Image, W: int, H: int) -> None:
    """知识图解风独立实现的显式 AI 标识（不复用 renderer.py 的绘制函数，
    保持两套渲染引擎独立，见 AGENT_RULES.md 规则二与规则三）。"""
    draw = ImageDraw.Draw(img, "RGBA")
    font = _get_cn_font(22)
    text_w = measure_width(draw, DISCLOSURE_TEXT, font)
    box_w, box_h = int(text_w) + 24, 38
    x, y = W - box_w - 16, 16  # 放在右上角，避开底部字幕条
    draw.rounded_rectangle([x, y, x + box_w, y + box_h], radius=8, fill=(0, 0, 0, 140))
    draw.text((x + 12, y + 5), safe_text(DISCLOSURE_TEXT), font=font, fill=(255, 255, 255, 235))


def render_hyperframes_frame(style, scene: dict, local_ms: float, W: int, H: int) -> Image.Image:
    from .renderer import _build_background  # 同一套渐变/暗角算法，两个引擎观感一致

    frame = _build_background(style, W, H).convert("RGBA")
    # 点阵底纹：给大面积留白一点质感（间距与透明度都很克制，不抢内容）
    grid = ImageDraw.Draw(frame, "RGBA")
    step = max(int(W / 40), 24)
    dot = (120, 112, 96, 26)
    for gy in range(step, H, step):
        for gx in range(step, W, step):
            grid.ellipse([gx, gy, gx + 2, gy + 2], fill=dot)
    for el in scene["elements"]:
        ELEMENT_RENDERERS[el["type"]](frame, el, local_ms, W, H)
    render_ai_disclosure_label(frame, W, H)
    return frame


def render_hyperframes_video_frames(scene_script: dict, style, out_dir: str) -> int:
    import os

    os.makedirs(out_dir, exist_ok=True)
    for f in os.listdir(out_dir):
        os.remove(os.path.join(out_dir, f))
    W, H = scene_script["resolution"]
    fps = scene_script["fps"]
    frame_idx = 0
    for scene in scene_script["scenes"]:
        n_frames = max(1, int(scene["duration_ms"] / 1000 * fps))
        for i in range(n_frames):
            local_ms = i / fps * 1000
            frame = render_hyperframes_frame(style, scene, local_ms, W, H)
            frame.convert("RGB").save(f"{out_dir}/frame_{frame_idx:06d}.png")
            frame_idx += 1
    return frame_idx


# 英文副字幕字体候选：Debian 的 fonts-liberation 装在 truetype/liberation 下，
# 旧代码写死的是不存在的 liberation-sans 目录（任何带英文副字幕的场景都会 OSError）。
# 找不到就用中文正文字体渲染英文——CJK 字体本身包含拉丁字形，总比整帧渲染失败好。
_EN_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf",
]


def _get_en_font(size: int):
    for path in _EN_FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return _get_cn_font(size)
