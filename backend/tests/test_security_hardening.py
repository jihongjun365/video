"""
安全加固相关测试：安全响应头 / 2FA(TOTP) / RBAC 角色 / 并发配额规则 /
Redis 限速后端 / 用户删除自己的视频。
"""
import os
import sys
import time
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import auth, config, db, pipeline, quota_rules, rbac, security, totp  # noqa: E402
from app.main import app  # noqa: E402
from tests.admin_helper import CsrfTestClient, login_admin, _TOKEN_RE  # noqa: E402

PASSWORD = "test123456"
ADMIN_EMAIL = "hard-admin@example.com"
VIEWER_EMAIL = "hard-viewer@example.com"
OPS_EMAIL = "hard-ops@example.com"
USER_EMAIL = "hard-user@example.com"
OTHER_EMAIL = "hard-other@example.com"


def _user(email: str) -> dict:
    return db.get_user_by_email(email) or db.create_user(email, auth.hash_password(PASSWORD))


class HeaderTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_api_has_security_headers(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.headers["x-content-type-options"], "nosniff")
        self.assertEqual(resp.headers["x-frame-options"], "SAMEORIGIN")
        self.assertEqual(resp.headers["referrer-policy"], "no-referrer")
        self.assertIn("default-src 'none'", resp.headers["content-security-policy"])

    def test_admin_denies_framing(self):
        resp = self.client.get("/admin/login")
        self.assertEqual(resp.headers["x-frame-options"], "SAMEORIGIN")
        csp = resp.headers["content-security-policy"]
        self.assertIn("frame-ancestors 'self'", csp)
        self.assertIn("form-action 'self'", csp)

    def test_storage_response_also_has_headers(self):
        # 不存在/未签名也应带安全头（403 响应同样补头）
        resp = self.client.get("/storage/whatever.mp4")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.headers["x-content-type-options"], "nosniff")


class TotpTests(unittest.TestCase):
    # RFC 6238 附录 B 的标准向量：secret "12345678901234567890"
    SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"

    def test_matches_rfc_vector(self):
        self.assertEqual(totp.code_at(self.SECRET, timestamp=59), "287082")

    def test_verify_accepts_current_and_neighbor_step(self):
        now = time.time()
        self.assertTrue(totp.verify(self.SECRET, totp.code_at(self.SECRET, now)))
        self.assertTrue(totp.verify(self.SECRET, totp.code_at(self.SECRET, now - 30)))
        self.assertFalse(totp.verify(self.SECRET, totp.code_at(self.SECRET, now - 300)))

    def test_verify_rejects_garbage(self):
        for bad in ("", "abcdef", "12345", "1234567", None):
            self.assertFalse(totp.verify(self.SECRET, bad))

    def test_provisioning_uri(self):
        uri = totp.provisioning_uri(self.SECRET, "a@b.com")
        self.assertTrue(uri.startswith("otpauth://totp/"))
        self.assertIn(f"secret={self.SECRET}", uri)
        self.assertIn("period=30", uri)

    def test_generate_secret_is_base32(self):
        secret = totp.generate_secret()
        self.assertEqual(len(secret), 26)   # 16 字节 → 26 个 base32 字符
        self.assertTrue(all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in secret))

    # ---------- 登录流程 ----------

    def test_login_requires_code_once_enabled(self):
        user = _user(ADMIN_EMAIL)
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        secret = totp.generate_secret()
        totp.set_secret(ADMIN_EMAIL, secret)
        try:
            client = CsrfTestClient(app)
            token = client.fetch_csrf_token("/admin/login")
            # 只填密码：要求补充动态码
            resp = client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": PASSWORD,
                                                     "csrf": token}, follow_redirects=False)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("动态码", resp.text)
            # 填错动态码：拒绝
            resp = client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": PASSWORD,
                                                     "totp_code": "000000", "csrf": token},
                               follow_redirects=False)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("动态码不正确", resp.text)
            # 填对：进入后台
            resp = client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": PASSWORD,
                                                     "totp_code": totp.code_at(secret), "csrf": token},
                               follow_redirects=False)
            self.assertEqual(resp.status_code, 303)
        finally:
            totp.clear_secret(ADMIN_EMAIL)
            security.login_limiter.clear_all()
            self.assertTrue(user)

    def test_security_page_enrolls_2fa(self):
        _user(ADMIN_EMAIL)
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        client = CsrfTestClient(app)
        login_admin(client, ADMIN_EMAIL, PASSWORD)
        page = client.get("/admin/security")
        self.assertEqual(page.status_code, 200)
        self.assertIn("生成密钥并开始绑定", page.text)
        secret = totp.generate_secret()
        resp = client.post("/admin/security/enable",
                           data={"secret": secret, "code": totp.code_at(secret)},
                           follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(totp.get_secret(ADMIN_EMAIL), secret)
        totp.clear_secret(ADMIN_EMAIL)


class RbacTests(unittest.TestCase):
    def setUp(self):
        for email in (ADMIN_EMAIL, VIEWER_EMAIL, OPS_EMAIL):
            _user(email)
        self.env = patch.dict(os.environ, {
            "ADMIN_EMAILS": f"{ADMIN_EMAIL},{VIEWER_EMAIL},{OPS_EMAIL}",
            "ADMIN_ROLES": f"{ADMIN_EMAIL}:owner,{VIEWER_EMAIL}:viewer,{OPS_EMAIL}:ops",
        }, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        for key in list(db.get_settings("credit.")):
            db.delete_setting(key)

    def test_role_parsing_defaults_to_owner(self):
        self.assertEqual(rbac.role_of(ADMIN_EMAIL), "owner")
        self.assertEqual(rbac.role_of(VIEWER_EMAIL), "viewer")
        self.assertEqual(rbac.role_of("someone-else@example.com"), "owner")

    def test_viewer_cannot_write(self):
        client = CsrfTestClient(app)
        login_admin(client, VIEWER_EMAIL, PASSWORD)
        page = client.get("/admin/credits")
        self.assertEqual(page.status_code, 200)          # 只读可以看
        resp = client.post("/admin/credits/default", data={"cost": "7"}, follow_redirects=False)
        self.assertEqual(resp.status_code, 403)
        self.assertIn("权限不足", resp.text)
        self.assertIsNone(db.get_settings("credit.").get("credit.default"))

    def test_ops_can_save_rules_but_cannot_refund(self):
        client = CsrfTestClient(app)
        login_admin(client, OPS_EMAIL, PASSWORD)
        ok = client.post("/admin/credits/default", data={"cost": "7"}, follow_redirects=False)
        self.assertEqual(ok.status_code, 303)
        order = db.create_order
        target = _user(USER_EMAIL)
        order_id = uuid.uuid4().hex[:12]
        db.create_order(order_id, target["id"], "starter", 990, 10, "mock")
        db.mark_order_paid(order_id)
        denied = client.post(f"/admin/orders/{order_id}/refund", follow_redirects=False)
        self.assertEqual(denied.status_code, 403)

    def test_owner_can_refund(self):
        client = CsrfTestClient(app)
        login_admin(client, ADMIN_EMAIL, PASSWORD)
        target = _user(USER_EMAIL)
        order_id = uuid.uuid4().hex[:12]
        db.create_order(order_id, target["id"], "starter", 990, 10, "mock")
        db.mark_order_paid(order_id)
        resp = client.post(f"/admin/orders/{order_id}/refund", follow_redirects=False)
        self.assertEqual(resp.status_code, 303)


class RedisLimiterTests(unittest.TestCase):
    class FakeRedis:
        """够用的假 Redis：只实现限速用到的几个命令"""

        def __init__(self):
            self.data: dict[str, int] = {}
            self.ttls: dict[str, int] = {}

        def ping(self):
            return True

        def incr(self, key):
            self.data[key] = self.data.get(key, 0) + 1
            return self.data[key]

        def expire(self, key, ttl):
            self.ttls[key] = ttl
            return True

        def set(self, key, value, ex=None):
            self.data[key] = int(value)
            if ex:
                self.ttls[key] = ex
            return True

        def get(self, key):
            return self.data.get(key)

        def delete(self, key):
            self.data.pop(key, None)
            self.ttls.pop(key, None)

        def ttl(self, key):
            return self.ttls.get(key, -2)

    def setUp(self):
        self.fake = self.FakeRedis()
        self.limiter = security.AttemptLimiter(
            max_attempts=3, window_seconds=60, lockout_seconds=120,
            backend=security.RedisBackend(self.fake), namespace="test",
        )

    def test_locks_after_threshold(self):
        self.assertEqual(self.limiter.backend_name, "redis")
        self.assertEqual(self.limiter.record_failure("k"), 0)
        self.assertEqual(self.limiter.record_failure("k"), 0)
        self.assertEqual(self.limiter.record_failure("k"), 120)
        self.assertEqual(self.limiter.retry_after("k"), 120)

    def test_reset_clears_both_keys(self):
        for _ in range(3):
            self.limiter.record_failure("k")
        self.limiter.reset("k")
        self.assertEqual(self.limiter.retry_after("k"), 0)
        self.assertEqual(self.fake.data, {})

    def test_redis_failure_degrades_gracefully(self):
        class Broken:
            def __getattr__(self, name):
                raise RuntimeError("redis down")

        limiter = security.AttemptLimiter(3, 60, 120,
                                          backend=security.RedisBackend(Broken()),
                                          namespace="broken")
        self.assertEqual(limiter.record_failure("k"), 0)   # 不抛异常、不误判
        self.assertEqual(limiter.retry_after("k"), 0)


class QuotaRuleTests(unittest.TestCase):
    def setUp(self):
        for key in list(db.get_settings("quota.")):
            db.delete_setting(key)
        self.user = _user(USER_EMAIL)
        self.other = _user(OTHER_EMAIL)
        db.admin_set_credits(self.user["id"], 200)

    def tearDown(self):
        for key in list(db.get_settings("quota.")):
            db.delete_setting(key)

    def test_priority_user_over_package_over_default(self):
        quota_rules.set_default(5)
        quota_rules.set_package_quota("pro", 20)
        self.assertEqual(quota_rules.quota_for(self.user["id"]), {"limit": 5, "source": "default"})

        order_id = uuid.uuid4().hex[:12]
        db.create_order(order_id, self.user["id"], "pro", 9900, 100, "mock")
        db.mark_order_paid(order_id)
        self.assertEqual(quota_rules.quota_for(self.user["id"]), {"limit": 20, "source": "package:pro"})

        quota_rules.set_user_quota(self.user["id"], 50)
        self.assertEqual(quota_rules.quota_for(self.user["id"]), {"limit": 50, "source": "user"})

    def test_clamp_range(self):
        rules = quota_rules.set_default(0)
        self.assertEqual(rules["default"], 1)
        rules = quota_rules.set_default(9999)
        self.assertEqual(rules["default"], 200)

    def test_generate_uses_resolved_quota(self):
        os.environ["APP_ENV"] = "development"
        quota_rules.set_user_quota(self.user["id"], 2)
        ids = []
        for _ in range(2):
            task_id = uuid.uuid4().hex[:12]
            db.create_task_state(task_id)
            db.record_generation_task(task_id, self.user["id"], "占位", "big_text_flash", credits_used=0)
            db.update_task_state(task_id, status="running")
            ids.append(task_id)
        headers = {"Authorization": f"Bearer {auth.create_token(self.user['id'], USER_EMAIL)}"}
        client = TestClient(app)
        with patch.object(db, "active_task_count", return_value=0):
            resp = client.post("/api/generate", json={"text": "配额测试", "style_id": "big_text_flash"},
                               headers=headers)
        self.assertEqual(resp.status_code, 429)
        self.assertIn("上限（2 条", resp.json()["detail"])
        for task_id in ids:
            db.update_task_state(task_id, status="failed", error="测试清理")

    def test_admin_quota_page_and_save(self):
        _user(ADMIN_EMAIL)
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        client = CsrfTestClient(app)
        login_admin(client, ADMIN_EMAIL, PASSWORD)
        page = client.get("/admin/quota")
        self.assertEqual(page.status_code, 200)
        self.assertIn("按套餐配额", page.text)
        self.assertIn("pkg_pro", page.text)       # 套餐列表来自 payment.CREDIT_PACKAGES
        resp = client.post("/admin/quota/default", data={"limit": "12"}, follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(quota_rules.get_rules()["default"], 12)
        resp = client.post("/admin/quota/user", data={"email": USER_EMAIL, "limit": "30"},
                           follow_redirects=False)
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(quota_rules.quota_for(self.user["id"])["limit"], 30)

    def test_api_status_exposes_quota_rules(self):
        quota_rules.set_default(8)
        status = TestClient(app).get("/api/system/status").json()
        self.assertEqual(status["quota_rules"]["default"], 8)


class UserDeleteVideoTests(unittest.TestCase):
    def setUp(self):
        self.user = _user(USER_EMAIL)
        self.other = _user(OTHER_EMAIL)
        self.headers = {"Authorization": f"Bearer {auth.create_token(self.user['id'], USER_EMAIL)}"}
        self.other_headers = {"Authorization": f"Bearer {auth.create_token(self.other['id'], OTHER_EMAIL)}"}
        self.client = TestClient(app)

    def _done_task(self, owner_id: str) -> tuple[str, str]:
        task_id = uuid.uuid4().hex[:12]
        db.create_task_state(task_id)
        db.record_generation_task(task_id, owner_id, "要删掉的视频", "big_text_flash")
        task_dir = os.path.join(pipeline.STORAGE_DIR, task_id)
        os.makedirs(task_dir, exist_ok=True)
        video_path = os.path.join(task_dir, "output.mp4")
        with open(video_path, "wb") as f:
            f.write(b"bytes")
        db.update_task_state(task_id, status="done", video_path=video_path)
        return task_id, video_path

    def test_owner_can_delete_video_and_record(self):
        task_id, video_path = self._done_task(self.user["id"])
        resp = self.client.delete(f"/api/tasks/{task_id}", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["deleted"])
        self.assertFalse(os.path.exists(video_path))
        self.assertFalse(os.path.exists(os.path.dirname(video_path)))
        self.assertIsNone(db.get_generation_task(task_id))
        self.assertIsNone(db.get_task_state(task_id))

    def test_cannot_delete_others_video(self):
        task_id, video_path = self._done_task(self.user["id"])
        resp = self.client.delete(f"/api/tasks/{task_id}", headers=self.other_headers)
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(os.path.exists(video_path))
        db.update_task_state(task_id, status="failed", error="测试清理")

    def test_cannot_delete_running_task(self):
        task_id, video_path = self._done_task(self.user["id"])
        db.update_task_state(task_id, status="running")
        resp = self.client.delete(f"/api/tasks/{task_id}", headers=self.headers)
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(os.path.exists(video_path))
        db.update_task_state(task_id, status="failed", error="测试清理")

    def test_requires_login(self):
        task_id, _ = self._done_task(self.user["id"])
        resp = self.client.delete(f"/api/tasks/{task_id}")
        self.assertEqual(resp.status_code, 401)
        db.update_task_state(task_id, status="failed", error="测试清理")


if __name__ == "__main__":
    unittest.main()
