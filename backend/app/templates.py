"""
模板/行业话术包注册表（P1 产品力补齐）—— 延续三层注册表模式，新增模板只加注册项。

价值：用户不用从零写文案，也不用挑风格/模式；选一个模板即可自动带出
推荐风格、创作模式和话术骨架（规则五：用户端操作尽可能少、默认值合理）。

【如实说明】
`script_starter` 是人工编写的通用话术骨架，不是 AI 生成结果；
若用户配置了 LLM 密钥，可再叠加 /api/expand_skill 做关键词扩写。
"""
from dataclasses import dataclass


@dataclass
class TemplatePack:
    template_id: str
    name: str
    scenario: str
    style_id: str
    mode_id: str
    tags: list[str]
    script_starter: str
    input_hint: str


TEMPLATE_REGISTRY: dict[str, TemplatePack] = {}


def register_template(pack: TemplatePack) -> None:
    TEMPLATE_REGISTRY[pack.template_id] = pack


def get_template(template_id: str) -> TemplatePack:
    if template_id not in TEMPLATE_REGISTRY:
        raise ValueError(f"未知的模板: {template_id}")
    return TEMPLATE_REGISTRY[template_id]


def list_templates() -> list[dict]:
    return [
        {
            "template_id": t.template_id, "name": t.name, "scenario": t.scenario,
            "style_id": t.style_id, "mode_id": t.mode_id, "tags": t.tags,
            "script_starter": t.script_starter, "input_hint": t.input_hint,
        }
        for t in TEMPLATE_REGISTRY.values()
    ]


register_template(TemplatePack(
    template_id="local_shop_promo",
    name="本地商家探店口播",
    scenario="餐饮/门店/生活服务的新品与优惠介绍",
    style_id="card_host", mode_id="motion_explainer",
    tags=["本地生活", "带货", "日更"],
    script_starter="今天带大家看看一家值得专门跑一趟的店。招牌是【产品/服务】，最打动我的是【核心卖点】。现在到店有【优惠】，想试的朋友记得先收藏，别跑空。",
    input_hint="填写店名、招牌产品、优惠信息",
))

register_template(TemplatePack(
    template_id="knowledge_explainer",
    name="知识科普图解",
    scenario="把一个概念拆成卡片、清单与要点，适合知识博主与培训",
    style_id="hyperframes_explainer", mode_id="motion_explainer",
    tags=["知识科普", "图解", "差异化"],
    script_starter="一句话讲清【概念】：它解决的是【痛点】。第一步【要点一】，第二步【要点二】，第三步【要点三】。记住这三点，你就能避开【常见误区】。",
    input_hint="填写主题、3 个步骤和常见误区",
))

register_template(TemplatePack(
    template_id="product_launch",
    name="产品卖点宣讲",
    scenario="功能介绍、产品发布、卖点拆解",
    style_id="icon_animation", mode_id="motion_explainer",
    tags=["产品", "B2B", "宣讲"],
    script_starter="如果你正在为【痛点】发愁，这个新功能可能正好帮得上。它做了三件事：第一【卖点一】，第二【卖点二】，第三【卖点三】。现在就可以试试，链接放在评论区。",
    input_hint="填写目标用户、痛点和 3 个卖点",
))

register_template(TemplatePack(
    template_id="opinion_flash",
    name="观点金句快闪",
    scenario="强节奏观点表达、金句摘录、评论区引流",
    style_id="big_text_flash", mode_id="motion_explainer",
    tags=["观点", "快闪", "涨粉"],
    script_starter="很多人以为【普遍认知】，但真相恰恰相反。真正决定结果的是【核心观点】。同意的留个「认同」，不同意的说说你的理由。",
    input_hint="填写反常识观点和一句结论",
))

register_template(TemplatePack(
    template_id="lead_gen",
    name="获客引流口播",
    scenario="留资、咨询引导、私域转化",
    style_id="card_host", mode_id="motion_explainer",
    tags=["获客", "转化", "商家"],
    script_starter="做【行业】的朋友，是不是经常遇到【具体难题】？我们整理了一份【资料/方案】，包含【覆盖内容】。需要的话在评论区打「领取」，或者私信我发给你。",
    input_hint="填写目标行业、具体难题、可提供的资料",
))

register_template(TemplatePack(
    template_id="personal_ip",
    name="个人 IP 观点口播",
    scenario="创始人/主理人出镜替代方案，讲经验与故事",
    style_id="card_host", mode_id="photo_narration",
    tags=["个人IP", "人像", "经验分享"],
    script_starter="我做【领域】第【年数】年，见过最多的坑是【踩坑点】。今天只讲一个能马上用的办法：【具体方法】。如果你也在起步阶段，先收藏这条。",
    input_hint="填写领域、年限、踩坑点、一个具体方法",
))

register_template(TemplatePack(
    template_id="training_module",
    name="培训课件讲解",
    scenario="企业内训、课程知识点拆解",
    style_id="hyperframes_explainer", mode_id="motion_explainer",
    tags=["培训", "教育", "图解"],
    script_starter="本节我们学【知识点】。为什么要学？因为【应用场景】。核心公式/步骤是【步骤一】加【步骤二】。最后用一道小练习检验一下：【练习】。",
    input_hint="填写课程主题、应用场景与核心步骤",
))

register_template(TemplatePack(
    template_id="event_notice",
    name="活动通知快讯",
    scenario="促销、直播预告、门店活动公告",
    style_id="big_text_flash", mode_id="motion_explainer",
    tags=["通知", "促销", "直播预告"],
    script_starter="通知：【时间】我们将举办【活动名】。亮点有【亮点一】和【亮点二】。名额/时间有限，点个关注，开播前会提醒你。",
    input_hint="填写时间、活动名、两个亮点",
))
