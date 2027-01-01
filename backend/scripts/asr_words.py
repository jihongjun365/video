#!/usr/bin/env python3
"""把一段音频转成**词级时间戳 JSON** —— `TALKING_HEAD_ASR_CMD` 的官方样例脚本。

## 它解决什么问题

真人口播的「自动字幕」需要词级时间戳（每个词的开始/结束毫秒），而不是整段文字。
本项目内置的 TinyASR 是可选的（需要原生库 + 模型文件），大多数部署上并没有编译它，
结果就是「一键剪辑」能剪气口、但生成不了字幕。

这个脚本让"接上真实字幕"变成两行配置：

```bash
pip install faster-whisper          # CPU 上 small 模型对这个场景足够
# backend/.env
TALKING_HEAD_ASR_CMD='python /app/scripts/asr_words.py'
```

后端会带着一个 16k 单声道 wav 的路径调用它，读它 stdout 上的 JSON。

## 输出的 JSON 约定

```json
[{"text": "今天", "start": 0.32, "end": 0.58}, {"text": "聊聊", "start": 0.58, "end": 0.94}]
```

- `start` / `end` 单位是**秒**（后端 `words_to_ms()` 会自动换成毫秒；写毫秒用 `start_ms` 也认）；
- 词按时间升序；
- **错误信息一律走 stderr + 非零退出码**，stdout 只能有 JSON —— 调用方先看退出码，再解析 stdout。

## 自检

```bash
python scripts/asr_words.py --check     # 打印本机可用的后端与模型配置，不转写
```

## 换成 FunASR

```bash
TALKING_HEAD_ASR_CMD='python /app/scripts/asr_words.py --backend funasr --model paraformer-zh'
```
（`funasr` 需要 `pip install funasr modelscope`，模型会在首次运行时下载，体积比 faster-whisper 大。）

## 如实说明

- 本脚本的转写逻辑按 faster-whisper 1.2.x / FunASR 的公开 API 编写，
  **作者沙盒里没有安装这两个包、也没有模型**，所以真实的识别质量未在开发环境验证；
  沙盒里验证的是：依赖缺失时的报错行为、JSON 契约、以及与后端 `TALKING_HEAD_ASR_CMD` 钩子的完整链路
  （见 `docs/RESEARCH_TALKING_HEAD_2026-12-31.md`）。
- 模型下载走 HuggingFace / ModelScope，需要你的服务器能访问对应域名。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_MODEL = os.environ.get("ASR_WHISPER_MODEL", "small")
DEFAULT_LANGUAGE = os.environ.get("ASR_WHISPER_LANG", "zh")
DEFAULT_DEVICE = os.environ.get("ASR_WHISPER_DEVICE", "cpu")
DEFAULT_COMPUTE_TYPE = os.environ.get("ASR_WHISPER_COMPUTE_TYPE", "int8")

# 退出码：调用方（talking_head_service）只按退出码判成败，所以要能区分"环境没装"和"转写失败"
EXIT_OK = 0
EXIT_ENV = 2      # 依赖缺失 / 参数不对：属于部署问题，改环境即可
EXIT_FAILED = 3   # 转写过程失败：属于数据/运行时问题


def has_module(name: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(name) is not None


def available_backends() -> dict:
    return {"faster-whisper": has_module("faster_whisper"), "funasr": has_module("funasr")}


# ---------------------------------------------------------------- 词表整理（纯函数，可单测）

def _clean_word(text: str) -> str:
    # faster-whisper 的词带前导空格（" 今天"），下游按字符数分行，空格会让字幕多出空位
    return (text or "").strip()


def segments_to_words(segments) -> list[dict]:
    """
    把各家的识别结果统一成 `[{"text", "start", "end"}]`（秒）。

    兼容两种形状：
    1. faster-whisper：segment 是对象，`segment.words` 里每个词有 `.word/.start/.end`；
    2. 字典形式：`{"words": [{"word"/"text", "start", "end"}]}` 或 `{"start","end","text"}`（无词级时降级用整句）。

    没有词级时间戳时**降级用整句的 start/end**，而不是丢掉这句话 —— 丢掉就等于字幕缺行。
    """
    words: list[dict] = []
    for seg in segments or []:
        seg_words = None
        if isinstance(seg, dict):
            seg_words = seg.get("words")
        else:
            seg_words = getattr(seg, "words", None)

        if seg_words:
            for item in seg_words:
                if isinstance(item, dict):
                    text = item.get("word") or item.get("text") or ""
                    start, end = item.get("start"), item.get("end")
                else:
                    text = getattr(item, "word", "") or getattr(item, "text", "")
                    start, end = getattr(item, "start", None), getattr(item, "end", None)
                text = _clean_word(text)
                if not text or start is None:
                    continue
                end = float(end) if end is not None else float(start) + 0.2
                words.append({"text": text, "start": round(float(start), 3), "end": round(float(end), 3)})
            continue

        # 降级：整句时间戳（至少让字幕有内容，只是不逐词）
        if isinstance(seg, dict):
            text = _clean_word(seg.get("text") or "")
            start, end = seg.get("start"), seg.get("end")
        else:
            text = _clean_word(getattr(seg, "text", ""))
            start, end = getattr(seg, "start", None), getattr(seg, "end", None)
        if text and start is not None:
            end = float(end) if end is not None else float(start) + 0.2
            words.append({"text": text, "start": round(float(start), 3), "end": round(float(end), 3)})

    words.sort(key=lambda w: w["start"])
    return words


# ---------------------------------------------------------------- 转写后端

def transcribe_faster_whisper(wav: str, model: str, language: str, device: str, compute_type: str) -> list[dict]:
    from faster_whisper import WhisperModel  # 延迟导入：没装这个包时也要能 --check / 给出可读报错

    engine = WhisperModel(model, device=device, compute_type=compute_type)
    segments, _info = engine.transcribe(
        wav,
        language=language or None,
        word_timestamps=True,   # 口播字幕必须有词级时间戳
        vad_filter=True,        # 口播里的长静音不交给模型猜，剪气口之后本来也没多少
        beam_size=5,
    )
    return segments_to_words(list(segments))


def transcribe_funasr(wav: str, model: str, language: str, device: str, compute_type: str) -> list[dict]:
    from funasr import AutoModel

    # FunASR 的 paraformer-zh 在 sentence_timestamp 模式下能给出字级时间戳
    engine = AutoModel(model=model or "paraformer-zh", device=device)
    result = engine.generate(input=wav, sentence_timestamp=True)
    words: list[dict] = []
    for item in result or []:
        sentence_info = item.get("sentence_info") or []
        if sentence_info:
            for sentence in sentence_info:
                for ch in sentence.get("timestamp") or []:
                    # FunASR 的 timestamp 是 [start_ms, end_ms] + 单字文本
                    if isinstance(ch, dict) and ch.get("text") and ch.get("timestamp"):
                        start_ms, end_ms = ch["timestamp"][:2]
                        words.append({
                            "text": ch["text"],
                            "start": round(start_ms / 1000, 3),
                            "end": round(end_ms / 1000, 3),
                        })
        elif item.get("text"):
            # 没有字级时间戳时降级为整句（不丢内容）
            words.append({"text": _clean_word(item["text"]), "start": 0.0, "end": 0.0})
    return words


def transcribe(wav: str, backend: str, model: str, language: str, device: str, compute_type: str) -> list[dict]:
    if not Path(wav).exists():
        raise FileNotFoundError(f"音频文件不存在：{wav}")

    if backend == "auto":
        ready = available_backends()
        if ready["faster-whisper"]:
            backend = "faster-whisper"
        elif ready["funasr"]:
            backend = "funasr"
        else:
            raise RuntimeError(
                "没有可用的 ASR 后端：请安装 faster-whisper（推荐）或 funasr：\n"
                "  pip install faster-whisper\n"
                "然后用 `python scripts/asr_words.py --check` 自检"
            )

    if backend == "faster-whisper":
        return transcribe_faster_whisper(wav, model, language, device, compute_type)
    if backend == "funasr":
        return transcribe_funasr(wav, model, language, device, compute_type)
    raise RuntimeError(f"不认识的后端：{backend}（可选：auto / faster-whisper / funasr）")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="音频 → 词级时间戳 JSON（TALKING_HEAD_ASR_CMD 样例）")
    parser.add_argument("wav", nargs="?", help="16k 单声道 wav 路径（后端会自动传进来）")
    parser.add_argument("--backend", default="auto", choices=["auto", "faster-whisper", "funasr"])
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"模型名/路径（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--language", default=DEFAULT_LANGUAGE, help="语言代码（默认 zh）")
    parser.add_argument("--device", default=DEFAULT_DEVICE, help="cpu / cuda（默认 cpu）")
    parser.add_argument("--compute-type", default=DEFAULT_COMPUTE_TYPE, help="int8 / float16（默认 int8）")
    parser.add_argument("--check", action="store_true", help="只打印环境自检结果，不转写")
    args = parser.parse_args(argv)

    if args.check:
        ready = available_backends()
        print(json.dumps({
            "backends": ready,
            "ready": any(ready.values()),
            "model": args.model,
            "language": args.language,
            "device": args.device,
            "compute_type": args.compute_type,
            "hint": None if any(ready.values()) else "pip install faster-whisper",
        }, ensure_ascii=False, indent=2))
        return EXIT_OK

    if not args.wav:
        print("缺少音频路径。用法：python scripts/asr_words.py /path/audio.wav", file=sys.stderr)
        return EXIT_ENV

    try:
        words = transcribe(args.wav, args.backend, args.model, args.language, args.device, args.compute_type)
    except (RuntimeError, FileNotFoundError, ImportError) as e:
        # 环境类问题（没装包 / 模型/文件缺失）：叫 EXIT_ENV，部署侧看到就知道要改环境
        print(f"[asr_words] {e}", file=sys.stderr)
        return EXIT_ENV
    except Exception as e:  # noqa: BLE001 —— 转写失败也要给调用方一个明确的退出码
        print(f"[asr_words] 转写失败：{type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_FAILED

    if not words:
        # 识别出空结果不能当成成功：调用方会以为"有字幕"却写不出内容
        print("[asr_words] 没有识别到任何词（音频可能是静音或模型不匹配）", file=sys.stderr)
        return EXIT_FAILED

    json.dump(words, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
