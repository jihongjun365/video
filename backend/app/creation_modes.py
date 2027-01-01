"""
创作模式注册表（CreationMode Registry）—— 对应截图里"选择创作方式"那一层。

【核心概念区分，不要和 styles.py 的"风格"混淆】
- "风格"（StylePack）= 画面长什么样（配色/动画/字体）
- "创作模式"（CreationMode）= 这次生成需要用户提供什么素材、走什么流程、

一个创作模式可以关联多个风格，这里先做成每个模式对应一个默认风格，简化实现。

【如实标注，不夸大能力】
- implementation_status 字段如实反映现在到底能不能真的跑出描述的效果；
- 计费口径在 MVP 阶段统一为"1 次生成 = 1 额度"（billing_unit="per_generation",
  credit_rate=1），不再展示未真正执行的 10/20/65 积分每分钟单价，避免误导用户；
  按分钟/按张差异化计费留作后续商业化升级（见 PRODUCT_ANALYSIS_2026.md）。
"""
from dataclasses import dataclass


@dataclass
class CreationMode:
    mode_id: str
    name: str
    description: str
    billing_unit: str          # 当前统一 "per_generation"；未来可扩展 "per_minute" | "per_image"
    credit_rate: int           # 每次生成扣减的额度数
    required_inputs: list[str]  # "text" | "portrait_photo" | "scene_media" | "courseware" | "xiaohongshu_note"
    default_style_id: str | None
    implementation_status: str  # "live" | "partial" | "coming_soon"
    status_note: str            # 如实说明这个模式目前到底能做到什么程度
    accepts_portrait: bool = False   # 允许把上传人像图传入简单风格渲染（注册表字段，主流程不写 if mode_id）
    accepts_scene_media: bool = False


MODE_REGISTRY: dict[str, CreationMode] = {}


def register_mode(mode: CreationMode) -> None:
    MODE_REGISTRY[mode.mode_id] = mode


def list_modes() -> list[dict]:
    return [
        {
            "mode_id": m.mode_id, "name": m.name, "description": m.description,
            "billing_unit": m.billing_unit, "credit_rate": m.credit_rate,
            "required_inputs": m.required_inputs,
            "implementation_status": m.implementation_status,
            "status_note": m.status_note,
            "accepts_portrait": m.accepts_portrait,
            "accepts_scene_media": m.accepts_scene_media,
        }
        for m in MODE_REGISTRY.values()
    ]


def get_mode(mode_id: str) -> CreationMode:
    if mode_id not in MODE_REGISTRY:
        raise ValueError(f"未知的创作模式: {mode_id}")
    return MODE_REGISTRY[mode_id]


def is_available(mode: CreationMode) -> bool:
    return mode.implementation_status in ("live", "partial")


# ---------------- 6种模式，对照截图逐一定义 ----------------

register_mode(CreationMode(
    mode_id="motion_explainer",
    name="动效解说",
    description="场景照片 + 动态字卡，文案逐字保留配音",
    billing_unit="per_generation", credit_rate=1,
    required_inputs=["text", "scene_media"],
    default_style_id="card_host",
    implementation_status="partial",
    status_note="文案配音+字卡渲染已跑通；支持上传图片做 Ken Burns 运镜背景，暂不支持视频素材自动静音。",
    accepts_scene_media=True,
))

register_mode(CreationMode(
    mode_id="photo_narration",
    name="照片口播",
    description="上传人物照片，合成到动态字卡画面中",
    billing_unit="per_generation", credit_rate=1,
    required_inputs=["text", "portrait_photo"],
    default_style_id="card_host",
    implementation_status="live",
    status_note="人像抠图+合成+色调匹配已实现；真实抠图效果需配置 RVM 模型文件后验证。",
    accepts_portrait=True,
))

register_mode(CreationMode(
    mode_id="digital_human_narration",
    name="人像口播（静态贴图，非口型同步）",
    description="上传人像照片，以静态立牌形式配合配音与动态字卡生成视频",
    billing_unit="per_generation", credit_rate=1,
    required_inputs=["text", "portrait_photo"],
    default_style_id="card_host",
    implementation_status="partial",
    status_note="【名实相符提示】当前是静态人像贴图+配音+字幕，不是数字人开口说话/口型同步；"
                "真口型同步需接入专门的唇形驱动模型，本版本没有实现，请勿按拟真数字人效果宣传。",
    accepts_portrait=True,
))

register_mode(CreationMode(
    mode_id="image_to_video",
    name="图转视频",
    description="把小红书图文笔记做成视频",
    billing_unit="per_generation", credit_rate=1,
    required_inputs=["xiaohongshu_note"],
    default_style_id=None,
    implementation_status="coming_soon",
    status_note="尚未实现。需要先做小红书笔记内容解析，这是一个独立的开发任务，本次没有开工。",
))

register_mode(CreationMode(
    mode_id="illustrated_video",
    name="图解视频",
    description="文稿转图解科普长图",
    billing_unit="per_generation", credit_rate=1,
    required_inputs=["text"],
    default_style_id="hyperframes_explainer",
    implementation_status="coming_soon",
    status_note="尚未实现。当前渲染引擎只产出视频，没有单张静态长图输出格式。",
))

register_mode(CreationMode(
    mode_id="knowledge_animation",
    name="知识动画",
    description="学科知识可视化",
    billing_unit="per_generation", credit_rate=1,
    required_inputs=["text"],
    default_style_id=None,
    implementation_status="coming_soon",
    status_note="规划中，当前未开放。",
))
