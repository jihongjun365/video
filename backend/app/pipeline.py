"""
任务编排 —— 文案 -> 分镜脚本 -> TTS配音 -> 渲染帧 -> FFmpeg导出 -> 质检。

P0 升级：任务状态已改为 SQLite 持久化（db.task_states），不再是进程内 TASKS 字典，
服务重启后任务状态不丢失，多 worker 部署也能读到同一份状态。
P0 合规：两条渲染路径导出视频时均写入 AI 隐式标识元数据（ai_disclosure.py）。
P1 模式：创作模式通过注册表字段（accepts_portrait/accepts_scene_media）控制素材生效，
主流程不写 `if mode_id == "xxx"` 特殊分支（见 AGENT_RULES.md 规则二）。
"""
import asyncio
import json
import logging
import os
import shutil
import time
import uuid

from . import ai_disclosure, asr_alignment, creation_modes, db, ffmpeg_export, pricing, script_builder, text_layout, tts
from .hyperframes_renderer import render_hyperframes_video_frames
from .renderer import render_video_frames
from .styles import StylePack, get_style

STORAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage")
os.makedirs(STORAGE_DIR, exist_ok=True)


_billing_logger = logging.getLogger("billing")


def _build_usage(
    kind: str, started: float, output_path: str | None = None, tts_chars: int = 0,
    output_duration_ms: int = 0, source_bytes: int = 0,
) -> dict:
    """
    真实用量：机时按墙钟时间（含 TTS、渲染、编码、质检整段），字数/体积都是实测值。

    【如实说明】墙钟时间在多任务并发时会低估 CPU 成本；需要更准就得按 cgroup/psutil 采 CPU 时间，
    本机单 worker 串行的场景下墙钟时间就是成本上限，先按这个口径来。
    """
    output_bytes = os.path.getsize(output_path) if output_path and os.path.exists(output_path) else 0
    return {
        "kind": kind,
        "machine_seconds": round(max(0.0, time.monotonic() - started), 2),
        "tts_chars": int(tts_chars),
        "output_bytes": output_bytes,
        "source_bytes": int(source_bytes),
        "output_duration_ms": int(output_duration_ms or 0),
    }


def _settle(task_id: str, user_id: str | None, credits_used: int, usage: dict) -> dict | None:
    """记用量 + 动态定价结算（多退少补）。结算失败绝不能让任务本身失败。"""
    try:
        # 关键：先保住已有账单再写用量。worker 重试/管理端重跑会走到这里第二次，
        # 如果把带 settlement 的 usage 整块覆盖掉，结算就会以为"还没结过"而重复退钱。
        existing = (db.get_task_state(task_id) or {}).get("usage") or {}
        merged = dict(usage)
        if isinstance(existing.get("settlement"), dict):
            merged["settlement"] = existing["settlement"]
        db.update_task_state(task_id, usage=merged)
        if pricing.get_mode() != "dynamic":
            return None
        settlement = pricing.settle_task(task_id, user_id, credits_used, usage)
        _billing_logger.info(
            "task settled", extra={
                "task_id": task_id, "charged": settlement.get("charged"),
                "credits": settlement.get("credits"), "refunded": settlement.get("refunded"),
                "cost_yuan": settlement.get("cost_yuan"),
            },
        )
        return settlement
    except Exception as e:      # 账可以后面补，成片不能因为算钱失败而丢
        _billing_logger.warning("结算失败（成片保留）: %s", e, extra={"task_id": task_id})
        return None


def create_task() -> str:
    task_id = uuid.uuid4().hex[:12]
    db.create_task_state(task_id)
    return task_id


def get_task(task_id: str) -> dict | None:
    return db.get_task_state(task_id)


async def _heartbeat(task_id: str, interval: float = 60.0) -> None:
    """
    渲染期间定期刷新 task_states.updated_at。
    没有心跳的话，长时间渲染的任务会被 db.reap_stale_tasks() 当成卡死任务误杀。
    """
    try:
        while True:
            await asyncio.sleep(interval)
            db.touch_task_state(task_id)
    except asyncio.CancelledError:
        return


async def run_task(payload: dict) -> None:
    """
    渲染队列的统一入口：worker 与进程内 BackgroundTasks 都调它。

    payload 里的 `kind` 决定跑哪条流水线（缺省 video = 改造前的行为，老队列数据仍然能跑）：
    - `video`：文案 → 配音 → 逐帧渲染 → FFmpeg 导出；
    - `talking_head`：真人拍摄的源片 → 气口检测 → 裁切（+ 可选烧字幕）。
    这样加新流水线不需要改 render_worker / 队列结构，也不会破坏已入队的旧 payload。
    """
    kind = (payload.get("kind") or "video").strip()
    kwargs = {k: v for k, v in payload.items() if k != "kind"}
    if kind == "talking_head":
        await run_talking_head(**kwargs)
        return
    await run_pipeline(**kwargs)


async def run_talking_head(
    task_id: str, source_id: str, user_id: str | None = None, credits_used: int = 0,
    options: dict | None = None, burn_subtitles: bool = True,
) -> None:
    """
    真人口播「一键剪辑」流水线：源片是用户自己拍的，我们只做两件事 ——
    剪掉气口（静音）和生成/烧入字幕。

    与文案生成流水线的区别：
    - 不调 TTS、不画帧，成片就是用户自己的画面，只是被剪短 + 加字幕；
    - 因此也不碰内容审核的文本入口（没有文本输入）；但如果启用外部 ASR 生成的字幕
      会写回文件（task_dir/subtitles.srt）供用户下载，属于可追溯的中间产物。

    合规：导出时仍然写入 AI 隐式标识元数据（字幕由 AI 生成，成片属于 AI 辅助加工产物），
    与其它路径保持一致，不做例外。
    """
    from . import talking_head, talking_head_service

    task_dir = os.path.join(STORAGE_DIR, task_id)
    os.makedirs(task_dir, exist_ok=True)
    db.update_task_state(task_id, status="running")
    heartbeat = asyncio.create_task(_heartbeat(task_id))
    started = time.monotonic()

    try:
        meta = talking_head_service.read_meta(source_id)
        if not meta:
            raise ValueError("源片不存在（或已过期），请重新上传")
        if user_id and meta.get("user_id") != user_id:
            raise ValueError("源片不属于当前账号")

        source_file = talking_head_service.source_path(source_id)
        caps = talking_head_service.require_ready()
        resolved = talking_head.resolve_options((options or {}).get("preset"), options)
        # 口癖剔除档位（off/safe/standard/aggressive）；口癖识别依赖词级时间戳，也就是必须有 ASR
        filler_preset = str((options or {}).get("fillers") or "off").strip().lower()
        if filler_preset not in talking_head.FILLER_PRESETS:
            filler_preset = "off"
        want_fillers = filler_preset != "off"

        db.update_task_state(task_id, stage="读取视频信息")
        info = await asyncio.to_thread(talking_head_service.probe_source, source_file)
        db.update_task_state(task_id, stage="检测气口（静音区间）")
        silences = await asyncio.to_thread(
            talking_head_service.detect_silences,
            source_file, resolved["noise_db"], resolved["min_silence_s"],
        )
        # （保留片段在下面和有口癖时一起算：plan_keeps_with_fillers）

        # ② 字幕：能烧就烧；不能烧要如实说明原因，而不是静默出一版"没字幕"的成片
        subtitle = {"burned": False, "reason": None, "provider": None, "cue_count": 0, "srt_path": None}
        srt_path = None
        cues: list[dict] = []
        words: list[dict] = []
        words_provider = None
        # 剔口癖也要词级时间戳：即使不烧字幕，只要开了口癖就得跑一次 ASR
        need_words = bool(burn_subtitles or want_fillers)
        if need_words and not caps["asr"]["available"]:
            subtitle["reason"] = (
                "未启用语音识别（TinyASR 未就绪且未配置 TALKING_HEAD_ASR_CMD）："
                + ("无法自动生成字幕；" if burn_subtitles else "")
                + ("口癖剔除也需要词级时间戳，本次跳过；" if want_fillers else "")
                + "仅做气口剪辑"
            )
        elif need_words:
            db.update_task_state(task_id, stage="语音识别（生成字幕/识别口癖）")
            try:
                words, words_provider = await asyncio.to_thread(
                    talking_head_service.transcribe_words, source_file, task_dir
                )
            except Exception as e:  # noqa: BLE001 —— ASR 挂了不能拖垮剪辑本身
                # 用户要的首要是"剪好的视频"：识别失败就降级成"只剪气口"，写清原因，
                # 而不是让整条任务失败退款（那样用户连气口都白剪了）
                words, words_provider = [], None
                subtitle["reason"] = f"语音识别失败，本次只做气口剪辑：{e}"

        # ①' 口癖剔除：需要词级时间戳，能拿到才做
        fillers: list[dict] = []
        filler_spans: list[tuple[int, int]] = []
        if want_fillers and words:
            fillers = talking_head.detect_filler_words(words, preset=filler_preset)
            filler_spans = talking_head.filler_cut_spans(fillers, padding_ms=resolved["padding_ms"])
        keeps, fillers_applied = talking_head.plan_keeps_with_fillers(
            silences, filler_spans, info["duration_ms"],
            min_gap_ms=resolved["min_gap_ms"], padding_ms=resolved["padding_ms"],
        )

        if burn_subtitles:
            if not caps["libass"]:
                subtitle["reason"] = "服务器 FFmpeg 未编译 libass（subtitles 滤镜），无法烧字幕；本次只出剪辑成片"
            elif not caps["subtitle_font"]:
                # 没有可信的中文字体时宁可不出字幕：烧出来是一排豆腐块，比没字幕更糟（R6 教训）
                subtitle["reason"] = (
                    "未找到可用中文字体（需 fonts-noto-cjk 或 CJK_FONT_PATH），"
                    "为避免烧出豆腐块字幕，本次不烧字幕；可参考 SRT 自行加字幕"
                )
            elif not words:
                # 走到这里有三种情况：ASR 不可用 / ASR 失败 / 识别出空结果，reason 已经在上面写过
                subtitle.setdefault("reason", "语音识别没有返回可用文本，本次没有字幕")
            else:
                # 字幕必须跟着剪切重排时间轴，否则剪完整体错位；
                # 被剪掉的口癖词也会在重映射时自动丢弃（词落在剪切区间内）
                remapped = talking_head.remap_words_after_cut(words, keeps)
                srt_text = talking_head.build_srt(remapped)
                srt_path = talking_head_service.write_srt(srt_text, task_dir)
                cues = talking_head.group_words_into_cues(remapped)
                subtitle.update({
                    "burned": bool(srt_path), "provider": words_provider,
                    "cue_count": len(cues),
                    "srt_path": srt_path, "word_count": len(remapped),
                    "font": caps["subtitle_font"],
                })
                if not srt_path:
                    subtitle["reason"] = "语音识别没有返回可用文本，本次没有字幕"

        plan = {
            "source_id": source_id,
            "source": info,
            "options": resolved,
            "silences": [[s.start_ms, s.end_ms] for s in silences],
            "keeps": keeps,
            "kept_ms": talking_head.total_kept_ms(keeps),
            "cut_ratio": round(talking_head.cut_ratio(keeps, info["duration_ms"]), 4),
            "fillers": {
                "preset": filler_preset,
                "detected": fillers,
                "applied": fillers_applied,
                "reason": None if (not want_fillers or fillers_applied) else (
                    "口癖剔除会让成片只剩不到 30% 的内容，已放弃（只剪气口）" if filler_spans
                    else "没有识别到需要剔除的口癖"
                ),
            },
            "subtitle": subtitle,
        }
        with open(os.path.join(task_dir, "plan.json"), "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=2)

        # ③ 裁切（+ 可选烧字幕）；AI 标识写入文件头，与其它导出路径一致
        db.update_task_state(task_id, stage="裁剪合成" + ("并烧入字幕" if srt_path else ""))
        metadata = ai_disclosure.build_video_metadata(task_id, "talking_head")
        out_path = os.path.join(task_dir, "output.mp4")
        await asyncio.to_thread(
            talking_head_service.render_cut,
            source_file, out_path, keeps, info["fps"], srt_path, metadata,
        )
        heartbeat.cancel()

        # ③' 字幕自检：FFmpeg 退出码为 0 不代表字幕真烧上了，用像素确认并写进 qc
        if srt_path and cues:
            check_at = cues[0]["start_ms"] / 1000 + 0.2
            subtitle["render_check"] = await asyncio.to_thread(
                talking_head_service.check_subtitle_pixels, out_path, check_at, task_dir
            )

        # ④ 质检：成片时长/分辨率/是否真的写进了 AI 标识
        db.update_task_state(task_id, stage="质检")
        qc: dict = {}
        try:
            qc = await asyncio.to_thread(ffmpeg_export.probe_video, out_path)
        except Exception as e:  # noqa: BLE001 —— 质检失败不该让已经剪好的成片作废
            # 精简 FFmpeg 构建可能没有 ffprobe（完整质检要它）：退回基础探测，
            # 至少把时长/分辨率报给用户，并说明完整质检为什么没做成
            try:
                out_info = await asyncio.to_thread(talking_head_service.probe_source, out_path)
                qc = {
                    "pass": True,
                    "issues": [f"完整质检不可用（{e}），已退回基础探测：仅校验时长/分辨率"],
                    "duration_sec": round(out_info["duration_ms"] / 1000, 2),
                    "resolution": f'{out_info["width"]}x{out_info["height"]}',
                }
            except Exception as e2:  # noqa: BLE001
                qc = {"pass": False, "issues": [f"质检失败：{e2}"]}
        qc["talking_head"] = {
            "source_duration_ms": info["duration_ms"],
            "output_duration_ms": talking_head.total_kept_ms(keeps),
            "cut_ratio": plan["cut_ratio"],
            "cut_count": max(0, len(keeps) - 1),
            "fillers": {
                "preset": filler_preset,
                "detected": len(fillers),
                "applied": fillers_applied,
                "texts": [f["text"] for f in fillers][:20],
            },
            "options": resolved,
            "subtitle": {k: v for k, v in subtitle.items() if k != "srt_path"},
        }
        db.update_task_state(task_id, **{
            "status": "done",
            "stage": None,
            "video_path": out_path,
            "qc": qc,
            "content_source": "user_recording",
        })
        # 动态定价结算：真实机时/成片体积/源片体积都有了，多扣的退回、少扣的补上
        _settle(task_id, user_id, credits_used, _build_usage(
            "talking_head", started, output_path=out_path, tts_chars=0,
            output_duration_ms=talking_head.total_kept_ms(keeps),
            source_bytes=os.path.getsize(source_file) if os.path.exists(source_file) else 0,
        ))

    except Exception as e:
        heartbeat.cancel()
        db.update_task_state(task_id, status="failed", stage=None, error=f"一键剪辑失败：{e}")
        if user_id and credits_used > 0:
            db.refund_credit(user_id, credits_used)


async def run_pipeline(
    task_id: str, text: str, style_id: str, voice: str | None = None,
    user_id: str | None = None, portrait_id: str | None = None,
    speech_rate: float = 1.0, scene_media_ids: list[str] | None = None,
    mode_id: str | None = None, template_id: str | None = None, credits_used: int = 1,
) -> None:
    """
    user_id 用于生成失败时退回额度（见 db.refund_credit）。额度在 app/routers/generation.py 的
    /api/generate 接口里提交任务前就已经扣减，这里失败时做补偿，避免用户因为
    系统故障（比如TTS服务挂了、渲染报错）白白损失一次生成额度。

    portrait_id / scene_media_ids 只对"简单风格"且创作模式注册表允许时生效；
    知识图解风(hyperframes)有独立人像占位元素，不接受外部人像图片（规则二/四）。
    """
    # 最后一道入口清洗：管理端「重跑」历史任务时 text 直接来自数据库，
    # 可能是修复前存下的多行文案；这里统一压平，避免把换行喂给 Pillow。
    text = text_layout.sanitize_text(text)
    if not text:
        db.update_task_state(task_id, status="failed", error="文案为空（清洗后无有效内容）")
        return

    task_dir = os.path.join(STORAGE_DIR, task_id)
    os.makedirs(task_dir, exist_ok=True)
    db.update_task_state(task_id, status="running")
    heartbeat = asyncio.create_task(_heartbeat(task_id))
    started = time.monotonic()

    try:
        style = get_style(style_id)
        mode = creation_modes.get_mode(mode_id) if mode_id else None
        if mode and not creation_modes.is_available(mode):
            raise ValueError(f"创作模式「{mode.name}」尚未开放: {mode.status_note}")

        # 未指定模式时保持旧行为兼容；指定模式时严格按注册表字段决定是否吃这些素材
        allow_portrait = (mode is None) or mode.accepts_portrait
        allow_scene_media = (mode is None) or mode.accepts_scene_media
        metadata = ai_disclosure.build_video_metadata(task_id, style.style_id)

        if style.engine == "hyperframes":
            parts = await _run_hyperframes_pipeline(task_id, task_dir, text, style, voice, speech_rate, metadata)
        else:
            parts = await _run_simple_pipeline(
                task_id, task_dir, text, style, voice,
                portrait_id if allow_portrait else None,
                speech_rate,
                scene_media_ids if allow_scene_media else None,
                metadata,
            )
        heartbeat.cancel()

        state = db.get_task_state(task_id) or {}
        _settle(task_id, user_id, credits_used, _build_usage(
            "text", started, output_path=state.get("video_path"),
            tts_chars=(parts or {}).get("tts_chars", 0),
            output_duration_ms=(parts or {}).get("duration_ms", 0),
        ))

    except Exception as e:
        heartbeat.cancel()
        message = str(e)
        if "measure length of multiline text" in message:
            # 理论上不会走到这里（入口/渲染层都有兜底），留着方便以后定位
            message = (
                "文案里含换行符导致图片文字测量失败（已在本版本修复，如仍出现请把这条文案反馈给开发）："
                + message
            )
        db.update_task_state(task_id, status="failed", error=message)
        if user_id and credits_used > 0:
            # 退实际扣掉的积分（运营可能把单价配成 >1，退 1 会让用户白亏）
            db.refund_credit(user_id, credits_used)


async def _run_hyperframes_pipeline(
    task_id: str, task_dir: str, text: str, style: StylePack, voice: str | None,
    speech_rate: float = 1.0, metadata: dict[str, str] | None = None,
) -> None:
    """HyperFrames风格（多元素图解）的生成流程：整段文案配一段完整配音，
    图解元素的出场节奏是预设的，不像简单风格那样逐词对齐字幕。"""
    scene_script = await script_builder.build_hyperframes_scene_script(text)

    audio_out = os.path.join(task_dir, "narration.mp3")
    tts_result = await tts.synthesize_speech(text, audio_out, voice=voice or tts.DEFAULT_VOICE, speech_rate=speech_rate)
    scene_script["scenes"][0]["duration_ms"] = tts_result["duration_ms"] + 500

    frames_dir = os.path.join(task_dir, "frames")
    # 逐帧绘制是 CPU 密集的同步代码，必须丢到线程池：
    # 否则整个 asyncio 事件循环会被一条视频卡住，期间连 /api/health 都要排队。
    await asyncio.to_thread(render_hyperframes_video_frames, scene_script, style, frames_dir)

    out_path = os.path.join(task_dir, "output.mp4")
    await asyncio.to_thread(
        ffmpeg_export.export_video,
        frames_glob=os.path.join(frames_dir, "frame_%06d.png"),
        fps=scene_script["fps"],
        audio_path=tts_result["audio_path"],
        out_path=out_path,
        metadata=metadata,
    )
    shutil.rmtree(frames_dir, ignore_errors=True)  # 导出成功后清理逐帧PNG，节省磁盘
    qc_result = await asyncio.to_thread(ffmpeg_export.probe_video, out_path)
    qc_result["tts"] = _summarize_tts([tts_result])
    db.update_task_state(task_id, **{
        "status": "done",
        "video_path": out_path,
        "qc": qc_result,
        "is_real_tts": tts_result["is_real_tts"],
        "content_source": scene_script.get("content_source"),
        "tts_provider": tts_result.get("provider"),
    })
    # 计费用的真实用量：只有真实配音才按字数算钱（静音回退不该让用户为"假配音"付费）
    return {
        "tts_chars": len(text) if tts_result.get("is_real_tts") else 0,
        "duration_ms": int(tts_result.get("duration_ms") or 0),
    }


async def _run_simple_pipeline(
    task_id: str, task_dir: str, text: str, style: StylePack, voice: str | None,
    portrait_id: str | None = None,
    speech_rate: float = 1.0, scene_media_ids: list[str] | None = None,
    metadata: dict[str, str] | None = None,
) -> None:
    """卡片口播风/大字快闪风/图标动画风 共用的生成流程。
    注意：这里不再吞掉异常，统一由外层 run_pipeline 记录失败并退额度，
    修复了原先简单风格失败时用户白扣额度的问题。
    """
    portrait_rgba = None
    if portrait_id:
        from PIL import Image
        portrait_path = os.path.join(STORAGE_DIR, "portraits", f"{portrait_id}.png")
        if os.path.exists(portrait_path):
            from . import portrait_matting
            raw_portrait = Image.open(portrait_path).convert("RGBA")
            portrait_rgba = portrait_matting.tone_match_overlay(raw_portrait, tuple(style.bg_color_top))

    scene_media_images = None
    if scene_media_ids:
        from PIL import Image
        scene_media_images = []
        for media_id in scene_media_ids[:10]:  # 对应"最多10个"的限制
            media_path = os.path.join(STORAGE_DIR, "scene_media", f"{media_id}.png")
            if os.path.exists(media_path):
                scene_media_images.append(Image.open(media_path).convert("RGB"))
        if not scene_media_images:
            scene_media_images = None

    # ① 文案 -> 分镜脚本（纯 CPU 计算，丢线程池）
    scene_script = await asyncio.to_thread(script_builder.build_scene_script, text, style.style_id)

    # ② 逐场景生成配音，并用真实音频时长校正该场景字幕时间戳
    scene_audio_paths = []
    any_real_tts = False
    tts_provider = "silence_fallback"
    asr_reports: list[dict | None] = []
    subtitle_alignment_modes: list[str] = []
    tts_results: list[dict] = []
    for idx, scene in enumerate(scene_script["scenes"]):
        audio_out = os.path.join(task_dir, f"scene_{idx}.mp3")
        tts_result = await tts.synthesize_speech(
            scene["raw_text"], audio_out, voice=voice or tts.DEFAULT_VOICE, speech_rate=speech_rate
        )
        tts_results.append(tts_result)
        scene_audio_paths.append(tts_result["audio_path"])
        any_real_tts = any_real_tts or tts_result["is_real_tts"]
        tts_provider = tts_result.get("provider", tts_provider)
        scene["duration_ms"] = tts_result["duration_ms"] + 400
        scene["subtitle_words"] = script_builder.estimate_word_timestamps(
            scene["raw_text"], total_duration_ms=tts_result["duration_ms"]
        )
        # ②' 真实配音已生成：有本地 ASR 时用它做强制对齐 + 配音质检，否则保持估算
        align = await asyncio.to_thread(
            _asr_align_scene, scene["raw_text"], tts_result["audio_path"], tts_result["duration_ms"]
        )
        if align["words"]:
            scene["subtitle_words"] = align["words"]
        asr_reports.append(align["report"])
        subtitle_alignment_modes.append(align["mode"])

    # ③ 拼接所有场景的音频为一条完整音轨
    full_audio_path = os.path.join(task_dir, "full_audio.wav")
    await asyncio.to_thread(_concat_audio, scene_audio_paths, full_audio_path)

    # ④ 渲染所有帧（CPU 密集，丢线程池，避免卡住事件循环）
    frames_dir = os.path.join(task_dir, "frames")
    await asyncio.to_thread(
        render_video_frames, scene_script, style, frames_dir,
        portrait_rgba=portrait_rgba, scene_media_images=scene_media_images,
    )

    # ⑤ FFmpeg 编码导出（含 AI 隐式标识元数据；子进程调用同样不占事件循环）
    out_path = os.path.join(task_dir, "output.mp4")
    await asyncio.to_thread(
        ffmpeg_export.export_video,
        frames_glob=os.path.join(frames_dir, "frame_%06d.png"),
        fps=scene_script["fps"],
        audio_path=full_audio_path,
        out_path=out_path,
        metadata=metadata,
    )
    shutil.rmtree(frames_dir, ignore_errors=True)

    # ⑥ 质检（含字幕对齐方式与配音质检结论，如实标注，不夸大）
    qc_result = await asyncio.to_thread(ffmpeg_export.probe_video, out_path)
    qc_result["subtitle_alignment"] = "asr" if "asr" in subtitle_alignment_modes else "estimated"
    qc_result["asr"] = _summarize_asr_reports(asr_reports)
    qc_result["tts"] = _summarize_tts(tts_results)

    db.update_task_state(task_id, **{
        "status": "done",
        "video_path": out_path,
        "qc": qc_result,
        "is_real_tts": any_real_tts,
        "tts_provider": tts_provider,
    })
    # 计费用量：字数按逐场景真实送去合成的字数累加（不是用户输入的原文长度，清洗/拆句会变），
    # 时长取各场景音频实测之和。静音回退时字数记 0 —— 没花的钱不算钱。
    real_chars = sum(len(scene["raw_text"]) for scene in scene_script["scenes"]) if any_real_tts else 0
    return {
        "tts_chars": real_chars,
        "duration_ms": sum(int(t.get("duration_ms") or 0) for t in tts_results),
    }


def _concat_audio(audio_paths: list[str], out_path: str) -> None:
    """简单拼接多段场景音频为一条完整音轨"""
    import ffmpeg as ffmpeg_lib

    if len(audio_paths) == 1:
        shutil.copy(audio_paths[0], out_path)
        return

    inputs = [ffmpeg_lib.input(p) for p in audio_paths]
    joined = ffmpeg_lib.concat(*inputs, v=0, a=1)
    joined.output(out_path).overwrite_output().run(quiet=True)


def _asr_align_scene(text: str, audio_path: str, duration_ms: int) -> dict:
    """
    用本地 TinyASR 给单场景配音做「强制对齐 + 质检」。
    未编译原生库、模型缺失或推理失败时**不抛异常、不假装成功**：
    返回 words=None 且 mode="estimated"，由调用方保留按字数估算的时间戳，
    并把真实原因写进 qc.asr.notes 供排查。
    """
    try:
        from . import asr_tinyasr

        if not asr_tinyasr.is_available():
            return {"words": None, "mode": "estimated", "report": None}
        asr_words = asr_tinyasr.transcribe_audio(audio_path)
        words = asr_alignment.align_script_to_words(text, asr_words, total_duration_ms=duration_ms)
        report = asr_alignment.qa_report(text, asr_words, audio_duration_ms=duration_ms)
        if not words:
            return {"words": None, "mode": "estimated", "report": {**report, "notes": ["ASR 未返回可用时间戳"]}}
        return {"words": words, "mode": "asr", "report": report}
    except Exception as e:  # noqa: BLE001 —— 对齐失败不能拖垮出片
        return {"words": None, "mode": "estimated", "report": {"notes": [f"本地 ASR 不可用/失败：{e}"]}}


def _summarize_asr_reports(reports: list[dict | None]) -> dict:
    usable = [r for r in reports if r]
    if not usable:
        return {"enabled": False, "notes": ["未启用本地语音识别（TinyASR 未编译或未找到模型），字幕时间戳为按字数估算"]}
    sims = [r.get("similarity") for r in usable if isinstance(r.get("similarity"), (int, float))]
    warnings = [w for r in usable for w in (r.get("warnings") or [])]
    notes = [n for r in usable for n in (r.get("notes") or [])]
    return {
        "enabled": True,
        "scenes": len(usable),
        "min_similarity": round(min(sims), 4) if sims else None,
        "warnings": warnings,
        "notes": notes,
    }


def _summarize_tts(results: list[dict]) -> dict:
    """
    汇总配音结果，核心目的：把「为什么会变成静音」的真实原因交给用户，
    而不是只给一个"静音占位"标签让人无从下手。
    """
    usable = [r for r in results if r]
    if not usable:
        return {"provider": None, "is_real": False, "error": "没有配音结果"}
    provider = usable[-1].get("provider")
    attempts: list[str] = []
    for r in usable:
        for a in r.get("attempts") or []:
            if a not in attempts:
                attempts.append(a)
    error = next((r.get("tts_error") for r in usable if r.get("tts_error")), None)
    return {
        "provider": provider,
        "is_real": all(r.get("is_real_tts") for r in usable),
        "scenes": len(usable),
        "error": error,
        "attempts": attempts,
    }
