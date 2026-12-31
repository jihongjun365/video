"""
内容安全审核 —— 优先调用专业第三方内容安全服务，未配置时如实降级。

【如实说明，请务必读完】
- 本项目不自行维护"政治敏感词库"或任何自攒的审查规则（见 AGENT_RULES.md 规则三）：
  自己攒词表既不可靠也容易误伤，语义审核必须交给阿里云内容安全、腾讯云天御等
  拥有持续更新规则库与人工复核能力的专业服务。
- 为了让"接专业服务"这件事在工程上可落地、可测试，本模块定义一个最小的
  **审核网关 HTTP 协议**，由部署方把网关映射到所选服务商的官方 SDK/API：
    POST  {CONTENT_MODERATION_API_URL}
    Header: Authorization: Bearer {CONTENT_MODERATION_API_KEY}
    Body:   {"text": "<待审核文案>"}
    Response: {"pass": true/false, "reason": "<可选原因>"}
  这不编造任何厂商 SDK 的字段名或接口地址；部署方对照所购服务的官方文档实现
  这个网关即可（例如用阿里云 TextModerationPlus / 腾讯云天御的官方 SDK）。
- 降级策略（遵循"失败降级且明确告知"模式）：
  * 开发环境：未配置网关或调用失败时，只做最基础格式检查，并在返回值里用
    `provider` 与 `warning` 明确告知"未启用专业内容审核"；
  * 生产环境：未配置或调用失败时 **直接拒绝请求（fail-closed）**，
    config.validate_production_config() 也会在启动时强制要求配置审核网关。
"""
import os

import requests

from . import moderation_adapters

ALIYUN_ENDPOINT = os.environ.get("ALIYUN_CONTENT_SECURITY_ENDPOINT")
ALIYUN_ACCESS_KEY = os.environ.get("ALIYUN_CONTENT_SECURITY_AK")
GATEWAY_URL = os.environ.get("CONTENT_MODERATION_API_URL", "").strip()
GATEWAY_KEY = os.environ.get("CONTENT_MODERATION_API_KEY", "").strip()
GATEWAY_TIMEOUT = float(os.environ.get("CONTENT_MODERATION_TIMEOUT", "5"))
PROVIDER = os.environ.get("MODERATION_PROVIDER", "gateway").strip().lower()  # gateway | tencent_tms | aliyun_green

FALLBACK_WARNING = "未启用专业内容审核（仅做了基础格式检查），不可作为正式上线的内容安全保障"


class ModerationUnavailable(RuntimeError):
    """专业审核服务不可用或生产环境未配置：调用方必须明确拒绝/告知，不能静默放行"""


def get_provider_name() -> str:
    if PROVIDER == "tencent_tms" and moderation_adapters.tencent_configured():
        return "tencent_tms"
    if PROVIDER == "aliyun_green" and moderation_adapters.aliyun_configured():
        return "aliyun_green"
    if GATEWAY_URL and GATEWAY_KEY:
        return "professional_gateway"
    return "fallback_basic_check"


def is_professional_moderation_configured() -> bool:
    if PROVIDER == "tencent_tms":
        return moderation_adapters.tencent_configured()
    if PROVIDER == "aliyun_green":
        return moderation_adapters.aliyun_configured()
    return bool(GATEWAY_URL and GATEWAY_KEY)


def _call_gateway(text: str) -> dict:
    try:
        resp = requests.post(
            GATEWAY_URL,
            json={"text": text},
            headers={"Authorization": f"Bearer {GATEWAY_KEY}"},
            timeout=GATEWAY_TIMEOUT,
        )
    except Exception as e:
        raise ModerationUnavailable(f"专业审核服务连接失败（{GATEWAY_URL}）: {e}") from e

    snippet = (resp.text or "").strip().replace("\n", " ")[:160] or "空响应"
    ctype = "未知"
    if hasattr(resp, "headers"):
        ctype = resp.headers.get("content-type") or resp.headers.get("Content-Type") or "未知"
    if resp.status_code >= 400:
        raise ModerationUnavailable(
            f"专业审核网关返回 HTTP {resp.status_code}（Content-Type: {ctype}）：{snippet}"
        )
    try:
        data = resp.json()
    except Exception as e:
        raise ModerationUnavailable(
            f"专业审核网关未返回 JSON（HTTP {resp.status_code}, Content-Type: {ctype}）：{snippet}；"
            "请确认 CONTENT_MODERATION_API_URL 指向按 POST {\"text\"} -> {\"pass\": bool} 约定实现的网关，"
            "而不是服务商控制台首页或反向代理错误页"
        ) from e

    if not isinstance(data, dict) or not isinstance(data.get("pass"), bool):
        raise ModerationUnavailable("专业审核服务返回格式不符合约定（需要 {\"pass\": bool, \"reason\"?: str}）")

    return {
        "pass": data["pass"],
        "reason": data.get("reason"),
        "provider": "professional_gateway",
        "warning": None,
    }


async def moderate_text(text: str) -> dict:
    """
    返回 {"pass": bool, "reason": str|None, "provider": str, "warning": str|None}
    生产环境在专业审核缺失/失败时抛 ModerationUnavailable，由接口层返回 503。
    """
    from . import config

    if PROVIDER == "tencent_tms" or PROVIDER == "aliyun_green":
        try:
            if PROVIDER == "tencent_tms":
                return moderation_adapters.moderate_tencent(text)
            return moderation_adapters.moderate_aliyun(text)
        except moderation_adapters.ModerationAdapterUnavailable as e:
            raise ModerationUnavailable(str(e)) from e

    if is_professional_moderation_configured():
        return _call_gateway(text)

    if config.IS_PRODUCTION:
        raise ModerationUnavailable(
            "生产环境未配置专业内容安全审核（需设置 MODERATION_PROVIDER=tencent_tms/aliyun_green + 官方密钥，"
            "或配置 CONTENT_MODERATION_API_URL/KEY 网关），拒绝放行 UGC 文案"
        )

    # 开发环境兜底：只做最基础的格式检查，不做语义违规判断
    if not text or not text.strip():
        return {"pass": False, "reason": "文案为空", "provider": "fallback_basic_check", "warning": FALLBACK_WARNING}
    if len(text.strip()) < 2:
        return {"pass": False, "reason": "文案过短", "provider": "fallback_basic_check", "warning": FALLBACK_WARNING}

    return {"pass": True, "reason": None, "provider": "fallback_basic_check", "warning": FALLBACK_WARNING}
