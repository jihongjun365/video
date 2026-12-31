"""
风格缩略图生成脚本 —— 一次性运行，生成 frontend/public/style_previews/ 下的静态预览图。

用法（在backend目录下）：
    python scripts/generate_style_previews.py

这些缩略图不是随便找的占位图，是用项目自己的渲染引擎（renderer.py / hyperframes_renderer.py）
实际渲染出来的真实画面截帧，所以能准确反映每种风格的视觉效果。
新增风格后，重新运行这个脚本即可自动生成新风格的预览图，不需要手动画。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.styles import STYLE_REGISTRY  # noqa: E402
from app.renderer import render_scene_frame  # noqa: E402
from app.hyperframes_renderer import render_hyperframes_frame  # noqa: E402

OUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "frontend", "public", "style_previews",
)

DEMO_SCENE_SIMPLE = {
    "duration_ms": 4000,
    "caption_card": {"title": "AI自动完成讲稿配图", "highlight": "配音字幕"},
    "subtitle_words": [
        {"text": "一句话", "start_ms": 100, "end_ms": 500},
        {"text": "生成", "start_ms": 510, "end_ms": 900},
        {"text": "口播视频", "start_ms": 910, "end_ms": 1400},
    ],
}

DEMO_SCENE_HYPERFRAMES = {
    "duration_ms": 4000,
    "elements": [
        {"type": "headline", "text": "AI自动完成", "pos": (100, 120), "enter_at_ms": 0},
        {"type": "info_card", "label": "核心观点", "title": "一句话生成视频", "pos": (100, 220), "enter_at_ms": 0},
        {"type": "speech_bubble", "text": "配音配图字幕全自动", "pos": (100, 380), "enter_at_ms": 0},
        {"type": "checklist", "items": ["粘贴文案", "选择风格", "一键生成"], "pos": (100, 500), "enter_at_ms": 0},
        {"type": "gauge_meter", "value": 0.85, "pos": (420, 650), "enter_at_ms": 0},
        {"type": "phone_frame_portrait", "pos": (1260, 80), "size": (480, 820), "enter_at_ms": 0},
        {"type": "caption_bar", "cn_text": "AI自动完成图解视频", "en_text": "", "enter_at_ms": 0},
    ],
}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for style_id, style in STYLE_REGISTRY.items():
        if style.engine == "hyperframes":
            frame = render_hyperframes_frame(style, DEMO_SCENE_HYPERFRAMES, 2500, 1920, 1080)
            thumb = frame.convert("RGB").resize((480, 270))
        else:
            frame = render_scene_frame(style, DEMO_SCENE_SIMPLE, 800, 1080, 1920)
            thumb = frame.convert("RGB").resize((270, 480))
        out_path = os.path.join(OUT_DIR, f"{style_id}.png")
        thumb.save(out_path)
        print(f"已生成: {out_path}")


if __name__ == "__main__":
    main()
