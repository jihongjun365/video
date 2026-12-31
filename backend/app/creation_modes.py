"""
创作模式注册表（CreationMode Registry）—— 对应截图里"选择创作方式"那一层。

【核心概念区分，不要和 styles.py 的"风格"混淆】
- "风格"（StylePack）= 画面长什么样（配色/动画/字体）
- "创作模式"（CreationMode）= 这次生成需要用户提供什么素材、走什么流程、
  按什么单位计费 —— 对应截图里"照片口播/动效解说/图转视频/数字人口播/
  图解视频/知识动画"这一层选择

一个创作模式可以关联多个风格（比如"动效解说"模式下，用户还能选具体是哪种
视觉风格），这里先做成每个模式对应一个默认风格，简化实现。

【如实标注，不夸大能力】每个模式的 implementation_status 字段如实反映
现在到底能不能真的跑出截图里描述的效果，而不是"反正定义了就算实现了"。
"""
from dataclasses import dataclass, field


@dataclass
class CreationMode:
    mode_id: str
    name: str
    description: str
    billing_unit: str          # "per_minute" | "per_image"
    credit_rate: int           # 对应billing_unit的单价（积分/分钟 或 积分/张）
    required_inputs: list[str]  # "text" | "portrait_photo" | "scene_media" | "courseware" | "xiaohongshu_note"
    default_style_id: str | None
    implementation_status: str  # "live" | "partial" | "coming_soon"
    status_note: str            # 如实说明这个模式目前到底能做到什么程度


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
        }
        for m in MODE_REGISTRY.values()
    ]


def get_mode(mode_id: str) -> CreationMode:
    if mode_id not in MODE_REGISTRY:
        raise ValueError(f"未知的创作模式: {mode_id}")
    return MODE_REGISTRY[mode_id]


# ---------------- 6种模式，对照截图逐一定义 ----------------

register_mode(CreationMode(
    mode_id="motion_explainer",
    name="动效解说",
    description="场景照片/视频 + 动态字卡，文案逐字保留配音",
    billing_unit="per_minute", credit_rate=10,
    required_inputs=["text", "scene_media"],
    default_style_id="card_host",
    implementation_status="partial",
    status_note="文案配音+字卡渲染是真实可跑的；但'场景素材上传并作为背景'这个能力本次"
                "刚实现，用你上传的照片做Ken Burns运镜背景，替代之前自带的渐变色背景。",
))

register_mode(CreationMode(
    mode_id="photo_narration",
    name="照片口播",
    description="上传人物照片，AI做成口播画面",
    billing_unit="per_minute", credit_rate=20,
    required_inputs=["text", "portrait_photo"],
    default_style_id="card_host",
    implementation_status="live",
    status_note="人像抠图+合成+色调匹配已实现并测试过（见portrait_matting.py），"
                "真实抠图效果需要你配置RVM模型文件后验证。",
))

register_mode(CreationMode(
    mode_id="digital_human_narration",
    name="数字人口播",
    description="数字人开口说话+动态字卡",
    billing_unit="per_minute", credit_rate=65,
    required_inputs=["text", "portrait_photo"],
    default_style_id="card_host",
    implementation_status="partial",
    status_note="【如实说明，和截图描述有差距】目前只能做到'人像静态贴图+配音+字幕'，"
                "不是真正的数字人开口说话/口型同步。真正的数字人需要接入MuseTalk这类"
                "口型驱动模型（PRD第二章有评估），当前没有GPU环境验证，不建议按这个"
                "描述对外宣传效果，容易造成用户预期落差。",
))

register_mode(CreationMode(
    mode_id="image_to_video",
    name="图转视频",
    description="把小红书图文笔记做成视频",
    billing_unit="per_minute", credit_rate=15,
    required_inputs=["xiaohongshu_note"],
    default_style_id=None,
    implementation_status="coming_soon",
    status_note="尚未实现。需要先做小红书笔记内容解析（类似video_extract.py对抖音的解析思路，"
                "但目标平台和数据结构都不同），这是一个独立的开发任务，本次没有开工。",
))

register_mode(CreationMode(
    mode_id="illustrated_video",
    name="图解视频",
    description="文稿转图解科普长图",
    billing_unit="per_image", credit_rate=6,
    required_inputs=["text"],
    default_style_id="hyperframes_explainer",
    implementation_status="coming_soon",
    status_note="尚未实现。我们的渲染引擎目前只产出视频，没有'单张静态长图'这种输出格式，"
                "需要新增一条'渲染单帧导出为长图'的流程，技术上可行（复用hyperframes_renderer），"
                "但本次没有开工。",
))

register_mode(CreationMode(
    mode_id="knowledge_animation",
    name="知识动画",
    description="学科知识可视化",
    billing_unit="per_minute", credit_rate=20,
    required_inputs=["text"],
    default_style_id=None,
    implementation_status="coming_soon",
    status_note="参考截图里这个模式本身也标注'开发中'，不是已上线功能，和我们一样处于规划阶段。",
))
