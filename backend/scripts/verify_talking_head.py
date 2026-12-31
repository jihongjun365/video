#!/usr/bin/env python3
"""真人口播一键剪辑的**真实**自检脚本 —— 造一条带气口的样片，跑完整链路，报数字而不是报"应该可以"。

为什么需要它：单元测试只能验证纯逻辑（剪辑计划、SRT、滤镜串），
真正的 `silencedetect` / `裁切` / `烧字幕` 依赖服务器上的 FFmpeg 构建。
这个脚本在**你的服务器上**跑一遍，就能知道这台机器的 FFmpeg 到底能不能干这活。

用法：

    cd backend
    python scripts/verify_talking_head.py            # 默认输出到临时目录，跑完清理
    python scripts/verify_talking_head.py --keep     # 保留样片，便于人工看效果

期望输出（全部为 PASS 才算这台机器能上一键剪辑）：

    [1] FFmpeg 能力    PASS/FAIL  ffmpeg=True silencedetect=True libass=True
    [2] 生成样片        PASS      12.0s 1080x1920，两段 2s 静音
    [3] 静音检测        PASS      检出 2 段，误差 <= 250ms
    [4] 剪辑计划        PASS      保留 8.0s / 剪掉 33%
    [5] 真实裁切        PASS      成片 8.0s（源片 12.0s）
    [6] 字幕烧制        PASS      底部检出字幕亮像素
    [7] 中文字体        PASS      Noto Sans SC @ /usr/share/fonts/...

任何一项 FAIL 都会打印可执行的修复建议，不会只说"失败了"。
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

from app import talking_head, talking_head_service  # noqa: E402

# 样片结构：说话(0-3.5s) 静音(3.5-5.5s) 说话(5.5-8s) 静音(8-10s) 说话(10-12s)
SPEECH_SEGMENTS = [(0.0, 3.5), (5.5, 8.0), (10.0, 12.0)]
SILENCE_GAPS = [(3.5, 5.5), (8.0, 10.0)]
TOTAL_S = 12.0


def _ffmpeg() -> str:
    return os.environ.get("FFMPEG_BINARY", "ffmpeg")


def build_sample(out_path: str) -> None:
    """合成一条"有说话有气口"的竖屏样片：画面用纯色，音轨是间隙式正弦音。

    做法：先给每段人声做 adelay（放到时间轴正确位置）+ apad（补齐到全长），再 amix 混起来。
    这样得到的就是"说话 - 静音 - 说话 - 静音 - 说话"，与真实口播的气口结构一致。
    """
    tmpdir = tempfile.mkdtemp(prefix="th_seg_")
    try:
        tracks = []
        for idx, (start, end) in enumerate(SPEECH_SEGMENTS):
            seg = os.path.join(tmpdir, f"seg{idx}.wav")
            delay_ms = int(start * 1000)
            subprocess.run([
                _ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={end - start:.3f}",
                "-af", (
                    f"volume=0.5,adelay={delay_ms}|{delay_ms},"
                    f"apad=whole_dur={TOTAL_S},atrim=0:{TOTAL_S}"
                ),
                "-ac", "1", "-c:a", "pcm_s16le", seg,
            ], check=True)
            tracks.append(seg)

        timeline = os.path.join(tmpdir, "timeline.wav")
        inputs: list[str] = []
        for track in tracks:
            inputs += ["-i", track]
        mix_inputs = "".join(f"[{i}:a]" for i in range(len(tracks)))
        subprocess.run([
            _ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *inputs,
            "-filter_complex", f"{mix_inputs}amix=inputs={len(tracks)}:normalize=0:duration=longest[aout]",
            "-map", "[aout]", "-t", f"{TOTAL_S}", "-ac", "1", "-c:a", "pcm_s16le", timeline,
        ], check=True)

        subprocess.run([
            _ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=0x223344:s=1080x1920:r=30:d={TOTAL_S}",
            "-i", timeline,
            "-map", "0:v", "-map", "1:a",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-shortest", out_path,
        ], check=True)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def report(name: str, ok: bool, detail: str, fix: str = "") -> bool:
    print(f"[{name}] {'PASS' if ok else 'FAIL'}  {detail}")
    if not ok and fix:
        print(f"        修复建议：{fix}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="保留生成的样片与成片")
    parser.add_argument("--workdir", default=None, help="指定工作目录（默认临时目录）")
    args = parser.parse_args()

    workdir = args.workdir or tempfile.mkdtemp(prefix="th_verify_")
    os.makedirs(workdir, exist_ok=True)
    failures = 0

    caps = talking_head_service.capabilities()
    ok = report(
        "1 FFmpeg 能力", caps["ready"] and caps["libass"],
        f"ffmpeg={caps['ffmpeg']} silencedetect={caps['silencedetect']} libass={caps['libass']} asr={caps['asr']}",
        "apt-get install -y ffmpeg fonts-noto-cjk",
    )
    failures += 0 if ok else 1
    if not caps["ready"]:
        print(f"\n工作目录：{workdir}（保留样片请加 --keep）")
        return 1

    source = os.path.join(workdir, "sample_source.mp4")
    build_sample(source)
    info = talking_head_service.probe_source(source)
    ok = report(
        "2 生成样片", abs(info["duration_ms"] / 1000 - TOTAL_S) < 0.5,
        f'{info["duration_ms"] / 1000:.2f}s {info["width"]}x{info["height"]} fps={info["fps"]}',
        "FFmpeg 无法合成样片：请确认构建包含 libx264 与 lavfi",
    )
    failures += 0 if ok else 1

    silences = talking_head_service.detect_silences(source, noise_db=-35, min_silence_s=0.35)
    detected = [(s.start_ms, s.end_ms) for s in silences]
    expected = [(int(a * 1000), int(b * 1000)) for a, b in SILENCE_GAPS]
    ok = len(detected) == len(expected) and all(
        abs(d[0] - e[0]) <= 250 and abs(d[1] - e[1]) <= 250 for d, e in zip(detected, expected)
    )
    report("3 静音检测", ok, f"期望 {expected} / 实检 {detected}", "检查源片音轨；底噪大的素材要调 noise_db")
    failures += 0 if ok else 1

    resolved = talking_head.resolve_options("standard")
    keeps = talking_head.plan_keep_segments(
        silences, info["duration_ms"],
        min_gap_ms=resolved["min_gap_ms"], padding_ms=resolved["padding_ms"],
    )
    kept_ms = talking_head.total_kept_ms(keeps)
    ratio = talking_head.cut_ratio(keeps, info["duration_ms"])
    ok = 0 < kept_ms < info["duration_ms"]
    report("4 剪辑计划", ok, f"保留 {kept_ms / 1000:.2f}s / 剪掉 {ratio * 100:.1f}% 片段数={len(keeps)}")
    failures += 0 if ok else 1

    # 字幕：直接构造 SRT（这里不测 ASR，ASR 是否需要另见 capabilities().asr）
    words = talking_head.words_to_ms([
        {"text": "这是", "start": 0.2, "end": 0.6},
        {"text": "一段", "start": 0.6, "end": 1.0},
        {"text": "口播测试", "start": 1.0, "end": 2.0},
    ])
    remapped = talking_head.remap_words_after_cut(words, keeps)
    srt_path = talking_head_service.write_srt(talking_head.build_srt(remapped), workdir)

    out_path = os.path.join(workdir, "sample_cut.mp4")
    talking_head_service.render_cut(source, out_path, keeps, info["fps"], srt_path, {"ai_generated": "true"})
    out_info = talking_head_service.probe_source(out_path)
    ok = abs(out_info["duration_ms"] - kept_ms) <= 600
    report("5 真实裁切", ok, f"成片 {out_info['duration_ms'] / 1000:.2f}s（源片 {info['duration_ms'] / 1000:.2f}s，计划 {kept_ms / 1000:.2f}s）")
    failures += 0 if ok else 1

    # 烧字幕是否真的进了成片：用像素判断，不看 FFmpeg 退出码（退出码 0 也可能没烧上）
    check = talking_head_service.check_subtitle_pixels(out_path, 0.8, workdir)
    ok = bool(check.get("appears_burned"))
    report("6 字幕烧制", ok,
           f"底部亮像素={check.get('bright_pixels_bottom_band')}（{check.get('note') or '有字幕像素'}）"
           if check.get("checked") else str(check.get("reason")),
           "ffmpeg -filters | grep subtitles 需要 libass；字体需 fonts-noto-cjk 或 CJK_FONT_PATH")
    failures += 0 if ok else 1
    font = talking_head_service.resolve_subtitle_font()
    report("7 中文字体", bool(font),
           f"{font.get('family')} @ {font.get('fontsdir')}" if font else "没有可用的中文字体文件",
           "apt-get install -y fonts-noto-cjk 或设置 CJK_FONT_PATH=/绝对路径/字体.ttf")
    failures += 0 if font else 1

    print(f"\n工作目录：{workdir}")
    if not args.keep:
        shutil.rmtree(workdir, ignore_errors=True)
        print("已清理（加 --keep 可保留样片与成片）")
    print("\n结论：" + ("这台机器可以开启真人口播一键剪辑" if failures == 0 else f"有 {failures} 项未通过，先按上面的建议修"))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
