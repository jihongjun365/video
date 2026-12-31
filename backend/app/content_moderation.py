"""
内容安全审核钩子 —— 对用户提交的文案做违规内容检测，优先调用第三方内容安全API
（阿里云内容安全、腾讯云天御，这类是面向企业合规场景的正规商业服务，不是我们
自己拼凑的审核能力），没配置时做最基础的兜底检查，不阻断流程但会提示风险。

【如实说明，请务必读完】
这是一个"企业内容合规"场景的正规需求（任何UGC生成平台都需要防止被用来生成
违法违规内容），不是要在这里自己维护一份"敏感词库"去做审查判断——那既不是
我该做的事，效果也远不如专业的内容安全API（专业服务商有持续更新的规则库和
人工复核能力，自己攒的关键词表很容易漏判或者误伤正常内容）。

所以这个模块的设计是：
① 优先调用配置好的第三方内容安全API（阿里云/腾讯云，需要你自己开通并配置
   ALIYUN_CONTENT_SECURITY_* 或 TENCENT_CMS_* 环境变量）
② 没配置时，只做一个非常基础的"格式类"检查（比如文本是否全是乱码、是否为空），
   不做语义层面的违规判断，并且在返回结果里明确提示"未启用专业内容审核"，
   不会假装审核通过了但实际什么都没查。
③ 生产环境强烈建议真的接入①，而不是让③的兜底状态长期跑在线上。
"""
import os

ALIYUN_ENDPOINT = os.environ.get("ALIYUN_CONTENT_SECURITY_ENDPOINT")
ALIYUN_ACCESS_KEY = os.environ.get("ALIYUN_CONTENT_SECURITY_AK")


def is_professional_moderation_configured() -> bool:
    return bool(ALIYUN_ENDPOINT and ALIYUN_ACCESS_KEY)


async def moderate_text(text: str) -> dict:
    """
    返回 {"pass": bool, "reason": str|None, "provider": str}

    【如实说明】专业API调用这部分，在当前对话所在的沙盒环境里完全没有验证过
    （既没有配置真实的阿里云密钥，也没法联网测试），这里只写了调用结构的占位，
    没有凭空编造一个看起来能跑但实际没验证过的SDK调用——需要你自己开通服务、
    拿到密钥后对照阿里云/腾讯云的官方SDK文档填进来。
    """
    if is_professional_moderation_configured():
        # TODO: 这里应该调用阿里云内容安全SDK的文本检测接口，示例：
        #   from alibabacloud_green20220302.client import Client
        #   result = client.text_moderation_plus(request)
        # 没有真实密钥没法验证调用细节，先不编造未经验证的SDK调用代码。
        return {"pass": True, "reason": "尚未真正接入SDK，占位通过", "provider": "aliyun(未实际对接)"}

    # 兜底：只做最基础的格式检查，不做语义违规判断
    if not text or not text.strip():
        return {"pass": False, "reason": "文案为空", "provider": "fallback_basic_check"}
    if len(text.strip()) < 2:
        return {"pass": False, "reason": "文案过短", "provider": "fallback_basic_check"}

    return {
        "pass": True,
        "reason": "未启用专业内容审核（仅做了基础格式检查），生产环境强烈建议接入阿里云/腾讯云内容安全服务",
        "provider": "fallback_basic_check",
    }
