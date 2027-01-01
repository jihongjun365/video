"""
数据层（SQLite 单机方案）—— 第 18 轮由 1005 行的单文件 `app/db.py` 按领域拆包。

对外接口保持不变：`from app import db` 之后照旧 `db.get_conn()` / `db.active_task_count()` /
`db.create_user()`，`__init__` 里把所有函数重新导出，调用方一行都不用改。
测试里 `patch.object(db, "DB_PATH", ...)`、`patch.object(db, "active_task_count", ...)`
仍然生效（常量留在本模块、函数以包属性的形式被调用）。

【如实说明，这仍是单机方案】SQLite 单文件库在多机部署/高并发写入时会锁等待，
这里靠 WAL + 连接超时缓解；正式商业化建议换 PostgreSQL，函数签名基本不用动。
"""
import os

# 库文件位置留在包上（测试会 patch 这个值指向临时库，core._db_path() 每次现取）
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "storage", "app.db")

DEFAULT_FREE_CREDITS = 5  # 新用户注册赠送的免费生成次数，可按需调整

# 常量定义在 re-export 之前（子模块会反过来 `from . import DEFAULT_FREE_CREDITS`），
# 所以这里必须豁免 E402：不是"导入写错了位置"，是刻意保持的初始化顺序。
# ruff: noqa: E402

from .codes import (  # noqa: F401
    count_user_redemptions,
    create_redemption_code,
    list_redemption_records,
    redeem_code,
)
from .core import (  # noqa: F401
    get_conn,
    init_db,
    stale_task_seconds,
)
from .migrations import (  # noqa: F401
    MIGRATIONS,
    SCHEMA_VERSION,
    apply_migrations,
    current_version,
    pending_versions,
    schema_info,
)
from .ops import (  # noqa: F401
    admin_channel_stats,
    delete_task,
    list_admin_actions,
    log_admin_action,
)
from .orders import (  # noqa: F401
    admin_mark_order_paid,
    admin_refund_order,
    create_order,
    get_order,
    mark_order_paid,
)
from .queue import (  # noqa: F401
    claim_next_task,
    enqueue_render_task,
    queue_stats,
    release_task,
)
from .settings import (  # noqa: F401
    delete_setting,
    get_settings,
    set_setting,
)
from .stats import (  # noqa: F401
    admin_daily_series,
    admin_list_orders,
    admin_list_redemption_codes,
    admin_list_tasks,
    admin_list_users,
    admin_stats,
)
from .tasks import (  # noqa: F401
    active_source_ids,
    active_task_count,
    count_stale_tasks,
    create_task_state,
    get_generation_task,
    get_task_state,
    get_user_usage_stats,
    has_active_task_for_source,
    list_user_tasks,
    mark_media_expired,
    media_task_index,
    prune_history,
    reap_stale_tasks,
    recent_usage,
    record_generation_task,
    touch_task_state,
    update_task_state,
    user_active_task_count,
)
from .users import (  # noqa: F401
    admin_adjust_credits,
    admin_set_credits,
    create_user,
    deduct_credit,
    get_user_by_email,
    get_user_by_id,
    get_user_latest_paid_package,
    is_user_banned,
    refund_credit,
    set_user_banned,
)

__all__ = [
    "media_task_index",
    "mark_media_expired",
    "active_source_ids",
    "schema_info",
    "pending_versions",
    "current_version",
    "apply_migrations",
    "SCHEMA_VERSION",
    "DB_PATH",
    "DEFAULT_FREE_CREDITS",
    "active_task_count",
    "admin_adjust_credits",
    "admin_channel_stats",
    "admin_daily_series",
    "admin_list_orders",
    "admin_list_redemption_codes",
    "admin_list_tasks",
    "admin_list_users",
    "admin_mark_order_paid",
    "admin_refund_order",
    "admin_set_credits",
    "admin_stats",
    "claim_next_task",
    "count_stale_tasks",
    "count_user_redemptions",
    "create_order",
    "create_redemption_code",
    "create_task_state",
    "create_user",
    "deduct_credit",
    "delete_setting",
    "delete_task",
    "enqueue_render_task",
    "get_conn",
    "get_generation_task",
    "get_order",
    "get_settings",
    "get_task_state",
    "get_user_by_email",
    "get_user_by_id",
    "get_user_latest_paid_package",
    "get_user_usage_stats",
    "has_active_task_for_source",
    "init_db",
    "is_user_banned",
    "list_admin_actions",
    "list_redemption_records",
    "list_user_tasks",
    "log_admin_action",
    "mark_order_paid",
    "prune_history",
    "queue_stats",
    "reap_stale_tasks",
    "recent_usage",
    "record_generation_task",
    "redeem_code",
    "refund_credit",
    "release_task",
    "set_setting",
    "set_user_banned",
    "stale_task_seconds",
    "touch_task_state",
    "update_task_state",
    "user_active_task_count",
]
