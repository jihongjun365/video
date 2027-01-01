#!/usr/bin/env python3
"""
源片 / 成片的过期清理（运维工具 + 服务启动时自动跑一次 + 管理端一键执行）。

## 为什么需要它

`storage/` 只会变大：每条任务一个目录（成片 + 中间音频），每次真人口播上传再存一份原片。
沙盒里跑了几十轮测试就 101 MB、两百个目录；真按日更 100 条算，一年是几十 GB 量级。
单机部署迟早把磁盘写满 —— 而写满的后果不是"新视频存不下"这么简单：
SQLite 的 WAL 也在这个磁盘上，写满会直接让任务进入 failed 并牵连整机。

## 清理什么、不清理什么

- **成片**：`storage/<task_id>/` 整个目录删掉（成片 + 中间 wav/mp3）。任务记录保留，
  `task_states.video_path` 置空并记 `media_expired_at`，历史列表里标「成片已过期」。
- **源片**：`storage/talking_head/<source_id>/`（用户上传的原片 + meta）。记录同样保留。
- **绝不清理**：`pending`/`running` 的任务目录；仍被排队/渲染中任务引用的源片；
  `portraits/` 与 `scene_media/`（用户素材库，按素材维度过期是另一件事）。

保留期默认成片 90 天、源片 7 天，`OUTPUT_RETENTION_DAYS` / `SOURCE_RETENTION_DAYS` 可调，
设为 0 表示不自动清理（只想手动跑的话就设 0）。

## 用法

    cd backend
    python -m app.expire_media --dry-run          # 只看会删多少、能省多少空间
    python -m app.expire_media                    # 真删（用默认保留期）
    python -m app.expire_media --output-days 30 --source-days 3
    python -m app.expire_media --kind source      # 只清源片

服务启动时会按保留期自动跑一次（见 app/main.py），管理端「系统状态」页也有按钮。
"""
import argparse
import json
import os
import shutil
import time

from . import config, db

STORAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage")
TALKING_HEAD_DIR = os.path.join(STORAGE_DIR, "talking_head")
SETTING_KEY = "media.last_expire"

# 成片目录名就是 task_id（12 位十六进制）；talking_head/portraits/scene_media 等是功能目录，跳过
_RESERVED_DIRS = {"talking_head", "portraits", "scene_media", "uploads", "tmp"}


def retention() -> dict:
    """当前保留期（天），0 表示该类不自动清理"""
    return {
        "output_days": config.get_output_retention_days(),
        "source_days": config.get_source_retention_days(),
    }


def _dir_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def _dir_mtime(path: str) -> float:
    """目录的"最后活动时间"：取目录自身与内部文件的 mtime 最大值"""
    latest = 0.0
    try:
        latest = os.path.getmtime(path)
    except OSError:
        return 0.0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                latest = max(latest, os.path.getmtime(os.path.join(root, name)))
            except OSError:
                continue
    return latest


def media_stats() -> dict:
    """当前占用了多少（给管理端展示与 dry-run 对照用），只统计成片与源片"""
    outputs = sources = 0
    output_bytes = source_bytes = 0
    if os.path.isdir(STORAGE_DIR):
        for name in os.listdir(STORAGE_DIR):
            path = os.path.join(STORAGE_DIR, name)
            if not os.path.isdir(path) or name in _RESERVED_DIRS:
                continue
            if os.path.exists(os.path.join(path, "output.mp4")):
                outputs += 1
                output_bytes += _dir_bytes(path)
    if os.path.isdir(TALKING_HEAD_DIR):
        for name in os.listdir(TALKING_HEAD_DIR):
            path = os.path.join(TALKING_HEAD_DIR, name)
            if not os.path.isdir(path):
                continue
            sources += 1
            source_bytes += _dir_bytes(path)
    return {
        "output_files": outputs,
        "output_bytes": output_bytes,
        "source_files": sources,
        "source_bytes": source_bytes,
        "total_bytes": output_bytes + source_bytes,
    }


def expire(output_days: int | None = None, source_days: int | None = None,
           kind: str = "all", dry_run: bool = False, now: float | None = None) -> dict:
    """
    执行一次过期清理，返回摘要：

        {"outputs_removed", "sources_removed", "bytes_freed", "skipped_active",
         "cutoff_output", "cutoff_source", "dry_run", "ran_at", "errors"}

    `dry_run=True` 只统计不删除（用于管理端预览/运维先看一眼）。
    """
    limits = retention()
    output_days = limits["output_days"] if output_days is None else output_days
    source_days = limits["source_days"] if source_days is None else source_days
    now = time.time() if now is None else now
    cutoff_output = now - output_days * 86400 if output_days else None
    cutoff_source = now - source_days * 86400 if source_days else None

    result = {
        "outputs_removed": 0, "sources_removed": 0, "bytes_freed": 0,
        "skipped_active": 0, "errors": [],
        "cutoff_output": cutoff_output, "cutoff_source": cutoff_source,
        "output_days": output_days, "source_days": source_days,
        "dry_run": dry_run, "ran_at": now,
    }
    index = db.media_task_index()

    if kind in ("all", "output") and cutoff_output is not None and os.path.isdir(STORAGE_DIR):
        for name in sorted(os.listdir(STORAGE_DIR)):
            path = os.path.join(STORAGE_DIR, name)
            if not os.path.isdir(path) or name in _RESERVED_DIRS:
                continue
            task = index.get(name, {})
            if task.get("status") in ("pending", "running"):
                result["skipped_active"] += 1
                continue
            if _dir_mtime(path) >= cutoff_output:
                continue
            size = _dir_bytes(path)
            if not dry_run:
                try:
                    shutil.rmtree(path)
                except OSError as exc:
                    result["errors"].append(f"{name}: {exc}")
                    continue
                if task:
                    db.mark_media_expired(name, cleared_video_path=task.get("video_path"))
            result["outputs_removed"] += 1
            result["bytes_freed"] += size

    if kind in ("all", "source") and cutoff_source is not None and os.path.isdir(TALKING_HEAD_DIR):
        busy = db.active_source_ids()
        for name in sorted(os.listdir(TALKING_HEAD_DIR)):
            path = os.path.join(TALKING_HEAD_DIR, name)
            if not os.path.isdir(path):
                continue
            if name in busy:
                result["skipped_active"] += 1
                continue
            # 源片的"活动时间"看它自己的目录（源片不会再被渲染写回，除非重跑）
            if _dir_mtime(path) >= cutoff_source:
                continue
            size = _dir_bytes(path)
            if not dry_run:
                try:
                    shutil.rmtree(path)
                except OSError as exc:
                    result["errors"].append(f"talking_head/{name}: {exc}")
                    continue
            result["sources_removed"] += 1
            result["bytes_freed"] += size

    if not dry_run:
        try:
            db.set_setting(SETTING_KEY, json.dumps(result, ensure_ascii=False))
        except Exception as exc:  # 记录失败不影响清理结果
            result["errors"].append(f"写记录失败: {exc}")
    return result


def stats() -> dict:
    """上一次清理的摘要（从 app_settings 读；服务重启后仍在）"""
    try:
        raw = db.get_settings(SETTING_KEY).get(SETTING_KEY)
    except Exception:
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def main(argv: list[str] | None = None) -> int:
    limits = retention()
    parser = argparse.ArgumentParser(description="按保留期清理源片/成片（只删文件，记录保留）")
    parser.add_argument("--output-days", type=int, default=limits["output_days"],
                        help="成片保留天数（0 = 不清理成片）")
    parser.add_argument("--source-days", type=int, default=limits["source_days"],
                        help="源片保留天数（0 = 不清理源片）")
    parser.add_argument("--kind", choices=("all", "output", "source"), default="all")
    parser.add_argument("--dry-run", action="store_true", help="只统计不删除")
    args = parser.parse_args(argv)

    db.init_db()
    before = media_stats()
    result = expire(output_days=args.output_days, source_days=args.source_days,
                    kind=args.kind, dry_run=args.dry_run)
    verb = "将删除" if args.dry_run else "已删除"
    print(
        f"{verb}成片 {result['outputs_removed']} 个、源片 {result['sources_removed']} 个，"
        f"释放 {result['bytes_freed'] / 1048576:.1f} MB；"
        f"跳过活跃任务 {result['skipped_active']} 个"
    )
    print(
        f"保留期：成片 {args.output_days} 天 / 源片 {args.source_days} 天；"
        f"当前占用 成片 {before['output_bytes'] / 1048576:.1f} MB / 源片 {before['source_bytes'] / 1048576:.1f} MB"
    )
    for err in result["errors"]:
        print(f"  ! {err}")
    return 0 if not result["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
