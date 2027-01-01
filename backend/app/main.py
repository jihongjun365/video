"""
FastAPI 入口 —— 只做应用装配：配置校验、日志、中间件、异常处理、静态挂载、路由注册。

业务路由按产品域拆在 app/routers/ 下：
  auth_routes   注册 / 登录 / 当前用户
  media         人像与素材上传、分享链接内容提取
  talking_head  真人口播一键剪辑
  catalog       风格 / 模板 / 音色 / 创作模式 / 技能 / 脚本 / 启动数据
  billing       套餐 / 订单 / 支付回调 / 兑换码 / 用量
  generation    文案生成流水线（单条 / 批量）与任务查询
  system        健康检查 / 系统状态 / 队列 / 配音自检 / 管理端统计
登录态与管理员权限依赖在 app/deps.py。

运行方式见 backend/README.md
"""
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (
    admin_console,
    ai_disclosure,
    config,
    content_moderation,
    db,
    expire_media,
    media_auth,
    pipeline,
    security_headers,
    tts,
)
from .deps import ADMIN_EMAILS, get_current_user, require_admin  # noqa: F401  # 兼容旧导入路径（tests / app.db 文档引用）
from .observability import (
    QUIET_PATHS,
    RequestTimer,
    get_request_id,
    log_extra,
    new_request_id,
    request_id_var,
    setup_logging,
)
from .routers import (
    auth_routes,
    billing,
    catalog,
    generation,
    media,
    system,
    talking_head_routes,
)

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

# 启动时按保留期清理源片/成片：磁盘写满会连带 SQLite 的 WAL 一起挂，比"新视频存不下"严重得多
try:
    _expired = expire_media.expire()
    if _expired["outputs_removed"] or _expired["sources_removed"]:
        print(
            f"[startup] 媒体过期清理：成片 {_expired['outputs_removed']} 个、"
            f"源片 {_expired['sources_removed']} 个，释放 {_expired['bytes_freed'] / 1048576:.1f} MB",
            flush=True,
        )
except Exception as _exc:  # 清理失败不能阻塞启动
    print(f"[startup] 媒体过期清理失败（忽略）：{_exc}", flush=True)

_schema = db.schema_info()
print(
    f"[startup] 数据库 schema=v{_schema['version']}/{_schema['target']}"
    f"{'（已最新）' if _schema['up_to_date'] else '（有未应用迁移！）'}",
    flush=True,
)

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

# 路由注册：顺序不影响匹配（都是普通前缀路径），但保持与拆分前的分组一致，便于对照。
for _module in (
    auth_routes,
    media,
    talking_head_routes,
    catalog,
    billing,
    generation,
    system,
):
    app.include_router(_module.router)
