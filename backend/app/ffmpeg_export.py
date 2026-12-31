"""
FFmpeg 导出封装 —— 对应 PRD 第七章诊断出的编码参数问题，这里直接用修复后的参数。

【如实说明】
下面用的是标准 FFmpeg（libx264 + crf），这是生产环境的推荐参数。
本项目在作者本地沙盒环境验证 PoC 时，沙盒自带的是裁剪版 FFmpeg（不支持 libx264/crf），
当时临时改用了 libopenh264 + 固定码率。部署这个项目时，请确认服务器上安装的是
标准/完整版 FFmpeg（apt install ffmpeg 或从官网下载的完整构建），
才能用到下面这套参数；如果你的环境也是裁剪版 FFmpeg，请把 vcodec 换成
服务器上 `ffmpeg -encoders | grep 264` 实际能看到的编码器名称。
"""
import ffmpeg


def export_video(frames_glob: str, fps: int, audio_path: str | None, out_path: str, vertical: bool = True) -> None:
    video_in = ffmpeg.input(frames_glob, framerate=fps)
    video = video_in.video

    output_kwargs = dict(
        vcodec="libx264",
        crf=20,              # 修复第七章诊断的码率过低问题：CRF模式替代固定低码率
        preset="slow",        # 同码率下压缩效率更高
        pix_fmt="yuv420p",    # 保证各平台播放器兼容性
    )

    if audio_path:
        audio_in = ffmpeg.input(audio_path)
        audio = audio_in.audio.filter("aresample", 44100)  # 修复第七章诊断的采样率过低问题
        (
            ffmpeg
            .output(video, audio, out_path, acodec="aac", audio_bitrate="192k", shortest=None, **output_kwargs)
            .overwrite_output()
            .run(quiet=True)
        )
    else:
        (
            ffmpeg
            .output(video, out_path, **output_kwargs)
            .overwrite_output()
            .run(quiet=True)
        )


def probe_video(path: str) -> dict:
    """质检：对应 PRD 第八章 qc_check.py 的逻辑"""
    probe = ffmpeg.probe(path)
    v = next(s for s in probe["streams"] if s["codec_type"] == "video")
    a = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)

    issues = []
    bit_rate = int(v.get("bit_rate", 0) or 0)
    if bit_rate and bit_rate < 1_500_000:
        issues.append(f"视频码率偏低: {bit_rate} bps，建议>=2000kbps")
    if a:
        sr = int(a.get("sample_rate", 0) or 0)
        if sr and sr < 44100:
            issues.append(f"音频采样率过低: {sr} Hz，建议44100Hz")

    return {
        "pass": len(issues) == 0,
        "issues": issues,
        "duration_sec": float(probe["format"]["duration"]),
        "resolution": f'{v.get("width")}x{v.get("height")}',
        "video_bitrate": bit_rate,
    }
