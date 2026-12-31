"""
单用户并发配额规则 —— 按「用户 > 套餐 > 默认」三级取值（和积分规则同一套思路）。

【为什么需要】
原来 `MAX_ACTIVE_TASKS_PER_USER` 只是一个全局环境变量：买 3900 元年度套餐的商家和
免费试用用户拿到同一个并发上限，既不公平也没法做商业分层。

【取值优先级】
1. `quota.user.<user_id>`   —— 运营对单个账号的临时特许（谈大客户时最常用）
2. `quota.package.<package_id>` —— 按该用户**最近一笔已支付订单**的套餐定价
3. `quota.default`           —— 全局默认（未配置时回落到环境变量 MAX_ACTIVE_TASKS_PER_USER）

范围 1~200，改完立即生效（存 `app_settings`，容器重建不丢），所有改动写审计。
"""
from __future__ import annotations

import os

from . import db

DEFAULT_KEY = "quota.default"
PACKAGE_PREFIX = "quota.package."
USER_PREFIX = "quota.user."

MIN_QUOTA = 1
MAX_QUOTA = 200


def _fallback_default() -> int:
    """没有配置过任何规则时的默认值：沿用环境变量，保持向后兼容"""
    try:
        value = int(os.environ.get("MAX_ACTIVE_TASKS_PER_USER", "10"))
    except ValueError:
        value = 10
    return max(MIN_QUOTA, min(MAX_QUOTA, value))


def _clamp(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = _fallback_default()
    return max(MIN_QUOTA, min(MAX_QUOTA, number))


def get_rules() -> dict:
    """返回 {default, by_package: {id: n}, by_user: {user_id: n}}"""
    default = _fallback_default()
    by_package: dict[str, int] = {}
    by_user: dict[str, int] = {}
    for key, value in db.get_settings("quota.").items():
        if key == DEFAULT_KEY:
            default = _clamp(value)
        elif key.startswith(PACKAGE_PREFIX) and key[len(PACKAGE_PREFIX):]:
            by_package[key[len(PACKAGE_PREFIX):]] = _clamp(value)
        elif key.startswith(USER_PREFIX) and key[len(USER_PREFIX):]:
            by_user[key[len(USER_PREFIX):]] = _clamp(value)
    return {"default": default, "by_package": by_package, "by_user": by_user}


def quota_for(user_id: str) -> dict:
    """
    解析某账号的配额，返回 {limit, source}：
    source = user / package / default（便于排查"为什么他只有 10 条"）
    """
    rules = get_rules()
    if user_id in rules["by_user"]:
        return {"limit": rules["by_user"][user_id], "source": "user"}

    package_id = db.get_user_latest_paid_package(user_id)
    if package_id and package_id in rules["by_package"]:
        return {"limit": rules["by_package"][package_id], "source": f"package:{package_id}"}

    return {"limit": rules["default"], "source": "default"}


def set_default(value) -> dict:
    db.set_setting(DEFAULT_KEY, _clamp(value))
    return get_rules()


def set_package_quota(package_id: str, value) -> dict:
    package_id = (package_id or "").strip()
    if not package_id:
        raise ValueError("套餐 ID 不能为空")
    db.set_setting(PACKAGE_PREFIX + package_id, _clamp(value))
    return get_rules()


def clear_package_quota(package_id: str) -> dict:
    db.delete_setting(PACKAGE_PREFIX + (package_id or "").strip())
    return get_rules()


def set_user_quota(user_id: str, value) -> dict:
    user_id = (user_id or "").strip()
    if not user_id:
        raise ValueError("用户 ID 不能为空")
    db.set_setting(USER_PREFIX + user_id, _clamp(value))
    return get_rules()


def clear_user_quota(user_id: str) -> dict:
    db.delete_setting(USER_PREFIX + (user_id or "").strip())
    return get_rules()
