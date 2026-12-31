"""
运营管理端验证：登录鉴权、非白名单拒绝、写操作必须登录、XSS 转义、兑换码生成。
"""
import os
import sys
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.admin_helper import CsrfTestClient, login_admin

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import admin_console, auth, db  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_EMAIL = "admin-console-test@example.com"
NORMAL_EMAIL = "normal-user-test@example.com"
PASSWORD = "test123456"


class AdminConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        for email in (ADMIN_EMAIL, NORMAL_EMAIL):
            if not db.get_user_by_email(email):
                db.create_user(email, auth.hash_password(PASSWORD))

    def setUp(self):
        self.client = CsrfTestClient(app)
        self.env = patch.dict(os.environ, {"ADMIN_EMAILS": ADMIN_EMAIL}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _login(self, email=ADMIN_EMAIL, password=PASSWORD):
        return self.client.post(
            "/admin/login", data={"email": email, "password": password}, follow_redirects=False
        )

    def test_login_page_renders(self):
        res = self.client.get("/admin/login")
        self.assertEqual(res.status_code, 200)
        self.assertIn("运营管理端", res.text)
        self.assertIn("text/html", res.headers["content-type"])

    def test_unauthenticated_visitors_are_redirected(self):
        for path in ("/admin/dashboard", "/admin/users", "/admin/orders", "/admin/tasks", "/admin/redeem", "/admin/system"):
            res = self.client.get(path, follow_redirects=False)
            self.assertEqual(res.status_code, 303, path)
            self.assertEqual(res.headers["location"], "/admin/login")

    def test_non_whitelisted_account_cannot_log_in(self):
        res = self._login(NORMAL_EMAIL)
        self.assertEqual(res.status_code, 200)
        self.assertIn("不是管理员", res.text)
        self.assertNotIn(admin_console.COOKIE_NAME, res.cookies)

    def test_wrong_password_rejected(self):
        res = self._login(ADMIN_EMAIL, "wrong-password")
        self.assertEqual(res.status_code, 200)
        self.assertIn("邮箱或密码不正确", res.text)

    def test_admin_login_sets_httponly_cookie_and_opens_dashboard(self):
        res = self._login()
        self.assertEqual(res.status_code, 303)
        self.assertEqual(res.headers["location"], "/admin/dashboard")
        cookie_header = res.headers.get("set-cookie", "")
        self.assertIn(admin_console.COOKIE_NAME, cookie_header)
        self.assertIn("HttpOnly", cookie_header)
        self.assertIn("SameSite=lax", cookie_header)

        dashboard = self.client.get("/admin/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("概览", dashboard.text)
        self.assertIn("注册用户", dashboard.text)

    def test_all_pages_render_for_admin(self):
        self._login()
        for path, marker in (
            ("/admin/users", "用户"),
            ("/admin/orders", "订单"),
            ("/admin/tasks", "生成任务"),
            ("/admin/redeem", "兑换码"),
            ("/admin/system", "系统状态"),
        ):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            self.assertIn(marker, res.text)

    def test_credit_adjustment_requires_login(self):
        user = db.get_user_by_email(NORMAL_EMAIL)
        before = user["credits"]
        res = self.client.post(
            f"/admin/users/{user['id']}/credits", data={"delta": "99"}, follow_redirects=False
        )
        self.assertEqual(res.status_code, 303)
        self.assertEqual(res.headers["location"], "/admin/login")
        self.assertEqual(db.get_user_by_email(NORMAL_EMAIL)["credits"], before)

    def test_credit_adjustment_works_and_never_goes_negative(self):
        self._login()
        user = db.get_user_by_email(NORMAL_EMAIL)
        self.client.post(f"/admin/users/{user['id']}/credits", data={"delta": "20"}, follow_redirects=False)
        self.assertEqual(db.get_user_by_email(NORMAL_EMAIL)["credits"], user["credits"] + 20)
        self.client.post(f"/admin/users/{user['id']}/credits", data={"delta": "-99999"}, follow_redirects=False)
        self.assertGreaterEqual(db.get_user_by_email(NORMAL_EMAIL)["credits"], 0)

    def test_redeem_code_generation(self):
        self._login()
        res = self.client.post(
            "/admin/redeem",
            data={"credits": "30", "count": "2", "max_uses": "1", "prefix": "t"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        location = res.headers["location"]
        self.assertIn("/admin/redeem?created=", location)
        codes = location.split("created=")[1].split(",")
        self.assertEqual(len(codes), 2)
        for code in codes:
            self.assertTrue(code.startswith("T"), code)

    def test_redeem_requires_login(self):
        res = self.client.post(
            "/admin/redeem", data={"credits": "1", "count": "1"}, follow_redirects=False
        )
        self.assertEqual(res.headers["location"], "/admin/login")

    def test_html_escaping_blocks_injected_markup(self):
        self.assertEqual(admin_console.e("<script>alert(1)</script>"),
                         "&lt;script&gt;alert(1)&lt;/script&gt;")

    def test_logout_clears_cookie(self):
        self._login()
        res = self.client.post("/admin/logout", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(res.headers["location"], "/admin/login")
        self.assertEqual(self.client.get("/admin/dashboard", follow_redirects=False).status_code, 303)

    def test_forged_cookie_is_rejected(self):
        self.client.cookies.set(admin_console.COOKIE_NAME, "forged.token")
        self.assertEqual(self.client.get("/admin/dashboard", follow_redirects=False).status_code, 303)

    def test_token_of_non_admin_email_is_rejected(self):
        token = auth.create_token(uuid.uuid4().hex, NORMAL_EMAIL)
        self.client.cookies.set(admin_console.COOKIE_NAME, token)
        self.assertEqual(self.client.get("/admin/dashboard", follow_redirects=False).status_code, 303)


if __name__ == "__main__":
    unittest.main()
