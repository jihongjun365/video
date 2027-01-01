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

ROUTERS_DIR = os.path.join(BACKEND_DIR, "app", "routers")   # 历史遗留：早期只检查 routers，现在扫全部子包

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


# 管理端（/admin）的路由快照：第 17 轮把 admin_console.py（1643 行）拆成 app/admin/ 包，
# 拆分前后 47 条路由逐条比对一致。改后台功能时请同步这里。
ADMIN_ROUTES = [
    ("GET", "/", "index"),
    ("GET", "/channels", "channels_page"),
    ("GET", "/credits", "credits_page"),
    ("GET", "/dashboard", "dashboard"),
    ("GET", "/dialog", "dialog_page"),
    ("GET", "/export/channels.csv", "export_channels"),
    ("GET", "/export/codes.csv", "export_codes"),
    ("GET", "/export/orders.csv", "export_orders"),
    ("GET", "/export/tasks.csv", "export_tasks"),
    ("GET", "/export/users.csv", "export_users"),
    ("GET", "/login", "login_form"),
    ("GET", "/orders", "orders_page"),
    ("GET", "/pricing", "pricing_page"),
    ("GET", "/quota", "quota_page"),
    ("GET", "/redeem", "redeem_page"),
    ("GET", "/security", "security_page"),
    ("GET", "/system", "system_page"),
    ("GET", "/tasks", "tasks_page"),
    ("GET", "/users", "users_page"),
    ("POST", "/credits/default", "save_default_cost"),
    ("POST", "/credits/mode", "save_mode_cost"),
    ("POST", "/credits/mode/clear", "clear_mode_cost"),
    ("POST", "/credits/style", "save_style_cost"),
    ("POST", "/credits/style/clear", "clear_style_cost"),
    ("POST", "/dialog", "save_dialog_rules"),
    ("POST", "/login", "login_submit"),
    ("POST", "/logout", "logout"),
    ("POST", "/orders/{order_id}/mark-paid", "mark_paid_order"),
    ("POST", "/orders/{order_id}/refund", "refund_order"),
    ("POST", "/pricing/mode", "save_pricing_mode"),
    ("POST", "/pricing/save", "save_prices"),
    ("POST", "/quota/default", "save_quota_default"),
    ("POST", "/quota/package", "save_quota_package"),
    ("POST", "/quota/package/clear", "clear_quota_package"),
    ("POST", "/quota/user", "save_quota_user"),
    ("POST", "/quota/user/clear", "clear_quota_user"),
    ("POST", "/redeem", "create_redeem"),
    ("POST", "/redeem/rules", "save_redeem_rules"),
    ("POST", "/security/disable", "disable_2fa"),
    ("POST", "/security/enable", "enable_2fa"),
    ("POST", "/system/expire-media", "expire_media_now"),
    ("POST", "/system/reap-tasks", "reap_tasks"),
    ("POST", "/tasks/{task_id}/delete", "delete_task"),
    ("POST", "/tasks/{task_id}/rerun", "rerun_task"),
    ("POST", "/users/{user_id}/ban", "ban_user"),
    ("POST", "/users/{user_id}/credits", "adjust_credits"),
    ("POST", "/users/{user_id}/credits/set", "set_user_credits"),
    ("POST", "/users/{user_id}/unban", "unban_user"),
]


class AdminRouteTableTests(unittest.TestCase):
    """管理端拆分后的护栏：路由快照 + 模块归属 + 页面真渲染"""

    def test_admin_route_table_matches_snapshot(self):
        from app.admin import admin_app

        actual = sorted(
            (sorted(r.methods)[0], r.path, r.name)
            for r in admin_app.routes
            if isinstance(r, APIRoute)
        )
        self.assertEqual(actual, sorted(ADMIN_ROUTES), "管理端路由表与拆分前快照不一致")

    def test_admin_route_count(self):
        from app.admin import admin_app

        self.assertEqual(sum(1 for r in admin_app.routes if isinstance(r, APIRoute)), 48)

    def test_admin_routes_live_in_admin_package(self):
        """路由定义只能出现在 app/admin/*，别再往单个大文件里堆"""
        from app.admin import admin_app

        offenders = []
        for route in admin_app.routes:
            if not isinstance(route, APIRoute):
                continue
            module = getattr(route.endpoint, "__module__", "")
            if not module.startswith("app.admin."):
                offenders.append(f"{route.path} -> {module}")
        self.assertEqual(offenders, [], "管理端路由定义出现在了意外的模块里：" + "；".join(offenders))

    def test_login_page_renders(self):
        """拆完至少整页能渲染出来（CSRF 注入、CSS、导航都在 _page 里）"""
        from app.admin import admin_app

        client = TestClient(admin_app)
        res = client.get("/login")
        self.assertEqual(res.status_code, 200)
        self.assertIn("运营管理端", res.text)
        self.assertIn('name="csrf"', res.text)

    def test_legacy_module_still_exports(self):
        """兼容外壳：老代码 from app import admin_console 仍可用"""
        from app import admin_console
        from app.admin import admin_app

        self.assertIs(admin_console.admin_app, admin_app)
        self.assertTrue(admin_console.COOKIE_NAME)
        self.assertEqual(admin_console.e("<b>"), "&lt;b&gt;")


class DbPackageTests(unittest.TestCase):
    """
    数据层拆包（第 18 轮：app/db.py 1005 行 → app/db/ 目录）后的护栏。

    最关键的一条是"patch 还能不能被吃到"：全仓库有 20+ 处
    `patch.object(db, "DB_PATH" | "active_task_count" | ...)`，只要包没有再导出这些名字，
    patch 会静静地作用在一个没人用的对象上 —— 测试全绿，实际上全在写开发库。
    """

    def test_public_names_are_reexported(self):
        from app import db

        for name in ("DB_PATH", "DEFAULT_FREE_CREDITS", "get_conn", "init_db", "create_user",
                     "active_task_count", "claim_next_task", "admin_stats", "redeem_code",
                     "get_settings", "log_admin_action"):
            self.assertTrue(hasattr(db, name), f"app.db 少了 {name}")
        self.assertTrue(callable(db.get_conn))
        self.assertTrue(db.__file__.endswith(os.path.join("app", "db", "__init__.py")))

    def test_init_module_declares_no_logic(self):
        """包的 __init__ 只做常量 + 再导出，不该再长出函数来"""
        app_db = os.path.join(BACKEND_DIR, "app", "db")
        with open(os.path.join(app_db, "__init__.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        funcs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
        self.assertEqual(funcs, [], f"app/db/__init__.py 里出现了函数定义：{funcs}")
        self.assertLess(len(open(os.path.join(app_db, "__init__.py"), encoding="utf-8").readlines()), 200)

    def test_db_path_patch_redirects_connections(self):
        """patch.object(db, "DB_PATH") 必须真的换库（否则测试会写脏开发库）"""
        from app import db

        tmpdir = tempfile.mkdtemp(prefix="db-patch-")
        original = db.DB_PATH
        try:
            with mock.patch.object(db, "DB_PATH", os.path.join(tmpdir, "patch.db")):
                db.init_db()
                db.create_user("patch-check@example.com", "x$y")
                with db.get_conn() as conn:
                    got = conn.execute("SELECT email FROM users").fetchall()
                self.assertEqual([r["email"] for r in got], ["patch-check@example.com"])
                self.assertTrue(os.path.exists(os.path.join(tmpdir, "patch.db")))
        finally:
            db.DB_PATH = original

    def test_function_patch_is_honored(self):
        from app import db

        with mock.patch.object(db, "active_task_count", return_value=4242):
            self.assertEqual(db.active_task_count(), 4242)


class RelativeImportTests(unittest.TestCase):
    """
    `from . import x` 在子包里必须是「本包.x」，跨到 app.* 得写 `..`。

    这条护栏是有血泪的：
    - 第 15 轮拆 main.py → app/routers/ 时，函数体里的 `from . import talking_head_service`
      就从 app.* 变成了 app.routers.*，一调用就 ImportError，300 个测试全绿没发现；
    - 第 17 轮拆 admin_console.py → app/admin/ 时同一条坑又踩了一次（`from . import pipeline`、
      `from .payment import CREDIT_PACKAGES`），这次是管理端「重跑」500 + 配额页套餐列表空着。
    所以这里扫 **app/ 下所有子包**，不只有 routers。
    """

    @staticmethod
    def _import(dotted):
        """按点号导入模块；不存在返回 None（find_spec 在父级不是包时会抛异常）"""
        try:
            return importlib.import_module(dotted)
        except ModuleNotFoundError:
            return None

    def _package_files(self):
        """app/ 下每个子包里的 .py 文件（routers/、admin/、以及以后新增的）"""
        app_dir = os.path.join(BACKEND_DIR, "app")
        for name in sorted(os.listdir(app_dir)):
            sub = os.path.join(app_dir, name)
            if not os.path.isdir(sub) or not os.path.exists(os.path.join(sub, "__init__.py")):
                continue
            for fname in sorted(os.listdir(sub)):
                if fname.endswith(".py"):
                    yield name, os.path.join(sub, fname)

    def test_relative_imports_resolve(self):
        broken = []
        for pkg, path in self._package_files():
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or not node.level:
                    continue
                # level 1 = 当前包(.=app.<pkg>)，level 2 = 上一级(.=app)
                package = f"app.{pkg}" if node.level == 1 else "app"
                dotted = package if node.module is None else f"{package}.{node.module}"
                module = self._import(dotted)
                if module is None:
                    broken.append(f"{pkg}/{os.path.basename(path)}: from {'.' * node.level}{node.module or ''} -> {dotted} 不存在")
                    continue
                if node.module is None:
                    # `from . import x` 里的 x 可以是子模块也可以是包内属性
                    for alias in node.names:
                        if self._import(f"{dotted}.{alias.name}") is None and not hasattr(module, alias.name):
                            broken.append(
                                f"{pkg}/{os.path.basename(path)}: from . import {alias.name} -> {dotted}.{alias.name} 不存在"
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
