"""
环境配置 —— 区分开发/生产环境，production 环境下会做几件"上线前必须做对"的事：
① 禁止使用默认的不安全密钥（APP_SECRET_KEY）
② 禁用开发测试专用接口（mock支付等）
③ 更严格的CORS来源限制

【为什么单独抽一个config.py】
之前的实现里，"这是开发环境专用，上线前记得删"这种提醒，全部只存在于代码注释里，
靠人肉记得去改，这是真实场景里最容易出问题的地方——人一忙就忘了删。
现在改成用 APP_ENV 环境变量做运行时强制检查，生产环境下如果密钥没改、
或者访问了mock接口，会直接报错拒绝启动/拒绝请求，而不是"希望你记得"。
"""
import os
import sys

APP_ENV = os.environ.get("APP_ENV", "development")  # "development" | "production"
IS_PRODUCTION = APP_ENV == "production"

INSECURE_DEFAULT_SECRET = "dev-only-insecure-secret-change-me-in-production"


def validate_production_config() -> None:
    """
    在生产环境启动时做强制检查，检查不过直接让进程退出，而不是带着不安全配置
    "看起来正常"地跑起来。main.py 会在应用启动时调用这个函数。
    """
    if not IS_PRODUCTION:
        return

    errors = []

    secret = os.environ.get("APP_SECRET_KEY", INSECURE_DEFAULT_SECRET)
    placeholder_markers = ("change-me", "changeme", "your-", "example", "replace-me")
    if secret == INSECURE_DEFAULT_SECRET or any(m in secret.lower() for m in placeholder_markers) or len(secret) < 32:
        errors.append(
            "APP_SECRET_KEY 仍是占位符或过短，生产环境必须用 secrets.token_hex(32) 生成至少 32 位真实随机密钥"
        )

    if not os.environ.get("ADMIN_EMAILS"):
        errors.append("ADMIN_EMAILS 未配置，管理后台将对所有人不可访问（这可能是你想要的，但请确认）")

    cors_origins = os.environ.get("CORS_ALLOWED_ORIGINS", "")
    if not cors_origins or cors_origins == "*":
        errors.append("生产环境不应该用 CORS_ALLOWED_ORIGINS=* （允许任意来源跨域），请设置成你真实的前端域名")

    # 《人工智能生成合成内容标识办法》+ UGC 内容安全是上线红线：
    # 生产环境必须接入专业内容安全审核网关，不允许靠"基础格式检查"裸奔上线。
    provider = os.environ.get("MODERATION_PROVIDER", "gateway").strip().lower()
    if provider == "tencent_tms":
        moderation_ready = bool(os.environ.get("TENCENT_SECRET_ID") and os.environ.get("TENCENT_SECRET_KEY"))
    elif provider == "aliyun_green":
        moderation_ready = bool(
            os.environ.get("ALIBABA_CLOUD_ACCESS_KEY_ID") and os.environ.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET")
        )
    else:
        moderation_ready = bool(
            os.environ.get("CONTENT_MODERATION_API_URL") and os.environ.get("CONTENT_MODERATION_API_KEY")
        )
    if not moderation_ready:
        errors.append(
            "生产环境必须配置专业内容安全审核：设置 MODERATION_PROVIDER=tencent_tms 或 aliyun_green 并填对应官方密钥"
            "（有免费额度），或配置 CONTENT_MODERATION_API_URL 与 CONTENT_MODERATION_API_KEY 网关；"
            "不得只靠基础格式检查"
        )

    if errors:
        print("=" * 60, file=sys.stderr)
        print("【生产环境配置检查未通过，拒绝启动】", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        print("=" * 60, file=sys.stderr)
        sys.exit(1)


def get_cors_origins() -> list[str]:
    if not IS_PRODUCTION:
        return ["*"]  # 开发环境放开跨域，方便本地调试
    origins = os.environ.get("CORS_ALLOWED_ORIGINS", "")
    return [o.strip() for o in origins.split(",") if o.strip()]


def get_max_concurrent_renders() -> int:
    """单机同时渲染的参考并发数（用于推导排队上限），保护 CPU/磁盘不被打满"""
    try:
        return max(1, int(os.environ.get("MAX_CONCURRENT_RENDERS", "2")))
    except ValueError:
        return 2


def get_worker_mode() -> str:
    """
    渲染任务怎么执行：
      - "inline"（默认）：跑在 API 进程的 BackgroundTasks 里，行为和改造前完全一致，
        单机小规模够用，也是出问题时的回滚开关；
      - "process"：只入队（task_states.payload_json），由独立进程 `python -m app.render_worker`
        领取执行，API 不再做重活，可以起多个 worker 横向扩。
    非法值一律按 inline 处理，避免打错一个字母就"任务永远不跑"。
    """
    mode = (os.environ.get("WORKER_MODE") or "inline").strip().lower()
    return mode if mode in ("inline", "process") else "inline"


def get_max_queued_tasks() -> int:
    """允许同时处于 pending/running 的任务总数上限（含批量生成的排队条目）。
    默认按单机并发数保守推导（至少10），日产100条场景可用 MAX_QUEUED_TASKS 适度放宽到 20~50；
    前端批量工厂会自动分批提交并在队列满时等待，绝不绕过这个保护。
    """
    default = max(get_max_concurrent_renders() * 5, 10)
    try:
        return max(10, min(500, int(os.environ.get("MAX_QUEUED_TASKS", str(default)))))
    except ValueError:
        return default

def get_history_retention_days() -> int:
    """
    失败任务记录的保留天数（默认 30，`HISTORY_RETENTION_DAYS` 可调，最小 1，0 表示不清理）。

    为什么要留这个旋钮：task_states/generation_tasks 只增不减，跑久了单机 SQLite 会被
    历史失败行撑大（作者沙盒里 1299 行有 1253 行是测试残留的 failed），
    列表查询和计数都会变慢。成功任务不在此列 —— 它们带着成片文件，是用户的历史资产。
    """
    try:
        value = int(os.environ.get("HISTORY_RETENTION_DAYS", "30"))
    except ValueError:
        value = 30
    return max(0, value)


def get_output_retention_days() -> int:
    """
    成片保留天数（默认 90，`OUTPUT_RETENTION_DAYS` 可调，0 表示不自动清理）。

    成片是用户的历史资产，所以默认给得很宽（一个季度）。但磁盘不是无限的：一条 1 分钟
    成片约 1~3 MB，日更 100 条一年就是 70 GB 量级，单机部署迟早撑爆。
    过期清理只删文件、不删记录：任务列表里照样能看到这条历史，只是标成「成片已过期」。
    羊毛出在羊身上 —— 想长期保存的用户应该在到期前自己下载（产品侧的历史页就是这么写的）。
    """
    return _days("OUTPUT_RETENTION_DAYS", 90)


def get_source_retention_days() -> int:
    """
    源片（真人口播上传的原片）保留天数（默认 7，`SOURCE_RETENTION_DAYS` 可调，0 表示不清理）。

    源片给的保留期比成片短得多，理由：它是用户的原始素材（可能是别人的脸和声音），
    长期躺在服务器上只有风险没有收益；而重跑/再剪通常在上传后当天就完成。
    清理前会跳过「仍有排队/渲染中的任务在用这个源片」的情况。
    """
    return _days("SOURCE_RETENTION_DAYS", 7)


def _days(env: str, default: int) -> int:
    try:
        value = int(os.environ.get(env, str(default)))
    except ValueError:
        return default
    return max(0, value)


def get_max_active_tasks_per_user() -> int:
    """
    单个用户同时排队/渲染的任务上限（默认 10，与批量生成单次上限一致）。
    目的是防止一个账号吃满全局队列；`MAX_ACTIVE_TASKS_PER_USER` 可调，最小 1。
    """
    try:
        value = int(os.environ.get("MAX_ACTIVE_TASKS_PER_USER", "10"))
    except ValueError:
        value = 10
    return max(1, value)
