"""结构化日志与 request_id 的护栏测试。

线上排障的两个硬要求：
1. 日志能被机器解析（一行一个 JSON，字段固定），否则接不进 Loki/ELK，只能人肉 grep；
2. 一次请求的日志能用 request_id 串起来，并且这个 ID 会回给调用方 ——
   用户报障时给个 ID，运维一搜就是那一次，而不是按时间戳猜。

这里断言的是格式与接线，不是"日志好不好看"。
"""
import io
import json
import logging
import os
import sys
import unittest
from unittest import mock

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import main as app_main  # noqa: E402
from app import observability  # noqa: E402


class JsonFormatterTests(unittest.TestCase):
    def _format(self, record: logging.LogRecord) -> dict:
        payload = observability.JsonFormatter().format(record)
        return json.loads(payload)  # 必须是合法 JSON，否则下游解析会全挂

    def test_required_fields(self):
        record = logging.LogRecord("demo", logging.INFO, __file__, 1, "生成任务 %s", ("abc",), None)
        payload = self._format(record)
        for key in ("ts", "level", "logger", "msg", "request_id"):
            self.assertIn(key, payload)
        self.assertEqual(payload["msg"], "生成任务 abc")
        self.assertEqual(payload["level"], "INFO")

    def test_request_id_comes_from_context(self):
        token = observability.request_id_var.set("rid-in-context")
        try:
            payload = self._format(logging.LogRecord("demo", logging.INFO, __file__, 1, "x", (), None))
        finally:
            observability.request_id_var.reset(token)
        self.assertEqual(payload["request_id"], "rid-in-context")

    def test_extra_fields_are_flattened(self):
        record = logging.LogRecord("demo", logging.INFO, __file__, 1, "x", (), None)
        record.request_id = "rid-1"
        record.fields = {"path": "/api/x", "status": 200, "duration_ms": 12}
        payload = self._format(record)
        self.assertEqual(payload["path"], "/api/x")
        self.assertEqual(payload["status"], 200)
        self.assertEqual(payload["request_id"], "rid-1")

    def test_exception_is_included(self):
        try:
            raise ValueError("boom")
        except ValueError:
            record = logging.LogRecord("demo", logging.ERROR, __file__, 1, "失败", (), sys.exc_info())
        payload = self._format(record)
        self.assertIn("ValueError: boom", payload["exc"])

    def test_text_formatter_is_human_readable(self):
        record = logging.LogRecord("demo", logging.INFO, __file__, 1, "hello %s", ("world",), None)
        line = observability.TextFormatter().format(record)
        self.assertIn("INFO", line)
        self.assertIn("hello world", line)


class LoggingConfigTests(unittest.TestCase):
    def tearDown(self):
        observability.setup_logging()

    def test_json_logs_default_only_in_production(self):
        with mock.patch.dict(os.environ, {"APP_ENV": "production"}, clear=False):
            os.environ.pop("LOG_FORMAT", None)
            self.assertTrue(observability.use_json_logs())
        with mock.patch.dict(os.environ, {"APP_ENV": "development"}, clear=False):
            os.environ.pop("LOG_FORMAT", None)
            self.assertFalse(observability.use_json_logs())

    def test_log_format_can_be_forced(self):
        with mock.patch.dict(os.environ, {"LOG_FORMAT": "json", "APP_ENV": "development"}, clear=False):
            self.assertTrue(observability.use_json_logs())
        with mock.patch.dict(os.environ, {"LOG_FORMAT": "text", "APP_ENV": "production"}, clear=False):
            self.assertFalse(observability.use_json_logs())

    def test_setup_logging_is_idempotent(self):
        """重复调用不能叠加 handler —— 叠加会让每条日志重复出现 N 次"""
        root = logging.getLogger()
        before = [h for h in root.handlers if getattr(h, "_app_structured", False)]
        observability.setup_logging()
        observability.setup_logging()
        after = [h for h in root.handlers if getattr(h, "_app_structured", False)]
        self.assertEqual(len(after), 1)
        self.assertEqual(len(before) in (0, 1), True)


class RequestIdMiddlewareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app_main.app)

    def test_response_carries_request_id(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.headers.get("X-Request-ID"))

    def test_incoming_request_id_is_reused(self):
        res = self.client.get("/api/health", headers={"X-Request-ID": "trace-from-gateway"})
        self.assertEqual(res.headers["X-Request-ID"], "trace-from-gateway")

    def test_overlong_incoming_id_is_truncated(self):
        res = self.client.get("/api/health", headers={"X-Request-ID": "x" * 200})
        self.assertLessEqual(len(res.headers["X-Request-ID"]), 64)

    def test_access_log_line_contains_request_id_and_duration(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(observability.JsonFormatter())
        logger = logging.getLogger("access")
        logger.addHandler(handler)
        previous_level = logger.level
        logger.setLevel(logging.INFO)
        try:
            self.client.get("/api/styles", headers={"X-Request-ID": "rid-access-log"})
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)

        lines = [ln for ln in stream.getvalue().splitlines() if ln.strip()]
        self.assertTrue(lines, "访问日志没有写出来")
        entry = json.loads(lines[-1])
        self.assertEqual(entry["request_id"], "rid-access-log")
        self.assertEqual(entry["path"], "/api/styles")
        self.assertEqual(entry["status"], 200)
        self.assertIn("duration_ms", entry)

    def test_health_check_is_not_logged_as_access(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(observability.JsonFormatter())
        logger = logging.getLogger("access")
        logger.addHandler(handler)
        previous_level = logger.level
        logger.setLevel(logging.INFO)
        try:
            self.client.get("/api/health")
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)
        self.assertEqual(stream.getvalue().strip(), "")

    def test_error_response_exposes_request_id(self):
        """500 也要把 request_id 回给用户：这是用户能提供的最有用的排查信息

        这里单独搭一个最小 app 挂上真实的中间件 + 真实异常处理器来触发 500，
        避免为了测试往生产 app 里塞一条"必然报错"的路由。
        """
        from fastapi import FastAPI

        app = FastAPI()
        app.middleware("http")(app_main.request_context)
        app.add_exception_handler(Exception, app_main.unhandled_exception_handler)

        @app.get("/boom")
        def boom():
            raise RuntimeError("模拟未捕获异常")

        client = TestClient(app, raise_server_exceptions=False)
        res = client.get("/boom", headers={"X-Request-ID": "rid-500"})
        self.assertEqual(res.status_code, 500)
        self.assertEqual(res.headers.get("X-Request-ID"), "rid-500")
        self.assertEqual(res.json()["request_id"], "rid-500")
        self.assertEqual(res.json()["detail"], "服务器内部错误，请查看后端日志")


if __name__ == "__main__":
    unittest.main()
