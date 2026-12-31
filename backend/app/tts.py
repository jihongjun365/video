"""
TTS 封装 —— 优先尝试 edge-tts（微软免费在线TTS，无需密钥，PRD第二章推荐的性价比方案），
失败（无网络/服务不可用）时回退生成等时长静音音轨，保证流程不中断。

【如实说明】
这是异步函数，需要在 FastAPI 的 async 任务里调用。edge-tts 需要能访问公网，
如果部署环境无法访问境外网络，请替换为阿里云/火山引擎等国内TTS服务，
接口形状（输入文本，输出wav/mp3文件路径+音频时长ms）保持一致即可，
不需要改动 pipeline.py 的调用方式。
"""
import os
import wave
import struct

try:
    import edge_tts
    _EDGE_TTS_AVAILABLE = True
except ImportError:
    _EDGE_TTS_AVAILABLE = False

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"  # edge-tts 内置的中文女声之一


def _speech_rate_to_edge_tts_param(speech_rate: float) -> str:
    """
    edge-tts的语速参数是相对正常语速的百分比偏移(如"+20%"/"-10%")，不是倍率。
    这里做转换：speech_rate=1.0 -> "+0%"，1.2 -> "+20%"，0.8 -> "-20%"。
    限制在0.5~2.0之间，避免语速过快/过慢导致语音不可用。
    """
    speech_rate = max(0.5, min(2.0, speech_rate))
    percent = round((speech_rate - 1.0) * 100)
    sign = "+" if percent >= 0 else ""
    return f"{sign}{percent}%"


async def synthesize_speech(text: str, out_path: str, voice: str = DEFAULT_VOICE, speech_rate: float = 1.0) -> dict:
    """
    合成语音，返回 {"audio_path": str, "duration_ms": int, "is_real_tts": bool}
    speech_rate: 语速倍率，1.0=正常速度，截图里"1×"调节项对应这个参数。
    【如实说明】这部分依赖edge-tts真实联网调用，和模块里其他部分一样，当前对话
    所在环境没有验证过真实语速变化的听感效果，只保证了参数转换逻辑是对的
    （已经用单元测试验证速率换算公式）。
    """
    if _EDGE_TTS_AVAILABLE:
        try:
            rate_param = _speech_rate_to_edge_tts_param(speech_rate)
            communicate = edge_tts.Communicate(text, voice, rate=rate_param)
            await communicate.save(out_path)
            duration_ms = _probe_audio_duration_ms(out_path)
            return {"audio_path": out_path, "duration_ms": duration_ms, "is_real_tts": True}
        except Exception:
            pass  # 回退到静音占位，不让单次TTS失败中断整个生成流程

    # 回退方案：生成等时长静音 wav（保证pipeline不中断，但没有真实配音）
    # 静音回退也按语速粗略调整预估时长，避免语速调节在回退路径下完全不生效
    fallback_duration_ms = max(1800, int(len(text) / 4.2 / max(0.5, min(2.0, speech_rate)) * 1000) + 600)
    _write_silence_wav(out_path.replace(".mp3", ".wav"), fallback_duration_ms)
    return {
        "audio_path": out_path.replace(".mp3", ".wav"),
        "duration_ms": fallback_duration_ms,
        "is_real_tts": False,
    }


def _probe_audio_duration_ms(path: str) -> int:
    import ffmpeg
    probe = ffmpeg.probe(path)
    return int(float(probe["format"]["duration"]) * 1000)


def _write_silence_wav(path: str, duration_ms: int, sample_rate: int = 44100) -> None:
    n_frames = int(sample_rate * duration_ms / 1000)
    with wave.open(path, "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        silence_frame = struct.pack("<hh", 0, 0)
        wf.writeframes(silence_frame * n_frames)
