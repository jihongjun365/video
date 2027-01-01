"""
积分规则 —— 每次生成视频扣多少积分，由运营在管理端配置，而不是写死在代码里。

【规则优先级】（从高到低）
1. 创作模式单价    `credit.mode.<mode_id>`   —— 不同模式成本差异大（如带人像/多素材）时单独定价
2. 风格单价        `credit.style.<style_id>` —— 不同风格渲染开销不同
3. 全局默认单价    `credit.default`          —— 未单独配置时使用，缺省 1

规则存在 SQLite 的 `app_settings` 表里（键值对），改完立即生效，不需要重启服务。
超出范围的值一律夹到 0~1000（0 表示该风格免费），避免运营误填造成扣费事故。

【如实说明】
规则只影响「扣多少积分」，不影响真实渲染成本；批量生成按「条数 × 单价」一次性扣。
"""
import os

from . import db

SETTING_DEFAULT = "credit.default"
SETTING_STYLE_PREFIX = "credit.style."
SETTING_MODE_PREFIX = "credit.mode."
DEFAULT_COST = int(os.environ.get("CREDIT_COST_DEFAULT", "1") or 1)
MAX_COST = 1000


def _clamp(value) -> int:
    try:
        cost = int(value)
    except (TypeError, ValueError):
        return DEFAULT_COST
    return max(0, min(MAX_COST, cost))


def get_rules() -> dict:
    """返回 {'default': int, 'by_style': {...}, 'by_mode': {...}}"""
    settings = db.get_settings("credit.")
    default_cost = _clamp(settings.get(SETTING_DEFAULT, DEFAULT_COST))
    by_style, by_mode = {}, {}
    for key, value in settings.items():
        if key.startswith(SETTING_STYLE_PREFIX):
            by_style[key[len(SETTING_STYLE_PREFIX):]] = _clamp(value)
        elif key.startswith(SETTING_MODE_PREFIX):
            by_mode[key[len(SETTING_MODE_PREFIX):]] = _clamp(value)
    return {"default": default_cost, "by_style": by_style, "by_mode": by_mode}


def cost_for(style_id: str | None, mode_id: str | None = None) -> int:
    """计算单条视频的积分单价：模式 > 风格 > 默认"""
    rules = get_rules()
    if mode_id and mode_id in rules["by_mode"]:
        return rules["by_mode"][mode_id]
    if style_id and style_id in rules["by_style"]:
        return rules["by_style"][style_id]
    return rules["default"]


def cost_table(style_ids: list[str], mode_ids: list[str]) -> dict:
    """给前端/管理端用的完整价格表（含每个风格每个模式的最终单价）"""
    rules = get_rules()
    styles = {sid: cost_for(sid, None) for sid in style_ids}
    modes = {mid: cost_for(None, mid) for mid in mode_ids}
    effective = {
        sid: {mid: cost_for(sid, mid) for mid in (mode_ids or [None])}
        for sid in style_ids
    }
    return {"rules": rules, "styles": styles, "modes": modes, "effective": effective}


def set_default(cost) -> int:
    value = _clamp(cost)
    db.set_setting(SETTING_DEFAULT, value)
    return value


def set_style_cost(style_id: str, cost) -> int:
    value = _clamp(cost)
    if value == _clamp(DEFAULT_COST) and SETTING_DEFAULT not in db.get_settings("credit."):
        # 与默认价相同就没必要单独存一条，删掉即可（保持配置表干净）
        db.delete_setting(SETTING_STYLE_PREFIX + style_id)
        return value
    db.set_setting(SETTING_STYLE_PREFIX + style_id, value)
    return value


def set_mode_cost(mode_id: str, cost) -> int:
    value = _clamp(cost)
    db.set_setting(SETTING_MODE_PREFIX + mode_id, value)
    return value


def clear_style_cost(style_id: str) -> None:
    db.delete_setting(SETTING_STYLE_PREFIX + style_id)


def clear_mode_cost(mode_id: str) -> None:
    db.delete_setting(SETTING_MODE_PREFIX + mode_id)
