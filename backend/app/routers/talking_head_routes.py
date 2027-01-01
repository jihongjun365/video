"""
真人口播一键剪辑的 HTTP 入口

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile

from .. import (
    config,
    credit_rules,
    db,
    pipeline,
    pricing,
)
from ..deps import get_current_user
from ..schemas import (
    GenerateResponse,
    TalkingHeadPlanRequest,
    TalkingHeadRenderRequest,
)
from .generation import _dispatch_render, _ensure_user_quota

router = APIRouter()


@router.get("/api/talking_head/capabilities")
def talking_head_capabilities():
    """前端用它决定入口是否可用、字幕能否烧 —— 缺什么就明说，不让用户点空按钮"""
    from .. import talking_head_service

    caps = talking_head_service.capabilities()
    return {
        "ready": caps["ready"],
        "ffmpeg": caps["ffmpeg"],
        "ffprobe": caps["ffprobe"],
        "silencedetect": caps["silencedetect"],
        "burn_subtitles": caps["libass"],
        "subtitle_font": caps.get("subtitle_font"),  # libass 要的字体得真的存在，否则烧出来是方块
        "asr": caps["asr"],
        "error": caps.get("ffmpeg_error"),
        "presets": {
            "gentle": "保守：只剪长停顿，气口留得多",
            "standard": "标准：口播默认，剪掉 0.35s 以上的静音",
            "aggressive": "激进：节奏型短视频，剪得更狠",
        },
    }


def _talking_head_source(source_id: str, user_id: str) -> tuple[dict, str]:
    """校验源片归属并返回 (meta, 文件路径)；不属于自己的源片一律按不存在处理"""
    from .. import talking_head_service

    meta = talking_head_service.read_meta(source_id)
    if not meta or meta.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="源片不存在，请重新上传")
    return meta, talking_head_service.source_path(source_id)


@router.post("/api/talking_head/upload")
async def talking_head_upload(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """上传真人拍摄的口播原片（不做任何处理，只落地 + 记录归属）"""
    from .. import talking_head_service

    try:
        talking_head_service.require_ready()
    except talking_head_service.CapabilityError as e:
        raise HTTPException(status_code=503, detail=str(e))
    content = await file.read()
    try:
        meta = talking_head_service.save_source(content, file.filename or "source.mp4", current_user["id"])
    except talking_head_service.SourceError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"source_id": meta["source_id"], "filename": meta["filename"], "bytes": meta["bytes"]}


@router.post("/api/talking_head/plan")
def talking_head_plan(
    req: TalkingHeadPlanRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    剪辑计划预览（不扣积分、不产出成片）：告诉用户会剪掉多少、留多长时间。

    这一步是"点出气口"的可视化：气口区间、保留片段、剪掉比例都直接返回，
    用户可以据此换档位再决定要不要真的生成。
    """
    from .. import talking_head, talking_head_service

    _, source_file = _talking_head_source(req.source_id, current_user["id"])
    resolved = talking_head.resolve_options(req.preset, req.model_dump())
    try:
        talking_head_service.require_ready()
        info = talking_head_service.probe_source(source_file)
        silences = talking_head_service.detect_silences(
            source_file, resolved["noise_db"], resolved["min_silence_s"]
        )
    except talking_head_service.CapabilityError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except talking_head_service.SourceError as e:
        raise HTTPException(status_code=400, detail=str(e))

    keeps = talking_head.plan_keep_segments(
        silences, info["duration_ms"],
        min_gap_ms=resolved["min_gap_ms"], padding_ms=resolved["padding_ms"],
    )
    caps = talking_head_service.capabilities()
    asr_ready = caps["asr"]["available"]
    return {
        "source_id": req.source_id,
        "source": info,
        "options": resolved,
        "silences": [{"start_ms": s.start_ms, "end_ms": s.end_ms} for s in silences],
        "keeps": [{"start_ms": a, "end_ms": b} for a, b in keeps],
        "kept_ms": talking_head.total_kept_ms(keeps),
        "cut_ratio": round(talking_head.cut_ratio(keeps, info["duration_ms"]), 4),
        "cut_count": max(0, len(keeps) - 1),
        "fillers": {
            "preset": req.fillers,
            "available": asr_ready,
            "presets": {name: label for name, label in (
                ("off", "不剔除"),
                ("safe", "只剪语气词（嗯/呃/啊），最安全"),
                ("standard", "safe + 停顿旁的「那个/这个/就是」"),
                ("aggressive", "standard + 话语标记（然后/其实/反正）"),
            )},
            "reason": None if asr_ready else "口癖识别需要词级时间戳（语音识别），当前未启用",
        },
        "subtitle_available": bool(caps["libass"] and asr_ready),
        "subtitle_reason": None if (caps["libass"] and asr_ready) else (
            "服务器 FFmpeg 未编译 libass，无法烧字幕" if not caps["libass"]
            else "未启用语音识别（TinyASR 未就绪且未配置 TALKING_HEAD_ASR_CMD），只能出无字幕成片"
        ),
    }


@router.post("/api/talking_head/render", response_model=GenerateResponse)
async def talking_head_render(
    req: TalkingHeadRenderRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    """
    一键剪辑：扣额度 → 建任务 → 分发。走的是和文案生成同一条队列/配额/退款逻辑，
    因此 worker 模式（WORKER_MODE=process）对真人口播同样生效。
    """
    from .. import talking_head, talking_head_service

    meta, source_file = _talking_head_source(req.source_id, current_user["id"])
    resolved = talking_head.resolve_options(req.preset, req.model_dump())

    try:
        talking_head_service.require_ready()
        info = talking_head_service.probe_source(source_file)
    except talking_head_service.CapabilityError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except talking_head_service.SourceError as e:
        raise HTTPException(status_code=400, detail=str(e))

    db.reap_stale_tasks()
    if db.active_task_count() >= config.get_max_queued_tasks():
        raise HTTPException(status_code=429, detail="当前生成队列已满，请稍后再试（避免单机渲染过载）")
    _ensure_user_quota(current_user["id"], 1)

    # 动态定价：按源片时长 + 体积估算（剪辑成本随片长线性增长，和文案生成的计价维度不同）
    fixed_cost = credit_rules.cost_for("talking_head", None)
    cost, pricing_estimate = pricing.credits_for_submit(
        "talking_head", fixed_cost,
        duration_ms=int(info.get("duration_ms") or 0),
        source_bytes=int(meta.get("bytes") or 0),
    )
    if not db.deduct_credit(current_user["id"], cost):
        detail = (
            f"生成额度不足：按成本估算这条 {int(info.get('duration_ms') or 0) / 1000:.0f} 秒原片需要 {cost} 积分，请充值后再试"
            if pricing_estimate else
            f"生成额度不足：一键剪辑每条需要 {cost} 积分，请充值后再试"
        )
        raise HTTPException(status_code=402, detail=detail)

    task_id = pipeline.create_task()
    db.record_generation_task(
        task_id, current_user["id"], f"[真人口播] {meta.get('filename') or req.source_id}",
        "talking_head", None, None, credits_used=cost,
    )
    _dispatch_render(background_tasks, {
        "kind": "talking_head",
        "task_id": task_id,
        "source_id": req.source_id,
        "user_id": current_user["id"],
        "credits_used": cost,
        # fillers 放在 options 里一起下发：pipeline 只认 dict，不关心入口是哪个接口
        "options": {**resolved, "fillers": req.fillers},
        "burn_subtitles": req.burn_subtitles,
    })
    return GenerateResponse(
        task_id=task_id, credits_used=cost,
        credits_estimated=pricing_estimate is not None, pricing=pricing_estimate,
    )


@router.delete("/api/talking_head/source/{source_id}")
def talking_head_delete_source(
    source_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    删掉自己上传的原片（成片不受影响）。

    原片默认不会随任务自动清理（用户可能想换档位重剪），但长期不清理会把磁盘吃满，
    所以给一个显式入口。**正在剪辑的任务不允许删**：删了会让那条任务在读到源片时失败，
    对用户来说是莫名其妙的报错，不如直接拒绝并告诉他等一会儿。
    """
    from .. import talking_head_service

    meta, _ = _talking_head_source(source_id, current_user["id"])
    if db.has_active_task_for_source(source_id):
        raise HTTPException(status_code=409, detail="这条原片正在剪辑中，请等任务结束后再删除")
    talking_head_service.delete_source(source_id)
    return {"deleted": True, "source_id": meta["source_id"]}


