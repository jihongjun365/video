"""
字幕对齐与配音质检 —— 纯 Python 逻辑，不依赖任何原生库，可独立单元测试。

【为什么需要这个模块】
项目原先的字幕时间戳由 `script_builder.estimate_word_timestamps` 按「字数等比分配」估算。
中文 TTS 的语速并不均匀（标点停顿、数字、中英混读、重音），估算出来的逐字高亮会和真实
语音逐渐漂移。TinyASR 的文件模式会返回每个词的 `{"text","start","end"}`（秒），
于是可以拿到真实时间轴，把「我们自己写的原文」重新对齐上去。

【关键设计：用 ASR 的时间，不用 ASR 的字】
TinyASR 中文 CER 约 10~13%（FLEURS 10.0 / Common Voice 17 13.1），
直接把它转写的文本当字幕会出现错别字。所以这里做的是「强制对齐」：
 - 先把 ASR 词序列展开成逐字时间轴；
 - 再用 difflib 把「原文」与「ASR 文本」做字符级最长公共子序列匹配；
 - 命中的字直接拿 ASR 时间，未命中的字在前后锚点之间按字数插值。
字幕文字始终来自原文，ASR 只提供时间。
"""
import difflib
import re

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_WORDISH = re.compile(r"[0-9a-zA-Z\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

# 低于这个相似度就认为「念出来的不是这段文案」，需要提示用户
QA_SIMILARITY_WARN = 0.55


def _keep_char(ch: str) -> bool:
    return bool(_WORDISH.match(ch))


def normalize(text: str) -> tuple[str, list[int]]:
    """只保留可发音字符（汉字/字母/数字），返回 (规范化字符串, 每个字符在原文中的下标)"""
    chars, index_map = [], []
    for i, ch in enumerate(text):
        if _keep_char(ch):
            chars.append(ch.lower())
            index_map.append(i)
    return "".join(chars), index_map


def asr_char_timeline(asr_words: list[dict]) -> tuple[str, list[tuple[int, int]]]:
    """
    把 ASR 词序列展开成「逐字时间轴」：
    一个词的时长按它的字符数平均分给每个字符（中文词通常 1~3 字）。
    返回 (规范化文本, [(start_ms, end_ms), ...])
    """
    text_parts: list[str] = []
    times: list[tuple[int, int]] = []
    for w in asr_words or []:
        word = str(w.get("text") or "")
        norm = [c for c in word if _keep_char(c)]
        if not norm:
            continue
        start = float(w.get("start") or 0.0) * 1000.0
        end = float(w.get("end") or 0.0) * 1000.0
        if end <= start:
            end = start + max(60.0, 120.0 * len(norm))
        step = (end - start) / len(norm)
        for k, c in enumerate(norm):
            text_parts.append(c.lower())
            times.append((int(round(start + step * k)), int(round(start + step * (k + 1)))))
    return "".join(text_parts), times


def _interpolate_gap(times: list[tuple[int, int]], idxs: list[int], lo: int, hi: int) -> None:
    """把 idxs 里这批未命中的字，在 lo/hi 两个已对齐锚点之间按顺序摊开"""
    if not idxs:
        return
    span_start, span_end = times[lo][1], times[hi][0]
    if span_end <= span_start:
        span_end = span_start + 60 * len(idxs)
    step = (span_end - span_start) / len(idxs)
    for k, i in enumerate(idxs):
        times[i] = (int(round(span_start + step * k)), int(round(span_start + step * (k + 1))))


def align_script_to_words(text: str, asr_words: list[dict], total_duration_ms: int | None = None) -> list[dict] | None:
    """
    用 ASR 词时间轴对齐原文，返回与 `estimate_word_timestamps` 同结构的逐字时间戳。
    ASR 结果为空/不可用时返回 None，由调用方回退到估算（不要静默假装对齐成功）。
    """
    asr_text, asr_times = asr_char_timeline(asr_words)
    script_norm, index_map = normalize(text)
    if not script_norm or not asr_text:
        return None

    char_times: list[tuple[int, int] | None] = [None] * len(script_norm)
    matcher = difflib.SequenceMatcher(None, script_norm, asr_text, autojunk=False)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            char_times[block.a + k] = asr_times[block.b + k]

    matched = [i for i, t in enumerate(char_times) if t is not None]
    if not matched:
        return None

    # 头部未命中：从第一个锚点往前回推
    head = list(range(0, matched[0]))
    if head:
        first_start = char_times[matched[0]][0]
        step = first_start / len(head)
        for k, i in enumerate(head):
            char_times[i] = (int(round(step * k)), int(round(step * (k + 1))))

    # 中间空洞：在前后锚点之间摊开
    for left, right in zip(matched, matched[1:]):
        gap = list(range(left + 1, right))
        if gap:
            _interpolate_gap(char_times, gap, left, right)

    # 尾部未命中：从最后一个锚点往后按平均字长延伸
    tail = list(range(matched[-1] + 1, len(script_norm)))
    if tail:
        last_end = char_times[matched[-1]][1]
        avg = max(60, int((last_end - char_times[matched[0]][0]) / max(1, len(matched))))
        for k, i in enumerate(tail):
            char_times[i] = (last_end + avg * k, last_end + avg * (k + 1))

    # 保证单调递增，并裁剪到音频总时长内
    words: list[dict] = []
    prev_end = 0
    limit = int(total_duration_ms) if total_duration_ms else None
    for norm_i, original_i in enumerate(index_map):
        start, end = char_times[norm_i] or (prev_end, prev_end + 60)
        start = max(start, prev_end)
        end = max(end, start + 20)
        if limit:
            start = min(start, limit)
            end = min(max(end, start + 20), limit)
        words.append({"text": text[original_i], "start_ms": start, "end_ms": end})
        prev_end = end
    return words


def qa_report(text: str, asr_words: list[dict], audio_duration_ms: int | None = None) -> dict:
    """
    配音质检：把 ASR 转写和原文比对，暴露「配音念错/被截断/根本没念」这类问题。
    100 条/天自动出片时，这是唯一能自动发现 TTS 事故的手段。
    """
    script_norm, _ = normalize(text)
    asr_text, asr_times = asr_char_timeline(asr_words)
    if not asr_text:
        return {"similarity": 0.0, "warnings": ["ASR 未识别到任何语音（音频可能是静音或纯音乐）"], "asr_text": ""}

    similarity = difflib.SequenceMatcher(None, script_norm, asr_text, autojunk=False).ratio()
    warnings: list[str] = []
    if similarity < QA_SIMILARITY_WARN:
        warnings.append(
            f"转写与原文相似度仅 {similarity:.0%}，配音内容可能与文案不符（念错、串词或截断）"
        )
    if audio_duration_ms and asr_times:
        last_end = asr_times[-1][1]
        if last_end < audio_duration_ms * 0.5:
            warnings.append(
                f"语音在 {last_end/1000:.1f}s 结束，但音频长 {audio_duration_ms/1000:.1f}s，可能有大段静音"
            )
    return {
        "similarity": round(similarity, 4),
        "asr_text": asr_text[:200],
        "speech_end_ms": asr_times[-1][1] if asr_times else None,
        "warnings": warnings,
    }
