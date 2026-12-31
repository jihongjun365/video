"""
运营管理端的粗略角色分级（RBAC 的最小可用版）。

【为什么需要】
之前只要邮箱进了 `ADMIN_EMAILS` 就是「全能管理员」：客服同学为了查订单也必须能退款、
删视频、改单价。这在真实团队里是不能接受的。

【三个角色】
| 角色 | 能做什么 |
|---|---|
| `owner`    | 全部（默认角色，兼容旧的 ADMIN_EMAILS 行为） |
| `ops`      | 查看全部页面 + 日常运营写操作（改积分规则/兑换码/对话规则、补单、清理卡死任务），但不能退款、删除、封禁、重跑、改用户余额 |
| `viewer`   | 只读，任何写操作都 403 |

【怎么配】
环境变量 `ADMIN_ROLES="a@x.com:owner,b@x.com:viewer"`；
未在 `ADMIN_ROLES` 里出现的 `ADMIN_EMAILS` 账号默认 `owner`（保证既有部署不受影响）。

【如实说明】
这是**路径前缀级别**的粗粒度控制，不是完整的 RBAC 模型（没有资源级权限、没有角色继承、
没有操作日志里的权限校验）。要上真正的权限系统，建议接 Casbin / 企业 SSO 并做资源级鉴权。
"""
from __future__ import annotations

import os

ROLE_OWNER = "owner"
ROLE_OPS = "ops"
ROLE_VIEWER = "viewer"
ROLES = (ROLE_OWNER, ROLE_OPS, ROLE_VIEWER)

# ops 也不能碰的"高危写操作"（退款、删除、封禁、重跑、用户余额、2FA 设置）
OWNER_ONLY_MARKERS = (
    "/refund",
    "/delete",
    "/ban",
    "/unban",
    "/rerun",
    "/credits/set",
    "/users/",      # 用户页上的增减额度
    "/security/disable",
)


def parse_roles(raw: str | None = None) -> dict[str, str]:
    raw = os.environ.get("ADMIN_ROLES", "") if raw is None else raw
    mapping: dict[str, str] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        email, _, role = part.partition(":")
        email = email.strip().lower()
        role = role.strip().lower()
        if email and role in ROLES:
            mapping[email] = role
    return mapping


def role_of(email: str) -> str:
    return parse_roles().get((email or "").strip().lower(), ROLE_OWNER)


def can_write(role: str, path: str) -> bool:
    """写操作是否允许；path 是去掉 /admin 前缀后的路径"""
    if role == ROLE_VIEWER:
        return False
    if role == ROLE_OWNER:
        return True
    # ops：除高危操作外都能写
    normalized = "/" + (path or "").strip("/")
    return not any(marker in normalized for marker in OWNER_ONLY_MARKERS)


def role_label(role: str) -> str:
    return {
        ROLE_OWNER: "管理员（全部权限）",
        ROLE_OPS: "运营（常规写权限，不能退款/删除/封禁/改余额）",
        ROLE_VIEWER: "只读",
    }.get(role, role)
