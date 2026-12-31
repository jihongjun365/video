"""
统一渲染器 —— 对应 PRD 第八/十章验证过的"数据驱动逐帧渲染"逻辑。

renderer.py 本身完全不感知具体风格的视觉细节，只读 StylePack 里的参数
（配色/字号/缓动曲线/字幕模式）来决定怎么画。新增风格不需要改这个文件。

注意（如实说明，不回避）：
这是用 Pillow 逐帧绘制 + FFmpeg 编码的轻量实现，用来验证"结构化分镜数据驱动渲染"
这个核心思路在工程上成立。正式产品如果需要更强的动画表达力（更复杂的缓动、
矢量图形、滤镜特效），建议参考 PRD 第八章把这一层替换为 Remotion
（React + Chromium 渲染），数据结构和风格注册机制可以完全复用，只是
把 render_scene_frame() 的实现从 Pillow 换成 React 组件渲染。
"""
import os
import math
from PIL import Image, ImageDraw, ImageFont

from .text_layout import measure_width, safe_text, single_line
from .styles import StylePack

# 仓库自带的兜底中文字体（SIL OFL 1.1，见 backend/assets/fonts/README.md）。
# 系统字体优先，只有都找不到时才用它，因此不会改变已部署环境的观感。
BUNDLED_FONT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "assets", "fonts", "NotoSansCJK-Bold.ttc",
)

# 字体路径：Linux 服务器上常见的开源中文字体位置，部署时请确认字体文件实际存在。
FONT_CANDIDATES = [
    "/usr/share/fonts/cjkuni-uming/uming.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",  # Debian fonts-noto-cjk（Dockerfile 默认安装）
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    BUNDLED_FONT,
]


def _resolve_font_path() -> str:
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    raise RuntimeError(
        "未找到可用的中文字体：系统字体都没命中，仓库自带的 "
        "backend/assets/fonts/NotoSansCJK-Bold.ttc 也缺失（可能被部署脚本裁剪）。"
        "请在 FONT_CANDIDATES 里加入服务器上实际存在的中文字体路径。"
    )


_FONT_PATH = None


def get_font(size: int) -> ImageFont.FreeTypeFont:
    global _FONT_PATH
    if _FONT_PATH is None:
        _FONT_PATH = _resolve_font_path()
    return ImageFont.truetype(_FONT_PATH, max(size, 1))


def ease_spring(t: float) -> float:
    c1, c3 = 1.70158, 2.70158
    t = min(max(t, 0), 1)
    return 1 + c3 * pow(t - 1, 3) + c1 * pow(t - 1, 2)


def ease_fast_snap(t: float) -> float:
    t = min(max(t, 0), 1)
    return 1 - pow(1 - t, 6)


def ease_linear(t: float) -> float:
    return min(max(t, 0), 1)


EASE_FN = {"spring": ease_spring, "fast_snap": ease_fast_snap, "linear": ease_linear}


def render_background(
    style: StylePack, scene: dict, local_ms: float, duration_ms: int, W: int, H: int,
    scene_media_image: Image.Image | None = None,
) -> Image.Image:
    """
    背景渲染：有用户上传的场景素材(scene_media_image)时用它做Ken Burns运镜背景
    （对应"动效解说"模式的"场景素材"功能，截图里的核心卖点之一）；
    没有则沿用之前的渐变色背景。Ken Burns的缩放/平移逻辑两种情况完全复用，
    只是素材来源不同。
    """
    import numpy as np

    if scene_media_image is not None:
        # 按画面比例裁剪填满(cover模式)，保证用户照片不变形也不留黑边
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
    else:
        top = np.array(style.bg_color_top)
        bottom = np.array(style.bg_color_bottom)
        grad = np.zeros((H, W, 3), dtype=np.uint8)
        for y in range(H):
            tt = y / H
            grad[y, :, :] = (top * (1 - tt) + bottom * tt).astype(np.uint8)
        img = Image.fromarray(grad, "RGB")

    mode = style.kenburns_mode
    if mode == "none":
        return img
    t = local_ms / duration_ms
    scale = 1.0 + 0.1 * t if mode == "zoom_in" else 1.15
    new_w, new_h = int(W * scale), int(H * scale)
    img = img.resize((new_w, new_h))
    if mode == "zoom_in":
        left, top_ = (new_w - W) // 2, (new_h - H) // 2
    else:  # pan_right
        left = int((new_w - W) * t)
        top_ = (new_h - H) // 2
    return img.crop((left, top_, left + W, top_ + H))


def render_title(draw_img: Image.Image, style: StylePack, title: str, highlight: str | None, local_ms: float, W: int, H: int) -> None:
    """标题/卡片渲染：按风格的 card_color / 字号 / 缓动方式决定表现形式"""
    draw = ImageDraw.Draw(draw_img, "RGBA")
    ease_fn = EASE_FN[style.card_ease]
    t = min(local_ms / style.card_enter_duration_ms, 1.0)
    scale = ease_fn(t)
    opacity = min(local_ms / 150, 1.0)
    alpha = int(255 * max(0, min(1, opacity)))

    font = get_font(style.title_font_size)
    title = single_line(title)          # Pillow 测量多行文本会抛 ValueError，这里统一压成单行
    highlight = single_line(highlight) if highlight else None
    text_w = measure_width(draw, title, font)
    hl_w = measure_width(draw, highlight, font) if highlight else 0
    total_w = text_w + (hl_w + 20 if highlight else 0)

    cx, cy = W // 2, int(H * 0.32)
    has_card = len(style.card_color) >= 3 and (len(style.card_color) < 4 or style.card_color[3] > 0)

    if has_card:
        card_w = int((total_w + 80) * scale)
        card_h = int((style.title_font_size + 70) * scale)
        box = [cx - card_w // 2, cy - card_h // 2, cx + card_w // 2, cy + card_h // 2]
        draw.rounded_rectangle(box, radius=style.card_radius, fill=tuple(style.card_color[:3]) + (alpha,))
        if scale < 0.5:
            return

    fx = cx - int(total_w * (scale if not has_card else 1)) // 2
    fy = cy - style.title_font_size // 2
    draw.text((fx, fy), safe_text(title), font=font, fill=tuple(style.text_color) + (alpha,))
    if highlight:
        hl_x = fx + text_w + 10
        hl_rgb = tuple(style.highlight_color[:3])
        if has_card:
            hl_box = [hl_x - 6, fy - 4, hl_x + hl_w + 6, fy + style.title_font_size + 4]
            draw.rounded_rectangle(hl_box, radius=6, fill=hl_rgb + (alpha,))
            draw.text((hl_x, fy), safe_text(highlight), font=font, fill=(20, 20, 20, alpha))
        else:
            draw.text((hl_x, fy), safe_text(highlight), font=font, fill=hl_rgb + (alpha,))


def render_subtitle(draw_img: Image.Image, style: StylePack, words: list[dict], local_ms: float, W: int, H: int) -> None:
    """字幕渲染：按风格的 subtitle_mode 决定逐词高亮 / 打字机 / 不显示"""
    if style.subtitle_mode == "static" or style.subtitle_font_size == 0 or not words:
        return
    draw = ImageDraw.Draw(draw_img, "RGBA")
    font_normal = get_font(style.subtitle_font_size)
    font_active = get_font(int(style.subtitle_font_size * 1.12))

    if style.subtitle_mode == "typewriter":
        visible = [w["text"] for w in words if local_ms >= w["start_ms"]]
        text = single_line("".join(visible))
        tw = measure_width(draw, text, font_normal)
        draw.text((W // 2 - tw // 2, int(H * 0.78)), safe_text(text), font=font_normal, fill=tuple(style.text_color) + (255,))
        return

    widths = []
    for w in words:
        f = font_active if (w["start_ms"] <= local_ms <= w["end_ms"]) else font_normal
        widths.append(measure_width(draw, w["text"], f))
    total_w = sum(widths) + 14 * (len(words) - 1)
    x = W // 2 - total_w // 2
    y = int(H * 0.78)
    for w, wid in zip(words, widths):
        is_active = w["start_ms"] <= local_ms <= w["end_ms"]
        has_appeared = local_ms >= w["start_ms"]
        font = font_active if is_active else font_normal
        color = (
            tuple(style.highlight_color[:3]) + (255,) if is_active
            else (tuple(style.text_color) + (255,) if has_appeared else tuple(style.text_color) + (90,))
        )
        draw.text((x, y), safe_text(w["text"]), font=font, fill=color)
        x += wid + 14


def render_ai_disclosure_label(draw_img: Image.Image, W: int, H: int) -> None:
    """
    AI生成内容标识 —— 对应《人工智能生成合成内容标识办法》的强制要求，
    不是产品美化项，是法律合规项。固定显示在画面角落，不受风格切换影响
    （所有风格都必须有，不能被某个风格的设计覆盖掉）。

    【如实说明】具体的标识方式（文字/图标/位置/显著度）该办法有更细的规范
    要求，这里实现的是"视觉水印文字"这种最基础的形式，正式上线前建议找
    合规顾问/法务核对一下你的具体实现是否完全符合最新的办法细则要求，
    这不是能单靠写代码自证合规的事情。
    """
    from .ai_disclosure import DISCLOSURE_TEXT

    draw = ImageDraw.Draw(draw_img, "RGBA")
    font = get_font(22)
    text_w = measure_width(draw, DISCLOSURE_TEXT, font)
    box_w, box_h = int(text_w) + 24, 38
    x, y = W - box_w - 16, H - box_h - 16
    # 加半透明深色底，保证在浅色风格（图标动画风/知识图解风）上也清晰可见
    draw.rounded_rectangle([x, y, x + box_w, y + box_h], radius=8, fill=(0, 0, 0, 140))
    draw.text((x + 12, y + 5), safe_text(DISCLOSURE_TEXT), font=font, fill=(255, 255, 255, 235))


def render_portrait_layer(frame: Image.Image, portrait_rgba: Image.Image, W: int, H: int) -> None:
    """
    把已经抠好图、做过色调匹配的人像图层贴到画面上（对应PRD第二章路径A的"人像立牌"效果）。
    position按画面比例计算，固定在右侧偏下区域，和截图参考里的人物站位大致对应。
    """
    target_h = int(H * 0.72)
    scale = target_h / portrait_rgba.height
    target_w = int(portrait_rgba.width * scale)
    resized = portrait_rgba.resize((target_w, target_h))
    pos = (int(W * 0.5), int(H * 0.22))
    frame.alpha_composite(resized, pos)


def render_scene_frame(
    style: StylePack, scene: dict, local_ms: float, W: int, H: int,
    portrait_rgba: Image.Image | None = None,
    scene_media_image: Image.Image | None = None,
) -> Image.Image:
    """单帧渲染入口：主流程只调这一个函数，完全不用关心风格内部实现"""
    duration_ms = scene["duration_ms"]
    frame = render_background(style, scene, local_ms, duration_ms, W, H, scene_media_image=scene_media_image).convert("RGBA")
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
        # 场景素材按顺序分配给各个场景，素材数量少于场景数时循环复用（而不是报错或留空）
        scene_media = None
        if scene_media_images:
            scene_media = scene_media_images[scene_idx % len(scene_media_images)]
        n_frames = max(1, int(scene["duration_ms"] / 1000 * fps))
        for i in range(n_frames):
            local_ms = i / fps * 1000
            frame = render_scene_frame(style, scene, local_ms, W, H, portrait_rgba=portrait_rgba, scene_media_image=scene_media)
            frame.convert("RGB").save(f"{out_dir}/frame_{frame_idx:06d}.png")
            frame_idx += 1
    return frame_idx
