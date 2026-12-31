"""
TTS 封装 —— 多供应商降级链："国内商业 TTS 网关 -> edge-tts -> 静音占位"。

【如实说明】
1. 默认优先使用配置好的国内商业 TTS 网关（火山引擎豆包 Seed TTS / 阿里云百炼等
   提供 OpenAI 兼容语音接口的服务，通过 TTS_API_URL/TTS_API_KEY/TTS_MODEL 配置），
   解决大陆访问 edge-tts 不稳定、以及免费服务不可商用的问题。
   网关协议（不编造具体厂商 SDK 字段）：
     POST {TTS_API_URL}
     Header: Authorization: Bearer {TTS_API_KEY}
     Body:   {"model": ..., "input": text, "voice": ..., "speed": speech_rate}
     Response: 音频二进制（audio/mpeg|audio/wav|...）或 JSON {"audio_base64": "..."}
   部署时按所选服务商官方接口做一个薄适配即可。
2. 未配置或调用失败时回退 edge-tts（免费、需公网）；再失败则回退等时长静音。
   每一次都会在返回值里带 is_real_tts 与 provider，调用方/前端可明确告知用户，
   绝不把静音占位说成"配音成功"（见 AGENT_RULES.md 规则一）。
"""
import asyncio
import base64
import os
import struct
import wave

import requests

try:
    import edge_tts
    _EDGE_TTS_AVAILABLE = True
except ImportError:
    _EDGE_TTS_AVAILABLE = False

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"  # edge-tts 内置的中文女声之一

TTS_PROVIDER = os.environ.get("TTS_PROVIDER", "auto").strip().lower()  # auto | http | edge
TTS_API_URL = os.environ.get("TTS_API_URL", "").strip()
TTS_API_KEY = os.environ.get("TTS_API_KEY", "").strip()
TTS_MODEL = os.environ.get("TTS_MODEL", "").strip()
TTS_VOICE = os.environ.get("TTS_VOICE", "").strip()
TTS_TIMEOUT = float(os.environ.get("TTS_TIMEOUT", "20"))


def is_http_tts_configured() -> bool:
    return bool(TTS_API_URL and TTS_API_KEY)


def _speech_rate_to_edge_tts_param(speech_rate: float) -> str:
    """edge-tts的语速参数是百分比偏移(如"+20%")，不是倍率；限制在0.5~2.0"""
    speech_rate = max(0.5, min(2.0, speech_rate))
    percent = round((speech_rate - 1.0) * 100)
    sign = "+" if percent >= 0 else ""
    return f"{sign}{percent}%"


def _estimate_duration_ms(text: str, speech_rate: float) -> int:
    return max(1800, int(len(text) / 4.2 / max(0.5, min(2.0, speech_rate)) * 1000) + 600)


def _http_tts_sync(text: str, out_path: str, voice: str | None, speech_rate: float) -> int:
    """同步调用配置的商业 TTS 网关，返回音频时长(ms)，失败时抛异常由上层降级"""
    payload: dict = {
        "input": text,
        "voice": voice or TTS_VOICE or "default",
        "speed": max(0.5, min(2.0, speech_rate)),
    }
    if TTS_MODEL:
        payload["model"] = TTS_MODEL

    resp = requests.post(
        TTS_API_URL,
        json=payload,
        headers={"Authorization": f"Bearer {TTS_API_KEY}"},
        timeout=TTS_TIMEOUT,
    )
    resp.raise_for_status()

    content_type = resp.headers.get("Content-Type", "")
    if "application/json" in content_type:
        data = resp.json()
        encoded = data.get("audio_base64") or data.get("audio")
        if not isinstance(encoded, str) or not encoded:
            raise ValueError("TTS 网关 JSON 响应中没有 audio_base64/audio 字段")
        audio_bytes = base64.b64decode(encoded)
    else:
        audio_bytes = resp.content

    if not audio_bytes:
        raise ValueError("TTS 网关返回了空音频")

    with open(out_path, "wb") as f:
        f.write(audio_bytes)
    try:
        return _probe_audio_duration_ms(out_path)
    except Exception:
        return _estimate_duration_ms(text, speech_rate)


async def synthesize_speech(text: str, out_path: str, voice: str = DEFAULT_VOICE, speech_rate: float = 1.0) -> dict:
    """
    合成语音，返回 {"audio_path", "duration_ms", "is_real_tts", "provider"}
    provider 取值：http_tts | edge_tts | silence_fallback
    """
    # ① 国内商业 TTS 网关（大陆部署推荐）
    use_http = is_http_tts_configured() and TTS_PROVIDER in ("auto", "http")
    if use_http:
        try:
            duration_ms = await asyncio.to_thread(_http_tts_sync, text, out_path, voice, speech_rate)
            return {"audio_path": out_path, "duration_ms": duration_ms, "is_real_tts": True, "provider": "http_tts"}
        except Exception:
            pass  # 降级到 edge-tts，不让单次网络/网关故障中断生成

    # ② edge-tts（免费，需公网）
    if _EDGE_TTS_AVAILABLE and TTS_PROVIDER != "http":
        try:
            rate_param = _speech_rate_to_edge_tts_param(speech_rate)
            communicate = edge_tts.Communicate(text, voice, rate=rate_param)
            await communicate.save(out_path)
            duration_ms = _probe_audio_duration_ms(out_path)
            return {"audio_path": out_path, "duration_ms": duration_ms, "is_real_tts": True, "provider": "edge_tts"}
        except Exception:
            pass

    # ③ 静音回退：保证 pipeline 不中断，但明确标记 is_real_tts=False
    fallback_duration_ms = _estimate_duration_ms(text, speech_rate)
    silence_path = out_path.replace(".mp3", ".wav")
    _write_silence_wav(silence_path, fallback_duration_ms)
    return {
        "audio_path": silence_path,
        "duration_ms": fallback_duration_ms,
        "is_real_tts": False,
        "provider": "silence_fallback",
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
