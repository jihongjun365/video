"""
FastAPI 入口 —— 提供 3 个核心接口：
  GET  /api/styles          列出可选风格（前端渲染风格选择卡片）
  POST /api/generate        提交生成任务（文案+风格） -> 返回 task_id
  GET  /api/tasks/{task_id} 查询任务状态 -> running/done/failed + 视频下载地址
  以及用户注册/登录、生成额度控制的接口（见下方 /api/auth/* ）
  以及人像照片上传+抠图接口（见下方 /api/upload_portrait）

运行方式见 backend/README.md
"""
import logging
import os
import shutil
import uuid

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (
    admin_console,
    ai_disclosure,
    alipay_service,
    auth,
    batch_factory,
    config,
    content_moderation,
    creation_modes,
    credit_rules,
    db,
    dialog_rules,
    media_auth,
    payment,
    pipeline,
    portrait_matting,
    quota_rules,
    redeem_rules,
    security,
    security_headers,
    templates,
    text_layout,
    tts,
    video_extract,
    video_skills,
    voice_catalog,
)
from .observability import (
    QUIET_PATHS,
    RequestTimer,
    get_request_id,
    log_extra,
    new_request_id,
    request_id_var,
    setup_logging,
)
from .schemas import (
    AdminStats,
    AuthResponse,
    BatchGenerateRequest,
    BatchGenerateResponse,
    CreateOrderRequest,
    CreateOrderResponse,
    ExpandSkillRequest,
    ExpandSkillResponse,
    ExtractRequest,
    ExtractResponse,
    GenerateRequest,
    GenerateResponse,
    LoginRequest,
    PortraitUploadResponse,
    RedeemRequest,
    RedeemResponse,
    RegisterRequest,
    SceneMediaUploadResponse,
    ScriptBatchRequest,
    ScriptBatchResponse,
    ScriptImportRequest,
    ScriptImportResponse,
    TalkingHeadPlanRequest,
    TalkingHeadRenderRequest,
    TaskStatus,
    UserInfo,
    UserUsageStats,
)
from .styles import get_style, list_styles

config.validate_production_config()  # 生产环境配置不达标会在这里直接拒绝启动，而不是带病运行
setup_logging()                       # 之后所有日志都带 request_id，生产默认 JSON 格式

_access_logger = logging.getLogger("access")

app = FastAPI(title="一句话生成口播视频 - MVP API")


@app.middleware("http")
async def request_context(request: Request, call_next):
    """
    给每个请求挂一个 request_id，并写一条结构化访问日志。

    - 调用方（前端/网关）传了 `X-Request-ID` 就用它，方便跨服务串起来；没传就生成；
    - 响应头一定回写 `X-Request-ID`，用户报障时把这个 ID 给我们，日志里一搜就是那一次；
    - 健康检查/静态资源不记，避免刷屏。
    """
    incoming = (request.headers.get("x-request-id") or "").strip()
    rid = incoming[:64] if incoming else new_request_id()
    # 同时挂到 request.state：unhandled_exception_handler 由 ServerErrorMiddleware 调用，
    # 那时本中间件已经退出、ContextVar 已复位，只能从 request 上取
    request.state.request_id = rid
    token = request_id_var.set(rid)
    timer = RequestTimer()
    try:
        response = await call_next(request)
    except Exception:
        # 这里记一次带 request_id 的完整堆栈；下面的 unhandled handler 负责回 JSON 给前端
        logging.getLogger("app.error").exception(
            "请求处理异常 %s %s", request.method, request.url.path, extra={"request_id": rid}
        )
        raise
    finally:
        request_id_var.reset(token)

    response.headers["X-Request-ID"] = rid
    path = request.url.path
    if not path.startswith(QUIET_PATHS):
        _access_logger.info(
            "%s %s -> %s", request.method, path, response.status_code,
            extra=log_extra(request_id=rid, method=request.method, path=path,
                            status=response.status_code, duration_ms=timer.elapsed_ms),
        )
    return response

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """未捕获异常也返回 JSON，避免前端 res.json() 收到纯文本 'Internal Server Error' 崩溃。
    服务端仍打印完整堆栈，便于查日志定位真实原因。"""
    rid = getattr(request.state, "request_id", None) or get_request_id()
    logging.getLogger("app.error").exception(
        "未捕获异常 %s %s [request_id=%s]", request.method, request.url.path, rid,
        extra={"request_id": rid},
    )
    # 把 request_id 一起返回：用户报障时给这个 ID，运维能在日志里精确定位到这一条
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误，请查看后端日志", "request_id": rid},
        headers={"X-Request-ID": rid},
    )


db.init_db()

# 启动自愈：上次进程被杀死/容器重启会残留 pending/running 任务，既占满队列又让用户拿不回额度
try:
    _reaped = db.reap_stale_tasks()
    if _reaped["reaped"]:
        print(f"[startup] 清理卡死任务 {_reaped['reaped']} 个，退还积分 {_reaped['refunded_credits']}", flush=True)
except Exception as _exc:  # 清理失败不能阻塞启动
    print(f"[startup] 卡死任务清理失败（忽略）：{_exc}", flush=True)

# 启动时按保留期清理历史失败记录：只删 failed（没有任何产物），成功任务不动
try:
    _pruned = db.prune_history(days=config.get_history_retention_days())
    if _pruned["task_rows"]:
        print(
            f"[startup] 清理 {config.get_history_retention_days()} 天前的失败任务 "
            f"{_pruned['task_rows']} 行（含历史记录 {_pruned['generation_rows']} 行）",
            flush=True,
        )
except Exception as _exc:  # 清理失败不能阻塞启动
    print(f"[startup] 历史记录清理失败（忽略）：{_exc}", flush=True)

print(
    f"[startup] APP_ENV={config.APP_ENV} | moderation_professional="
    f"{content_moderation.is_professional_moderation_configured()} | "
    f"http_tts={tts.is_http_tts_configured()} | "
    f"ai_provider_code={ai_disclosure.get_provider_code()} | db={db.DB_PATH}",
    flush=True,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.get_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)

class SignedStaticFiles(StaticFiles):
    """
    /storage 下的文件必须带有效签名（见 media_auth.py），否则 403。
    之前这里是裸 StaticFiles：谁拿到 URL 谁就能下载别人的成片。
    """

    async def get_response(self, path: str, scope):
        from urllib.parse import parse_qs

        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        sig = (query.get("sig") or [None])[0]
        if not media_auth.verify(path, sig):
            from starlette.responses import JSONResponse

            return JSONResponse(
                status_code=403,
                content={"detail": "链接无效或已过期，请重新打开该视频（签名有效期默认 6 小时）"},
            )
        return await super().get_response(path, scope)


app.mount("/storage", SignedStaticFiles(directory=pipeline.STORAGE_DIR), name="storage")
app.add_middleware(security_headers.SecurityHeadersMiddleware)   # nosniff / XFO / Referrer / 最小 CSP

# 运营管理端：独立的 Python 服务端渲染后台，与用户端前端完全分开（见 admin_console.py）
admin_console.mount(app)


ADMIN_EMAILS = set(os.environ.get("ADMIN_EMAILS", "").split(","))


def get_current_user(authorization: str = Header(None)) -> dict:
    """
    从 Authorization: Bearer <token> 头解析出当前登录用户。
    未登录/令牌无效/过期统一返回 401，不区分具体原因，避免给攻击者提示信息。
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization[len("Bearer "):]
    payload = auth.decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录")
    user = db.get_user_by_id(payload["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    if db.is_user_banned(user):
        # 封禁要能立即生效：已签发的令牌在过期前也一并拒绝
        raise HTTPException(status_code=403, detail="账号已被封禁，如有疑问请联系客服")
    return user


def require_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """
    【如实说明】管理员判断目前只是"邮箱在环境变量ADMIN_EMAILS白名单里"这种
    最简单的方式，没有做角色权限系统(RBAC)。正式商业化运营，团队人数变多后
    建议换成真正的角色权限管理，这里先用最小成本的方式满足"能看到数据"这个
    当下最迫切的需求。
    """
    if current_user["email"] not in ADMIN_EMAILS:
        raise HTTPException(status_code=403, detail="无权限访问")
    return current_user


@app.post("/api/auth/register", response_model=AuthResponse)
def register(req: RegisterRequest):
    if "@" not in req.email or len(req.password) < 6:
        raise HTTPException(status_code=400, detail="邮箱格式不对，或密码长度不足6位")
    try:
        user = db.create_user(req.email, auth.hash_password(req.password))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    token = auth.create_token(user["id"], user["email"])
    return AuthResponse(access_token=token, email=user["email"], credits=user["credits"])


@app.post("/api/auth/login", response_model=AuthResponse)
def login(req: LoginRequest, request: Request):
    """登录带失败限速：同一 IP/账号连续失败过多会被锁定一段时间（见 security.py）"""
    limit_key = f"{req.email.strip().lower()}|{security.client_key(request, 'login')}"
    retry_after = security.login_limiter.retry_after(limit_key)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail=f"登录失败次数过多，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )
    user = db.get_user_by_email(req.email)
    if not user or not auth.verify_password(req.password, user["password_hash"]):
        security.login_limiter.record_failure(limit_key)
        raise HTTPException(status_code=401, detail="邮箱或密码不正确")
    if db.is_user_banned(user):
        raise HTTPException(status_code=403, detail="账号已被封禁，如有疑问请联系客服")
    security.login_limiter.reset(limit_key)
    token = auth.create_token(user["id"], user["email"])
    return AuthResponse(access_token=token, email=user["email"], credits=user["credits"])


@app.get("/api/auth/me", response_model=UserInfo)
def me(current_user: dict = Depends(get_current_user)):
    return UserInfo(email=current_user["email"], credits=current_user["credits"])


PORTRAIT_DIR = os.path.join(pipeline.STORAGE_DIR, "portraits")
os.makedirs(PORTRAIT_DIR, exist_ok=True)


@app.post("/api/upload_portrait", response_model=PortraitUploadResponse)
async def upload_portrait(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """
    上传一张人像照片，尝试做RVM抠图。模型不可用时直接保存原图并返回
    matting_applied=False，不阻断流程——人像抠图是"锦上添花"，不是硬依赖。
    """
    portrait_id = uuid.uuid4().hex[:12]
    raw_path = os.path.join(PORTRAIT_DIR, f"{portrait_id}_raw.png")
    content = await file.read()
    with open(raw_path, "wb") as f:
        f.write(content)

    matted = portrait_matting.matte_portrait(raw_path)
    matting_applied = matted is not None
    if matted is None:
        from PIL import Image
        matted = Image.open(raw_path).convert("RGBA")  # 降级：直接用原图，不做抠图

    final_path = os.path.join(PORTRAIT_DIR, f"{portrait_id}.png")
    matted.save(final_path)
    return PortraitUploadResponse(portrait_id=portrait_id, matting_applied=matting_applied)


SCENE_MEDIA_DIR = os.path.join(pipeline.STORAGE_DIR, "scene_media")
os.makedirs(SCENE_MEDIA_DIR, exist_ok=True)



@app.post("/api/upload_scene_media", response_model=SceneMediaUploadResponse)
async def upload_scene_media(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """
    场景素材上传（对应截图"场景素材（选填）·0/10"）—— 对应"动效解说"模式用。

    【如实说明，现在只支持静态图片】截图里描述支持上传视频（单段MP4/MOV，
    最多30秒/50MB，自动静音），本次只实现了图片上传接入渲染背景这一部分，
    视频素材上传（含自动静音、按比例保留）没有做——这是明确的后续工作，
    不是本次假装做了。前端目前也只应该暴露"上传照片"的入口，不要放视频
    上传按钮误导用户，等视频支持做完再放开。
    """
    media_id = uuid.uuid4().hex[:12]
    path = os.path.join(SCENE_MEDIA_DIR, f"{media_id}.png")
    content = await file.read()
    import io

    from PIL import Image
    try:
        img = Image.open(io.BytesIO(content)).convert("RGB")
    except Exception:
        raise HTTPException(status_code=400, detail="文件不是有效的图片格式")
    img.save(path)
    return SceneMediaUploadResponse(media_id=media_id, count_uploaded=1)


# ---------------------------------------------------------------- 真人口播一键剪辑
# 入口差异：文案生成是"给一句话，我们造一条视频"；真人口播是"用户自己拍，我们只剪气口+加字幕"。
# 因此这里不接文案、不接 TTS，参数只有源片 + 剪辑档位 + 是否烧字幕。
# 能力探测（FFmpeg / libass / ASR）与 I/O 都在 talking_head_service.py，纯逻辑在 talking_head.py。

@app.get("/api/talking_head/capabilities")
def talking_head_capabilities():
    """前端用它决定入口是否可用、字幕能否烧 —— 缺什么就明说，不让用户点空按钮"""
    from . import talking_head_service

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
    from . import talking_head_service

    meta = talking_head_service.read_meta(source_id)
    if not meta or meta.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="源片不存在，请重新上传")
    return meta, talking_head_service.source_path(source_id)


@app.post("/api/talking_head/upload")
async def talking_head_upload(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """上传真人拍摄的口播原片（不做任何处理，只落地 + 记录归属）"""
    from . import talking_head_service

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


@app.post("/api/talking_head/plan")
def talking_head_plan(
    req: TalkingHeadPlanRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    剪辑计划预览（不扣积分、不产出成片）：告诉用户会剪掉多少、留多长时间。

    这一步是"点出气口"的可视化：气口区间、保留片段、剪掉比例都直接返回，
    用户可以据此换档位再决定要不要真的生成。
    """
    from . import talking_head, talking_head_service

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


@app.post("/api/talking_head/render", response_model=GenerateResponse)
async def talking_head_render(
    req: TalkingHeadRenderRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    """
    一键剪辑：扣额度 → 建任务 → 分发。走的是和文案生成同一条队列/配额/退款逻辑，
    因此 worker 模式（WORKER_MODE=process）对真人口播同样生效。
    """
    from . import talking_head, talking_head_service

    meta, source_file = _talking_head_source(req.source_id, current_user["id"])
    resolved = talking_head.resolve_options(req.preset, req.model_dump())

    try:
        talking_head_service.require_ready()
        talking_head_service.probe_source(source_file)
    except talking_head_service.CapabilityError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except talking_head_service.SourceError as e:
        raise HTTPException(status_code=400, detail=str(e))

    db.reap_stale_tasks()
    if db.active_task_count() >= config.get_max_queued_tasks():
        raise HTTPException(status_code=429, detail="当前生成队列已满，请稍后再试（避免单机渲染过载）")
    _ensure_user_quota(current_user["id"], 1)

    cost = credit_rules.cost_for("talking_head", None)
    if not db.deduct_credit(current_user["id"], cost):
        raise HTTPException(status_code=402, detail=f"生成额度不足：一键剪辑每条需要 {cost} 积分，请充值后再试")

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
    return GenerateResponse(task_id=task_id, credits_used=cost)


@app.get("/api/video_skills")
def get_video_skills():
    """
    "视频技能"列表——对应"给AI一个说明书"的产品需求。用户选一个场景化的技能
    （产品宣传/个人IP口播/获客引流/品牌故事），只填几个关键词，不用自己写完整文案。
    """
    return {"skills": video_skills.list_skills()}


@app.post("/api/expand_skill", response_model=ExpandSkillResponse)
async def expand_skill(req: ExpandSkillRequest, current_user: dict = Depends(get_current_user)):
    """
    把用户填的几个关键词，按选定技能的"说明书"扩写成完整口播文案。
    这一步不消耗生成额度（只是文案准备阶段，真正生成视频时才扣额度）。
    """
    try:
        result = await video_skills.expand_with_skill(req.skill_id, req.user_input)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ExpandSkillResponse(**result)


@app.post("/api/scripts/generate", response_model=ScriptBatchResponse)
async def generate_scripts(req: ScriptBatchRequest, current_user: dict = Depends(get_current_user)):
    """批量口播文案生成（日产100条场景）：默认确定性模板组合，不消耗生成额度；AI 扩写需显式选择"""
    try:
        return ScriptBatchResponse(**await batch_factory.generate_scripts(req.model_dump()))
    except batch_factory.LLMUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/scripts/import", response_model=ScriptImportResponse)
def import_scripts(req: ScriptImportRequest, current_user: dict = Depends(get_current_user)):
    """批量导入已有文案（TXT 每行一条或 CSV 文案列），自动清洗编号、去重和长度校验"""
    return ScriptImportResponse(**batch_factory.parse_imported_scripts(req.raw))


@app.get("/api/queue/status")
def queue_status():
    """实时排队占用，供前端批量工厂自动分批与限速（不绕过后端保护）"""
    return {
        "active": db.active_task_count(),
        "max_queued": config.get_max_queued_tasks(),
        "max_concurrent": config.get_max_concurrent_renders(),
        "batch_texts_limit": 10,
    }


@app.get("/api/creation_modes")
def get_creation_modes():
    """对应截图里"选择创作方式"那一层，诚实标注每个模式的真实完成度(live/partial/coming_soon)"""
    return {"modes": creation_modes.list_modes()}


@app.post("/api/redeem", response_model=RedeemResponse)
def redeem(req: RedeemRequest, request: Request, current_user: dict = Depends(get_current_user)):
    """
    核销兑换码。规则（每人上限/有效期/使用次数）全部在 db.redeem_code 里强制校验，
    任一不满足直接 400 并给出可读原因，不会出现"扣了一半"的中间状态。
    """
    code = (req.code or "").strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="请输入兑换码")

    limit_key = security.client_key(request, "redeem")
    retry_after = security.redeem_limiter.retry_after(limit_key)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail=f"尝试次数过多，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        result = db.redeem_code(code, current_user["id"])
    except ValueError as e:
        # 只有"码不存在"这类输错才计数；已过期/已用完/自己已用过不算暴力破解
        if "不存在" in str(e):
            security.redeem_limiter.record_failure(limit_key)
        raise HTTPException(status_code=400, detail=str(e))
    security.redeem_limiter.reset(limit_key)
    user = db.get_user_by_id(current_user["id"])
    return RedeemResponse(credits_added=result["credits"], total_credits=user["credits"])


@app.get("/api/redeem/rules")
def get_redeem_rules():
    """公开的兑换规则摘要：前端据此提示「每人最多兑换 N 个」等信息"""
    rules = redeem_rules.get_rules()
    return {
        "per_user_limit": rules["per_user_limit"],
        "default_valid_days": rules["default_valid_days"],
        "hint": (
            f"每个账号最多可兑换 {rules['per_user_limit']} 个兑换码"
            if rules["per_user_limit"] > 0 else "兑换码数量不限，每个码的有效期以发放时为准"
        ),
    }


@app.get("/api/packages")
def get_packages():
    return {"packages": payment.list_packages()}


@app.post("/api/orders", response_model=CreateOrderResponse)
def create_order(req: CreateOrderRequest, current_user: dict = Depends(get_current_user)):
    try:
        order = payment.create_order(current_user["id"], req.package_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 如果支付宝已配置（沙盒或正式均可），顺带生成真实支付链接；未配置时仅返回订单信息，
    # 前端此时应该走 mock_pay（仅限非生产环境，见下方端点的环境判断）
    pay_url = None
    if alipay_service.is_configured():
        pay_url = alipay_service.create_payment_url(
            order_id=order["order_id"],
            amount_yuan=order["amount_cents"] / 100,
            subject=f"视频生成额度充值-{req.package_id}",
        )
    return CreateOrderResponse(**order, pay_url=pay_url)


@app.post("/api/payment/alipay/notify")
async def alipay_notify(request: Request):
    """
    支付宝异步回调地址（ALIPAY_NOTIFY_URL要指向这里）。验签通过后才会给订单加额度，
    防止任何人伪造回调白嫖额度。这个接口在sandbox和生产环境都应该保持开启——
    它和mock_pay不是一回事，不能混为一谈去禁用。
    """
    form = await request.form()
    data = dict(form)
    if not alipay_service.verify_callback(dict(data)):
        raise HTTPException(status_code=400, detail="签名验证失败")
    if data.get("trade_status") in ("TRADE_SUCCESS", "TRADE_FINISHED"):
        db.mark_order_paid(data["out_trade_no"], provider_transaction_id=data.get("trade_no"))
    return "success"  # 支付宝要求收到"success"字符串才会停止重试回调


@app.post("/api/orders/{order_id}/mock_pay")
def mock_pay_order(order_id: str, current_user: dict = Depends(get_current_user)):
    """
    【仅开发/测试环境可用，生产环境直接403拒绝】
    这不再是"靠注释提醒自己记得删"，而是运行时强制检查 config.IS_PRODUCTION，
    生产环境下这个接口即使部署上去了也无法被调用。
    """
    if config.IS_PRODUCTION:
        raise HTTPException(status_code=403, detail="该接口仅限开发/测试环境使用")
    if not payment.mock_pay(order_id):
        raise HTTPException(status_code=400, detail="订单不存在或已处理过")
    user = db.get_user_by_id(current_user["id"])
    return {"ok": True, "credits": user["credits"]}


@app.get("/api/admin/stats", response_model=AdminStats)
def get_admin_stats(current_user: dict = Depends(require_admin)):
    return AdminStats(**db.admin_stats())


@app.get("/api/styles")
def get_styles():
    """风格列表附带积分单价，前端可在按钮上直接显示「本次消耗 X 积分」"""
    styles = list_styles()
    rules = credit_rules.get_rules()
    for item in styles:
        item["credits"] = credit_rules.cost_for(item["style_id"], None)
    return {"styles": styles, "credit_rules": {"default": rules["default"]}}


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


@app.get("/api/bootstrap")
def bootstrap(authorization: str = Header(None)):
    """前端首屏一次拉取全部目录与状态，减少请求数，避免多点失败。
    带有效 token 时顺便返回用户信息、额度与用量；无 token/失效时只返回公共目录。"""
    data = {
        "styles": list_styles(),
        "templates": templates.list_templates(),
        "skills": video_skills.list_skills(),
        "modes": [m for m in creation_modes.list_modes() if creation_modes.is_available(creation_modes.get_mode(m["mode_id"]))],
        "voices": voice_catalog.list_voices(),
        "system": get_system_status(),
    }
    if authorization and authorization.startswith("Bearer "):
        payload = auth.decode_token(authorization[len("Bearer "):])
        user = db.get_user_by_id(payload["user_id"]) if payload else None
        if user:
            data["user"] = {"email": user["email"], "credits": user["credits"]}
            data["usage"] = db.get_user_usage_stats(user["id"])
            data["packages"] = payment.list_packages()
    return data


@app.get("/api/templates")
def get_templates():
    """P1 行业模板/话术包列表：选模板自动带出推荐风格与模式，减少用户操作"""
    return {"templates": templates.list_templates()}


@app.get("/api/voices")
def get_voices():
    """P2 音色目录：包含中文/粤语/多语种，可通过 VOICE_CATALOG_JSON 追加商业音色"""
    return {"voices": voice_catalog.list_voices()}


@app.get("/api/system/status")
def get_system_status():
    """如实暴露当前内容审核/TTS/AI标识的真实状态，前端据此提示用户，不静默降级"""
    return {
        "moderation_provider": content_moderation.get_provider_name(),
        "moderation_professional": content_moderation.is_professional_moderation_configured(),
        "moderation_warning": None if content_moderation.is_professional_moderation_configured() else content_moderation.FALLBACK_WARNING,
        "tts_provider": "http_tts" if tts.is_http_tts_configured() and tts.TTS_PROVIDER in ("auto", "http") else (
            "piper" if tts.PIPER_VOICE and tts.piper_ready() else "edge_tts"
        ),
        "tts": tts.diagnose(),
        "ai_disclosure_text": ai_disclosure.DISCLOSURE_TEXT,
        "ai_provider_code": ai_disclosure.get_provider_code(),
        "max_concurrent_renders": config.get_max_concurrent_renders(),
        "max_queued_tasks": config.get_max_queued_tasks(),
        "max_active_tasks_per_user": config.get_max_active_tasks_per_user(),
        "worker_mode": config.get_worker_mode(),
        "render_queue": db.queue_stats(),
        "quota_rules": quota_rules.get_rules(),
        "credit_rules": credit_rules.get_rules(),
        "redeem_rules": redeem_rules.get_rules(),
        "dialog_rules": dialog_rules.get_rules(),
    }


@app.get("/api/usage", response_model=UserUsageStats)
def get_usage(current_user: dict = Depends(get_current_user)):
    stats = db.get_user_usage_stats(current_user["id"])
    return UserUsageStats(**stats, credits=current_user["credits"])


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

@app.post("/api/generate", response_model=GenerateResponse)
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
    cost = credit_rules.cost_for(style_id, mode_id)
    if not db.deduct_credit(current_user["id"], cost):
        raise HTTPException(
            status_code=402,
            detail=f"生成额度不足：该风格每条需要 {cost} 积分，请充值后再试",
        )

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
    return GenerateResponse(task_id=task_id, credits_used=cost)


@app.delete("/api/talking_head/source/{source_id}")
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
    from . import talking_head_service

    meta, _ = _talking_head_source(source_id, current_user["id"])
    if db.has_active_task_for_source(source_id):
        raise HTTPException(status_code=409, detail="这条原片正在剪辑中，请等任务结束后再删除")
    talking_head_service.delete_source(source_id)
    return {"deleted": True, "source_id": meta["source_id"]}


@app.post("/api/generate/batch", response_model=BatchGenerateResponse)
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
    unit_cost = credit_rules.cost_for(style_id, mode_id)
    total_cost = unit_cost * count
    if not db.deduct_credit(current_user["id"], total_cost):
        raise HTTPException(
            status_code=402,
            detail=f"额度不足：该风格每条 {unit_cost} 积分，本次 {count} 条共需 {total_cost} 积分，当前余额不够",
        )

    task_ids: list[str] = []
    try:
        for idx, value in accepted:
            task_id = pipeline.create_task()
            db.record_generation_task(
                task_id, current_user["id"], value, style_id, mode_id, req.template_id, credits_used=unit_cost
            )
            task_ids.append(task_id)
            _dispatch_render(background_tasks, {
                "task_id": task_id, "text": value, "style_id": style_id, "voice": req.voice,
                "user_id": current_user["id"], "portrait_id": req.portrait_id,
                "speech_rate": req.speech_rate, "scene_media_ids": req.scene_media_ids,
                "mode_id": mode_id, "template_id": req.template_id, "credits_used": unit_cost,
            })
    except Exception:
        db.refund_credit(current_user["id"], total_cost)
        raise
    return BatchGenerateResponse(task_ids=task_ids, credits_used=total_cost, rejected=rejected)


@app.get("/api/tasks/{task_id}", response_model=TaskStatus)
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
    )


@app.get("/api/tasks/{task_id}/subtitles")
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


@app.post("/api/extract", response_model=ExtractResponse)
def extract_video(req: ExtractRequest, current_user: dict = Depends(get_current_user)):
    """
    提取抖音/快手/视频号分享内容的文案+视频信息，并附带本地启发式结构拆解。

    需要登录：这个接口会让服务端出站去抓第三方页面，匿名可用等于给任何人一个
    "拿我们服务器 IP 去刷抖音"的免费代理，既耗资源也容易把我们自己的出口 IP 打脏。
    【如实说明】目前只实现了抖音，快手/视频号会返回 501，不是bug，
    见 video_extract.py 文件顶部说明。这类接口依赖对方平台页面结构，
    随时可能因平台调整而失效，失败时会返回明确的错误信息而不是假数据。
    """
    try:
        result = video_extract.extract_from_share_text(req.share_text)
        result["structure"] = video_extract.analyze_caption_structure(result.get("caption", ""))
        return ExtractResponse(**result)
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"提取失败: {e}")


@app.get("/api/history")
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
        })
    return {"history": results}


@app.delete("/api/tasks/{task_id}")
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



@app.get("/api/health")
def health():
    return {"ok": True, "ai_disclosure": ai_disclosure.DISCLOSURE_TEXT}


@app.get("/api/tts/status")
def get_tts_status():
    """
    配音能力静态探测：哪些渠道已配置/已安装、Piper 模型是否就位。
    用于回答「为什么生成的视频没有声音」——先看这里，再跑 /api/tts/test。
    """
    return tts.diagnose()


@app.post("/api/tts/test")
def test_tts(current_user: dict = Depends(get_current_user)):
    """
    真实合成一小段测试语音，返回实际使用的渠道 + 每一步失败原因。
    不扣额度、不落库，只写临时文件后删除。
    """
    import asyncio
    import tempfile

    tmp_dir = tempfile.mkdtemp(prefix="tts_test_")
    out_path = os.path.join(tmp_dir, "test.mp3")
    try:
        result = asyncio.run(tts.synthesize_speech("这是一段配音测试，用于确认内容是否正常。", out_path))
        return {
            "provider": result.get("provider"),
            "is_real_tts": result.get("is_real_tts"),
            "duration_ms": result.get("duration_ms"),
            "attempts": result.get("attempts"),
            "tts_error": result.get("tts_error"),
            "hint": None if result.get("is_real_tts") else (
                "所有真实配音渠道都失败，正式任务会产出静音视频。"
                "请按 attempts 里的原因处理：升级 edge-tts 需可访问微软语音服务；"
                "或配置 TTS_API_URL/TTS_API_KEY；或启用本地 Piper 离线配音。"
            ),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
