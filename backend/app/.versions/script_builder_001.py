"""
分镜脚本构建器 —— 把用户输入的一句话/一段文案拆成多个场景(scene)，
每个场景再拆成逐词时间戳，供 renderer.py 渲染字幕高亮使用。

【如实说明，这是 MVP 简化方案，不是最终推荐方案】
PRD 第七/八章诊断过："按字数平均分配时间戳"是字幕显得呆板的头号原因，
正式产品应该用 faster-whisper 对 TTS 生成的真实音频做字级强制对齐
（见 PRD alignment_service.py 示例）。
这个 MVP 版本因为要独立于具体 TTS 返回的对齐数据跑通，默认先用
"按字符数估算阅读时长"的方式打时间戳，等接入 tts.py 的真实时长后
会按音频实际时长等比缩放，比纯粹瞎猜要准一些，但本质仍是估算。
升级路径：把 build_scenes() 里 estimate_word_timestamps() 的调用，
换成对 TTS 输出音频跑一次 faster-whisper word_timestamps=True 的结果。
"""
import re

CHARS_PER_SECOND = 4.2  # 中文正常语速粗略估算，供"按字符数估算时长"兜底使用


def split_into_scenes(text: str, max_scenes: int = 6) -> list[str]:
    """按中文/英文句末标点切分文案为若干场景文本"""
    text = text.strip()
    if not text:
        return []
    parts = re.split(r"(?<=[。！？!?])\s*", text)
    parts = [p.strip() for p in parts if p.strip()]
    if not parts:
        parts = [text]
    if len(parts) > max_scenes:
        # 场景数超过上限时，按顺序合并相邻短句，避免视频被切得过碎
        merged = []
        chunk = ""
        target_per_chunk = max(1, len(parts) // max_scenes)
        for i, p in enumerate(parts):
            chunk += p
            if (i + 1) % target_per_chunk == 0:
                merged.append(chunk)
                chunk = ""
        if chunk:
            merged.append(chunk)
        parts = merged[:max_scenes]
    return parts


def estimate_word_timestamps(scene_text: str, total_duration_ms: int | None = None) -> list[dict]:
    """
    把一句话拆成逐字时间戳。
    若提供 total_duration_ms（比如真实TTS音频时长），按字符数等比缩放分配；
    否则按 CHARS_PER_SECOND 估算总时长。
    """
    chars = [c for c in scene_text if c.strip()]
    if not chars:
        return []
    if total_duration_ms is None:
        total_duration_ms = int(len(chars) / CHARS_PER_SECOND * 1000)
    per_char_ms = total_duration_ms / len(chars)
    words = []
    cursor = 0.0
    for c in chars:
        start = cursor
        end = cursor + per_char_ms
        words.append({"text": c, "start_ms": round(start), "end_ms": round(end)})
        cursor = end
    return words


def build_scene_script(text: str, style_id: str, resolution=(1080, 1920), fps=30, max_scenes: int = 6) -> dict:
    """文案 -> 完整分镜脚本（SceneScript），供 renderer.render_video_frames 直接使用"""
    scene_texts = split_into_scenes(text, max_scenes=max_scenes)
    scenes = []
    for text_part in scene_texts:
        duration_ms = max(1800, int(len(text_part) / CHARS_PER_SECOND * 1000) + 600)
        title = text_part[:18]  # 卡片标题截断，避免过长卡片溢出画面
        words = estimate_word_timestamps(text_part, total_duration_ms=duration_ms - 400)
        scenes.append({
            "duration_ms": duration_ms,
            "caption_card": {"title": title, "highlight": None},
            "subtitle_words": words,
            "raw_text": text_part,
        })
    return {
        "style_id": style_id,
        "resolution": list(resolution),
        "fps": fps,
        "scenes": scenes,
    }
