"""
内置官方 SDK 审核适配器 —— 免自建 HTTP 网关，直接对接腾讯云天御 / 阿里云内容安全。

【为什么提供这一层】
原先只支持自建 HTTP 网关（CONTENT_MODERATION_API_URL），部署方容易把 URL 填成控制台页面
或反代错误页，导致网关返回 HTML 而被 fail-closed 拒绝。这里直接调用两家厂商官方 Python SDK，
配置 SecretId/SecretKey 即可，返回统一结构 {"pass": bool, "reason": str|None, "provider": ...}。

【诚实说明】
- 字段与调用方式依据腾讯云 TMS `TextModeration`（2020-12-29）与阿里云
  `alibabacloud_green20220302.text_moderation_plus` 官方 API 文档实现；
  当前沙盒没有真实云账号密钥，**未做真实联调**，首次使用请先在厂商控制台按文档开通服务并自测。
- 两家都不是永久免费，但有可覆盖日产 100 条的新用户免费额度（详见 DEPLOYMENT.md）。
- 遇到「Review / 需人工复核」或未识别的返回结构，一律按不通过处理（fail-closed）。
"""
import base64
import json
import os


def _cfg(key: str, default: str = "") -> str:
    """每次调用时读取环境变量，避免导入时机与环境变化不同步"""
    return os.environ.get(key, default).strip()


class ModerationAdapterUnavailable(RuntimeError):
    """SDK 缺失、凭据无效或返回结构无法识别"""


def tencent_configured() -> bool:
    return bool(_cfg("TENCENT_SECRET_ID") and _cfg("TENCENT_SECRET_KEY"))


def aliyun_configured() -> bool:
    return bool(_cfg("ALIBABA_CLOUD_ACCESS_KEY_ID") and _cfg("ALIBABA_CLOUD_ACCESS_KEY_SECRET"))


def moderate_tencent(text: str) -> dict:
    """腾讯云天御文本内容安全 TextModeration：Suggestion=Pass 才放行"""
    if not tencent_configured():
        raise ModerationAdapterUnavailable("未配置 TENCENT_SECRET_ID / TENCENT_SECRET_KEY")
    try:
        from tencentcloud.common import credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.tms.v20201229 import models, tms_client
    except ImportError as e:
        raise ModerationAdapterUnavailable("缺少官方 SDK，请安装 tencentcloud-sdk-python-tms") from e

    try:
        cred = credential.Credential(_cfg("TENCENT_SECRET_ID"), _cfg("TENCENT_SECRET_KEY"))
        hp = HttpProfile(endpoint="tms.tencentcloudapi.com")
        client = tms_client.TmsClient(cred, _cfg("TENCENT_TMS_REGION", "ap-guangzhou"), ClientProfile(http_profile=hp))
        req = models.TextModerationRequest()
        req.Content = base64.b64encode(text.encode("utf-8")).decode("ascii")
        biz_type = _cfg("TENCENT_TMS_BIZ_TYPE")
        if biz_type:
            req.BizType = biz_type
        resp = client.TextModeration(req)
    except Exception as e:
        raise ModerationAdapterUnavailable(f"腾讯云 TMS 调用失败: {e}") from e

    suggestion = str(getattr(resp, "Suggestion", "") or "")
    label = str(getattr(resp, "Label", "") or "")
    keywords = getattr(resp, "Keywords", None) or []
    passed = suggestion == "Pass"
    reason = None if passed else (
        f"腾讯云天御处置建议={suggestion or '未知'}, 标签={label or '未知'}, "
        f"命中关键词={','.join(keywords[:5]) or '无'}"
    )
    return {"pass": passed, "reason": reason, "provider": "tencent_tms", "warning": None}


def _extract_aliyun_payload(body) -> dict:
    """阿里云不同 Service 的 Data 字段可能是 JSON 字符串、dict 或对象，统一转成 dict"""
    data = getattr(body, "data", None) if not isinstance(body, dict) else body.get("data") or body.get("Data")
    if data is None:
        data = getattr(body, "Data", None)
    if isinstance(data, str):
        try:
            return json.loads(data)
        except ValueError:
            return {}
    if isinstance(data, dict):
        return data
    if hasattr(data, "to_map"):
        return data.to_map() or {}
    return {}


def moderate_aliyun(text: str) -> dict:
    """阿里云内容安全增强版 TextModerationPlus：按 RiskLevel / Suggestion 判定"""
    if not aliyun_configured():
        raise ModerationAdapterUnavailable("未配置 ALIBABA_CLOUD_ACCESS_KEY_ID / ALIBABA_CLOUD_ACCESS_KEY_SECRET")
    try:
        from alibabacloud_green20220302 import models as green_models
        from alibabacloud_green20220302.client import Client
        from alibabacloud_tea_openapi.models import Config
    except ImportError as e:
        raise ModerationAdapterUnavailable("缺少官方 SDK，请安装 alibabacloud-green20220302==3.2.4") from e

    try:
        cfg = Config(
            access_key_id=_cfg("ALIBABA_CLOUD_ACCESS_KEY_ID"),
            access_key_secret=_cfg("ALIBABA_CLOUD_ACCESS_KEY_SECRET"),
            region_id=_cfg("ALIYUN_GREEN_REGION", "cn-hangzhou"),
            endpoint=_cfg("ALIYUN_GREEN_ENDPOINT", "green-cip.cn-hangzhou.aliyuncs.com"),
            connect_timeout=10000,
            read_timeout=5000,
        )
        client = Client(cfg)
        req = green_models.TextModerationPlusRequest(
            service=_cfg("ALIYUN_GREEN_SERVICE", "query_security_check"),
            service_parameters=json.dumps({"content": text}, ensure_ascii=False),
        )
        resp = client.text_moderation_plus(req)
    except Exception as e:
        raise ModerationAdapterUnavailable(f"阿里云内容安全调用失败: {e}") from e

    status = getattr(resp, "status_code", 200)
    if status != 200:
        raise ModerationAdapterUnavailable(f"阿里云内容安全返回 HTTP {status}")
    payload = _extract_aliyun_payload(resp.body if hasattr(resp, "body") else resp)
    risk_level = str(payload.get("riskLevel") or payload.get("RiskLevel") or "").lower()
    suggestion = str(payload.get("suggestion") or payload.get("Suggestion") or "").lower()
    labels = payload.get("labels") or payload.get("Labels") or payload.get("result") or payload.get("Result") or []

    if not risk_level and not suggestion:
        raise ModerationAdapterUnavailable(
            f"阿里云内容安全返回结构未识别（service={_cfg('ALIYUN_GREEN_SERVICE', 'query_security_check')}），为安全起见拒绝放行；"
            f"返回片段={json.dumps(payload, ensure_ascii=False)[:160]}"
        )
    blocked = risk_level in ("high", "medium") or suggestion in ("block", "review", "reject")
    reason = None if not blocked else (
        f"阿里云内容安全判定 riskLevel={risk_level or '未知'}, suggestion={suggestion or '未知'}, "
        f"标签={json.dumps(labels, ensure_ascii=False)[:120]}"
    )
    return {"pass": not blocked, "reason": reason, "provider": "aliyun_green", "warning": None}
