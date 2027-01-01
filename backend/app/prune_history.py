#!/usr/bin/env python3
"""清理超过保留期的失败任务记录（手动运维工具）。

## 为什么需要它

`task_states` / `generation_tasks` 只增不减。成功任务不删（带着成片，是用户的历史资产），
但**失败任务没有任何产物**，只会拖慢历史列表查询、队列计数和心跳自愈扫描。
作者沙盒里 1299 行任务记录中有 1253 行是测试残留的 failed —— 真实部署跑一年也差不多。

## 用法

    cd backend
    python -m app.prune_history                  # 用默认保留期（HISTORY_RETENTION_DAYS，默认 30 天）
    python -m app.prune_history --days 7         # 只清 7 天前的失败记录
    python -m app.prune_history --days 7 --dry-run   # 只看会删多少，不真删

服务启动时也会按同一策略自动跑一次（见 app/main.py），所以正常情况下你不需要手动执行。
"""
import argparse
import sys

from . import config, db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理超过保留期的失败任务记录")
    parser.add_argument("--days", type=int, default=config.get_history_retention_days(),
                        help="保留天数（默认取 HISTORY_RETENTION_DAYS，0 表示不清理）")
    parser.add_argument("--dry-run", action="store_true", help="只统计不删除")
    args = parser.parse_args(argv)

    db.init_db()
    result = db.prune_history(days=args.days, dry_run=args.dry_run)
    if result["cutoff"] is None:
        print(f"保留期设为 {args.days} 天（0 = 不清理），本次什么都没做")
        return 0

    mode = "将删除" if args.dry_run else "已删除"
    print(
        f"{mode} {args.days} 天前的失败任务：task_states {result['task_rows']} 行"
        + ("" if args.dry_run else f"、generation_tasks {result['generation_rows']} 行")
        + "（成功任务不受影响）"
    )
    if args.dry_run and result["task_rows"]:
        print("这是 dry-run，加 --dry-run 之外的参数重新执行才会真正删除")
    return 0


if __name__ == "__main__":
    sys.exit(main())
