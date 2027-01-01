"""
数据库版本与迁移 —— 第 18 轮把 `init_db()` 里那堆「按需 ALTER TABLE」升级成有编号的迁移。

## 为什么要有这个

以前 `init_db()` 最后是四段手写的「取 PRAGMA table_info → 列不存在就 ALTER」。
它在**只做加法**的改动里够用，但有三个说不清的地方：

1. 没人知道库到底是什么版本。出问题时只能 `PRAGMA table_info` 一条条数，
   线上和本地谁新谁旧全靠猜；
2. 改动没有先后顺序，也没有记录。想回滚某个列、想让一个列改名或改类型（SQLite 需要
   重建表），这套「缺了就加」的写法根本表达不出来；
3. 每加一个列都要再补一段差不多的样板代码。

现在：迁移是一个有序列表，版本号存在 SQLite 自带的 `PRAGMA user_version` 里（不需要
额外建表，随事务一起原子提交）。启动时 `init_db()` 会自动把没跑过的迁移按顺序跑完，
并在日志里说清楚"从几升到几、跑了哪几条"。

## 老库怎么办

老库的 `user_version` 是 0，但列其实早就被旧的 ALTER 补上了。所以**每条迁移都必须可重复执行**
（内部先看列在不在），老库跑一遍等于什么都没改，然后被打上当前版本号。这也是"迁移必须幂等"
这条规矩的由来 —— 不幂等的话，第一次升级就会在已经存在的列上炸掉。

## 加一条迁移

在 `MIGRATIONS` 末尾追加：

    Migration(6, "给 orders 加 channel 列", _v6_orders_channel)

版本号必须连续递增（测试里会检查），不要改已经发布过的迁移 —— 它们已经在别人的库上跑过了。
"""
import sqlite3

# 每条迁移：(版本号, 说明, 执行函数(conn) -> None)
# 执行函数只接收连接，不需要自己提交事务（外层统一 BEGIN IMMEDIATE + 提交）。


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_columns(conn: sqlite3.Connection, table: str, columns: list[tuple[str, str]]) -> None:
    """幂等地补列：已经存在的列跳过（老库上重复执行不会报错）"""
    existing = _columns(conn, table)
    for name, decl in columns:
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _v1_generation_task_meta(conn) -> None:
    """生成任务记录补上模式/模板/实际扣费（早期只有文案 + 风格）"""
    _add_columns(conn, "generation_tasks", [
        ("mode_id", "TEXT"),
        ("template_id", "TEXT"),
        ("credits_used", "INTEGER DEFAULT 1"),
    ])


def _v2_task_state_queue(conn) -> None:
    """任务状态表补上渲染队列需要的字段（worker 化：payload / 认领者 / 阶段）"""
    _add_columns(conn, "task_states", [
        ("payload_json", "TEXT"),
        ("claimed_by", "TEXT"),
        ("stage", "TEXT"),
    ])


def _v3_task_usage(conn) -> None:
    """用量与账单落库（动态定价：机时/字数/字节 → 成本 → 退补）"""
    _add_columns(conn, "task_states", [("usage_json", "TEXT")])


def _v4_bans_and_refunds(conn) -> None:
    """用户封禁 + 订单售后（退款时间/运营备注/已扣回的积分）"""
    _add_columns(conn, "users", [("banned", "INTEGER NOT NULL DEFAULT 0")])
    _add_columns(conn, "orders", [
        ("refunded_at", "REAL"),
        ("admin_note", "TEXT"),
        ("refund_credits_deducted", "INTEGER DEFAULT 0"),
    ])


def _v5_media_expired_at(conn) -> None:
    """成片/源片过期清理的时间戳（媒体过期策略：文件删了，但记录保留并说明为什么没有视频）"""
    _add_columns(conn, "task_states", [("media_expired_at", "REAL")])


class Migration:
    def __init__(self, version: int, description: str, apply):
        self.version = version
        self.description = description
        self.apply = apply

    def __repr__(self) -> str:  # 便于日志/测试打印
        return f"Migration(#{self.version}, {self.description})"


MIGRATIONS: list[Migration] = [
    Migration(1, "generation_tasks 补 mode_id / template_id / credits_used", _v1_generation_task_meta),
    Migration(2, "task_states 补 payload_json / claimed_by / stage", _v2_task_state_queue),
    Migration(3, "task_states 补 usage_json（用量与账单）", _v3_task_usage),
    Migration(4, "users.banned + orders 售后字段", _v4_bans_and_refunds),
    Migration(5, "task_states 补 media_expired_at（媒体过期）", _v5_media_expired_at),
]

SCHEMA_VERSION = MIGRATIONS[-1].version if MIGRATIONS else 0


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def pending_versions(conn: sqlite3.Connection | None = None) -> list[int]:
    """还没跑的迁移版本号（给管理端展示"该升级了"用）"""
    from .core import get_conn

    if conn is not None:
        return [m.version for m in MIGRATIONS if m.version > current_version(conn)]
    with get_conn() as own:
        return [m.version for m in MIGRATIONS if m.version > current_version(own)]


def apply_migrations(conn: sqlite3.Connection | None = None, verbose: bool = True) -> dict:
    """
    把没跑过的迁移按版本顺序跑完，返回 {"from", "to", "applied": [(版本, 说明), ...]}。

    用 `BEGIN IMMEDIATE` 把「跑迁移 + 写版本号」放在一个事务里：中途崩溃要么全做要么全不做，
    不会出现"列加了但版本号没写"这种下次启动又要重跑的状态（迁移本身也幂等，双保险）。
    """
    from .core import get_conn

    if conn is not None:
        return _apply(conn, verbose)
    with get_conn() as own:
        return _apply(own, verbose)


def _apply(conn: sqlite3.Connection, verbose: bool) -> dict:
    start = current_version(conn)
    applied: list[tuple[int, str]] = []
    if start >= SCHEMA_VERSION:
        return {"from": start, "to": start, "applied": applied}

    conn.execute("BEGIN IMMEDIATE")
    try:
        # 事务内再读一次：并发启动的另一个进程可能刚跑完（SQLite 写锁会串行化）
        version = current_version(conn)
        for migration in MIGRATIONS:
            if migration.version <= version:
                continue
            migration.apply(conn)
            conn.execute(f"PRAGMA user_version = {migration.version}")
            applied.append((migration.version, migration.description))
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if verbose and applied:
        for version, desc in applied:
            print(f"[db] 迁移 #{version}: {desc}", flush=True)
    return {"from": start, "to": current_version(conn), "applied": applied}


def schema_info(conn: sqlite3.Connection | None = None) -> dict:
    """给管理端/接口用的概览：当前版本、目标版本、还差哪几条。"""
    from .core import get_conn

    if conn is not None:
        version = current_version(conn)
    else:
        with get_conn() as own:
            version = current_version(own)
    pending = [{"version": m.version, "description": m.description}
               for m in MIGRATIONS if m.version > version]
    return {
        "version": version,
        "target": SCHEMA_VERSION,
        "pending": pending,
        "up_to_date": not pending,
        "applied_count": sum(1 for m in MIGRATIONS if m.version <= version),
    }
