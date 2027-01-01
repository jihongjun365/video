"""写接口鉴权覆盖率的结构化护栏。

这个仓库的接口是靠"每个函数自己写 `Depends(get_current_user)`"来保护的，
没有集中式路由守卫。少写一行 `Depends(...)` 就是一个匿名可用的写接口，
而代码评审很难每次都能发现 —— 所以这里用**结构化断言**：遍历所有 `/api`
下的写方法路由，逐个检查依赖树里是否有 `get_current_user`。

新增接口如果忘了加鉴权，这条测试会直接变红，并打印出忘记的那个路由。
"""
import os
import sys
import unittest

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import main as app_main  # noqa: E402
from app.main import get_current_user  # noqa: E402  # 权限依赖定义在 main.py

# 允许匿名访问的写接口（必须有明确理由，评审时逐条核对）
PUBLIC_WRITE_ALLOWLIST = {
    "/api/auth/register",           # 注册本身不可能需要登录
    "/api/auth/login",              # 登录
    "/api/payment/alipay/notify",   # 支付宝异步回调，靠签名验签，不能要求用户会话
}

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _has_current_user_dependency(dependant) -> bool:
    """递归检查依赖树里是否出现 get_current_user（require_admin 之类会间接依赖它）"""
    stack = [dependant]
    while stack:
        node = stack.pop()
        if node.call is get_current_user:
            return True
        stack.extend(node.dependencies)
    return False


class ApiWriteAuthCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app_main.app)

    def test_every_api_write_route_requires_login(self):
        unprotected = []
        for route in app_main.app.routes:
            if not isinstance(route, APIRoute):
                continue
            methods = {m.upper() for m in route.methods}
            if not methods & WRITE_METHODS:
                continue
            if not route.path.startswith("/api"):
                continue
            if route.path in PUBLIC_WRITE_ALLOWLIST:
                continue
            if not _has_current_user_dependency(route.dependant):
                unprotected.append(f"{','.join(sorted(methods))} {route.path}")
        self.assertEqual(
            unprotected,
            [],
            "以下写接口没有登录校验，请在函数签名里加 `current_user: dict = Depends(get_current_user)`："
            + "；".join(unprotected),
        )

    def test_allowlist_entries_still_exist(self):
        """白名单不能变成"僵尸条目"：接口改名/删除后要同步清理，否则白名单会悄悄放行新接口"""
        existing = {
            route.path
            for route in app_main.app.routes
            if isinstance(route, APIRoute)
        }
        stale = {p for p in PUBLIC_WRITE_ALLOWLIST if p not in existing}
        self.assertEqual(stale, set(), f"白名单里的接口已不存在，请清理：{stale}")

    def test_extract_requires_login(self):
        """/api/extract 会让服务端出站抓第三方页面，匿名可用等于免费代理（曾漏鉴权）"""
        resp = self.client.post("/api/extract", json={"share_text": "https://v.douyin.com/xxxxx/"})
        self.assertIn(resp.status_code, (401, 403), f"匿名调用应被拒绝，实际 {resp.status_code}")


if __name__ == "__main__":
    unittest.main()
