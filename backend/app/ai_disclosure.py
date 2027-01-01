"""
AI 生成合成内容标识 — 显式标识文案与文件元数据隐式标识的统一数据定义。

合规依据：《人工智能生成合成内容标识办法》及配套强制性国标 GB 45438-2025
（2025-09-01 施行），要求显式标识与文件元数据隐式标识并存：
  - 显式标识：视频起始画面及导出文件中可被用户明显感知的文字提示；
  - 隐式标识：文件元数据中记录生成合成属性、服务提供者名称/编码、内容编号。

【如实说明，不伪称完全合规】
本项目只实现"可机读的通用元数据字段 + 画面文字水印"这条工程链路；
国标附录 E 对元数据标签的精确字段名/编码规则，需要由法务或合规顾问在上线前
对照正式标准文本核对后调整 build_video_metadata() 的键名。这里不编造未经核实的
国标字段编码，也不把"代码里写了 metadata"等同于"已通过合规验收"。

本模块只放纯数据构造函数，不放任何 Pillow 绘制逻辑：
renderer.py 与 hyperframes_renderer.py 的渲染路径刻意保持独立（见 AGENT_RULES.md 规则二），
各自实现自己的画面标识绘制，仅共享这里的文案常量与元数据构造函数。
"""
import json
import os

DISCLOSURE_TEXT = "AI生成"  # 同时包含"AI"与"生成"两个要素

DEFAULT_PROVIDER_CODE = "mvp-video-self-hosted"


def get_provider_code() -> str:
    """服务提供者编码：生产环境建议通过环境变量配置成在监管侧备案的编码"""
    return os.environ.get("AI_CONTENT_PROVIDER_CODE", DEFAULT_PROVIDER_CODE).strip() or DEFAULT_PROVIDER_CODE


def get_provider_name() -> str:
    return os.environ.get("AI_CONTENT_PROVIDER_NAME", "一句话生成口播视频").strip() or "一句话生成口播视频"


def build_video_metadata(task_id: str, style_id: str | None = None) -> dict[str, str]:
    """
    构造写入 MP4 文件头的隐式标识元数据。

    返回扁平字符串字典，便于直接传给 FFmpeg 的 -metadata key=value。
    同时放一份 JSON 到 comment 字段，方便第三方平台/监管工具读取完整要素。
    """
    payload = {
        "ai_generated": True,
        "disclosure_text": DISCLOSURE_TEXT,
        "provider_name": get_provider_name(),
        "provider_code": get_provider_code(),
        "content_id": task_id,
        "style_id": style_id or "",
    }
    return {
        "title": f"{DISCLOSURE_TEXT} - {task_id}",
        "comment": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        "ai_generated": "true",
        "ai_provider_name": payload["provider_name"],
        "ai_provider_code": payload["provider_code"],
        "ai_content_id": task_id,
        "ai_disclosure": DISCLOSURE_TEXT,
    }
