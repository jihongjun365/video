"""独立渲染 worker —— 把渲染从 API 进程里搬出来。

## 为什么要有它

之前渲染跑在 API 进程的 `BackgroundTasks` 里：
- 一条视频的逐帧绘制会把 CPU 吃满，API 的响应（包括健康检查、轮询任务状态）跟着变慢；
- 想加机器没有意义 —— 任务根本不在队列里，只存在于那个进程的内存中；
- 进程被重启，正在跑的任务就丢了（虽然有心跳自愈兜底，但那是补救，不是设计）。

现在拆成两半：
- **API**：只做校验、扣额度、写 `task_states(pending, payload_json)`，立刻返回 task_id；
- **worker**（本文件）：`claim_next_task()` 原子领取 → 执行 `pipeline.run_task`（按 payload 的 kind
  分派到文案生成或真人口播剪辑）→ 写结果。

两者通过数据库通信，所以可以起 1 个 worker，也可以起 N 个；worker 挂了任务会因心跳超时
被 `db.reap_stale_tasks()` 回收并退款，不会永远卡在 running。

## 用法

    python -m app.render_worker                # 常驻，轮询队列
    python -m app.render_worker --once         # 只处理一条（CI / 手动排障）
    python -m app.render_worker --poll 1.0     # 调整轮询间隔（秒）
    python -m app.render_worker --max-tasks 5  # 处理 N 条后退出

API 侧需要设置 `WORKER_MODE=process` 才会把任务入队（默认 `inline` 保持旧行为，方便回滚）。

## 并发

一个 worker 进程**串行**处理任务（不在这里开线程池）：单机 CPU 是瓶颈，进程内塞并发只会
互相抢 CPU、把单条任务的耗时拉长。要提吞吐就**起更多 worker 容器**
（`docker compose --profile worker up -d --scale render-worker=3`）或换更强的机器。

多开的前提已经在队列层保证了：`claim_next_task()` 用 `BEGIN IMMEDIATE` 拿写锁，
多个 worker 并发领取也不会拿到同一条（`tests/test_render_worker.py` 有 20 条任务 × 4 线程的验证）。
"""
import argparse
import asyncio
import logging
import os
import socket
import sys
import time

from . import db, pipeline

logger = logging.getLogger("render_worker")


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def process_one(wid: str | None = None) -> bool:
    """领取并执行一条任务。返回 True 表示确实处理了一条，False 表示队列为空。"""
    wid = wid or worker_id()
    claimed = db.claim_next_task(wid)
    if not claimed:
        return False

    task_id, payload = claimed["task_id"], claimed["payload"]
    if not payload:
        # payload 损坏：不能让它一直占着队列，标记失败（不退款由管理端人工判断，
        # 因为无法确认这条任务当初是否成功扣过费）
        db.update_task_state(task_id, status="failed", error="任务参数缺失（payload 解析失败），请重新提交")
        logger.error("任务 %s 的 payload 无法解析，已标记失败", task_id)
        return True

    logger.info("领取任务 %s（worker=%s）", task_id, wid)
    started = time.monotonic()
    try:
        # run_task 按 payload["kind"] 选流水线；老队列数据没有 kind → 走文案生成
        asyncio.run(pipeline.run_task(payload))
    except Exception as exc:  # run_pipeline 内部已处理业务异常，这里兜住"连状态都没写成功"的情况
        logger.exception("任务 %s 执行异常", task_id)
        try:
            db.update_task_state(task_id, status="failed", error=f"渲染进程异常：{type(exc).__name__}: {exc}")
            user_id = payload.get("user_id")
            credits = int(payload.get("credits_used") or 0)
            if user_id and credits > 0:
                db.refund_credit(user_id, credits)
        except Exception:
            logger.exception("任务 %s 失败状态写入也失败了（等心跳超时自愈）", task_id)
    else:
        state = db.get_task_state(task_id) or {}
        logger.info("任务 %s 结束：status=%s，耗时 %.1fs", task_id, state.get("status"), time.monotonic() - started)
    return True


def run_forever(poll_interval: float = 2.0, max_tasks: int | None = None) -> None:
    wid = worker_id()
    logger.info("渲染 worker 启动（id=%s，轮询 %.1fs）", wid, poll_interval)
    handled = 0
    idle_logged = False
    try:
        while True:
            if process_one(wid):
                handled += 1
                idle_logged = False
                if max_tasks is not None and handled >= max_tasks:
                    logger.info("已处理 %d 条，达到上限退出", handled)
                    return
                continue
            if not idle_logged:
                logger.debug("队列为空，等待中…")
                idle_logged = True
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        logger.info("收到中断，worker 退出（已处理 %d 条）", handled)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="渲染队列 worker")
    parser.add_argument("--once", action="store_true", help="只处理一条后退出")
    parser.add_argument("--poll", type=float, default=float(os.environ.get("WORKER_POLL_INTERVAL", "2.0")),
                        help="空闲时的轮询间隔（秒），默认 2.0")
    parser.add_argument("--max-tasks", type=int, default=None, help="处理 N 条后退出")
    parser.add_argument("--quiet", action="store_true", help="只输出 WARNING 及以上日志")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    db.init_db()

    if args.once:
        handled = process_one()
        if not handled:
            logger.info("队列为空")
        return 0

    run_forever(poll_interval=max(args.poll, 0.1), max_tasks=args.max_tasks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
