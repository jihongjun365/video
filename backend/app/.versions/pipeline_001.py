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

from . import script_builder, tts, ffmpeg_export
from .renderer import render_video_frames
from .styles import get_style

STORAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage")
os.makedirs(STORAGE_DIR, exist_ok=True)

TASKS: dict[str, dict] = {}


def create_task() -> str:
    task_id = uuid.uuid4().hex[:12]
    TASKS[task_id] = {"status": "pending"}
    return task_id


async def run_pipeline(task_id: str, text: str, style_id: str, voice: str | None = None) -> None:
    task_dir = os.path.join(STORAGE_DIR, task_id)
    os.makedirs(task_dir, exist_ok=True)
    TASKS[task_id]["status"] = "running"

    try:
        style = get_style(style_id)

        # ① 文案 -> 分镜脚本（先用估算时长占位，拿到TTS真实时长后逐场景校正）
        scene_script = script_builder.build_scene_script(text, style_id)

        # ② 逐场景生成配音，并用真实音频时长校正该场景字幕时间戳
        scene_audio_paths = []
        any_real_tts = False
        for idx, scene in enumerate(scene_script["scenes"]):
            audio_out = os.path.join(task_dir, f"scene_{idx}.mp3")
            tts_result = await tts.synthesize_speech(scene["raw_text"], audio_out, voice=voice or tts.DEFAULT_VOICE)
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
        render_video_frames(scene_script, style, frames_dir)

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
