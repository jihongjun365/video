"""
兑换码规则 —— 运营可在管理端配置，不用改代码就能调整发码策略。

【可配置项】（都存在 SQLite `app_settings` 表，键前缀 `redeem.`）
| 键 | 含义 | 默认 |
|---|---|---|
| `redeem.default_credits`      | 新建兑换码时默认发放的积分 | 50 |
| `redeem.default_max_uses`     | 默认每个码可被使用次数   | 1 |
| `redeem.default_valid_days`   | 默认有效期天数，0 = 长期有效 | 0 |
| `redeem.code_prefix`          | 默认码前缀（字母/数字） | 空 |
| `redeem.code_length`          | 随机段长度（6~16）       | 8 |
| `redeem.per_user_limit`       | 每个用户最多可兑换的码数量，0 = 不限 | 0 |

【兑换时的强制校验】顺序固定，任一失败即报错，不会出现"扣了一半"：
1. 码存在 → 2. 未过期 → 3. 未达使用上限 → 4. 同一用户未用过该码（DB 唯一约束）
→ 5. 用户累计兑换数未超过 `per_user_limit`

【如实说明】
- 规则只作用于"新建兑换码"的默认值和"兑换时的用户上限"，不会追溯修改已发出的码；
- 已过期/已用完的码仍然可用管理端作废（删除），但删除后无法恢复，操作会写入审计表。
"""
from . import db

PREFIX_DEFAULT_CREDITS = "redeem.default_credits"
PREFIX_DEFAULT_MAX_USES = "redeem.default_max_uses"
PREFIX_DEFAULT_VALID_DAYS = "redeem.default_valid_days"
PREFIX_CODE_PREFIX = "redeem.code_prefix"
PREFIX_CODE_LENGTH = "redeem.code_length"
PREFIX_PER_USER_LIMIT = "redeem.per_user_limit"

DEFAULTS = {
    "default_credits": 50,
    "default_max_uses": 1,
    "default_valid_days": 0,
    "code_prefix": "",
    "code_length": 8,
    "per_user_limit": 0,
}

LIMITS = {
    "default_credits": (1, 100000),
    "default_max_uses": (1, 10000),
    "default_valid_days": (0, 3650),
    "code_length": (6, 16),
    "per_user_limit": (0, 1000),
}


def _clamp(name: str, value) -> int:
    low, high = LIMITS[name]
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = DEFAULTS[name]
    return max(low, min(high, number))


def _clean_prefix(value: str) -> str:
    return "".join(ch for ch in (value or "").upper() if ch.isalnum())[:8]


def get_rules() -> dict:
    raw = db.get_settings("redeem.")
    rules = dict(DEFAULTS)
    for name in ("default_credits", "default_max_uses", "default_valid_days", "code_length", "per_user_limit"):
        key = {
            "default_credits": PREFIX_DEFAULT_CREDITS,
            "default_max_uses": PREFIX_DEFAULT_MAX_USES,
            "default_valid_days": PREFIX_DEFAULT_VALID_DAYS,
            "code_length": PREFIX_CODE_LENGTH,
            "per_user_limit": PREFIX_PER_USER_LIMIT,
        }[name]
        if key in raw:
            rules[name] = _clamp(name, raw[key])
    if PREFIX_CODE_PREFIX in raw:
        rules["code_prefix"] = _clean_prefix(raw[PREFIX_CODE_PREFIX])
    return rules


def save_rules(
    default_credits=None,
    default_max_uses=None,
    default_valid_days=None,
    code_prefix=None,
    code_length=None,
    per_user_limit=None,
) -> dict:
    """保存规则：只更新传入的字段，返回保存后的完整规则"""
    changed: list[str] = []
    if default_credits is not None:
        db.set_setting(PREFIX_DEFAULT_CREDITS, _clamp("default_credits", default_credits))
        changed.append("default_credits")
    if default_max_uses is not None:
        db.set_setting(PREFIX_DEFAULT_MAX_USES, _clamp("default_max_uses", default_max_uses))
        changed.append("default_max_uses")
    if default_valid_days is not None:
        db.set_setting(PREFIX_DEFAULT_VALID_DAYS, _clamp("default_valid_days", default_valid_days))
        changed.append("default_valid_days")
    if code_prefix is not None:
        db.set_setting(PREFIX_CODE_PREFIX, _clean_prefix(code_prefix))
        changed.append("code_prefix")
    if code_length is not None:
        db.set_setting(PREFIX_CODE_LENGTH, _clamp("code_length", code_length))
        changed.append("code_length")
    if per_user_limit is not None:
        db.set_setting(PREFIX_PER_USER_LIMIT, _clamp("per_user_limit", per_user_limit))
        changed.append("per_user_limit")
    return {"rules": get_rules(), "changed": changed}


def expires_at_from(days: int | None = None) -> float | None:
    """按规则换算过期时间戳；0 或未配置表示长期有效"""
    import time

    days = get_rules()["default_valid_days"] if days is None else days
    days = _clamp("default_valid_days", days)
    if days <= 0:
        return None
    return time.time() + days * 86400


def check_redeem_allowed(user_id: str) -> None:
    """兑换前的用户维度校验；不通过抛 ValueError（由 /api/redeem 转成 400）"""
    limit = get_rules()["per_user_limit"]
    if limit <= 0:
        return
    used = db.count_user_redemptions(user_id)
    if used >= limit:
        raise ValueError(f"每个账号最多可兑换 {limit} 个兑换码，你已达到上限")
