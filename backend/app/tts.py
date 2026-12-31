"""
TTS 封装 —— 多供应商降级链：商业 HTTP 网关 → edge-tts（免费·需公网）→ Piper（免费·完全离线） → 静音占位。

【为什么要有这么多级】
用户实测「生成的视频没有声音」，本质是配音链路整条失败后静默降级成了静音占位。
最可能的原因：项目原先锁定 `edge-tts==6.1.12`（2024 年版本），而微软在 2026 年
升级了鉴权（`Sec-MS-GEC v2` token，见 edge-tts 7.3.0 / 7.4.x 更新日志），
旧客户端拿不到音频就会 403 / NoAudioReceived。已升级到 7.4.3，并补上：
  - 每一次失败的**真实原因**都被记录下来，随任务结果返回（`tts_error`），不再静默吞掉；
  - 新增 **Piper** 本地离线合成（MIT 协议，免费、无需外网），作为 edge-tts 失败后的兜底；
  - `TTS_REQUIRE_REAL=1` 时可让任务直接失败并退额度，而不是产出一个没声音的视频。

【降级链】
1. 商业 TTS 网关（`TTS_API_URL`/`TTS_API_KEY`，火山/阿里云百炼等 OpenAI 兼容接口）——最稳，需付费
2. edge-tts（免费，依赖境外网络；成功与否取决于网络与微软鉴权）
3. Piper（免费、离线、MIT；需一次性下载语音模型，见 `scripts/download_piper_voice.sh`）
4. 静音占位：保证 pipeline 不中断，但 `is_real_tts=False` + `tts_error` 明确告知，绝不假装配音成功
   （AGENT_RULES.md 规则一）

【如实说明】
Piper 分支的代码按 `piper-tts==1.9.3` 的公开 API（`PiperVoice.load` / `synthesize_wav`）实现，
但当前开发环境**无法访问 Hugging Face，没有下载到中文语音模型，因此没有做过真实合成验证**；
未安装 piper 或模型缺失时会记录原因并继续降级。部署后请用
`curl -X POST http://127.0.0.1:8000/api/tts/test` 实测一次。
"""
import asyncio
import base64
import os
import shutil
import struct
import subprocess
import wave

import requests

try:
    import edge_tts
    _EDGE_TTS_AVAILABLE = True
    EDGE_TTS_VERSION = getattr(edge_tts, "__version__", "unknown")
except ImportError:
    _EDGE_TTS_AVAILABLE = False
    EDGE_TTS_VERSION = "not-installed"

try:
    from piper_tts import PiperVoice, SynthesisConfig
    _PIPER_AVAILABLE = True
except ImportError:
    _PIPER_AVAILABLE = False

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"  # edge-tts 内置的中文女声之一

TTS_PROVIDER = os.environ.get("TTS_PROVIDER", "auto").strip().lower()  # auto|http|edge|piper
TTS_API_URL = os.environ.get("TTS_API_URL", "").strip()
TTS_API_KEY = os.environ.get("TTS_API_KEY", "").strip()
TTS_MODEL = os.environ.get("TTS_MODEL", "").strip()
TTS_VOICE = os.environ.get("TTS_VOICE", "").strip()
TTS_TIMEOUT = float(os.environ.get("TTS_TIMEOUT", "20"))
TTS_PROXY = os.environ.get("TTS_PROXY", "").strip()  # 给 edge-tts 用的 HTTP 代理
TTS_REQUIRE_REAL = os.environ.get("TTS_REQUIRE_REAL", "0").strip() in ("1", "true", "yes", "on")

PIPER_VOICE = os.environ.get("PIPER_VOICE", "zh_CN-huayan-medium").strip()
PIPER_VOICE_DIR = os.environ.get("PIPER_VOICE_DIR", os.path.join(BACKEND_DIR, "models", "piper")).strip()
# 大陆默认走 hf-mirror（Hugging Face 官方域名在境内基本不可用）
PIPER_BASE_URL = os.environ.get(
    "PIPER_BASE_URL", "https://hf-mirror.com/rhasspy/piper-voices/resolve/main"
).strip().rstrip("/")
PIPER_AUTO_DOWNLOAD = os.environ.get("PIPER_AUTO_DOWNLOAD", "1").strip() in ("1", "true", "yes", "on")


class TTSUnavailable(RuntimeError):
    """所有真实配音渠道都失败（TTS_REQUIRE_REAL=1 时抛出，让任务失败并退额度，而不是产出静音视频）"""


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


# ---------------------------------------------------------------- 商业 HTTP 网关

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


# ---------------------------------------------------------------- edge-tts（免费·需公网）

async def _edge_tts_async(text: str, out_path: str, voice: str, speech_rate: float) -> None:
    kwargs = {"rate": _speech_rate_to_edge_tts_param(speech_rate), "max_retries": 3}
    if TTS_PROXY:
        kwargs["proxy"] = TTS_PROXY
    communicate = edge_tts.Communicate(text, voice, **kwargs)
    await communicate.save(out_path)
    if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        raise RuntimeError("edge-tts 未产生音频数据（可能是鉴权失败或被网络拦截）")


# ---------------------------------------------------------------- Piper（免费·完全离线）

def piper_voice_files(voice: str = "", voice_dir: str = "") -> tuple[str, str]:
    voice = voice or PIPER_VOICE
    voice_dir = voice_dir or PIPER_VOICE_DIR
    onnx = os.path.join(voice_dir, f"{voice}.onnx")
    config = os.path.join(voice_dir, f"{voice}.onnx.json")
    return onnx, config


def piper_ready() -> bool:
    onnx, config = piper_voice_files()
    return _PIPER_AVAILABLE and os.path.exists(onnx) and os.path.exists(config)


def _piper_voice_url(voice: str) -> str:
    """
    把 zh_CN-huayan-medium 映射成上游目录结构：
    rhasspy/piper-voices 的路径是 <语言族>/<语区代码>/<音色>/<质量>/<语区代码>-<音色>-<质量>
    即 zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx
    """
    lang_code, name, quality = voice.split("-", 2)   # zh_CN / huayan / medium
    lang_family = lang_code.split("_", 1)[0]         # zh
    return f"{PIPER_BASE_URL}/{lang_family}/{lang_code}/{name}/{quality}/{voice}"


def ensure_piper_voice(allow_download: bool | None = None) -> tuple[str, str]:
    """确保语音模型存在；缺失时按 PIPER_AUTO_DOWNLOAD 决定是否从镜像站下载（.onnx + .onnx.json）"""
    onnx, config = piper_voice_files()
    if os.path.exists(onnx) and os.path.exists(config):
        return onnx, config
    allow = PIPER_AUTO_DOWNLOAD if allow_download is None else allow_download
    if not allow:
        raise RuntimeError(
            f"缺少 Piper 语音模型 {os.path.basename(onnx)}（{PIPER_VOICE_DIR}），"
            "可执行 bash scripts/download_piper_voice.sh 或设置 PIPER_AUTO_DOWNLOAD=1"
        )
    os.makedirs(PIPER_VOICE_DIR, exist_ok=True)
    base = _piper_voice_url(PIPER_VOICE)
    for suffix, dest in ((".onnx", onnx), (".onnx.json", config)):
        if os.path.exists(dest):
            continue
        resp = requests.get(base + suffix, timeout=120, stream=True)
        resp.raise_for_status()
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1 << 16):
                if chunk:
                    f.write(chunk)
        os.replace(tmp, dest)
    return onnx, config


def _piper_sync(text: str, out_path: str, speech_rate: float) -> int:
    """Piper 本地合成（MIT，离线免费）；返回音频时长(ms)"""
    if not _PIPER_AVAILABLE:
        raise RuntimeError("未安装 piper-tts（pip install piper-tts），无法使用本地离线配音")
    onnx, _ = ensure_piper_voice()
    voice = PiperVoice.load(onnx)
    # Piper 的 length_scale 是"时长倍数"：越大越慢，所以语速倍率要取倒数
    syn = SynthesisConfig(length_scale=max(0.5, min(2.0, 1.0 / max(0.5, speech_rate))))
    tmp_wav = os.path.splitext(out_path)[0] + ".piper.wav"
    with wave.open(tmp_wav, "wb") as wf:
        voice.synthesize_wav(text, wf, syn_config=syn)
    if os.path.getsize(tmp_wav) <= 44:
        raise RuntimeError("Piper 合成结果为空音频")
    if out_path.lower().endswith(".wav"):
        os.replace(tmp_wav, out_path)
    else:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", tmp_wav, out_path],
            check=True, capture_output=True, timeout=120,
        )
        os.unlink(tmp_wav)
    return _probe_audio_duration_ms(out_path)


# ---------------------------------------------------------------- 统一入口

async def synthesize_speech(text: str, out_path: str, voice: str = DEFAULT_VOICE, speech_rate: float = 1.0) -> dict:
    """
    合成语音，返回 {"audio_path", "duration_ms", "is_real_tts", "provider", "attempts", "tts_error"}
    provider 取值：http_tts | edge_tts | piper | silence_fallback
    attempts：每一步失败的真实原因，便于定位「为什么没声音」
    """
    attempts: list[str] = []
    order = {
        "http": ["http"],
        "edge": ["edge"],
        "piper": ["piper"],
        "auto": ["http", "edge", "piper"],
    }.get(TTS_PROVIDER, ["http", "edge", "piper"])

    for name in order:
        if name == "http":
            if not is_http_tts_configured():
                attempts.append("商业 TTS 网关未配置（TTS_API_URL/TTS_API_KEY 为空）")
                continue
            try:
                duration_ms = await asyncio.to_thread(_http_tts_sync, text, out_path, voice, speech_rate)
                return {"audio_path": out_path, "duration_ms": duration_ms, "is_real_tts": True,
                        "provider": "http_tts", "attempts": attempts, "tts_error": None}
            except Exception as e:
                attempts.append(f"商业 TTS 网关失败: {type(e).__name__}: {e}")
                continue

        if name == "edge":
            if not _EDGE_TTS_AVAILABLE:
                attempts.append("未安装 edge-tts")
                continue
            try:
                await _edge_tts_async(text, out_path, voice, speech_rate)
                duration_ms = _probe_audio_duration_ms(out_path)
                return {"audio_path": out_path, "duration_ms": duration_ms, "is_real_tts": True,
                        "provider": "edge_tts", "attempts": attempts, "tts_error": None}
            except Exception as e:
                attempts.append(f"edge-tts 失败（{EDGE_TTS_VERSION}）: {type(e).__name__}: {e}")
                continue

        if name == "piper":
            if not _PIPER_AVAILABLE:
                attempts.append("未安装 piper-tts")
                continue
            try:
                duration_ms = await asyncio.to_thread(_piper_sync, text, out_path, speech_rate)
                return {"audio_path": out_path, "duration_ms": duration_ms, "is_real_tts": True,
                        "provider": "piper", "attempts": attempts, "tts_error": None}
            except Exception as e:
                attempts.append(f"Piper 本地合成失败: {type(e).__name__}: {e}")
                continue

    error_summary = "；".join(attempts) or "没有可用的配音渠道"
    if TTS_REQUIRE_REAL:
        raise TTSUnavailable(f"所有真实配音渠道均失败（TTS_REQUIRE_REAL=1，拒绝产出静音视频）：{error_summary}")

    fallback_duration_ms = _estimate_duration_ms(text, speech_rate)
    silence_path = os.path.splitext(out_path)[0] + ".wav"
    _write_silence_wav(silence_path, fallback_duration_ms)
    return {
        "audio_path": silence_path,
        "duration_ms": fallback_duration_ms,
        "is_real_tts": False,
        "provider": "silence_fallback",
        "attempts": attempts,
        "tts_error": error_summary,
    }


def diagnose() -> dict:
    """给 /api/tts/status 用的静态能力探测（不发起合成请求）"""
    onnx, config = piper_voice_files()
    return {
        "provider_mode": TTS_PROVIDER,
        "require_real": TTS_REQUIRE_REAL,
        "http_gateway": {"configured": is_http_tts_configured(), "url_set": bool(TTS_API_URL)},
        "edge_tts": {"installed": _EDGE_TTS_AVAILABLE, "version": EDGE_TTS_VERSION, "proxy_set": bool(TTS_PROXY)},
        "piper": {
            "installed": _PIPER_AVAILABLE,
            "voice": PIPER_VOICE,
            "voice_dir": PIPER_VOICE_DIR,
            "model_present": os.path.exists(onnx) and os.path.exists(config),
            "auto_download": PIPER_AUTO_DOWNLOAD,
        },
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
