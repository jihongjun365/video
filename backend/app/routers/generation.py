"""
文案生成流水线的入口与任务查询

（本文件由 main.py 拆分而来：路由按产品域分组，main.py 只保留应用装配。）
"""
import os
import shutil

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from .. import (
    config,
    content_moderation,
    creation_modes,
    credit_rules,
    db,
    media_auth,
    pipeline,
    pricing,
    quota_rules,
    templates,
    text_layout,
)
from ..deps import ADMIN_EMAILS, get_current_user
from ..schemas import (
    BatchGenerateRequest,
    BatchGenerateResponse,
    GenerateRequest,
    GenerateResponse,
    TaskStatus,
)
from ..styles import get_style

router = APIRouter()


def _validate_style_mode_template(style_id: str, mode_id: str | None, template_id: str | None) -> None:
    """风格/模式/模板都从注册表校验；无效值直接400，不让任务跑一半才失败退额度"""
    try:
        get_style(style_id)
        if mode_id:
            mode = creation_modes.get_mode(mode_id)
            if not creation_modes.is_available(mode):
                raise ValueError(f"创作模式「{mode.name}」尚未开放: {mode.status_note}")
        if template_id:
            templates.get_template(template_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _resolve_generation_options(
    style_id: str, mode_id: str | None, template_id: str | None, explicit_fields: set[str],
) -> tuple[str, str | None]:
    """业务重构：选了行业模板且未手动指定风格/模式时，自动采用模板推荐默认值（规则五：少操作）"""
    if template_id:
        tpl = templates.get_template(template_id)
        if "style_id" not in explicit_fields:
            style_id = tpl.style_id
        if "mode_id" not in explicit_fields and mode_id is None:
            mode_id = tpl.mode_id
    return style_id, mode_id


async def _moderate_or_raise(text: str) -> None:
    try:
        moderation = await content_moderation.moderate_text(text)
    except content_moderation.ModerationUnavailable as e:
        raise HTTPException(status_code=503, detail=f"内容安全审核服务不可用，暂时无法生成: {e}")
    if not moderation["pass"]:
        raise HTTPException(status_code=400, detail=f"文案未通过内容检查: {moderation['reason']}")


def _dispatch_render(background_tasks, payload: dict) -> None:
    """
    渲染任务分发：WORKER_MODE=process 时只入队，交给独立 worker；
    默认 inline 走 BackgroundTasks（与改造前逐字节一致的行为，可随时回滚）。
    """
    if config.get_worker_mode() == "process":
        db.enqueue_render_task(payload["task_id"], payload)
    else:
        # run_task 按 payload["kind"] 选流水线（video / talking_head），
        # 老 payload 没有 kind 字段 → 走原来的文案生成流水线
        background_tasks.add_task(pipeline.run_task, payload)


def _ensure_user_quota(user_id: str, incoming: int) -> None:
    """
    单用户公平配额：防止一个账号把全局队列吃满、其他人全部 429。
    默认上限 10（=批量生成单次上限），可用 MAX_ACTIVE_TASKS_PER_USER 调整。
    报错会告诉用户"还能再提交几条"，便于前端引导等待而不是盲目重试。
    """
    resolved = quota_rules.quota_for(user_id)
    cap = resolved["limit"]
    active = db.user_active_task_count(user_id)
    if active + incoming > cap:
        remaining = max(0, cap - active)
        raise HTTPException(
            status_code=429,
            detail=(
                f"你同时排队的任务已达上限（{cap} 条，每个账号独立计算）。"
                f"当前可再提交 {remaining} 条，请等前面的生成完成后再提交。"
            ),
        )

@router.post("/api/generate", response_model=GenerateResponse)
async def generate(
    req: GenerateRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    # 入口清洗：把换行/制表/零宽等控制字符统一成空格。
    # Pillow 的 textlength() 遇到 "\n" 会直接抛 "can't measure length of multiline text"，
    # 虽然渲染层已有 single_line/measure_width 兜底，这里再从入口掐掉一类脏输入。
    req.text = text_layout.sanitize_text(req.text)
    if not req.text:
        raise HTTPException(status_code=400, detail="文案不能为空")
    if len(req.text) > 600:
        raise HTTPException(status_code=400, detail="MVP版本暂限制文案长度<=600字，避免单条视频过长")

    style_id, mode_id = _resolve_generation_options(
        req.style_id, req.mode_id, req.template_id, req.model_fields_set
    )
    _validate_style_mode_template(style_id, mode_id, req.template_id)
    db.reap_stale_tasks()   # 提交前自愈：卡死任务不该永久占用队列
    if db.active_task_count() >= config.get_max_queued_tasks():
        raise HTTPException(status_code=429, detail="当前生成队列已满，请稍后再试（避免单机渲染过载）")
    _ensure_user_quota(current_user["id"], 1)

    await _moderate_or_raise(req.text)

    # 积分单价由运营在管理端配置（模式 > 风格 > 默认），见 credit_rules.py
    # 动态定价（pricing.mode=dynamic）时按估算预扣，跑完按实测多退少补；
    # 退回到固定单价模式时这一段与改造前完全一致（cost = 旧规则单价）。
    fixed_cost = credit_rules.cost_for(style_id, mode_id)
    cost, pricing_estimate = pricing.credits_for_submit("text", fixed_cost, text=req.text)
    if not db.deduct_credit(current_user["id"], cost):
        detail = (
            f"生成额度不足：按成本估算这条需要 {cost} 积分，请充值后再试"
            if pricing_estimate else
            f"生成额度不足：该风格每条需要 {cost} 积分，请充值后再试"
        )
        raise HTTPException(status_code=402, detail=detail)

    task_id = pipeline.create_task()
    db.record_generation_task(
        task_id, current_user["id"], req.text, style_id, mode_id, req.template_id, credits_used=cost
    )
    _dispatch_render(background_tasks, {
        "task_id": task_id, "text": req.text, "style_id": style_id, "voice": req.voice,
        "user_id": current_user["id"], "portrait_id": req.portrait_id,
        "speech_rate": req.speech_rate, "scene_media_ids": req.scene_media_ids,
        "mode_id": mode_id, "template_id": req.template_id, "credits_used": cost,
    })
    return GenerateResponse(
        task_id=task_id, credits_used=cost,
        credits_estimated=pricing_estimate is not None, pricing=pricing_estimate,
    )


@router.post("/api/generate/batch", response_model=BatchGenerateResponse)
async def generate_batch(
    req: BatchGenerateRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    """P1 批量生成：一次提交多条文案（最多10条），适合矩阵号/日更商家。
    逐条做审核与长度校验，通过的条目一次性原子扣额度；全部失败则不扣额度。"""
    style_id, mode_id = _resolve_generation_options(
        req.style_id, req.mode_id, req.template_id, req.model_fields_set
    )
    _validate_style_mode_template(style_id, mode_id, req.template_id)
    max_queued = config.get_max_queued_tasks()
    db.reap_stale_tasks()
    if db.active_task_count() + len(req.texts) > max_queued:
        raise HTTPException(status_code=429, detail=f"当前排队任务过多（上限 {max_queued}），请分批提交")
    _ensure_user_quota(current_user["id"], len(req.texts))

    accepted: list[tuple[int, str]] = []
    rejected: list[dict] = []
    for idx, text in enumerate(req.texts):
        value = text_layout.sanitize_text(text)
        if not value or len(value) > 600:
            rejected.append({"index": idx, "reason": "文案为空或超过600字"})
            continue
        try:
            await _moderate_or_raise(value)
        except HTTPException as e:
            rejected.append({"index": idx, "reason": str(e.detail)})
            continue
        accepted.append((idx, value))

    if not accepted:
        return BatchGenerateResponse(task_ids=[], credits_used=0, rejected=rejected)

    count = len(accepted)
    fixed_unit_cost = credit_rules.cost_for(style_id, mode_id)
    # 动态定价下每条的预扣可能不同（文案字数不一样），所以逐条算、分别记在各自任务上，
    # 否则跑完结算时「多退少补」会拿平均值去对真实成本，谁也说不清为什么退了 1 个积分。
    unit_costs: dict[int, int] = {}
    estimates: list[dict] = []
    for idx, value in accepted:
        unit_cost, estimate = pricing.credits_for_submit("text", fixed_unit_cost, text=value)
        unit_costs[idx] = unit_cost
        if estimate:
            estimates.append({"index": idx, **estimate})
    total_cost = sum(unit_costs.values())
    if not db.deduct_credit(current_user["id"], total_cost):
        detail = (
            f"额度不足：按成本估算本次 {count} 条共需 {total_cost} 积分，当前余额不够"
            if estimates else
            f"额度不足：该风格每条 {fixed_unit_cost} 积分，本次 {count} 条共需 {total_cost} 积分，当前余额不够"
        )
        raise HTTPException(status_code=402, detail=detail)

    task_ids: list[str] = []
    try:
        for idx, value in accepted:
            task_id = pipeline.create_task()
            item_cost = unit_costs[idx]
            db.record_generation_task(
                task_id, current_user["id"], value, style_id, mode_id, req.template_id, credits_used=item_cost
            )
            task_ids.append(task_id)
            _dispatch_render(background_tasks, {
                "task_id": task_id, "text": value, "style_id": style_id, "voice": req.voice,
                "user_id": current_user["id"], "portrait_id": req.portrait_id,
                "speech_rate": req.speech_rate, "scene_media_ids": req.scene_media_ids,
                "mode_id": mode_id, "template_id": req.template_id, "credits_used": item_cost,
            })
    except Exception:
        db.refund_credit(current_user["id"], total_cost)
        raise
    return BatchGenerateResponse(
        task_ids=task_ids, credits_used=total_cost, rejected=rejected,
        credits_estimated=bool(estimates),
        pricing={"per_task": estimates, "total_credits": total_cost} if estimates else None,
    )


@router.get("/api/tasks/{task_id}", response_model=TaskStatus)
def get_task(task_id: str, current_user: dict = Depends(get_current_user)):
    """
    任务状态 + 成片地址。必须登录，且只能查自己的任务（管理员可查全部）。
    成片地址带时效签名，过期后需要重新请求本接口换新链接。
    """
    task = pipeline.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    generation = db.get_generation_task(task_id) or {}
    is_owner = generation.get("user_id") == current_user["id"]
    if not is_owner and current_user["email"] not in ADMIN_EMAILS:
        # 不区分"不存在"和"没权限"，避免被用来探测任务 ID
        raise HTTPException(status_code=404, detail="任务不存在")

    video_url = None
    if task.get("status") == "done" and task.get("video_path"):
        rel_path = os.path.relpath(task["video_path"], pipeline.STORAGE_DIR)
        video_url = media_auth.public_url(rel_path)

    return TaskStatus(
        task_id=task_id,
        status=task["status"],
        video_url=video_url,
        error=task.get("error"),
        qc=task.get("qc"),
        is_real_tts=task.get("is_real_tts"),
        tts_provider=task.get("tts_provider"),
        content_source=task.get("content_source"),
        stage=task.get("stage"),
        mode_id=generation.get("mode_id"),
        template_id=generation.get("template_id"),
        # 动态定价账单：预扣多少、实际多少、退了/补了多少、钱花在哪（前端直接展示，不用再猜）
        billing=(task.get("usage") or {}).get("settlement"),
        # 媒体过期：文件已被按保留期清理，任务记录还在 —— 前端要明说"成片已过期"，
        # 而不是显示一个点了 404 的播放按钮（保留期见 OUTPUT_RETENTION_DAYS / SOURCE_RETENTION_DAYS）
        media_expired=bool(task.get("media_expired_at")),
        media_expired_at=task.get("media_expired_at"),
    )


@router.get("/api/tasks/{task_id}/subtitles")
def get_task_subtitles(task_id: str, current_user: dict = Depends(get_current_user)):
    """
    下载成片对应的 SRT 字幕文件（真人口播一键剪辑会生成它）。

    为什么单独给一个下载口：字幕是**可复用资产** —— 平台自带字幕识别不好用、
    或者用户想自己改顺序/换字体时，手里有一份 SRT 比重新识别一遍省事。
    没生成字幕（未启用 ASR、或字幕没烧上）时返回 404 并说明原因，不给空文件。
    """
    task = pipeline.get_task(task_id)
    generation = db.get_generation_task(task_id) or {}
    is_owner = generation.get("user_id") == current_user["id"]
    if not task or (not is_owner and current_user["email"] not in ADMIN_EMAILS):
        raise HTTPException(status_code=404, detail="任务不存在")
    srt_path = os.path.join(pipeline.STORAGE_DIR, task_id, "subtitles.srt")
    if not os.path.exists(srt_path):
        reason = ((task.get("qc") or {}).get("talking_head") or {}).get("subtitle", {}).get("reason")
        raise HTTPException(
            status_code=404,
            detail="这条任务没有字幕文件" + (f"：{reason}" if reason else "（不是真人口播任务，或未启用语音识别）"),
        )
    return FileResponse(srt_path, media_type="text/plain; charset=utf-8", filename=f"{task_id}.srt")


@router.get("/api/history")
def get_history(limit: int = Query(20, ge=1, le=200), current_user: dict = Depends(get_current_user)):
    """
    生成历史记录 —— 从 SQLite 读取，联查持久化状态（task_states），
    服务重启后仍能看到 done/failed 状态，不再依赖内存字典。
    日产100条场景可传 limit=200 拉回完整当日记录。
    """
    tasks = db.list_user_tasks(current_user["id"], limit)
    results = []
    for t in tasks:
        video_path = os.path.join(pipeline.STORAGE_DIR, t["task_id"], "output.mp4")
        video_url = None
        if os.path.exists(video_path):
            video_url = media_auth.public_url(f"{t['task_id']}/output.mp4")
        results.append({
            "task_id": t["task_id"],
            "text": t["text"],
            "style_id": t["style_id"],
            "mode_id": t.get("mode_id"),
            "template_id": t.get("template_id"),
            "status": t.get("status"),
            "error": t.get("error"),
            "created_at": t["created_at"],
            "video_url": video_url,
            "billing": t.get("billing"),   # 动态定价账单（预扣/实扣/退补），见 pricing.settle_task
            "media_expired": bool(t.get("media_expired_at")),   # 成片已按保留期清理（见 expire_media.py）
        })
    return {"history": results}


@router.delete("/api/tasks/{task_id}")
def delete_task(task_id: str, current_user: dict = Depends(get_current_user)):
    """
    用户删除自己的成片/记录（含视频文件与中间产物），释放磁盘。

    - 只能删自己的任务（管理员走 /admin/tasks 的删除按钮）；
    - 还在排队/渲染中的任务不允许删，避免和渲染进程抢文件导致半成品；
    - 删除不退还额度：额度在生成成功时已经消耗，删视频属于用户的主动清理。
    """
    generation = db.get_generation_task(task_id)
    if not generation or generation.get("user_id") != current_user["id"]:
        raise HTTPException(status_code=404, detail="任务不存在")

    state = db.get_task_state(task_id) or {}
    if state.get("status") in ("pending", "running"):
        raise HTTPException(status_code=400, detail="任务还在进行中，请等生成结束后再删除")

    removed = db.delete_task(task_id) or {}
    _remove_task_files(removed.get("video_path"))
    return {"deleted": True, "task_id": task_id}


def _remove_task_files(video_path: str | None) -> None:
    """删掉成片所在的整个任务目录（成片/配音/字幕中间产物都在里面）"""
    if not video_path:
        return
    task_dir = os.path.dirname(video_path)
    try:
        if task_dir and os.path.isdir(task_dir) and os.path.commonpath(
            [os.path.abspath(task_dir), os.path.abspath(pipeline.STORAGE_DIR)]
        ) == os.path.abspath(pipeline.STORAGE_DIR):
            shutil.rmtree(task_dir, ignore_errors=True)
        elif os.path.exists(video_path):
            os.remove(video_path)
    except (OSError, ValueError) as exc:
        print(f"[tasks] 删除成片文件失败 {video_path}: {exc}", flush=True)



