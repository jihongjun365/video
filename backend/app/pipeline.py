"""
任务编排 —— 文案 -> 分镜脚本 -> TTS配音 -> 渲染帧 -> FFmpeg导出 -> 质检。

P0 升级：任务状态已改为 SQLite 持久化（db.task_states），不再是进程内 TASKS 字典，
服务重启后任务状态不丢失，多 worker 部署也能读到同一份状态。
P0 合规：两条渲染路径导出视频时均写入 AI 隐式标识元数据（ai_disclosure.py）。
P1 模式：创作模式通过注册表字段（accepts_portrait/accepts_scene_media）控制素材生效，
主流程不写 `if mode_id == "xxx"` 特殊分支（见 AGENT_RULES.md 规则二）。
"""
import asyncio
import os
import shutil
import uuid

from . import ai_disclosure, asr_alignment, creation_modes, db, ffmpeg_export, script_builder, text_layout, tts
from .hyperframes_renderer import render_hyperframes_video_frames
from .renderer import render_video_frames
from .styles import StylePack, get_style

STORAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage")
os.makedirs(STORAGE_DIR, exist_ok=True)


def create_task() -> str:
    task_id = uuid.uuid4().hex[:12]
    db.create_task_state(task_id)
    return task_id


def get_task(task_id: str) -> dict | None:
    return db.get_task_state(task_id)


async def _heartbeat(task_id: str, interval: float = 60.0) -> None:
    """
    渲染期间定期刷新 task_states.updated_at。
    没有心跳的话，长时间渲染的任务会被 db.reap_stale_tasks() 当成卡死任务误杀。
    """
    try:
        while True:
            await asyncio.sleep(interval)
            db.touch_task_state(task_id)
    except asyncio.CancelledError:
        return


async def run_pipeline(
    task_id: str, text: str, style_id: str, voice: str | None = None,
    user_id: str | None = None, portrait_id: str | None = None,
    speech_rate: float = 1.0, scene_media_ids: list[str] | None = None,
    mode_id: str | None = None, template_id: str | None = None, credits_used: int = 1,
) -> None:
    """
    user_id 用于生成失败时退回额度（见 db.refund_credit）。额度在 main.py 的
    /api/generate 接口里提交任务前就已经扣减，这里失败时做补偿，避免用户因为
    系统故障（比如TTS服务挂了、渲染报错）白白损失一次生成额度。

    portrait_id / scene_media_ids 只对"简单风格"且创作模式注册表允许时生效；
    知识图解风(hyperframes)有独立人像占位元素，不接受外部人像图片（规则二/四）。
    """
    # 最后一道入口清洗：管理端「重跑」历史任务时 text 直接来自数据库，
    # 可能是修复前存下的多行文案；这里统一压平，避免把换行喂给 Pillow。
    text = text_layout.sanitize_text(text)
    if not text:
        db.update_task_state(task_id, status="failed", error="文案为空（清洗后无有效内容）")
        return

    task_dir = os.path.join(STORAGE_DIR, task_id)
    os.makedirs(task_dir, exist_ok=True)
    db.update_task_state(task_id, status="running")
    heartbeat = asyncio.create_task(_heartbeat(task_id))

    try:
        style = get_style(style_id)
        mode = creation_modes.get_mode(mode_id) if mode_id else None
        if mode and not creation_modes.is_available(mode):
            raise ValueError(f"创作模式「{mode.name}」尚未开放: {mode.status_note}")

        # 未指定模式时保持旧行为兼容；指定模式时严格按注册表字段决定是否吃这些素材
        allow_portrait = (mode is None) or mode.accepts_portrait
        allow_scene_media = (mode is None) or mode.accepts_scene_media
        metadata = ai_disclosure.build_video_metadata(task_id, style.style_id)

        if style.engine == "hyperframes":
            await _run_hyperframes_pipeline(task_id, task_dir, text, style, voice, speech_rate, metadata)
        else:
            await _run_simple_pipeline(
                task_id, task_dir, text, style, voice,
                portrait_id if allow_portrait else None,
                speech_rate,
                scene_media_ids if allow_scene_media else None,
                metadata,
            )
        heartbeat.cancel()

    except Exception as e:
        heartbeat.cancel()
        message = str(e)
        if "measure length of multiline text" in message:
            # 理论上不会走到这里（入口/渲染层都有兜底），留着方便以后定位
            message = (
                "文案里含换行符导致图片文字测量失败（已在本版本修复，如仍出现请把这条文案反馈给开发）："
                + message
            )
        db.update_task_state(task_id, status="failed", error=message)
        if user_id and credits_used > 0:
            # 退实际扣掉的积分（运营可能把单价配成 >1，退 1 会让用户白亏）
            db.refund_credit(user_id, credits_used)


async def _run_hyperframes_pipeline(
    task_id: str, task_dir: str, text: str, style: StylePack, voice: str | None,
    speech_rate: float = 1.0, metadata: dict[str, str] | None = None,
) -> None:
    """HyperFrames风格（多元素图解）的生成流程：整段文案配一段完整配音，
    图解元素的出场节奏是预设的，不像简单风格那样逐词对齐字幕。"""
    scene_script = await script_builder.build_hyperframes_scene_script(text)

    audio_out = os.path.join(task_dir, "narration.mp3")
    tts_result = await tts.synthesize_speech(text, audio_out, voice=voice or tts.DEFAULT_VOICE, speech_rate=speech_rate)
    scene_script["scenes"][0]["duration_ms"] = tts_result["duration_ms"] + 500

    frames_dir = os.path.join(task_dir, "frames")
    # 逐帧绘制是 CPU 密集的同步代码，必须丢到线程池：
    # 否则整个 asyncio 事件循环会被一条视频卡住，期间连 /api/health 都要排队。
    await asyncio.to_thread(render_hyperframes_video_frames, scene_script, style, frames_dir)

    out_path = os.path.join(task_dir, "output.mp4")
    await asyncio.to_thread(
        ffmpeg_export.export_video,
        frames_glob=os.path.join(frames_dir, "frame_%06d.png"),
        fps=scene_script["fps"],
        audio_path=tts_result["audio_path"],
        out_path=out_path,
        metadata=metadata,
    )
    shutil.rmtree(frames_dir, ignore_errors=True)  # 导出成功后清理逐帧PNG，节省磁盘
    qc_result = await asyncio.to_thread(ffmpeg_export.probe_video, out_path)
    qc_result["tts"] = _summarize_tts([tts_result])
    db.update_task_state(task_id, **{
        "status": "done",
        "video_path": out_path,
        "qc": qc_result,
        "is_real_tts": tts_result["is_real_tts"],
        "content_source": scene_script.get("content_source"),
        "tts_provider": tts_result.get("provider"),
    })


async def _run_simple_pipeline(
    task_id: str, task_dir: str, text: str, style: StylePack, voice: str | None,
    portrait_id: str | None = None,
    speech_rate: float = 1.0, scene_media_ids: list[str] | None = None,
    metadata: dict[str, str] | None = None,
) -> None:
    """卡片口播风/大字快闪风/图标动画风 共用的生成流程。
    注意：这里不再吞掉异常，统一由外层 run_pipeline 记录失败并退额度，
    修复了原先简单风格失败时用户白扣额度的问题。
    """
    portrait_rgba = None
    if portrait_id:
        from PIL import Image
        portrait_path = os.path.join(STORAGE_DIR, "portraits", f"{portrait_id}.png")
        if os.path.exists(portrait_path):
            from . import portrait_matting
            raw_portrait = Image.open(portrait_path).convert("RGBA")
            portrait_rgba = portrait_matting.tone_match_overlay(raw_portrait, tuple(style.bg_color_top))

    scene_media_images = None
    if scene_media_ids:
        from PIL import Image
        scene_media_images = []
        for media_id in scene_media_ids[:10]:  # 对应"最多10个"的限制
            media_path = os.path.join(STORAGE_DIR, "scene_media", f"{media_id}.png")
            if os.path.exists(media_path):
                scene_media_images.append(Image.open(media_path).convert("RGB"))
        if not scene_media_images:
            scene_media_images = None

    # ① 文案 -> 分镜脚本（纯 CPU 计算，丢线程池）
    scene_script = await asyncio.to_thread(script_builder.build_scene_script, text, style.style_id)

    # ② 逐场景生成配音，并用真实音频时长校正该场景字幕时间戳
    scene_audio_paths = []
    any_real_tts = False
    tts_provider = "silence_fallback"
    asr_reports: list[dict | None] = []
    subtitle_alignment_modes: list[str] = []
    tts_results: list[dict] = []
    for idx, scene in enumerate(scene_script["scenes"]):
        audio_out = os.path.join(task_dir, f"scene_{idx}.mp3")
        tts_result = await tts.synthesize_speech(
            scene["raw_text"], audio_out, voice=voice or tts.DEFAULT_VOICE, speech_rate=speech_rate
        )
        tts_results.append(tts_result)
        scene_audio_paths.append(tts_result["audio_path"])
        any_real_tts = any_real_tts or tts_result["is_real_tts"]
        tts_provider = tts_result.get("provider", tts_provider)
        scene["duration_ms"] = tts_result["duration_ms"] + 400
        scene["subtitle_words"] = script_builder.estimate_word_timestamps(
            scene["raw_text"], total_duration_ms=tts_result["duration_ms"]
        )
        # ②' 真实配音已生成：有本地 ASR 时用它做强制对齐 + 配音质检，否则保持估算
        align = await asyncio.to_thread(
            _asr_align_scene, scene["raw_text"], tts_result["audio_path"], tts_result["duration_ms"]
        )
        if align["words"]:
            scene["subtitle_words"] = align["words"]
        asr_reports.append(align["report"])
        subtitle_alignment_modes.append(align["mode"])

    # ③ 拼接所有场景的音频为一条完整音轨
    full_audio_path = os.path.join(task_dir, "full_audio.wav")
    await asyncio.to_thread(_concat_audio, scene_audio_paths, full_audio_path)

    # ④ 渲染所有帧（CPU 密集，丢线程池，避免卡住事件循环）
    frames_dir = os.path.join(task_dir, "frames")
    await asyncio.to_thread(
        render_video_frames, scene_script, style, frames_dir,
        portrait_rgba=portrait_rgba, scene_media_images=scene_media_images,
    )

    # ⑤ FFmpeg 编码导出（含 AI 隐式标识元数据；子进程调用同样不占事件循环）
    out_path = os.path.join(task_dir, "output.mp4")
    await asyncio.to_thread(
        ffmpeg_export.export_video,
        frames_glob=os.path.join(frames_dir, "frame_%06d.png"),
        fps=scene_script["fps"],
        audio_path=full_audio_path,
        out_path=out_path,
        metadata=metadata,
    )
    shutil.rmtree(frames_dir, ignore_errors=True)

    # ⑥ 质检（含字幕对齐方式与配音质检结论，如实标注，不夸大）
    qc_result = await asyncio.to_thread(ffmpeg_export.probe_video, out_path)
    qc_result["subtitle_alignment"] = "asr" if "asr" in subtitle_alignment_modes else "estimated"
    qc_result["asr"] = _summarize_asr_reports(asr_reports)
    qc_result["tts"] = _summarize_tts(tts_results)

    db.update_task_state(task_id, **{
        "status": "done",
        "video_path": out_path,
        "qc": qc_result,
        "is_real_tts": any_real_tts,
        "tts_provider": tts_provider,
    })


def _concat_audio(audio_paths: list[str], out_path: str) -> None:
    """简单拼接多段场景音频为一条完整音轨"""
    import ffmpeg as ffmpeg_lib

    if len(audio_paths) == 1:
        shutil.copy(audio_paths[0], out_path)
        return

    inputs = [ffmpeg_lib.input(p) for p in audio_paths]
    joined = ffmpeg_lib.concat(*inputs, v=0, a=1)
    joined.output(out_path).overwrite_output().run(quiet=True)


def _asr_align_scene(text: str, audio_path: str, duration_ms: int) -> dict:
    """
    用本地 TinyASR 给单场景配音做「强制对齐 + 质检」。
    未编译原生库、模型缺失或推理失败时**不抛异常、不假装成功**：
    返回 words=None 且 mode="estimated"，由调用方保留按字数估算的时间戳，
    并把真实原因写进 qc.asr.notes 供排查。
    """
    try:
        from . import asr_tinyasr

        if not asr_tinyasr.is_available():
            return {"words": None, "mode": "estimated", "report": None}
        asr_words = asr_tinyasr.transcribe_audio(audio_path)
        words = asr_alignment.align_script_to_words(text, asr_words, total_duration_ms=duration_ms)
        report = asr_alignment.qa_report(text, asr_words, audio_duration_ms=duration_ms)
        if not words:
            return {"words": None, "mode": "estimated", "report": {**report, "notes": ["ASR 未返回可用时间戳"]}}
        return {"words": words, "mode": "asr", "report": report}
    except Exception as e:  # noqa: BLE001 —— 对齐失败不能拖垮出片
        return {"words": None, "mode": "estimated", "report": {"notes": [f"本地 ASR 不可用/失败：{e}"]}}


def _summarize_asr_reports(reports: list[dict | None]) -> dict:
    usable = [r for r in reports if r]
    if not usable:
        return {"enabled": False, "notes": ["未启用本地语音识别（TinyASR 未编译或未找到模型），字幕时间戳为按字数估算"]}
    sims = [r.get("similarity") for r in usable if isinstance(r.get("similarity"), (int, float))]
    warnings = [w for r in usable for w in (r.get("warnings") or [])]
    notes = [n for r in usable for n in (r.get("notes") or [])]
    return {
        "enabled": True,
        "scenes": len(usable),
        "min_similarity": round(min(sims), 4) if sims else None,
        "warnings": warnings,
        "notes": notes,
    }


def _summarize_tts(results: list[dict]) -> dict:
    """
    汇总配音结果，核心目的：把「为什么会变成静音」的真实原因交给用户，
    而不是只给一个"静音占位"标签让人无从下手。
    """
    usable = [r for r in results if r]
    if not usable:
        return {"provider": None, "is_real": False, "error": "没有配音结果"}
    provider = usable[-1].get("provider")
    attempts: list[str] = []
    for r in usable:
        for a in r.get("attempts") or []:
            if a not in attempts:
                attempts.append(a)
    error = next((r.get("tts_error") for r in usable if r.get("tts_error")), None)
    return {
        "provider": provider,
        "is_real": all(r.get("is_real_tts") for r in usable),
        "scenes": len(usable),
        "error": error,
        "attempts": attempts,
    }
