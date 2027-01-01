"""真人口播一键剪辑的 I/O 层 —— 真的去调 FFmpeg 与本地 ASR。

## 分工

- `talking_head.py`：纯逻辑（气口 → 剪辑计划、词级时间戳 → SRT、滤镜串），可单测；
- 本文件：跑二进制（FFmpeg 检测静音/裁切/烧字幕、TinyASR 或外部 ASR 命令出词）。

## 如实说明（重要）

开发沙盒里**没有 FFmpeg、也没有任何 ASR 模型**，因此本文件的真实分支
（`detect_silences` / `render_cut` / `_transcribe`）只验证了「环境缺失时如何如实报错」，
真实裁切与字幕烧制需要部署到装了 FFmpeg 的机器上验证：

    docker compose exec backend ffmpeg -version
    docker compose exec backend python -c "from app import talking_head_service as s; print(s.capabilities())"

`capabilities()` 会把 ffmpeg / silencedetect / libass / ASR 四项是否就绪如实回报，
前端据此显示「本机能否一键剪辑」，而不是等用户点了才报 500。

## ASR 接入

字幕需要**词级时间戳**。本项目已有的 TinyASR 是可选组件；此外支持一个外部命令钩子
`TALKING_HEAD_ASR_CMD`（把 wav 路径作为唯一参数、向 stdout 打印 JSON 词表），
这样接 FunASR / faster-whisper 不需要改代码，见 docs/RESEARCH_TALKING_HEAD_2026-12-31.md。
"""
from __future__ import annotations

import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import uuid

from . import talking_head

STORAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage")
TALKING_HEAD_DIR = os.path.join(STORAGE_DIR, "talking_head")
os.makedirs(TALKING_HEAD_DIR, exist_ok=True)

# 手机拍的口播常见 30~150MB；上限给到 500MB 覆盖 4K 素材，再大就该先转码再传
MAX_UPLOAD_BYTES = int(os.environ.get("TALKING_HEAD_MAX_UPLOAD_MB", "500")) * 1024 * 1024
ALLOWED_EXTENSIONS = (".mp4", ".mov", ".m4v", ".mkv", ".webm")
# 单条源片时长上限：一键剪辑是"再加工"，不是转码服务，超长的直接拒绝并提示先剪片段
MAX_DURATION_S = int(os.environ.get("TALKING_HEAD_MAX_DURATION_S", "1800"))
COMMAND_TIMEOUT_S = int(os.environ.get("TALKING_HEAD_CMD_TIMEOUT_S", "1800"))


class CapabilityError(RuntimeError):
    """运行环境缺能力（FFmpeg/滤镜/ASR）：必须给出可执行的修复动作，不能只说失败"""


class SourceError(RuntimeError):
    """源片本身不可用（损坏、没有音轨、过长）"""


def _ffmpeg_bin() -> str:
    return os.environ.get("FFMPEG_BINARY", "ffmpeg")


def _ffprobe_bin() -> str:
    return os.environ.get("FFPROBE_BINARY", "ffprobe")


def _run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except FileNotFoundError as e:
        raise CapabilityError(
            f"找不到可执行文件 {cmd[0]}：一键剪辑需要 FFmpeg（apt-get install -y ffmpeg），"
            "或用 FFMPEG_BINARY/FFPROBE_BINARY 指向容器内的完整构建"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise CapabilityError(f"命令 {cmd[0]} 执行超时（{timeout}s），源片可能过长或磁盘很慢") from e


@functools.lru_cache(maxsize=1)
def capabilities() -> dict:
    """
    一次性探测环境能力并缓存（进程内）。

    前端用它决定「一键剪辑」按钮是否可用、字幕能不能烧。缺哪项就说明缺什么，
    避免用户点半天最后只拿到一句 Internal Server Error。
    """
    report: dict = {"ffmpeg": False, "ffprobe": False, "silencedetect": False, "libass": False, "asr": {}}
    try:
        version = _run([_ffmpeg_bin(), "-version"])
        report["ffmpeg"] = version.returncode == 0
        filters = _run([_ffmpeg_bin(), "-hide_banner", "-filters"]).stdout.decode("utf-8", "ignore")
        report["silencedetect"] = "silencedetect" in filters
        # libass 提供 subtitles/ass 滤镜；没有它就不能烧字幕，只能出剪好的成片 + 单独 SRT
        report["libass"] = bool(re.search(r"^\s*\S+\s+(subtitles|ass)\s", filters, re.MULTILINE))
    except CapabilityError as e:
        report["ffmpeg_error"] = str(e)
    try:
        report["ffprobe"] = _run([_ffprobe_bin(), "-version"]).returncode == 0
    except CapabilityError:
        pass

    from . import asr_tinyasr

    tiny_state = asr_tinyasr.describe_state()
    report["asr"] = {
        "tinyasr": tiny_state["available"],
        "external_cmd": bool(os.environ.get("TALKING_HEAD_ASR_CMD")),
        "missing": tiny_state["missing"],
    }
    report["asr"]["available"] = report["asr"]["tinyasr"] or report["asr"]["external_cmd"]
    font = resolve_subtitle_font()
    report["subtitle_font"] = font.get("family") or None
    # ffprobe 不是硬依赖：缺失时用 `ffmpeg -i` 的 stderr 兜底读时长/流信息（见 _probe_json_via_ffmpeg），
    # 只有 ffmpeg 本身或 silencedetect 滤镜缺失才真的做不了
    report["ready"] = report["ffmpeg"] and report["silencedetect"]
    return report


def require_ready() -> dict:
    caps = capabilities()
    if not caps["ready"]:
        missing = [name for name in ("ffmpeg", "silencedetect") if not caps[name]]
        raise CapabilityError(
            "服务器缺少一键剪辑所需的 FFmpeg 能力（缺：" + "、".join(missing) + "）。"
            "请在镜像内安装完整 FFmpeg：apt-get install -y ffmpeg，然后用 "
            "`python -c \"from app import talking_head_service as s; print(s.capabilities())\"` 自检。"
        )
    return caps


# ---------------------------------------------------------------- 源片存取

def source_dir(source_id: str) -> str:
    return os.path.join(TALKING_HEAD_DIR, source_id)


def source_path(source_id: str) -> str:
    return os.path.join(source_dir(source_id), "source.bin")  # 扩展名无关：FFmpeg 看内容不看后缀


def _meta_path(source_id: str) -> str:
    return os.path.join(source_dir(source_id), "meta.json")


def save_source(content: bytes, filename: str, user_id: str) -> dict:
    """保存上传的源片 + 归属信息（归属写进 meta.json：查/剪都只能用自己的源片）"""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise SourceError(f"不支持的视频格式 {ext}，请上传 " + "/".join(ALLOWED_EXTENSIONS))
    if not content:
        raise SourceError("上传的文件是空的")
    if len(content) > MAX_UPLOAD_BYTES:
        raise SourceError(f"文件太大（{len(content) / 1024 / 1024:.0f}MB），上限 {MAX_UPLOAD_BYTES // 1024 // 1024}MB")

    source_id = uuid.uuid4().hex[:12]
    os.makedirs(source_dir(source_id), exist_ok=True)
    with open(source_path(source_id), "wb") as f:
        f.write(content)
    meta = {"source_id": source_id, "filename": os.path.basename(filename or "source.mp4"),
            "bytes": len(content), "user_id": user_id}
    with open(_meta_path(source_id), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    return meta


def delete_source(source_id: str) -> bool:
    """删掉一条原片目录（含 meta）。返回是否真的删掉了东西。"""
    if not re.fullmatch(r"[0-9a-f]{12}", source_id or ""):
        return False
    path = source_dir(source_id)
    if not os.path.isdir(path):
        return False
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.exists(path)


def read_meta(source_id: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{12}", source_id or ""):
        return None
    try:
        with open(_meta_path(source_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- 探测 / 检测

def probe_source(path: str) -> dict:
    """读源片基本信息；没有音轨直接拒绝（口播剪辑的全部依据都是音频）"""
    if not os.path.exists(path):
        raise SourceError("源片不存在（可能已被清理），请重新上传")
    if _ffprobe_bin() != "ffprobe" or _has_binary("ffprobe"):
        try:
            data = _probe_json(path)
        except CapabilityError:
            data = _probe_json_via_ffmpeg(path)
    else:
        data = _probe_json_via_ffmpeg(path)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        raise SourceError("文件里没有视频流，请上传拍摄好的口播视频")
    if not audio:
        raise SourceError("文件里没有音轨：一键剪辑靠音频检测气口，没有音轨剪不了")

    duration_s = float((data.get("format") or {}).get("duration") or 0)
    if duration_s > MAX_DURATION_S:
        raise SourceError(f"视频时长 {duration_s / 60:.1f} 分钟，超过上限 {MAX_DURATION_S // 60} 分钟，请先剪成片段再上传")

    fps_text = str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1")
    try:
        num, _, den = fps_text.partition("/")
        fps = round(float(num) / float(den or 1), 3) if float(den or 1) else 30.0
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    return {
        "duration_ms": int(duration_s * 1000),
        "fps": fps if 1 <= fps <= 240 else 30.0,
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "has_audio": True,
    }


def _has_binary(name: str) -> bool:
    from shutil import which

    return which(name) is not None


def _probe_json(path: str) -> dict:
    """用 ffprobe 读元数据（标准做法，apt 装的 ffmpeg 都带 ffprobe）"""
    result = _run([
        _ffprobe_bin(), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", path,
    ], timeout=60)
    if result.returncode != 0:
        raise SourceError("无法解析这个视频文件：" + result.stderr.decode("utf-8", "ignore")[-200:])
    return json.loads(result.stdout.decode("utf-8", "ignore") or "{}")


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_STREAM_RE = re.compile(r"Stream #\S+.*?: (Video|Audio): ")


def _probe_json_via_ffmpeg(path: str) -> dict:
    """
    ffprobe 缺失时的兜底：解析 `ffmpeg -i` 的 stderr。

    有些精简构建（比如只带 ffmpeg 二进制的静态包）没有 ffprobe，但成片能不能用
    只取决于"时长/有没有音轨/帧率"，这些 `ffmpeg -i` 都会打印。兜底只覆盖这三个字段，
    精度够用来做剪辑计划；解析不到就如实报错，不猜。
    """
    result = _run([_ffmpeg_bin(), "-hide_banner", "-i", path], timeout=60)
    text = result.stderr.decode("utf-8", "ignore")
    duration = _DURATION_RE.search(text)
    streams = _STREAM_RE.findall(text)
    if not duration or not streams:
        raise SourceError("无法解析这个视频文件（ffprobe 不可用，ffmpeg 输出里也读不到时长/流信息）")
    hours, minutes, seconds = duration.groups()
    fps_match = re.search(r"(\d+(?:\.\d+)?) fps", text)
    size_match = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
    audio_match = re.search(r"Audio: .*?(\d+) Hz", text)
    data = {
        "format": {"duration": str(int(hours) * 3600 + int(minutes) * 60 + float(seconds))},
        "streams": [
            {
                "codec_type": kind.lower(),
                "avg_frame_rate": f"{fps_match.group(1)}/1" if fps_match else "30/1",
                "width": int(size_match.group(1)) if size_match else 0,
                "height": int(size_match.group(2)) if size_match else 0,
                "sample_rate": int(audio_match.group(1)) if audio_match else 0,
            }
            for kind in streams
        ],
    }
    return data


@functools.lru_cache(maxsize=1)
def resolve_subtitle_font() -> dict:
    """
    找一份**真的能画出中文**的字体文件，返回 {"path","family","fontsdir"}；找不到返回 {}。

    直接用 renderer 里已经解决过的那套解析（CJK_FONT_PATH → 系统字体 → assets/fonts），
    并用 `font_renders_cjk()` 做真实位图校验 —— 光看文件名不算数，R6 那次就是
    文件名写着 CJK、实际只有拉丁字形，烧出来一排方块。校验不过就当没有字体：
    **宁可不烧字幕，也不烧豆腐块**。
    """
    try:
        from . import renderer

        path = renderer.get_font_path("regular")
        if not renderer.font_renders_cjk(path):
            return {}
    except Exception:  # noqa: BLE001 —— 找不到字体不是异常路径，降级处理
        return {}
    try:
        from PIL import ImageFont

        family = ImageFont.truetype(path, 32).getname()[0]
    except Exception:  # noqa: BLE001
        return {}
    return {"path": path, "family": family, "fontsdir": os.path.dirname(path)}


def detect_silences(path: str, noise_db: int = -35, min_silence_s: float = 0.35) -> list[talking_head.Silence]:
    """跑 FFmpeg silencedetect（只检测、不裁切），返回静音区间（毫秒）"""
    require_ready()
    result = _run(
        talking_head.build_silencedetect_command(path, noise_db=noise_db, min_silence_s=min_silence_s),
        timeout=COMMAND_TIMEOUT_S,
    )
    stderr = result.stderr.decode("utf-8", "ignore")
    if result.returncode != 0:
        raise SourceError("FFmpeg 检测音轨失败：" + stderr[-300:])
    return talking_head.parse_silencedetect_output(stderr)


def _external_asr_words(wav_path: str) -> list[dict]:
    """
    外部 ASR 钩子：`TALKING_HEAD_ASR_CMD` 收到一个 wav 路径，向 stdout 打印 JSON 词表。

    例（faster-whisper，词级时间戳）：
        TALKING_HEAD_ASR_CMD='python /app/scripts/asr_words.py'
    脚本内部读 sys.argv[1]，输出 [{"text": "...", "start": 0.0, "end": 0.4}, ...]
    """
    cmd = os.environ.get("TALKING_HEAD_ASR_CMD")
    if not cmd:
        raise CapabilityError("未配置外部 ASR 命令")
    result = _run(shlex.split(cmd) + [wav_path], timeout=COMMAND_TIMEOUT_S)
    if result.returncode != 0:
        # 命令没输出 stderr 时只报"失败："会让人无从下手，补上退出码
        detail = result.stderr.decode("utf-8", "ignore").strip()[-300:] or "（命令没有输出 stderr）"
        raise CapabilityError(f"外部 ASR 命令退出码 {result.returncode}：{detail}")
    return json.loads(result.stdout.decode("utf-8", "ignore") or "[]")


def _transcribe(wav_path: str) -> tuple[list[dict], str]:
    """返回 (毫秒词表, 用的哪家 ASR)。都不可用时抛 CapabilityError，由调用方降级。"""
    from . import asr_tinyasr

    if asr_tinyasr.is_available():
        try:
            return talking_head.words_to_ms(asr_tinyasr.transcribe_audio(wav_path)), "tinyasr"
        except Exception as e:  # noqa: BLE001 —— ASR 失败不能拖垮剪辑本身
            tiny_reason = str(e)
    else:
        tiny_reason = f"TinyASR 未就绪（缺失: {', '.join(asr_tinyasr.describe_state()['missing'])}）"

    if os.environ.get("TALKING_HEAD_ASR_CMD"):
        return talking_head.words_to_ms(_external_asr_words(wav_path)), "external_cmd"
    raise CapabilityError(tiny_reason + "；可用 TALKING_HEAD_ASR_CMD 接入 FunASR/faster-whisper")


def extract_wav(path: str, work_dir: str) -> str:
    """抽取 16k 单声道 wav：ASR 只吃这种格式，同时比直接喂 mp4 稳定"""
    os.makedirs(work_dir, exist_ok=True)
    wav_path = os.path.join(work_dir, "asr_input.wav")
    result = _run([
        _ffmpeg_bin(), "-hide_banner", "-nostats", "-y", "-i", path,
        "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", wav_path,
    ], timeout=COMMAND_TIMEOUT_S)
    if result.returncode != 0:
        raise SourceError("抽取音轨失败：" + result.stderr.decode("utf-8", "ignore")[-300:])
    return wav_path


def transcribe_words(path: str, work_dir: str) -> tuple[list[dict], str]:
    wav_path = extract_wav(path, work_dir)
    return _transcribe(wav_path)


def render_cut(
    input_path: str, out_path: str, keeps: list[tuple[int, int]], fps: float = 30.0,
    srt_path: str | None = None, metadata: dict[str, str] | None = None,
) -> None:
    """真正执行裁切（+ 可选烧字幕）。失败时把 FFmpeg stderr 尾部带出来，便于定位。"""
    require_ready()
    font = resolve_subtitle_font() if srt_path else {}
    cmd = talking_head.build_cut_command(
        input_path, out_path, keeps, fps=int(round(fps or 30)),
        srt_path=srt_path, metadata=metadata,
        subtitle_style_str=talking_head.subtitle_style(font["family"]) if font else None,
        fontsdir=font.get("fontsdir"),
    )
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    result = _run(cmd, timeout=COMMAND_TIMEOUT_S)
    if result.returncode != 0 or not os.path.exists(out_path):
        raise RuntimeError("FFmpeg 裁剪失败：" + result.stderr.decode("utf-8", "ignore")[-500:])


def write_srt(srt_text: str, work_dir: str) -> str | None:
    if not srt_text.strip():
        return None
    os.makedirs(work_dir, exist_ok=True)
    srt_path = os.path.join(work_dir, "subtitles.srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(srt_text)
    return srt_path


def check_subtitle_pixels(video_path: str, at_s: float, work_dir: str) -> dict:
    """
    从成片里抽一帧，看画面底部有没有"亮像素"（字幕是白字黑边，必然在底部带出一片亮点）。

    为什么要这个：FFmpeg 退出码 0 **不代表字幕真的烧上了** —— 时间轴错位、滤镜没生效、
    字体缺失都会安静地出一版没字幕的视频。这里用像素说话，并把结论写进 qc，
    让人知道"字幕到底有没有出现在成片里"。（沙盒里 libass 是精简实现，
    这项检查只能证明"有东西画上去了"，字形是否清晰仍需人眼确认。）
    """
    os.makedirs(work_dir, exist_ok=True)
    frame_path = os.path.join(work_dir, "subtitle_check.png")
    result = _run([
        _ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{max(at_s, 0):.3f}", "-i", video_path,
        "-frames:v", "1", frame_path,
    ], timeout=120)
    if result.returncode != 0 or not os.path.exists(frame_path):
        return {"checked": False, "reason": "抽帧失败，无法确认字幕是否烧上"}
    try:
        from PIL import Image

        image = Image.open(frame_path).convert("L")
        width, height = image.size
        band = image.crop((0, int(height * 0.75), width, height))
        bright = sum(1 for px in band.getdata() if px > 200)
        return {
            "checked": True,
            "bright_pixels_bottom_band": bright,
            "appears_burned": bright > 50,
            "note": None if bright > 50 else "底部亮像素过少，字幕可能没有真正烧上（请人工确认成片）",
        }
    except Exception as e:  # noqa: BLE001 —— 自检失败不影响成片
        return {"checked": False, "reason": f"像素自检失败：{e}"}
    finally:
        try:
            os.unlink(frame_path)
        except OSError:
            pass


# 说明：这里只做"有没有画上去"的像素检查，**不**判断字形是否正确。
# 试过用"字形重复度"识别豆腐块，但相邻方块的分割不稳定（实测 8 个方块被切成 9 段），
# 假阳性风险高于收益 —— 字形清晰度需要在部署机上人工看一眼（见 DEPLOYMENT.md 自检步骤）。
