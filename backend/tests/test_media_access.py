"""
成片文件访问控制测试。

修复的两个问题：
1. `GET /api/tasks/{task_id}` 之前**完全不需要登录**，任何人拿到任务 ID 就能读状态和成片地址；
2. `/storage/*` 是裸静态目录，拿到 URL 就能下载别人的视频（可能有客户人像/业务信息）。
"""
import os
import sys
import time
import unittest
import uuid

from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import auth, db, media_auth, pipeline  # noqa: E402
from app.main import app  # noqa: E402

PASSWORD = "test123456"
OWNER_EMAIL = "media-owner@example.com"
OTHER_EMAIL = "media-other@example.com"
ADMIN_EMAIL = "media-admin@example.com"


def _user(email: str) -> dict:
    return db.get_user_by_email(email) or db.create_user(email, auth.hash_password(PASSWORD))


class MediaAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.owner = _user(OWNER_EMAIL)
        cls.other = _user(OTHER_EMAIL)
        cls.admin = _user(ADMIN_EMAIL)
        cls.task_id = uuid.uuid4().hex[:12]
        db.create_task_state(cls.task_id)
        db.record_generation_task(cls.task_id, cls.owner["id"], "测试文案", "big_text_flash")
        # 造一个真实的成片文件，路径与 pipeline 约定一致
        cls.task_dir = os.path.join(pipeline.STORAGE_DIR, cls.task_id)
        os.makedirs(cls.task_dir, exist_ok=True)
        cls.video_path = os.path.join(cls.task_dir, "output.mp4")
        with open(cls.video_path, "wb") as f:
            f.write(b"fake-mp4-bytes")
        db.update_task_state(cls.task_id, status="done", video_path=cls.video_path)

    @classmethod
    def tearDownClass(cls):
        try:
            os.remove(cls.video_path)
            os.rmdir(cls.task_dir)
        except OSError:
            pass

    def setUp(self):
        self.client = TestClient(app)
        self.owner_headers = {"Authorization": f"Bearer {auth.create_token(self.owner['id'], OWNER_EMAIL)}"}
        self.other_headers = {"Authorization": f"Bearer {auth.create_token(self.other['id'], OTHER_EMAIL)}"}
        os.environ["ADMIN_EMAILS"] = ADMIN_EMAIL
        self.admin_headers = {"Authorization": f"Bearer {auth.create_token(self.admin['id'], ADMIN_EMAIL)}"}

    # ---------- 任务状态接口 ----------

    def test_task_status_requires_login(self):
        resp = self.client.get(f"/api/tasks/{self.task_id}")
        self.assertEqual(resp.status_code, 401)

    def test_owner_can_read_own_task(self):
        resp = self.client.get(f"/api/tasks/{self.task_id}", headers=self.owner_headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "done")
        self.assertIn("/storage/", body["video_url"])
        self.assertIn("sig=", body["video_url"])

    def test_other_user_cannot_read_task(self):
        resp = self.client.get(f"/api/tasks/{self.task_id}", headers=self.other_headers)
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["detail"], "任务不存在")   # 不暴露任务是否存在

    # ---------- 成片文件签名 ----------

    def test_storage_denies_unsigned_request(self):
        resp = self.client.get(f"/storage/{self.task_id}/output.mp4")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("链接无效或已过期", resp.json()["detail"])

    def test_storage_denies_tampered_signature(self):
        sig = media_auth.sign_path(f"{self.task_id}/output.mp4")
        resp = self.client.get(f"/storage/other-task/output.mp4?sig={sig}")
        self.assertEqual(resp.status_code, 403)

    def test_storage_allows_signed_request(self):
        url = media_auth.public_url(f"{self.task_id}/output.mp4")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"fake-mp4-bytes")

    def test_expired_signature_rejected(self):
        rel = f"{self.task_id}/output.mp4"
        signature = media_auth.sign_path(rel, ttl=-10)   # 已过期
        self.assertFalse(media_auth.verify(rel, signature))
        resp = self.client.get(f"/storage/{rel}?sig={signature}")
        self.assertEqual(resp.status_code, 403)

    def test_verify_handles_garbage(self):
        for bad in (None, "", "abc", "notanumber.deadbeef", "9999999999.short"):
            self.assertFalse(media_auth.verify("a/b.mp4", bad))

    def test_signature_is_path_bound(self):
        sig_a = media_auth.sign_path("task-a/output.mp4")
        sig_b = media_auth.sign_path("task-b/output.mp4")
        self.assertNotEqual(sig_a, sig_b)
        self.assertTrue(media_auth.verify("task-a/output.mp4", sig_a))
        self.assertFalse(media_auth.verify("task-b/output.mp4", sig_a))


if __name__ == "__main__":
    unittest.main()
