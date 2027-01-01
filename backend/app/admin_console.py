"""
兼容入口 —— 运营管理端的实现已按页面拆到 `app/admin/` 包（第 17 轮）。

保留这个模块是为了不打断既有导入（`app/main.py` 的 `admin_console.mount(app)`、
测试里的 `admin_console.COOKIE_NAME` / `admin_console.e`）。新代码请直接
`from app.admin import ...`。
"""
from .admin import COOKIE_NAME, PAGE_SIZE, admin_app, e, mount  # noqa: F401

__all__ = ["COOKIE_NAME", "PAGE_SIZE", "admin_app", "e", "mount"]
