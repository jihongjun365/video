"""
风格注册表（Style Registry）—— 对应 PRD 第十章验证过的"风格可插拔机制"。

新增一种风格只需要在本文件新增一个 StylePack 并调用 register_style()，
不需要改动 renderer.py 里的渲染主流程。
"""
from dataclasses import dataclass


@dataclass
class StylePack:
    style_id: str
    name: str
    description: str
    # 配色 (R,G,B) 或 (R,G,B,A)
    bg_color_top: tuple
    bg_color_bottom: tuple
    card_color: tuple          # alpha=0 或长度<4 且前景透明表示该风格无卡片背景
    highlight_color: tuple
    text_color: tuple
    # 排版
    title_font_size: int
    subtitle_font_size: int    # 0 表示该风格不单独显示字幕条
    card_radius: int
    # 动画
    card_enter_duration_ms: int
    card_ease: str              # "spring" | "linear" | "fast_snap"
    subtitle_mode: str          # "word_highlight" | "typewriter" | "static"
    kenburns_mode: str          # "zoom_in" | "pan_right" | "none"
    # 渲染引擎分发：simple = 标题卡片+字幕（renderer.py）；
    # hyperframes = 多元素图解卡片（hyperframes_renderer.py），结构完全不同，需要单独的分镜构建器
    engine: str = "simple"  # 带默认值的字段必须排在dataclass最后，否则会在运行时报TypeError
    # 排版细调（有默认值，老风格不用改就继续能用）
    title_lines_max: int = 3      # 标题最多折几行，超出的部分用省略号收尾
    accent_bar: bool = True       # 卡片顶部是否画一条高亮短条（给卡片一个视觉锚点）


STYLE_REGISTRY: dict[str, StylePack] = {}


def register_style(pack: StylePack) -> None:
    STYLE_REGISTRY[pack.style_id] = pack


def get_style(style_id: str) -> StylePack:
    if style_id not in STYLE_REGISTRY:
        raise ValueError(f"未注册的风格: {style_id}")
    return STYLE_REGISTRY[style_id]


def list_styles() -> list[dict]:
    return [
        {"style_id": p.style_id, "name": p.name, "description": p.description}
        for p in STYLE_REGISTRY.values()
    ]


# ---------------- 内置风格（已在 PoC 中渲染验证过视觉效果） ----------------

register_style(StylePack(
    style_id="card_host",
    name="卡片口播风",
    description="深色背景 + 绿色卡片标题 + 黄色高亮关键词 + 逐词高亮字幕，适合知识口播/观点类内容",
    bg_color_top=(17, 22, 32), bg_color_bottom=(6, 8, 12),
    card_color=(17, 74, 58), highlight_color=(245, 197, 66), text_color=(255, 255, 255),
    title_font_size=64, subtitle_font_size=40, card_radius=26,
    card_enter_duration_ms=350, card_ease="spring",
    subtitle_mode="word_highlight", kenburns_mode="zoom_in",
    title_lines_max=3,
))

register_style(StylePack(
    style_id="big_text_flash",
    name="大字快闪风",
    description="纯黑背景 + 大字居中 + 红色高亮 + 极快速切换，适合观点金句/强节奏表达",
    bg_color_top=(0, 0, 0), bg_color_bottom=(0, 0, 0),
    card_color=(0, 0, 0, 0),
    highlight_color=(255, 78, 56), text_color=(255, 255, 255),
    title_font_size=92, subtitle_font_size=0, card_radius=0,
    card_enter_duration_ms=120, card_ease="fast_snap",
    subtitle_mode="static", kenburns_mode="none",
    title_lines_max=3, accent_bar=False,
))

register_style(StylePack(
    style_id="icon_animation",
    name="图标动画风",
    description="浅色背景 + 白色卡片 + 蓝色高亮 + 打字机字幕，适合知识讲解/步骤说明",
    bg_color_top=(246, 248, 252), bg_color_bottom=(226, 232, 241),
    card_color=(255, 255, 255), highlight_color=(52, 132, 255), text_color=(24, 27, 33),
    title_font_size=56, subtitle_font_size=38, card_radius=30,
    card_enter_duration_ms=300, card_ease="spring",
    subtitle_mode="typewriter", kenburns_mode="none",
    title_lines_max=3,
))

register_style(StylePack(
    style_id="hyperframes_explainer",
    name="知识图解风",
    description="米色背景 + 强调标题/信息卡片/对话气泡/清单/仪表盘 + 手机边框人像位 + 双语字幕条，适合知识科普/产品讲解类内容",
    engine="hyperframes",
    bg_color_top=(235, 232, 222), bg_color_bottom=(225, 222, 210),
    card_color=(255, 255, 255), highlight_color=(230, 90, 60), text_color=(20, 20, 20),
    title_font_size=48, subtitle_font_size=30, card_radius=18,
    card_enter_duration_ms=300, card_ease="spring",
    subtitle_mode="static", kenburns_mode="none",
    title_lines_max=3, accent_bar=False,
))
