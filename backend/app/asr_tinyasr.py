"""
TinyASR 原生绑定（可选能力）—— 本地、免费、可商用（Apache-2.0）的中文语音识别。

【先纠正一个常见误解】
TinyASR 是 **ASR（语音 → 文字）**，不是 TTS（文字 → 语音）。它不会「说话」，
所以不能当作语音合成引擎塞进 `tts.py` 替换 edge-tts/商业 TTS。
它在本项目里的正确位置是 **TTS 之后**：听 TTS 合成出来的音频，返回每个词的真实
起止时间（秒），用于 ① 字幕逐字对齐（`asr_alignment.py`）② 配音质检。

【为什么值得接】
- 完全本地推理，无按次计费；中文模型 `zh.tzf` 35.5 MiB（INT4 Zipformer，Apache-2.0，可商用）。
- 文件模式的输出直接带 word timestamps，正好补上项目里「按字数估算时间戳」的短板。
- 官方仓库 https://github.com/dkaraush/tinyasr 的 `models/` 目录里就有 `zh.tzf.gz` 和
  `silero_vad.onnx.gz`，不需要访问 Hugging Face。

【工程事实（务必读完）】
- 官方只提供 Rust 静态库（`crate-type = ["rlib","staticlib"]`）+ C 头文件 `include/tinyasr.h`，
  **没有 CLI、没有 Python 绑定**。所以这里用 ctypes 调用我们自己编译的薄壳
  `backend/native/tinyasr_cli.c`（由 `scripts/build_tinyasr.sh` 用 gcc 链接 libtinyasr.a 生成 .so）。
- 本仓库的沙盒环境**没有 Rust 工具链**，因此这条真实推理路径**没有在作者环境里跑通过**，
  只验证了 C 薄壳能对着官方头文件编译、Python 侧在库缺失时会明确降级。
  部署方必须自己执行 `bash scripts/build_tinyasr.sh` 才能启用；未启用时字幕回退到估算，
  并在 `qc.subtitle_alignment` 里如实标记为 `estimated`。
"""
import array
import ctypes
import json
import os
import subprocess
import tempfile
import wave

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LIB = os.path.join(BACKEND_DIR, "native", "libtinyasr_cli.so")
DEFAULT_MODEL_DIR = os.path.join(BACKEND_DIR, "native", "models")

LIB_PATH = os.environ.get("TINYASR_LIB_PATH", DEFAULT_LIB).strip()
MODEL_PATH = os.environ.get("TINYASR_MODEL_PATH", os.path.join(DEFAULT_MODEL_DIR, "zh.tzf")).strip()
VAD_PATH = os.environ.get("TINYASR_VAD_PATH", os.path.join(DEFAULT_MODEL_DIR, "silero_vad.onnx")).strip()
LANG = os.environ.get("TINYASR_LANG", "zh").strip()
BEAM = int(os.environ.get("TINYASR_BEAM", "0") or 0)
TARGET_RATE = 16000  # tinyasr 只接受 16k 单声道 float32


class ASRUnavailable(RuntimeError):
    """本地 ASR 未编译/未下载模型/调用失败：调用方必须回退并如实标注，不能假装对齐成功"""


def is_available() -> bool:
    return os.path.exists(LIB_PATH) and os.path.exists(MODEL_PATH) and os.path.exists(VAD_PATH)


def describe_state() -> dict:
    return {
        "available": is_available(),
        "lib_path": LIB_PATH,
        "model_path": MODEL_PATH,
        "vad_path": VAD_PATH,
        "lang": LANG,
        "missing": [
            label
            for label, path in (("lib", LIB_PATH), ("model", MODEL_PATH), ("vad", VAD_PATH))
            if not os.path.exists(path)
        ],
    }


_lib_cache = None


def _load_lib():
    global _lib_cache
    if _lib_cache is not None:
        return _lib_cache
    if not os.path.exists(LIB_PATH):
        raise ASRUnavailable(
            f"未找到 TinyASR 原生库 {LIB_PATH}，请先执行 bash scripts/build_tinyasr.sh（需要 Rust 工具链）"
        )
    try:
        lib = ctypes.CDLL(LIB_PATH)
    except OSError as e:
        raise ASRUnavailable(f"加载 TinyASR 原生库失败: {e}") from e
    lib.tasr_open.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.tasr_open.restype = ctypes.c_void_p
    lib.tasr_close.argtypes = [ctypes.c_void_p]
    lib.tasr_close.restype = None
    lib.tasr_transcribe.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_float),
        ctypes.c_size_t, ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.tasr_transcribe.restype = ctypes.c_void_p
    lib.tasr_free_str.argtypes = [ctypes.c_void_p]
    lib.tasr_free_str.restype = None
    _lib_cache = lib
    return lib


def _decode_wav_mono16k(path: str) -> array.array:
    """读 WAV -> 16k 单声道 float32（线性重采样；本项目配音都是 24k/48k 单声道）"""
    import numpy as np

    with wave.open(path, "rb") as wf:
        channels, width, rate, n_frames = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
        raw = wf.readframes(n_frames)
    if width == 2:
        samples = np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    elif width == 1:
        samples = (np.frombuffer(raw, dtype="u1").astype("float32") - 128.0) / 128.0
    elif width == 4:
        samples = np.frombuffer(raw, dtype="<i4").astype("float32") / 2147483648.0
    else:
        raise ASRUnavailable(f"不支持的 WAV 位深: {width * 8} bit")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != TARGET_RATE and samples.size:
        n_out = max(1, int(round(samples.size * TARGET_RATE / rate)))
        src_idx = np.linspace(0, samples.size - 1, n_out, dtype="float64")
        samples = np.interp(src_idx, np.arange(samples.size), samples).astype("float32")
    pcm = array.array("f", samples.tobytes())
    return pcm


def _to_wav16k(audio_path: str) -> tuple[str, bool]:
    """非 WAV（比如 edge-tts 输出的 mp3）先用 ffmpeg 转 16k 单声道 WAV"""
    if audio_path.lower().endswith(".wav"):
        return audio_path, False
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", audio_path, "-ar", str(TARGET_RATE), "-ac", "1", tmp.name],
            check=True, capture_output=True, timeout=60,
        )
    except Exception as e:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise ASRUnavailable(f"ffmpeg 转换音频失败: {e}") from e
    return tmp.name, True


def transcribe_audio(audio_path: str) -> list[dict]:
    """返回 [{"text": ..., "start": 秒, "end": 秒}, ...]；失败抛 ASRUnavailable"""
    if not is_available():
        raise ASRUnavailable(f"TinyASR 未就绪（缺失: {', '.join(describe_state()['missing'])}）")
    lib = _load_lib()
    wav_path, is_temp = _to_wav16k(audio_path)
    try:
        pcm = _decode_wav_mono16k(wav_path)
        if not pcm:
            raise ASRUnavailable("音频为空，无法识别")
        err = ctypes.create_string_buffer(512)
        models = lib.tasr_open(MODEL_PATH.encode(), VAD_PATH.encode(), err, 512)
        if not models:
            raise ASRUnavailable(f"加载 TinyASR 模型失败: {err.value.decode('utf-8', 'ignore')}")
        try:
            buf = (ctypes.c_float * len(pcm)).from_buffer(pcm)
            ptr = lib.tasr_transcribe(models, LANG.encode(), buf, len(pcm), BEAM, err, 512)
            if not ptr:
                raise ASRUnavailable(f"TinyASR 推理失败: {err.value.decode('utf-8', 'ignore')}")
            try:
                payload = ctypes.string_at(ptr).decode("utf-8", "ignore")
            finally:
                lib.tasr_free_str(ptr)
        finally:
            lib.tasr_close(models)
    finally:
        if is_temp:
            try:
                os.unlink(wav_path)
            except OSError:
                pass
    try:
        words = json.loads(payload)
    except ValueError as e:
        raise ASRUnavailable(f"TinyASR 返回无法解析: {payload[:160]}") from e
    if isinstance(words, dict):
        words = words.get("words") or []
    return [w for w in words if isinstance(w, dict) and w.get("text")]
