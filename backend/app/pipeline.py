"""
任务编排 —— 对应 PRD 第八章 pipeline.py 的设计思路，串联：
文案 -> 分镜脚本 -> TTS配音 -> 渲染帧 -> FFmpeg导出 -> 质检

MVP 版本用内存字典存任务状态，单进程后台任务跑生成逻辑。
【升级路径】正式上线后任务量变大时，把 TASKS 字典换成 Redis/数据库，
把 asyncio 后台任务换成 Celery/RQ 等任务队列，这里的函数签名基本不用变。
"""
import os
import shutil
import uuid

from . import script_builder, tts, ffmpeg_export, db
from .renderer import render_video_frames
from .hyperframes_renderer import render_hyperframes_video_frames
from .styles import get_style, StylePack

STORAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage")
os.makedirs(STORAGE_DIR, exist_ok=True)

TASKS: dict[str, dict] = {}


def create_task() -> str:
    task_id = uuid.uuid4().hex[:12]
    TASKS[task_id] = {"status": "pending"}
    return task_id


async def run_pipeline(
    task_id: str, text: str, style_id: str, voice: str | None = None,
    user_id: str | None = None, portrait_id: str | None = None,
    speech_rate: float = 1.0, scene_media_ids: list[str] | None = None,
) -> None:
    """
    user_id 用于生成失败时退回额度（见 db.refund_credit）。额度在 main.py 的
    /api/generate 接口里提交任务前就已经扣减，这里失败时做补偿，避免用户因为
    系统故障（比如TTS服务挂了、渲染报错）白白损失一次生成额度。

    portrait_id 对应 /api/upload_portrait 返回的引用id，只对"简单风格"
    （卡片口播风/大字快闪风/图标动画风）生效；知识图解风(hyperframes)
    有自己独立的人像占位元素，不接受外部上传的人像图片（见该风格的设计说明）。

    scene_media_ids 对应 /api/upload_scene_media 返回的引用id列表，用于替换
    渲染背景（"动效解说"模式的核心能力），同样只对"简单风格"生效。
    """
    task_dir = os.path.join(STORAGE_DIR, task_id)
    os.makedirs(task_dir, exist_ok=True)
    TASKS[task_id]["status"] = "running"

    try:
        style = get_style(style_id)

        if style.engine == "hyperframes":
            await _run_hyperframes_pipeline(task_id, task_dir, text, style, voice, speech_rate)
        else:
            await _run_simple_pipeline(task_id, task_dir, text, style, voice, portrait_id, speech_rate, scene_media_ids)

    except Exception as e:
        TASKS[task_id].update({"status": "failed", "error": str(e)})
        if user_id:
            db.refund_credit(user_id)


async def _run_hyperframes_pipeline(
    task_id: str, task_dir: str, text: str, style: StylePack, voice: str | None, speech_rate: float = 1.0,
) -> None:
    """HyperFrames风格（多元素图解）的生成流程：整段文案配一段完整配音，
    图解元素的出场节奏是预设的，不像简单风格那样逐词对齐字幕。"""
    scene_script = await script_builder.build_hyperframes_scene_script(text)

    audio_out = os.path.join(task_dir, "narration.mp3")
    tts_result = await tts.synthesize_speech(text, audio_out, voice=voice or tts.DEFAULT_VOICE, speech_rate=speech_rate)
    # 用真实配音时长校正整段场景时长，图解元素的相对出场时间戳不变
    scene_script["scenes"][0]["duration_ms"] = tts_result["duration_ms"] + 500

    frames_dir = os.path.join(task_dir, "frames")
    render_hyperframes_video_frames(scene_script, style, frames_dir)

    out_path = os.path.join(task_dir, "output.mp4")
    ffmpeg_export.export_video(
        frames_glob=os.path.join(frames_dir, "frame_%06d.png"),
        fps=scene_script["fps"],
        audio_path=tts_result["audio_path"],
        out_path=out_path,
    )
    qc_result = ffmpeg_export.probe_video(out_path)
    TASKS[task_id].update({
        "status": "done",
        "video_path": out_path,
        "qc": qc_result,
        "is_real_tts": tts_result["is_real_tts"],
        "content_source": scene_script.get("content_source"),
    })


async def _run_simple_pipeline(
    task_id: str, task_dir: str, text: str, style: StylePack, voice: str | None,
    portrait_id: str | None = None,
    speech_rate: float = 1.0, scene_media_ids: list[str] | None = None,
) -> None:
    """卡片口播风/大字快闪风/图标动画风 共用的生成流程（原有逻辑，未改动）"""
    try:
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
            for media_id in scene_media_ids[:10]:  # 对应截图里"最多10个"的限制
                media_path = os.path.join(STORAGE_DIR, "scene_media", f"{media_id}.png")
                if os.path.exists(media_path):
                    scene_media_images.append(Image.open(media_path).convert("RGB"))
            if not scene_media_images:
                scene_media_images = None  # 全部找不到文件时退化成默认渐变背景，而不是报错中断

        # ① 文案 -> 分镜脚本（先用估算时长占位，拿到TTS真实时长后逐场景校正）
        scene_script = script_builder.build_scene_script(text, style.style_id)

        # ② 逐场景生成配音，并用真实音频时长校正该场景字幕时间戳
        scene_audio_paths = []
        any_real_tts = False
        for idx, scene in enumerate(scene_script["scenes"]):
            audio_out = os.path.join(task_dir, f"scene_{idx}.mp3")
            tts_result = await tts.synthesize_speech(
                scene["raw_text"], audio_out, voice=voice or tts.DEFAULT_VOICE, speech_rate=speech_rate
            )
            scene_audio_paths.append(tts_result["audio_path"])
            any_real_tts = any_real_tts or tts_result["is_real_tts"]
            # 用真实音频时长重新估算该场景的逐字时间戳，比纯粹按字数猜要准
            scene["duration_ms"] = tts_result["duration_ms"] + 400
            scene["subtitle_words"] = script_builder.estimate_word_timestamps(
                scene["raw_text"], total_duration_ms=tts_result["duration_ms"]
            )

        # ③ 拼接所有场景的音频为一条完整音轨
        full_audio_path = os.path.join(task_dir, "full_audio.wav")
        _concat_audio(scene_audio_paths, full_audio_path)

        # ④ 渲染所有帧
        frames_dir = os.path.join(task_dir, "frames")
        render_video_frames(scene_script, style, frames_dir, portrait_rgba=portrait_rgba, scene_media_images=scene_media_images)

        # ⑤ FFmpeg 编码导出（含第七章修复的正确码率/采样率/分辨率参数）
        out_path = os.path.join(task_dir, "output.mp4")
        ffmpeg_export.export_video(
            frames_glob=os.path.join(frames_dir, "frame_%06d.png"),
            fps=scene_script["fps"],
            audio_path=full_audio_path,
            out_path=out_path,
        )

        # ⑥ 质检
        qc_result = ffmpeg_export.probe_video(out_path)

        TASKS[task_id].update({
            "status": "done",
            "video_path": out_path,
            "qc": qc_result,
            "is_real_tts": any_real_tts,
        })
    except Exception as e:
        TASKS[task_id].update({"status": "failed", "error": str(e)})


def _concat_audio(audio_paths: list[str], out_path: str) -> None:
    """简单拼接多段场景音频为一条完整音轨"""
    import ffmpeg as ffmpeg_lib

    if len(audio_paths) == 1:
        shutil.copy(audio_paths[0], out_path)
        return

    inputs = [ffmpeg_lib.input(p) for p in audio_paths]
    joined = ffmpeg_lib.concat(*inputs, v=0, a=1)
    joined.output(out_path).overwrite_output().run(quiet=True)
