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

from .text_layout import single_line

CHARS_PER_SECOND = 4.2  # 中文正常语速粗略估算，供"按字符数估算时长"兜底使用


def split_into_scenes(text: str, max_scenes: int = 6) -> list[str]:
    """
    按中文/英文句末标点**以及换行**切分文案为若干场景文本。

    换行必须当作句子边界：多行文案（一行一句、句末没标点）在旧实现里会被当成一个场景，
    换行符一路带进卡片标题，Pillow 测量多行文本时抛
    "can't measure length of multiline text" 导致整个任务渲染失败。
    """
    text = text.strip()
    if not text:
        return []
    parts = re.split(r"(?<=[。！？!?])[\s\u2028\u2029]*|[\r\n\u2028\u2029]+", text)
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
        text_part = single_line(text_part)  # 兜底：场景文本不允许含换行
        duration_ms = max(1800, int(len(text_part) / CHARS_PER_SECOND * 1000) + 600)
        title = single_line(text_part[:18])  # 卡片标题截断；single_line 防止多行标题撑爆卡片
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


async def build_hyperframes_scene_script(text: str, resolution=(1920, 1080), fps=24) -> dict:
    """
    把一句话/一段文案自动映射成 HyperFrames 风格的多元素分镜（知识图解风）。

    内容来源优先级：
    ① 尝试调用 llm_extract.extract_structure() 做语义级结构化抽取（需配置 OPENAI_API_KEY）
    ② 失败/未配置密钥时，自动回退到"按句子顺序硬分配"的启发式规则
    两条路径最终都组装成同一份 elements 数据结构，渲染器(hyperframes_renderer.py)
    不需要关心内容是哪条路径产出的。

    仪表盘(gauge_meter)数值和双语字幕的英文翻译，这一版都没有真实数据支撑，
    详见 hyperframes_renderer.py 文件顶部的说明。
    """
    from . import llm_extract  # 延迟导入，避免 openai SDK 未安装时影响其他不依赖它的功能

    W, H = resolution
    structured = await llm_extract.extract_structure(text)

    if structured:
        headline_text = structured["headline"][:10]
        info_card_title = structured["key_point"][:14]
        speech_text = structured["supporting_point"][:20]
        checklist_items = [s[:16] for s in structured["steps"]]
        content_source = "llm"
    else:
        sentences = split_into_scenes(text, max_scenes=4)
        if not sentences:
            sentences = [text.strip() or "示例文案"]
        headline_text = sentences[0][:10]
        info_card_title = sentences[0][:14]
        speech_text = (sentences[1] if len(sentences) > 1 else sentences[0])[:20]
        checklist_items = [s[:16] for s in (sentences[2:] if len(sentences) > 2 else sentences[:1])]
        content_source = "heuristic"

    caption_text = single_line(text)[:40]
    headline_text = single_line(headline_text)
    info_card_title = single_line(info_card_title)
    speech_text = single_line(speech_text)
    checklist_items = [single_line(i) for i in checklist_items if single_line(i)] or [single_line(text)[:16]]
    duration_ms = max(4000, int(len(text) / CHARS_PER_SECOND * 1000) + 1500)

    # 位置全部按画幅比例算，换分辨率不会错位；左栏排内容，右栏放人像，中部用仪表盘收尾，
    # 避免出现"左边挤成一坨、中间大片空白"的观感。
    left = int(W * 0.075)
    elements = [
        {"type": "headline", "text": headline_text, "pos": (left, int(H * 0.13)), "enter_at_ms": 100},
        {"type": "info_card", "label": "核心观点", "title": info_card_title,
         "pos": (left, int(H * 0.23)), "enter_at_ms": 300},
        {"type": "speech_bubble", "text": speech_text, "pos": (left, int(H * 0.41)), "enter_at_ms": 700},
        {"type": "checklist", "items": checklist_items, "pos": (left, int(H * 0.53)), "enter_at_ms": 1100},
        {"type": "gauge_meter", "value": 0.8,
         "pos": (int(W * 0.40), int(H * 0.72)), "enter_at_ms": 1900},
        {
            "type": "phone_frame_portrait",
            "pos": (int(W * 0.64), int(H * 0.09)),
            "size": (int(W * 0.27), int(H * 0.78)),
            "enter_at_ms": 100,
        },
        {"type": "caption_bar", "cn_text": caption_text, "en_text": "", "enter_at_ms": 500},
    ]

    return {
        "style_id": "hyperframes_explainer",
        "resolution": [W, H],
        "fps": fps,
        "content_source": content_source,  # "llm" 或 "heuristic"，供前端/日志展示内容生成方式
        "scenes": [{"duration_ms": duration_ms, "elements": elements, "raw_text": text}],
    }
