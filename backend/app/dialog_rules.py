"""
对话规则 —— 约束「AI 生成口播文案 / 对话式扩写」时模型要遵守的规则，运营可在管理端调整。

【为什么需要】
同一个产品要投不同平台、不同行业：抖音要短平快、视频号要说人话、招商加盟类不能乱承诺。
这些是**业务话术规则**，不是代码逻辑，写死在 prompt 里每次都发版就太蠢了。

【可配置项】（SQLite `app_settings`，键前缀 `dialog.`）
| 键 | 含义 | 默认 |
|---|---|---|
| `dialog.tone`              | 口播语气（professional/friendly/passionate/plain） | professional |
| `dialog.platform`          | 投放平台（douyin/channels/xiaohongshu/generic）  | generic |
| `dialog.max_chars`         | 单条文案字数上限（生成后超长会被截断） | 600（=系统原上限，即默认不额外收紧） |
| `dialog.cta`               | 默认行动号召（生成结果缺少时会补在结尾） | 空 |
| `dialog.banned_phrases`    | 表述规范词（逗号分隔），出现即提示，可用于规避广告法极限词 | 空 |
| `dialog.extra_instructions`| 附加要求，原样拼进 system prompt | 空 |

【重要边界（AGENT_RULES 规则三）】
`banned_phrases` 是**业务表述规范**（如"最便宜""绝对第一"这类广告法风险词、品牌竞品名），
**不是内容安全审核**。内容安全仍必须走专业审核服务（`content_moderation.py`），
这里不做也不该做政治/色情等合规判定，绝不充当中文敏感词库。
"""
from __future__ import annotations

from . import db

TONE_PRESETS = {
    "professional": "语气专业、克制，像行业顾问在讲干货，避免夸张形容词",
    "friendly": "语气亲和、口语化，像朋友之间聊天，多用短句",
    "passionate": "语气热情有感染力，节奏快，适当使用感叹与反问",
    "plain": "平实直白，不加情绪修饰，信息密度优先",
}

PLATFORM_PRESETS = {
    "douyin": "抖音：3 秒内抛出钩子，句子短，前 15 字必须出现核心利益点",
    "channels": "视频号：偏熟人社交，语速平稳，强调信任与真实案例",
    "xiaohongshu": "小红书：第一人称体验感，多具体细节，避免硬广口吻",
    "generic": "通用：开头点明价值，中段给理由，结尾给行动建议",
}

DEFAULTS = {
    "tone": "professional",
    "platform": "generic",
    "max_chars": 600,
    "cta": "",
    "banned_phrases": [],
    "extra_instructions": "",
}

MAX_CHARS_LIMIT = (20, 600)


def _clamp_max_chars(value) -> int:
    low, high = MAX_CHARS_LIMIT
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = DEFAULTS["max_chars"]
    return max(low, min(high, number))


def _split_phrases(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value or "").replace("，", ",").replace("、", ",").split(",")
    out: list[str] = []
    for item in items:
        phrase = str(item).strip()
        if phrase and phrase not in out:
            out.append(phrase[:20])
    return out[:50]


def get_rules() -> dict:
    raw = db.get_settings("dialog.")
    rules = dict(DEFAULTS)
    if "dialog.tone" in raw and raw["dialog.tone"] in TONE_PRESETS:
        rules["tone"] = raw["dialog.tone"]
    if "dialog.platform" in raw and raw["dialog.platform"] in PLATFORM_PRESETS:
        rules["platform"] = raw["dialog.platform"]
    if "dialog.max_chars" in raw:
        rules["max_chars"] = _clamp_max_chars(raw["dialog.max_chars"])
    if "dialog.cta" in raw:
        rules["cta"] = raw["dialog.cta"][:40]
    if "dialog.banned_phrases" in raw:
        rules["banned_phrases"] = _split_phrases(raw["dialog.banned_phrases"])
    if "dialog.extra_instructions" in raw:
        rules["extra_instructions"] = raw["dialog.extra_instructions"][:500]
    return rules


def save_rules(tone=None, platform=None, max_chars=None, cta=None,
               banned_phrases=None, extra_instructions=None) -> dict:
    if tone is not None:
        db.set_setting("dialog.tone", tone if tone in TONE_PRESETS else DEFAULTS["tone"])
    if platform is not None:
        db.set_setting("dialog.platform", platform if platform in PLATFORM_PRESETS else DEFAULTS["platform"])
    if max_chars is not None:
        db.set_setting("dialog.max_chars", _clamp_max_chars(max_chars))
    if cta is not None:
        db.set_setting("dialog.cta", (cta or "").strip()[:40])
    if banned_phrases is not None:
        db.set_setting("dialog.banned_phrases", ",".join(_split_phrases(banned_phrases)))
    if extra_instructions is not None:
        db.set_setting("dialog.extra_instructions", (extra_instructions or "").strip()[:500])
    return get_rules()


def build_prompt_suffix() -> str:
    """拼到 LLM system/user prompt 末尾的规则说明（没配置时返回空串）"""
    rules = get_rules()
    lines = [
        f"- 语气要求：{TONE_PRESETS[rules['tone']]}",
        f"- 平台要求：{PLATFORM_PRESETS[rules['platform']]}",
        f"- 单条文案不超过 {rules['max_chars']} 个字",
    ]
    if rules["cta"]:
        lines.append(f"- 结尾必须包含行动号召：{rules['cta']}")
    if rules["banned_phrases"]:
        lines.append(f"- 禁止出现以下表述：{'、'.join(rules['banned_phrases'])}")
    if rules["extra_instructions"]:
        lines.append(f"- 附加要求：{rules['extra_instructions']}")
    return "输出规则：\n" + "\n".join(lines)


def apply_to_script(text: str) -> dict:
    """
    生成后按规则做检查与修正：
    - 超过 max_chars 截断（保留完整语义尽量在标点处切）
    - 缺少 CTA 时补在结尾
    - 命中 banned_phrases 只做提示，不自动删（避免把句子改烂），交由人工确认
    返回 {"text": 处理后的文案, "issues": [...], "changed": bool}
    """
    rules = get_rules()
    original = (text or "").strip()
    issues: list[str] = []
    result = original

    limit = rules["max_chars"]
    if len(result) > limit:
        cut = result[:limit]
        for sep in ("。", "！", "？", "，", "；", " "):
            pos = cut.rfind(sep)
            if pos >= limit // 2:
                cut = cut[: pos + 1]
                break
        result = cut.strip()
        issues.append(f"超过 {limit} 字已截断")

    cta = rules["cta"]
    if cta and cta not in result:
        body = result.rstrip("，,、；;：: ")
        if not body:
            body = result
        result = f"{body}{'' if body.endswith(('。', '！', '？')) else '。'}{cta}"
        issues.append(f"已补结尾行动号召「{cta}」")

    hits = [p for p in rules["banned_phrases"] if p and p in (result or original)]
    if hits:
        issues.append("命中表述规范词（请人工确认）：" + "、".join(hits))

    return {"text": result, "issues": issues, "changed": result != original}
