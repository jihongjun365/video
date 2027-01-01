"""
音色目录（P2 多语言基础）—— 注册表模式，新增音色只需新增注册项。

【如实说明】
内置音色为 edge-tts 的公开音色名（免费路径）；若配置了商业 TTS 网关
（TTS_API_URL/TTS_API_KEY），可通过 VOICE_CATALOG_JSON 环境变量补充企业专属音色，
也可直接在生成请求里传 voice 参数指定网关支持的音色 ID。
"""
import json
import os
from dataclasses import dataclass


@dataclass
class VoiceInfo:
    voice_id: str
    name: str
    language: str
    provider: str


VOICE_REGISTRY: dict[str, VoiceInfo] = {}


def register_voice(voice: VoiceInfo) -> None:
    VOICE_REGISTRY[voice.voice_id] = voice


def list_voices() -> list[dict]:
    return [{"voice_id": v.voice_id, "name": v.name, "language": v.language, "provider": v.provider}
            for v in VOICE_REGISTRY.values()]


register_voice(VoiceInfo("zh-CN-XiaoxiaoNeural", "晓晓（中文女声·自然）", "zh-CN", "edge_tts"))
register_voice(VoiceInfo("zh-CN-YunxiNeural", "云希（中文男声·阳光）", "zh-CN", "edge_tts"))
register_voice(VoiceInfo("zh-CN-YunjianNeural", "云健（中文男声·沉稳）", "zh-CN", "edge_tts"))
register_voice(VoiceInfo("zh-CN-XiaoyiNeural", "晓伊（中文女声·亲切）", "zh-CN", "edge_tts"))
register_voice(VoiceInfo("zh-HK-HiuMaanNeural", "曉曼（粤语女声）", "zh-HK", "edge_tts"))
register_voice(VoiceInfo("en-US-JennyNeural", "Jenny（英语女声）", "en-US", "edge_tts"))
register_voice(VoiceInfo("en-US-GuyNeural", "Guy（英语男声）", "en-US", "edge_tts"))
register_voice(VoiceInfo("ja-JP-NanamiNeural", "Nanami（日语女声）", "ja-JP", "edge_tts"))

# 允许部署方通过环境变量追加商业 TTS 音色，无需改代码
_extra = os.environ.get("VOICE_CATALOG_JSON", "").strip()
if _extra:
    try:
        for item in json.loads(_extra):
            register_voice(VoiceInfo(
                voice_id=str(item["voice_id"]),
                name=str(item.get("name", item["voice_id"])),
                language=str(item.get("language", "zh-CN")),
                provider=str(item.get("provider", "http_tts")),
            ))
    except Exception:
        # 配置错误不影响主服务启动，但也不静默假装加载成功
        print("【警告】VOICE_CATALOG_JSON 解析失败，已忽略自定义音色配置", file=__import__("sys").stderr)
