"""结构化日志 + 请求 ID —— 让线上排障从"grep 时间戳"变成"给个 request_id"。

## 为什么需要

之前所有输出都是 `print()` 和 uvicorn 的默认访问日志：没有级别、没有请求关联、
多 worker 时几路日志交错在一起。用户报"我这条视频失败了"，运维只能按时间戳猜是哪一条、
哪一次请求，遇到并发就基本靠运气。

现在：

- 每条日志是一行 JSON（`ts/level/logger/msg/request_id/...`），可以直接喂给 Loki/ELK/`jq`；
- 每个 HTTP 请求有 `request_id`：优先用调用方传进来的 `X-Request-ID`（方便和前端/网关串起来），
  没有就生成一个，并写回响应头；
- 未捕获异常的 500 响应里也会带 `request_id`，用户可以把它报给我们，日志里一搜就是那一次。

## 开关

| 变量 | 默认 | 说明 |
|---|---|---|
| `LOG_FORMAT` | 生产 `json` / 其它 `text` | `json` 给机器看，`text` 给人看（本地开发） |
| `LOG_LEVEL` | `INFO` | 标准 logging 级别 |

开发环境保留人眼可读格式，是因为本地调试时看 `{"ts": "...", "msg": "..."}` 很痛苦；
生产环境必须结构化，否则日志没法按 request_id 聚合。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone

# 用 ContextVar 而不是线程局部变量：FastAPI 的 async 路径里同一条请求会跨多个 task，
# 线程局部在这条链路上根本追不住
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

# 这些路径不记访问日志：健康检查每秒都在打，静态资源没诊断价值
QUIET_PATHS = ("/api/health", "/storage/", "/static/", "/favicon.ico")


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def get_request_id() -> str:
    return request_id_var.get()


class JsonFormatter(logging.Formatter):
    """一行一条 JSON；额外字段通过 `logger.info(..., extra={"fields": {...}})` 传入。"""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", None) or request_id_var.get(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """本地开发用：`2026-12-31 12:00:00 INFO  [request_id] logger: msg`"""

    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S")
        rid = getattr(record, "request_id", None) or request_id_var.get()
        base = f"{stamp} {record.levelname:<5} [{rid}] {record.name}: {record.getMessage()}"
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict) and fields:
            base += " " + " ".join(f"{k}={v}" for k, v in fields.items())
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def use_json_logs() -> bool:
    """默认：生产用 JSON，其它环境用人眼可读格式；`LOG_FORMAT` 可强制覆盖"""
    forced = (os.environ.get("LOG_FORMAT") or "").strip().lower()
    if forced in ("json", "text"):
        return forced == "json"
    return (os.environ.get("APP_ENV") or "development").strip().lower() == "production"


def setup_logging() -> None:
    """幂等：重复调用只会更新级别/格式，不会叠加 handler（否则日志会成倍重复）"""
    level_name = (os.environ.get("LOG_LEVEL") or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    handler = next((h for h in root.handlers if getattr(h, "_app_structured", False)), None)
    if handler is None:
        handler = logging.StreamHandler(sys.stdout)
        handler._app_structured = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    handler.setFormatter(JsonFormatter() if use_json_logs() else TextFormatter())


def log_extra(**fields) -> dict:
    """给 `logger.xxx(..., extra=log_extra(...))` 用的语法糖"""
    return {"fields": fields}


class RequestTimer:
    """记录耗时（毫秒），供中间件写访问日志用"""

    def __init__(self) -> None:
        self.started = time.perf_counter()

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)
