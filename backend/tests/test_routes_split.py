"""main.py 拆分（第 15 轮）后的护栏：路由表、相对导入、真调用冒烟。

`app/main.py` 原来是 1143 行的单文件，所有路由都挂在里面；第 15 轮把它机械拆成
`app/routers/*.py`（按产品域）+ `app/deps.py`（权限依赖），main.py 只留应用装配。

拆分是机械动作，机械动作也会出错。真实踩到的坑：路由函数体里原有的
`from . import talking_head_service` 在 main.py 里指的是 `app.*`，搬到
`app/routers/` 之后 `from .` 变成了 `app.routers.*` —— 一调用就 ImportError。
全量 300 个测试没发现（这些端点没有被逐个调用），是 curl 冒烟发现的。
所以这里补三条护栏：
1. 路由表快照（方法 + 路径 + 函数名）：多一条、少一条、改名都变红；
2. 相对导入健全性：routers 包里任何 `from . import x` 都必须真实存在；
3. 零参/低参接口真调一次：保证路由函数体能跑，而不只是"导入得动"。
"""
import ast
import importlib
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app import main as app_main  # noqa: E402

ROUTERS_DIR = os.path.join(BACKEND_DIR, "app", "routers")

# 拆分前后逐条比对过的路由快照（拆分时 39 条；第 16 轮动态定价新增 /api/pricing/quote → 40 条）。改动接口时请同步更新这里——
# 这条断言的作用不是"锁死 API"，而是让任何意外增删都在评审里显形。
EXPECTED_ROUTES = [
    ("DELETE", "/api/talking_head/source/{source_id}", "talking_head_delete_source"),
    ("DELETE", "/api/tasks/{task_id}", "delete_task"),
    ("GET", "/api/admin/stats", "get_admin_stats"),
    ("GET", "/api/auth/me", "me"),
    ("GET", "/api/bootstrap", "bootstrap"),
    ("GET", "/api/creation_modes", "get_creation_modes"),
    ("GET", "/api/health", "health"),
    ("GET", "/api/history", "get_history"),
    ("GET", "/api/packages", "get_packages"),
    ("GET", "/api/queue/status", "queue_status"),
    ("GET", "/api/redeem/rules", "get_redeem_rules"),
    ("GET", "/api/styles", "get_styles"),
    ("GET", "/api/system/status", "get_system_status"),
    ("GET", "/api/talking_head/capabilities", "talking_head_capabilities"),
    ("GET", "/api/tasks/{task_id}", "get_task"),
    ("GET", "/api/tasks/{task_id}/subtitles", "get_task_subtitles"),
    ("GET", "/api/templates", "get_templates"),
    ("GET", "/api/tts/status", "get_tts_status"),
    ("GET", "/api/usage", "get_usage"),
    ("GET", "/api/video_skills", "get_video_skills"),
    ("GET", "/api/voices", "get_voices"),
    ("POST", "/api/auth/login", "login"),
    ("POST", "/api/auth/register", "register"),
    ("POST", "/api/expand_skill", "expand_skill"),
    ("POST", "/api/extract", "extract_video"),
    ("POST", "/api/generate", "generate"),
    ("POST", "/api/generate/batch", "generate_batch"),
    ("POST", "/api/orders", "create_order"),
    ("POST", "/api/orders/{order_id}/mock_pay", "mock_pay_order"),
    ("POST", "/api/payment/alipay/notify", "alipay_notify"),
    ("POST", "/api/pricing/quote", "price_quote"),
    ("POST", "/api/redeem", "redeem"),
    ("POST", "/api/scripts/generate", "generate_scripts"),
    ("POST", "/api/scripts/import", "import_scripts"),
    ("POST", "/api/talking_head/plan", "talking_head_plan"),
    ("POST", "/api/talking_head/render", "talking_head_render"),
    ("POST", "/api/talking_head/upload", "talking_head_upload"),
    ("POST", "/api/tts/test", "test_tts"),
    ("POST", "/api/upload_portrait", "upload_portrait"),
    ("POST", "/api/upload_scene_media", "upload_scene_media"),
]

# 匿名可用的零参 GET：不碰额度、不写库、不联网，可以随便调
PUBLIC_PROBES = [
    "/api/health",
    "/api/styles",
    "/api/templates",
    "/api/voices",
    "/api/packages",
    "/api/creation_modes",
    "/api/video_skills",
    "/api/redeem/rules",
    "/api/queue/status",
    "/api/system/status",
]


class RouteTableTests(unittest.TestCase):
    def test_route_table_matches_snapshot(self):
        actual = sorted(
            (sorted(r.methods)[0], r.path, r.name)
            for r in app_main.app.routes
            if isinstance(r, APIRoute) and r.path.startswith("/api")
        )
        self.assertEqual(
            actual,
            sorted(EXPECTED_ROUTES),
            "路由表与拆分前的快照不一致：新增/删除/改名都请同步 EXPECTED_ROUTES，"
            "并确认不是拆分过程中丢了路由。",
        )

    def test_route_count(self):
        count = sum(
            1 for r in app_main.app.routes
            if isinstance(r, APIRoute) and r.path.startswith("/api")
        )
        self.assertEqual(count, 40)

    def test_routes_live_in_expected_modules(self):
        """路由只允许出现在 main.py 或 app/routers/*（回归：别再往 main.py 里加路由）"""
        offenders = []
        for route in app_main.app.routes:
            if not isinstance(route, APIRoute):
                continue
            if not route.path.startswith("/api"):
                continue    # 其它测试可能临时注入探针路由，见 test_p0_p1_p2 的 /_test_500
            module = getattr(route.endpoint, "__module__", "")
            if module != "app.main" and not module.startswith("app.routers."):
                offenders.append(f"{route.path} -> {module}")
        self.assertEqual(offenders, [], "路由定义出现在了意外的模块里：" + "；".join(offenders))


class RelativeImportTests(unittest.TestCase):
    """`from . import x` 在 app/routers/ 里必须是 app.routers.x，`.. `才是 app.x"""

    @staticmethod
    def _import(dotted):
        """按点号导入模块；不存在返回 None（find_spec 在父级不是包时会抛异常）"""
        try:
            return importlib.import_module(dotted)
        except ModuleNotFoundError:
            return None

    def _router_modules(self):
        for name in sorted(os.listdir(ROUTERS_DIR)):
            if name.endswith(".py"):
                yield os.path.join(ROUTERS_DIR, name)

    def test_relative_imports_resolve(self):
        broken = []
        for path in self._router_modules():
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or not node.level:
                    continue
                # level 1 = 当前包(.=app.routers)，level 2 = 上一级(.=app)
                package = "app.routers" if node.level == 1 else "app"
                dotted = package if node.module is None else f"{package}.{node.module}"
                module = self._import(dotted)
                if module is None:
                    broken.append(f"{os.path.basename(path)}: from {'.' * node.level}{node.module or ''} -> {dotted} 不存在")
                    continue
                if node.module is None:
                    # `from . import x` 里的 x 可以是子模块也可以是包内属性
                    for alias in node.names:
                        if self._import(f"{dotted}.{alias.name}") is None and not hasattr(module, alias.name):
                            broken.append(
                                f"{os.path.basename(path)}: from . import {alias.name} -> {dotted}.{alias.name} 不存在"
                            )
        self.assertEqual(broken, [], "下列相对导入解析不到（拆分时层级没改对）：\n" + "\n".join(broken))


class RouteSmokeTests(unittest.TestCase):
    """真调一次：只导入得动不代表能跑（函数体内的相对导入是运行时才报错的）"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db_patch = mock.patch.object(db, "DB_PATH", os.path.join(cls.tmp, "test.db"))
        cls.db_patch.start()
        db.init_db()
        cls.client = TestClient(app_main.app)

    @classmethod
    def tearDownClass(cls):
        cls.db_patch.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _login(cls):
        email = "router-split@test.com"
        r = cls.client.post("/api/auth/register", json={"email": email, "password": "123456"})
        if r.status_code not in (200, 201):
            r = cls.client.post("/api/auth/login", json={"email": email, "password": "123456"})
        token = r.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_public_get_endpoints_respond(self):
        failures = []
        for path in PUBLIC_PROBES:
            resp = self.client.get(path)
            if resp.status_code != 200:
                failures.append(f"{path} -> {resp.status_code} {resp.text[:120]}")
        self.assertEqual(failures, [], "以下接口没返回 200（可能是拆分后导入/依赖断了）：\n" + "\n".join(failures))

    def test_authenticated_get_endpoints_respond(self):
        headers = self._login()
        failures = []
        for path in ("/api/auth/me", "/api/bootstrap", "/api/usage", "/api/history",
                     "/api/talking_head/capabilities"):
            resp = self.client.get(path, headers=headers)
            if resp.status_code != 200:
                failures.append(f"{path} -> {resp.status_code} {resp.text[:120]}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_talking_head_plan_route_runs(self):
        """/api/talking_head/plan 的函数体里有 `from .. import talking_head`（第 15 轮的坑点）"""
        headers = self._login()
        resp = self.client.post("/api/talking_head/plan", headers=headers, json={"source_id": "nope"})
        self.assertEqual(resp.status_code, 404, f"源素材不存在应返回 404，实际 {resp.status_code} {resp.text[:200]}")

    def test_admin_route_still_requires_admin(self):
        headers = self._login()
        resp = self.client.get("/api/admin/stats", headers=headers)
        self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
