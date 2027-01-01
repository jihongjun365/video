"""渲染管线不能阻塞 asyncio 事件循环。

背景：`pipeline` 是 `async def`，但里面的逐帧绘制（Pillow 纯 CPU）、FFmpeg 编码（子进程）、
音频拼接（读文件）都是**同步阻塞**调用。它们直接跑在事件循环上时，一条视频渲染期间整个
API 都会被冻住 —— 用户看到的是"点生成后页面全卡"，健康检查、任务状态轮询、登录全都排队。

修法是把这些调用统一 `await asyncio.to_thread(...)`。本文件用两条断言守住这个性质：

1. 渲染期间心跳协程仍在推进（事件循环没被占死）；
2. 渲染确实跑在**别的线程**里（而不是"看起来没卡"的假象）。
"""
import asyncio
import os
import sys
import threading
import time
import unittest
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import pipeline, styles  # noqa: E402

SCENE_SCRIPT = {"fps": 30, "scenes": [{"raw_text": "测试文案", "duration_ms": 1000}]}
TTS_RESULT = {
    "audio_path": "/tmp/fake.mp3", "duration_ms": 1000, "is_real_tts": False,
    "provider": "silence_fallback", "attempts": [], "tts_error": None,
}
# 模拟"渲染很慢"：0.3s 的 CPU 阻塞
BLOCKING_RENDER_SECONDS = 0.3


def _fake_style():
    """取一个已注册风格（不需要真的渲染，只要字段齐全）"""
    return styles.get_style(styles.list_styles()[0]["style_id"])


class PipelineEventLoopTests(unittest.TestCase):
    def _run_pipeline_with_mocks(self, record: dict):
        """跑一遍 _run_simple_pipeline，把重活全部替换成可控的阻塞函数"""

        def fake_build(text, style_id):
            return dict(SCENE_SCRIPT, scenes=[dict(SCENE_SCRIPT["scenes"][0])])

        def fake_render(scene_script, style, frames_dir, portrait_rgba=None, scene_media_images=None):
            record["render_thread"] = threading.current_thread().name
            time.sleep(BLOCKING_RENDER_SECONDS)  # 模拟逐帧绘制

        def fake_export(**kwargs):
            record["export_thread"] = threading.current_thread().name

        async def fake_tts(*args, **kwargs):
            return dict(TTS_RESULT)

        async def scenario():
            ticks = {"n": 0}

            async def ticker():
                while True:
                    await asyncio.sleep(0.01)
                    ticks["n"] += 1

            ticker_task = asyncio.create_task(ticker())
            with mock.patch.object(pipeline.script_builder, "build_scene_script", fake_build), \
                 mock.patch.object(pipeline.tts, "synthesize_speech", fake_tts), \
                 mock.patch.object(pipeline, "_asr_align_scene",
                                   lambda *a, **k: {"words": [], "report": None, "mode": "estimated"}), \
                 mock.patch.object(pipeline, "_concat_audio", lambda *a, **k: None), \
                 mock.patch.object(pipeline, "render_video_frames", fake_render), \
                 mock.patch.object(pipeline.ffmpeg_export, "export_video", fake_export), \
                 mock.patch.object(pipeline.ffmpeg_export, "probe_video", lambda *a, **k: {"duration_seconds": 1}), \
                 mock.patch.object(pipeline.db, "update_task_state", lambda *a, **k: None):
                await pipeline._run_simple_pipeline(
                    "nonblocking-test",        # task_id
                    "/tmp/nonblocking-test",   # task_dir
                    "测试文案",                 # text
                    _fake_style(),             # style
                    None,                      # voice
                )
            ticker_task.cancel()
            return ticks["n"]

        return asyncio.run(scenario())

    def test_event_loop_keeps_running_during_render(self):
        record: dict = {}
        os.makedirs("/tmp/nonblocking-test", exist_ok=True)
        ticks = self._run_pipeline_with_mocks(record)
        # 渲染阻塞了 0.3s，心跳 10ms 一次，正常情况下应推进 ~30 次；
        # 只要事件循环被占死，ticks 会接近 0。
        self.assertGreaterEqual(ticks, 5, f"渲染期间事件循环几乎停滞（心跳只有 {ticks} 次），说明又变成同步阻塞了")

    def test_render_runs_off_the_event_loop_thread(self):
        record: dict = {}
        os.makedirs("/tmp/nonblocking-test", exist_ok=True)
        self._run_pipeline_with_mocks(record)
        main_thread = threading.current_thread().name
        self.assertIn("render_thread", record, "渲染函数没有被调用，测试本身失效了")
        self.assertNotEqual(record["render_thread"], main_thread,
                            "逐帧渲染仍在事件循环线程里执行，应改为 await asyncio.to_thread(...)")


if __name__ == "__main__":
    unittest.main()
