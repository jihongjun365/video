"""
视频技能（Video Skill）—— 对应"给AI一个说明书"这个产品需求。

【核心思路】
用户不再需要自己写一整段文案，只需要：
① 选一个"目标"（产品宣传/个人IP口播/获客引流/品牌故事...）
② 填几个关键词（比如产品名、卖点、目标人群）
系统用对应Skill的"说明书"（system_prompt）调用LLM，把关键词展开成一段
结构完整、适合口播的文案，再喂给已有的生成流程（script_builder->tts->renderer），
全程不需要用户自己写文案、选风格细节——这是"让用户端尽可能简单"的落地方式。

【架构位置】这一层在 script_builder 之前，产出的是"扩写后的完整文案"，
之后的流程（分镜拆分/配音/渲染）完全复用现有代码，不需要改动。

【如实说明，和llm_extract.py一样的诚实度】
真正的"关键词->完整文案"扩写效果依赖LLM真实调用，当前沙盒环境没有配置
真实密钥，也没法联网，所以"扩写效果好不好"这件事没有被验证过。没有配置
LLM时，会老实地把用户输入原样返回（不假装扩写了），并在返回结果里标注
expanded=False，前端应该据此提示用户"未启用AI扩写，建议自己把文案写完整"。
"""
import json
import os

try:
    from openai import AsyncOpenAI
    _OPENAI_SDK_AVAILABLE = True
except ImportError:
    _OPENAI_SDK_AVAILABLE = False

from dataclasses import dataclass


@dataclass
class VideoSkill:
    skill_id: str
    name: str
    scenario: str              # 适用场景说明，给用户看的
    system_prompt: str         # "说明书"本体，告诉LLM怎么把关键词展开成文案
    recommended_style_id: str
    recommended_mode_id: str
    input_hint: str            # 输入框的提示文案，告诉用户该填什么关键词


SKILL_REGISTRY: dict[str, VideoSkill] = {}


def register_skill(skill: VideoSkill) -> None:
    SKILL_REGISTRY[skill.skill_id] = skill


def list_skills() -> list[dict]:
    return [
        {
            "skill_id": s.skill_id, "name": s.name, "scenario": s.scenario,
            "recommended_style_id": s.recommended_style_id,
            "recommended_mode_id": s.recommended_mode_id,
            "input_hint": s.input_hint,
        }
        for s in SKILL_REGISTRY.values()
    ]


def get_skill(skill_id: str) -> VideoSkill:
    if skill_id not in SKILL_REGISTRY:
        raise ValueError(f"未知的视频技能: {skill_id}")
    return SKILL_REGISTRY[skill_id]


# ---------------- 技能定义：每个对应一种常见商业视频目的 ----------------

register_skill(VideoSkill(
    skill_id="product_promo",
    name="产品宣传/带货",
    scenario="介绍产品卖点，吸引下单或咨询",
    system_prompt=(
        "你是资深带货文案写手。给定产品名称和卖点关键词，写一段15-30秒的口播文案："
        "开头3秒抛出痛点或吸引力钩子，中间讲清1-2个核心卖点，结尾引导行动"
        "（咨询/下单/关注）。语气真诚不浮夸，不使用绝对化用语（如'最好''第一'），"
        "不做医疗/功效类夸大宣传承诺。直接输出文案正文，不要输出任何解释说明。"
    ),
    recommended_style_id="card_host",
    recommended_mode_id="photo_narration",
    input_hint="填产品名称 + 2-3个核心卖点，比如：XX保温杯，316不锈钢，12小时保温，送礼体面",
))

register_skill(VideoSkill(
    skill_id="personal_ip",
    name="个人IP/观点口播",
    scenario="分享个人观点、经验或故事，打造人设",
    system_prompt=(
        "你是自媒体内容策划。给定一个观点或话题关键词，写一段20-40秒的口播文案："
        "用第一人称、真实口语化的语气表达观点，可以有一句反常识的开场抓注意力，"
        "中间给出具体理由或案例支撑，结尾可以抛出一个引发互动的问题。"
        "直接输出文案正文，不要输出任何解释说明。"
    ),
    recommended_style_id="big_text_flash",
    recommended_mode_id="motion_explainer",
    input_hint="填你想表达的观点或话题，比如：为什么我觉得年轻人不该一味追求稳定",
))

register_skill(VideoSkill(
    skill_id="lead_generation",
    name="获客引流",
    scenario="吸引目标客户关注/留资/咨询",
    system_prompt=(
        "你是私域获客文案专家。给定业务/服务关键词和目标人群，写一段15-25秒口播文案："
        "开头精准点出目标人群的痛点，中间说明能帮他们解决什么问题，结尾给出明确的"
        "行动指引（私信/评论区留言/点击了解）。避免使用医疗、金融理财等需要资质的"
        "夸大承诺用语。直接输出文案正文，不要输出任何解释说明。"
    ),
    recommended_style_id="card_host",
    recommended_mode_id="motion_explainer",
    input_hint="填业务关键词 + 目标人群，比如：企业内训课程，中小企业HR负责人",
))

register_skill(VideoSkill(
    skill_id="brand_story",
    name="品牌故事",
    scenario="传递品牌理念、建立信任感",
    system_prompt=(
        "你是品牌内容策划。给定品牌名称和核心理念关键词，写一段20-35秒口播文案："
        "语气温和有温度，讲一个小切口的故事或场景（而不是堆砌形容词），"
        "传递出品牌理念，结尾自然带出品牌名。直接输出文案正文，不要输出任何解释说明。"
    ),
    recommended_style_id="icon_animation",
    recommended_mode_id="motion_explainer",
    input_hint="填品牌名称 + 核心理念关键词，比如：XX茶饮，用料实在不玩营销噱头",
))


async def expand_with_skill(skill_id: str, user_input: str) -> dict:
    """
    返回 {"script": str, "expanded": bool}
    expanded=False 表示没有真正扩写（降级返回原文），前端应提示用户。
    """
    skill = get_skill(skill_id)
    api_key = os.environ.get("OPENAI_API_KEY")

    if not api_key or not _OPENAI_SDK_AVAILABLE:
        return {"script": user_input, "expanded": False}

    base_url = os.environ.get("OPENAI_BASE_URL")
    model = os.environ.get("OPENAI_EXTRACT_MODEL", "gpt-4o-mini")

    try:
        client = AsyncOpenAI(api_key=api_key, base_url=base_url) if base_url else AsyncOpenAI(api_key=api_key)
        resp = await client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": skill.system_prompt},
                {"role": "user", "content": user_input},
            ],
            temperature=0.7,
            max_tokens=400,
        )
        script = resp.choices[0].message.content.strip()
        if not script:
            return {"script": user_input, "expanded": False}
        return {"script": script, "expanded": True}
    except Exception:
        return {"script": user_input, "expanded": False}
