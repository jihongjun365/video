"""真人口播「一键剪辑」的核心逻辑：气口（静音）检测 → 剪辑计划 → 字幕。

## 这个模块负责什么 / 不负责什么

负责（纯 Python，可单测）：
- 把 ASR 词级时间戳整理成 SRT 字幕；
- 把 FFmpeg `silencedetect` 的输出解析成静音区间；
- 把静音区间**加工成剪辑计划**（留气口余量、合并相邻静音、过滤过短的气口、边界收敛）；
- 生成 FFmpeg 的 `select/aselect` 滤镜串（按帧率重排时间戳）。

不负责（需要真实 FFmpeg 与 ASR 运行时）：
- 真正跑 FFmpeg 裁切/烧字幕；
- 真正跑语音识别（本项目已有 TinyASR 可选接入，也可换 FunASR/faster-whisper，见
  `docs/RESEARCH_TALKING_HEAD_2026-12-31.md`）。

【为什么要参数化"留多大气口"】直接按检测到的静音整段剪掉，会剪到换气的起始音，
听起来像"抢拍"；留一点余量反而更自然。行业做法（包括 auto-editor 的 `--margin`）都是"两侧留一点"。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

# 短于这个时长的静音（减去两侧余量后）不剪：剪完只剩碎句子，语感更差
DEFAULT_MIN_GAP_MS = 180
# 气口两侧各保留的余量：太贴会剪掉换气起始音，听起来像被掐断
DEFAULT_PADDING_MS = 120
# 句间停顿低于这个阈值就不当"气口"，避免把正常语速里的自然停顿剪出机器感
DEFAULT_SILENCE_THRESHOLD_S = 0.35


@dataclass(frozen=True)
class Silence:
    start_ms: int
    end_ms: int

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


def normalize_silences(silences: list[Silence] | list[tuple[int, int]]) -> list[Silence]:
    """排序 + 合并重叠/相接的静音区间（FFmpeg 的 silencedetect 会输出成对事件，可能重叠）"""
    def _as_silence(item) -> Silence | None:
        if isinstance(item, Silence):
            return item if item.end_ms > item.start_ms else None
        start, end = item
        return Silence(int(start), int(end)) if int(end) > int(start) else None

    items = sorted(
        (s for s in (_as_silence(item) for item in silences) if s is not None),
        key=lambda s: (s.start_ms, s.end_ms),
    )
    merged: list[Silence] = []
    for item in items:
        if merged and item.start_ms <= merged[-1].end_ms:
            merged[-1] = Silence(merged[-1].start_ms, max(merged[-1].end_ms, item.end_ms))
        else:
            merged.append(item)
    return merged


def plan_keep_segments(
    silences: list[Silence] | list[tuple[int, int]],
    duration_ms: int,
    min_gap_ms: int = DEFAULT_MIN_GAP_MS,
    padding_ms: int = DEFAULT_PADDING_MS,
) -> list[tuple[int, int]]:
    """
    把"要剪掉的静音"翻译成"要保留的片段"。

    规则：
    1. 每段静音两侧各留 padding_ms 余量（气口不完全剪掉）；
    2. 留完余量后短于 min_gap_ms 的静音不剪（避免把正常停顿剪成碎片）；
    3. 边界收敛到 [0, duration_ms]，相邻保留段自动合并；
    4. 极端情况（整段都是静音 / 时长非法）返回整段保留 —— **宁可不出效果，也不能把视频剪没**。
    """
    if duration_ms <= 0:
        return []

    cuts: list[tuple[int, int]] = []
    for item in normalize_silences(silences):
        # 只有"这一侧真的有内容"时才留余量：片头/片尾的静音直接剪到边界，
        # 否则会在开头/结尾残留一小段静音，观感更差
        start = item.start_ms if item.start_ms <= 0 else item.start_ms + padding_ms
        end = duration_ms if item.end_ms >= duration_ms else item.end_ms - padding_ms
        start, end = max(0, min(start, duration_ms)), max(0, min(end, duration_ms))
        if end - start < min_gap_ms:
            continue
        cuts.append((start, end))

    if not cuts:
        return [(0, duration_ms)]

    keeps: list[tuple[int, int]] = []
    cursor = 0
    for start, end in cuts:
        if start > cursor:
            keeps.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < duration_ms:
        keeps.append((cursor, duration_ms))

    # 夹在两段剪切之间的极短保留段：留着只会闪一下画面，合并进剪切更自然
    keeps = [(a, b) for a, b in keeps if b - a >= min_gap_ms]

    # 全被剪掉（检测把整段都判成静音）→ 退回整段保留
    if not keeps:
        return [(0, duration_ms)]
    return keeps


def total_kept_ms(keeps: list[tuple[int, int]]) -> int:
    return sum(max(0, end - start) for start, end in keeps)


def cut_ratio(keeps: list[tuple[int, int]], duration_ms: int) -> float:
    """剪掉了多少比例 —— 用于给用户一个"这条视频宽松/激进"的直观数字"""
    if duration_ms <= 0:
        return 0.0
    return max(0.0, min(1.0, 1.0 - total_kept_ms(keeps) / duration_ms))


def build_ffmpeg_select_filter(keeps: list[tuple[int, int]], fps: int = 30) -> str:
    """
    生成 FFmpeg 滤镜串：按保留片段做 select/aselect，并用 setpts/asetpts 重排时间戳。

    `between(t, a, b)` 里的秒数保留 3 位小数（毫秒级），对 30fps 足够；
    两路都要重排时间戳，否则画面被剪短、音轨还是原长度，会出现后半段无声。
    """
    if not keeps:
        raise ValueError("剪辑计划为空，拒绝生成会把视频剪没的滤镜")

    video_terms = "+".join(f"between(t,{a / 1000:.3f},{b / 1000:.3f})" for a, b in keeps)
    return (
        f"select='{video_terms}',setpts=N/{max(fps, 1)}/TB[v];"
        f"aselect='{video_terms}',asetpts=N/SR/TB[a]"
    )


def build_silencedetect_command(input_path: str, noise_db: int = -35, min_silence_s: float = DEFAULT_SILENCE_THRESHOLD_S) -> list[str]:
    """
    只用 FFmpeg 检测静音（不裁切），拿到 stderr 里的 silence_start/end 事件。

    noise_db：低于这个音量算静音。口播常见 -35dB ~ -30dB；底噪大的录音要往上调（-28 之类）。
    """
    return [
        # 与 ffmpeg_export 一致地尊重 FFMPEG_BINARY：容器/精简构建里 ffmpeg 不一定在 PATH 上
        os.environ.get("FFMPEG_BINARY", "ffmpeg"),
        "-hide_banner", "-nostats", "-i", input_path,
        "-af", f"silencedetect=noise={noise_db}dB:d={min_silence_s}",
        "-f", "null", "-",
    ]


_SILENCE_START = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")


def parse_silencedetect_output(stderr: str) -> list[Silence]:
    """解析 FFmpeg silencedetect 输出为毫秒区间（成对事件，缺 end 的按到结尾处理）"""
    starts: list[float] = []
    pairs: list[tuple[float, float]] = []
    for line in stderr.splitlines():
        if (m := _SILENCE_START.search(line)):
            starts.append(float(m.group(1)))
        elif (m := _SILENCE_END.search(line)) and starts:
            pairs.append((starts.pop(0), float(m.group(1))))
    # 只有 start 没有 end：说明静音一直持续到音频结束，给一个很大的 end，交给 plan 收敛
    for leftover in starts:
        pairs.append((leftover, 1e9))
    return [Silence(int(s * 1000), int(min(e, 1e9) * 1000)) for s, e in pairs]


# ---------------------------------------------------------------- 字幕

def _srt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def group_words_into_cues(
    words: list[dict], max_chars: int = 18, max_duration_ms: int = 5000, max_gap_ms: int = 600,
) -> list[dict]:
    """
    把词级时间戳（[{"text","start_ms","end_ms"}]）按"每行不超过 max_chars 字、单条不超过 max_duration_ms、
    词间停顿超过 max_gap_ms 就断句"合并成字幕条。
    """
    cues: list[dict] = []
    current: dict | None = None
    for word in words:
        text = (word.get("text") or "").strip()
        if not text:
            continue
        start, end = int(word.get("start_ms") or 0), int(word.get("end_ms") or 0)
        if end <= start:
            end = start + 200
        if current is None:
            current = {"text": text, "start_ms": start, "end_ms": end}
            continue
        too_long = len(current["text"]) + len(text) > max_chars
        too_slow = end - current["start_ms"] > max_duration_ms
        big_gap = start - current["end_ms"] > max_gap_ms
        if too_long or too_slow or big_gap:
            cues.append(current)
            current = {"text": text, "start_ms": start, "end_ms": end}
        else:
            current["text"] += text
            current["end_ms"] = max(current["end_ms"], end)
    if current:
        cues.append(current)
    return cues


def build_srt(words: list[dict], **kwargs) -> str:
    """词级时间戳 → SRT 文本（序号 / 时间轴 / 文本，空行分隔）"""
    lines: list[str] = []
    for idx, cue in enumerate(group_words_into_cues(words, **kwargs), start=1):
        lines.append(str(idx))
        lines.append(f"{_srt_timestamp(cue['start_ms'])} --> {_srt_timestamp(cue['end_ms'])}")
        lines.append(cue["text"])
        lines.append("")
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def remap_words_after_cut(words: list[dict], keeps: list[tuple[int, int]]) -> list[dict]:
    """
    剪辑后时间轴会变短：把落在保留片段里的词按"已保留时长"重新映射，
    落在被剪静音里的词直接丢弃（那些本来就是气口，不带字）。
    """
    if not keeps:
        return []
    offsets: list[tuple[int, int, int]] = []  # (原起点, 原终点, 新起点)
    cursor = 0
    for start, end in keeps:
        offsets.append((start, end, cursor))
        cursor += end - start

    remapped: list[dict] = []
    for word in words:
        w_start, w_end = int(word.get("start_ms") or 0), int(word.get("end_ms") or 0)
        mid = (w_start + w_end) // 2
        for start, end, new_start in offsets:
            if start <= mid < end:
                remapped.append({
                    **word,
                    "start_ms": new_start + (w_start - start),
                    "end_ms": new_start + (w_end - start),
                })
                break
    return remapped


# ---------------------------------------------------------------- 参数预设

# 三档"剪多狠"。真人口播的实际风格差别很大（知识口播停顿多、带货节奏快），
# 给一个档位比让用户填毫秒更实用；高级参数仍然可以逐项覆盖。
CUT_PRESETS: dict[str, dict] = {
    # 保守：只剪很长的停顿，气口留得多，几乎不会有"抢拍"感
    "gentle": {"min_gap_ms": 400, "padding_ms": 220, "noise_db": -38, "min_silence_s": 0.50},
    # 标准：口播默认值（README/文档里引用的就是这一组）
    "standard": {"min_gap_ms": DEFAULT_MIN_GAP_MS, "padding_ms": DEFAULT_PADDING_MS,
                 "noise_db": -35, "min_silence_s": DEFAULT_SILENCE_THRESHOLD_S},
    # 激进：节奏型短视频用，剪得狠一点，底噪大的录音也能剪
    "aggressive": {"min_gap_ms": 120, "padding_ms": 80, "noise_db": -30, "min_silence_s": 0.25},
}

# 参数合法区间：越界的值不是报错，而是夹到边界——手机录的口播底噪差异很大，
# 用户（或运营）填个 -60dB 只会得到"什么都没剪掉"的困惑，不如直接夹住并回显生效值。
OPTION_BOUNDS = {
    "noise_db": (-50, -15),
    "min_silence_s": (0.15, 2.0),
    "padding_ms": (0, 500),
    "min_gap_ms": (50, 2000),
}


def resolve_options(preset: str = "standard", overrides: dict | None = None) -> dict:
    """把档位 + 用户覆盖项合成一份**已夹紧**的剪辑参数，并把生效值回显给前端。"""
    base = dict(CUT_PRESETS.get(preset) or CUT_PRESETS["standard"])
    base["preset"] = preset if preset in CUT_PRESETS else "standard"
    for key, value in (overrides or {}).items():
        if key not in OPTION_BOUNDS or value is None:
            continue
        low, high = OPTION_BOUNDS[key]
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        clamped = min(high, max(low, number))
        base[key] = int(clamped) if (key.endswith("_ms") or key == "noise_db") else round(clamped, 3)
    return base


# ---------------------------------------------------------------- 口癖（口头禅）剔除
#
# 气口（静音）只是"沉默"的部分，真人说话还有大量**有声音的废字**：
# "嗯"、"呃"、"那个"、"就是"、"然后"。把它们也剪掉，口播才真的像剪过的。
#
# 难点：中文里"那个/这个/就是"既可能是口头禅，也可能是实词
# （"那个视频"、"这就是答案"）。**误剪实词比多留一个口头禅糟糕得多**，所以分级：
#   safe       只剪语气词（嗯/呃/额/啊…），几乎不可能误伤；
#   standard   safe + "那个/这个/就是"，但必须满足上下文条件（挨着明显停顿，或紧挨着重复一次）；
#   aggressive safe + standard + 话语标记（然后/其实/反正/怎么说/对吧…），同样要上下文条件。
#
# 另外两条硬规则：单字持续超过 max_word_ms 的一律不剪（拉长的"嗯～～"其实是情绪，
# 剪掉会像卡帧）；剪完剩下的片段太短时由 plan_keep_segments 的既有兜底处理。

FILLER_PRESETS = ("off", "safe", "standard", "aggressive")

# 纯语气词：单字或少数单字重复（"嗯嗯"）
INTERJECTIONS = frozenset("嗯呃额啊唉唔哦噢咦呀哈呐")
# 语义模糊、要靠上下文才能判定的口头禅
HEDGE_WORDS = frozenset({"那个", "这个", "就是", "那", "这"})
# 话语标记（aggressive 才剪）
DISCOURSE_MARKERS = frozenset({"然后", "其实", "反正", "怎么说", "对吧", "你知道", "这样的话", "所以说"})

# 判定"挨着停顿"的阈值：口头禅前后如果有明显空档，多半是在想词
FILLER_PAUSE_MS = 350
# 单个词超过这个时长就别剪了（拉长的"嗯"带情绪，剪掉像卡帧）
FILLER_MAX_WORD_MS = 900
# 口头禅本身要剪得比静音更贴：两侧只留这么点余量，避免把相邻字的起音削掉
FILLER_PADDING_MS = 60


def _normalize_word(text: str) -> str:
    return "".join(ch for ch in (text or "") if ch.strip())


def _is_interjection(text: str) -> bool:
    """纯语气词：全部字符都是语气词且不超过 3 个字（"嗯"/"嗯嗯"/"啊呃"都算）"""
    return bool(text) and len(text) <= 3 and all(ch in INTERJECTIONS for ch in text)


def detect_filler_words(
    words: list[dict],
    preset: str = "safe",
    pause_ms: int = FILLER_PAUSE_MS,
    max_word_ms: int = FILLER_MAX_WORD_MS,
) -> list[dict]:
    """
    从词级时间戳里挑出"可以剪掉的口癖"，返回 `[{"text","start_ms","end_ms","reason"}]`。

    只做**语义判定**（剪不剪），几何上的余量由 `filler_cut_spans()` 负责 —— 两件事分开才好单测。
    """
    if preset not in FILLER_PRESETS or preset == "off":
        return []

    items = [w for w in (words or []) if _normalize_word(w.get("text"))]
    picked: list[dict] = []

    def gap_before(idx: int) -> int:
        if idx == 0:
            return 1 << 30  # 句首视为"前面是长停顿"
        return int(items[idx]["start_ms"]) - int(items[idx - 1]["end_ms"])

    def gap_after(idx: int) -> int:
        if idx == len(items) - 1:
            return 1 << 30  # 句尾同理
        return int(items[idx + 1]["start_ms"]) - int(items[idx]["end_ms"])

    for idx, word in enumerate(items):
        text = _normalize_word(word.get("text"))
        start, end = int(word.get("start_ms") or 0), int(word.get("end_ms") or 0)
        if end - start > max_word_ms:
            continue

        reason = None
        if _is_interjection(text):
            reason = "语气词"
        elif text in HEDGE_WORDS and preset in ("standard", "aggressive"):
            repeated = (idx + 1 < len(items) and _normalize_word(items[idx + 1].get("text")) == text)
            if repeated:
                reason = "重复的口头禅"
            elif gap_before(idx) >= pause_ms or gap_after(idx) >= pause_ms:
                reason = "停顿旁的口头禅"
        elif text in DISCOURSE_MARKERS and preset == "aggressive":
            if gap_before(idx) >= pause_ms or gap_after(idx) >= pause_ms:
                reason = "停顿旁的话语标记"

        if reason:
            picked.append({"text": text, "start_ms": start, "end_ms": end, "reason": reason})

    return picked


def filler_cut_spans(
    fillers: list[dict], padding_ms: int = DEFAULT_PADDING_MS, filler_padding_ms: int = FILLER_PADDING_MS,
) -> list[tuple[int, int]]:
    """
    把口癖词的时间戳换成"喂给 plan_keep_segments 的剪切区间"。

    `plan_keep_segments` 会给每个剪切区间两侧留 `padding_ms` 的余量；口癖希望留得更少，
    所以这里先把区间**反向加宽** `padding_ms - filler_padding_ms`，
    最终净余量就是 `filler_padding_ms`。这个转换看着绕，但能复用同一套保留片段逻辑，
    不必再写一份"口癖专用"的合并/边界代码。
    """
    widen = max(0, padding_ms - filler_padding_ms)
    spans: list[tuple[int, int]] = []
    for item in fillers or []:
        start = max(0, int(item["start_ms"]) - widen)
        end = max(start, int(item["end_ms"]) + widen)
        spans.append((start, end))
    return spans


def merge_cut_spans(spans: list[tuple[int, int]], extra: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """把静音区间和口癖区间合成一份有序、不重叠的剪切列表（后面的 plan 会再合并一次，这里先保证输入干净）"""
    merged = normalize_silences(list(spans or []) + list(extra or []))
    return [(s.start_ms, s.end_ms) for s in merged]


# 剪完之后至少要留下源片这么多比例的内容，否则视为"剪过头"并放弃口癖剔除。
# 一条几乎空白的成片比"多留两个口头禅"糟糕得多；气口剪得太狠通常说明素材本身有问题，
# 那种情况交给用户换档位，而不是我们擅自把视频剪没。
MIN_KEEP_RATIO_WITH_FILLERS = 0.30


def plan_keeps_with_fillers(
    silences: list[tuple[int, int]] | list[Silence],
    filler_spans: list[tuple[int, int]],
    duration_ms: int,
    min_gap_ms: int = DEFAULT_MIN_GAP_MS,
    padding_ms: int = DEFAULT_PADDING_MS,
    min_keep_ratio: float = MIN_KEEP_RATIO_WITH_FILLERS,
) -> tuple[list[tuple[int, int]], bool]:
    """
    静音 + 口癖一起剪的保留计划。返回 `(keeps, fillers_applied)`。

    只有当"加了口癖剔除之后"仍保留了源片至少 `min_keep_ratio` 的内容才采纳；
    否则退回**只剪气口**的结果（`fillers_applied=False`），并把口癖数量写进 qc 供排查。
    """
    base = plan_keep_segments(silences, duration_ms, min_gap_ms=min_gap_ms, padding_ms=padding_ms)
    if not filler_spans or duration_ms <= 0:
        return base, False

    combined = plan_keep_segments(
        merge_cut_spans(list(silences or []), filler_spans),
        duration_ms, min_gap_ms=min_gap_ms, padding_ms=padding_ms,
    )
    if total_kept_ms(combined) < duration_ms * min_keep_ratio:
        return base, False
    return combined, True


# ---------------------------------------------------------------- FFmpeg 命令

# 字幕 fontconfig 名称：生产镜像用 `apt-get install fonts-noto-cjk`（字体名 Noto Sans CJK SC）。
# 不显式指定字体，libass 的默认字体通常没有中文字形，会烧出「豆腐块」字幕 ——
# 本项目在 R6 已经因为字体踩过一次坑，这里不留第二次机会。
# 换字体不需要改代码：设置 TALKING_HEAD_SUBTITLE_FONT=Noto Sans SC 即可。
DEFAULT_SUBTITLE_FONT = "Noto Sans CJK SC"


def subtitle_style(font_name: str | None = None) -> str:
    """竖屏口播的常见排版：底部居中、留出安全区、描边保证任何背景都看得清"""
    font = (font_name or os.environ.get("TALKING_HEAD_SUBTITLE_FONT") or DEFAULT_SUBTITLE_FONT).strip()
    return (
        # MarginV/Fontsize 是 libass 的脚本坐标单位（默认 PlayResY=288），
        # 24 ≈ 画面高度的 8%，16 ≈ 5.5%（1080x1920 下约 106px 字、160px 下边距）
        f"Alignment=2,MarginV=24,FontName={font},Fontsize=16,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0"
    )


def escape_filter_path(path: str) -> str:
    """
    FFmpeg 滤镜参数里传文件路径要转义：`\\` `:` `'` 这三个字符会破坏滤镜语法
    （Windows 盘符、含冒号的目录名、含单引号的临时目录都会炸）。
    """
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def build_subtitle_burn_filter(srt_path: str, style: str | None = None, fontsdir: str | None = None) -> str:
    """
    生成 libass 烧字幕滤镜（需要 FFmpeg 编译了 libass，自检见 capabilities）。

    fontsdir 一定要传：libass 靠 fontconfig 找字体，容器里没装 fonts-noto-cjk 时
    它会拿一个没有中文字形的回退字体，烧出来是一排豆腐块（本项目 R6 踩过）。
    把本项目**已解析到的中文字体文件所在目录**交给它，字体名用该文件的真实 family name。
    """
    parts = [f"filename='{escape_filter_path(srt_path)}'"]
    if fontsdir:
        parts.append(f"fontsdir='{escape_filter_path(fontsdir)}'")
    parts.append(f"force_style='{style or subtitle_style()}'")
    return "subtitles=" + ":".join(parts)


def build_cut_command(
    input_path: str, out_path: str, keeps: list[tuple[int, int]], fps: int = 30,
    srt_path: str | None = None, metadata: dict[str, str] | None = None,
    crf: int = 20, preset: str = "veryfast",
    subtitle_style_str: str | None = None, fontsdir: str | None = None,
) -> list[str]:
    """
    合成"剪气口 + 可选烧字幕"的 FFmpeg 命令（纯函数，便于单测）。

    与 `ffmpeg_export.export_video` 保持同样的编码参数（libx264/crf20/yuv420p/aac 192k），
    区别是输入不再是逐帧 PNG 而是整段原始 MP4，所以必须显式 `-movflags +faststart`
    让成片能边下边播（口播成片都是直接发平台的）。
    """
    if not keeps:
        raise ValueError("剪辑计划为空，拒绝生成会把视频剪没的命令")

    filter_complex = build_ffmpeg_select_filter(keeps, fps=fps)
    # build_ffmpeg_select_filter 产出 "...[v];...[a]"：字幕只能在重排时间轴之后挂，
    # 否则烧上去的字幕还是原时间轴，剪完就整体错位。
    if srt_path:
        video_part, audio_part = filter_complex.split(";", 1)
        burn = build_subtitle_burn_filter(srt_path, style=subtitle_style_str, fontsdir=fontsdir)
        video_part = video_part.replace("[v]", f",{burn}[v]")
        filter_complex = video_part + ";" + audio_part

    cmd = [
        os.environ.get("FFMPEG_BINARY", "ffmpeg"),
        "-hide_banner", "-nostats", "-y",
        "-i", input_path,
        "-filter_complex", filter_complex,
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-movflags", "+faststart",
    ]
    for key, value in (metadata or {}).items():
        cmd.extend(["-metadata", f"{key}={value}"])
    cmd.append(out_path)
    return cmd


def words_to_ms(words: list[dict], default_word_ms: int = 200) -> list[dict]:
    """
    统一词级时间戳格式。

    本地 TinyASR 返回的是**秒**（{"text","start","end"}），FunASR / faster-whisper 的
    导出同理；本模块内部的 `group_words_into_cues` / `remap_words_after_cut` 用毫秒。
    不统一格式，字幕时间轴就会整体差 1000 倍 —— 这种 bug 在成片里极难一眼看出。
    """
    def _ms(word: dict, key_ms: str, key_s: str) -> int | None:
        if word.get(key_ms) is not None:
            return int(float(word[key_ms]))
        if word.get(key_s) is not None:
            return int(float(word[key_s]) * 1000)
        return None

    result: list[dict] = []
    for word in words or []:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        start = _ms(word, "start_ms", "start")
        end = _ms(word, "end_ms", "end")
        if start is None:
            continue
        if end is None or end <= start:
            end = start + default_word_ms
        result.append({"text": text, "start_ms": max(0, start), "end_ms": max(0, end)})
    result.sort(key=lambda w: w["start_ms"])
    return result
