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
    if secret == INSECURE_DEFAULT_SECRET:
        errors.append("APP_SECRET_KEY 仍然是不安全的默认值，生产环境必须设置一个随机密钥")

    if not os.environ.get("ADMIN_EMAILS"):
        errors.append("ADMIN_EMAILS 未配置，管理后台将对所有人不可访问（这可能是你想要的，但请确认）")

    cors_origins = os.environ.get("CORS_ALLOWED_ORIGINS", "")
    if not cors_origins or cors_origins == "*":
        errors.append("生产环境不应该用 CORS_ALLOWED_ORIGINS=* （允许任意来源跨域），请设置成你真实的前端域名")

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
