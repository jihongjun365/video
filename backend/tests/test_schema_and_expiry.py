"""
第 18 轮两块基础设施的测试：数据库版本迁移（schema_version）+ 源片/成片过期清理。

这两件事都属于"平时感觉不到、出事时全靠它"的那类，所以要测的不是 happy path，
而是几个真会出问题的边界：
- 老库（user_version=0 但列早就被旧的 ALTER 补上了）能不能平滑追上版本号；
- 迁移重复执行会不会炸（启动时每次都会检查）；
- 过期清理会不会误删正在渲染的任务、以及正在用的源片；
- 保留期设成 0 时是不是真的什么都不删。
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import db, expire_media  # noqa: E402


class TestIsolationTests(unittest.TestCase):
    """测试自己不该写开发库（`tests/conftest.py` 的 session 级临时库）"""

    def test_tests_run_on_temp_database(self):
        dev_db = os.path.join(BACKEND_DIR, "storage", "app.db")
        self.assertNotEqual(os.path.abspath(db.DB_PATH), os.path.abspath(dev_db),
                            "测试连到了开发库 —— conftest 的 isolated_db 没生效")
        self.assertTrue(os.path.exists(db.DB_PATH))
        self.assertIn("pytest", db.DB_PATH.replace(os.sep, "/") + "/", "临时库应当建在 pytest 的临时目录下")


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mig-")
        self.db_path = os.path.join(self.tmp, "t.db")
        self.patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_migrations_are_ordered_and_unique(self):
        versions = [m.version for m in db.MIGRATIONS]
        self.assertEqual(versions, sorted(versions), "迁移必须按版本号递增排列")
        self.assertEqual(len(versions), len(set(versions)), "版本号不能重复")
        self.assertEqual(versions, list(range(1, len(versions) + 1)), "版本号必须从 1 连续递增")
        self.assertEqual(db.SCHEMA_VERSION, versions[-1])

    def test_fresh_database_reaches_target_version(self):
        info_before = db.schema_info()
        self.assertEqual(info_before["version"], 0, "空库版本号应当从 0 开始")
        self.assertEqual(len(info_before["pending"]), len(db.MIGRATIONS))

        db.init_db()

        info = db.schema_info()
        self.assertEqual(info["version"], db.SCHEMA_VERSION)
        self.assertTrue(info["up_to_date"])
        self.assertEqual(info["pending"], [])
        # 迁移加出来的列必须真的在表里
        with db.get_conn() as conn:
            state_cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_states)")}
            user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
            order_cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
        for col in ("payload_json", "claimed_by", "stage", "usage_json", "media_expired_at"):
            self.assertIn(col, state_cols)
        self.assertIn("banned", user_cols)
        for col in ("refunded_at", "admin_note", "refund_credits_deducted"):
            self.assertIn(col, order_cols)

    def test_rerun_is_noop(self):
        """启动时每次都会调 init_db，迁移不能重复执行、也不能反复改版本号"""
        db.init_db()
        first = db.apply_migrations(verbose=False)
        self.assertEqual(first["applied"], [])
        self.assertEqual(first["from"], db.SCHEMA_VERSION)
        self.assertEqual(db.apply_migrations(verbose=False)["applied"], [])

    def test_legacy_database_catches_up(self):
        """老库：表已经在（列也被旧的 ALTER 补过）但 user_version 是 0 —— 迁移要幂等并打上版本"""
        db.init_db()
        with db.get_conn() as conn:
            conn.execute("PRAGMA user_version = 0")  # 假装是升级前的老库
        self.assertEqual(db.schema_info()["version"], 0)
        self.assertFalse(db.schema_info()["up_to_date"])

        result = db.apply_migrations(verbose=False)

        self.assertEqual(result["from"], 0)
        self.assertEqual(result["to"], db.SCHEMA_VERSION)
        self.assertEqual(len(result["applied"]), len(db.MIGRATIONS))
        self.assertEqual(db.schema_info()["version"], db.SCHEMA_VERSION)

    def test_partially_migrated_database_only_runs_the_rest(self):
        db.init_db()
        target = db.SCHEMA_VERSION
        with db.get_conn() as conn:
            conn.execute(f"PRAGMA user_version = {target - 1}")
        result = db.apply_migrations(verbose=False)
        self.assertEqual([v for v, _ in result["applied"]], [target])

    def test_user_version_survives_reconnect(self):
        db.init_db()
        with db.get_conn() as conn:
            self.assertEqual(db.current_version(conn), db.SCHEMA_VERSION)
        # 再开一个连接读一次（版本号存在文件里，不是内存里）
        with db.get_conn() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)


class ExpireMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="media-")
        self.storage = os.path.join(self.tmp, "storage")
        self.th = os.path.join(self.storage, "talking_head")
        os.makedirs(self.th, exist_ok=True)
        self.patches = [
            mock.patch.object(db, "DB_PATH", os.path.join(self.tmp, "m.db")),
            mock.patch.object(expire_media, "STORAGE_DIR", self.storage),
            mock.patch.object(expire_media, "TALKING_HEAD_DIR", self.th),
        ]
        for patch in self.patches:
            patch.start()
        db.init_db()
        self.user = db.create_user("expire-user@example.com", "x$y")

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- helpers ----
    def _task_dir(self, task_id: str, age_days: float, size: int = 32, status: str = "done") -> str:
        path = os.path.join(self.storage, task_id)
        os.makedirs(path, exist_ok=True)
        video = os.path.join(path, "output.mp4")
        with open(video, "wb") as fh:
            fh.write(b"x" * size)
        old = time.time() - age_days * 86400
        os.utime(video, (old, old))
        os.utime(path, (old, old))
        db.create_task_state(task_id)
        db.update_task_state(task_id, status=status, video_path=video)
        return path

    def _source_dir(self, source_id: str, age_days: float) -> str:
        path = os.path.join(self.th, source_id)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "source.bin"), "wb") as fh:
            fh.write(b"y" * 16)
        old = time.time() - age_days * 86400
        for name in ("source.bin",):
            os.utime(os.path.join(path, name), (old, old))
        os.utime(path, (old, old))
        return path

    # ---- 成片 ----
    def test_old_output_is_removed_and_record_kept(self):
        old_dir = self._task_dir("aaaaaaaaaaaa", age_days=120)
        result = expire_media.expire(output_days=90, source_days=0)
        self.assertEqual(result["outputs_removed"], 1)
        self.assertFalse(os.path.exists(old_dir))
        state = db.get_task_state("aaaaaaaaaaaa")
        self.assertIsNotNone(state, "任务记录不能删")
        self.assertIsNone(state["video_path"], "成片没了，video_path 要置空")
        self.assertIsNotNone(state["media_expired_at"])

    def test_fresh_output_is_kept(self):
        fresh = self._task_dir("bbbbbbbbbbbb", age_days=1)
        result = expire_media.expire(output_days=90, source_days=0)
        self.assertEqual(result["outputs_removed"], 0)
        self.assertTrue(os.path.exists(fresh))

    def test_active_task_output_is_kept(self):
        """正在渲染的任务目录不能删 —— 删了 worker 会写不出来然后失败退款"""
        running = self._task_dir("cccccccccccc", age_days=200, status="running")
        result = expire_media.expire(output_days=90, source_days=0)
        self.assertTrue(os.path.exists(running))
        self.assertEqual(result["outputs_removed"], 0)
        self.assertEqual(result["skipped_active"], 1)

    def test_dry_run_deletes_nothing(self):
        old_dir = self._task_dir("dddddddddddd", age_days=120)
        result = expire_media.expire(output_days=90, source_days=0, dry_run=True)
        self.assertEqual(result["outputs_removed"], 1)
        self.assertGreater(result["bytes_freed"], 0)
        self.assertTrue(os.path.exists(old_dir), "dry-run 不能真删")
        self.assertIsNotNone(db.get_task_state("dddddddddddd")["video_path"])

    def test_zero_days_disables_cleanup(self):
        old_dir = self._task_dir("eeeeeeeeeeee", age_days=999)
        result = expire_media.expire(output_days=0, source_days=0)
        self.assertEqual(result["outputs_removed"], 0)
        self.assertTrue(os.path.exists(old_dir))

    # ---- 源片 ----
    def test_old_source_is_removed(self):
        path = self._source_dir("old-source01", age_days=30)
        result = expire_media.expire(output_days=0, source_days=7)
        self.assertEqual(result["sources_removed"], 1)
        self.assertFalse(os.path.exists(path))

    def test_source_in_use_by_running_task_is_kept(self):
        path = self._source_dir("busy-source1", age_days=30)
        db.create_task_state("ffffffffffff")
        db.enqueue_render_task("ffffffffffff", {"source_id": "busy-source1", "kind": "talking_head"})
        result = expire_media.expire(output_days=0, source_days=7)
        self.assertTrue(os.path.exists(path), "排队中的任务还在用这个源片")
        self.assertEqual(result["sources_removed"], 0)
        self.assertGreaterEqual(result["skipped_active"], 1)

    def test_kind_filter(self):
        old_out = self._task_dir("111111111111", age_days=120)
        old_src = self._source_dir("old-source02", age_days=30)
        only_source = expire_media.expire(output_days=90, source_days=7, kind="source")
        self.assertEqual(only_source["sources_removed"], 1)
        self.assertTrue(os.path.exists(old_out), "kind=source 不该动成片")
        self.assertFalse(os.path.exists(old_src))

    # ---- 统计与记录 ----
    def test_stats_and_last_run_are_recorded(self):
        self._task_dir("222222222222", age_days=120)
        before = expire_media.media_stats()
        self.assertEqual(before["output_files"], 1)
        self.assertGreater(before["output_bytes"], 0)

        expire_media.expire(output_days=90, source_days=0)

        after = expire_media.media_stats()
        self.assertEqual(after["output_files"], 0)
        last = expire_media.stats()
        self.assertEqual(last["outputs_removed"], 1)
        self.assertIn("bytes_freed", last)

    def test_retention_follows_env(self):
        with mock.patch.dict(os.environ, {"OUTPUT_RETENTION_DAYS": "30", "SOURCE_RETENTION_DAYS": "3"}):
            self.assertEqual(expire_media.retention(), {"output_days": 30, "source_days": 3})
        with mock.patch.dict(os.environ, {"OUTPUT_RETENTION_DAYS": "abc", "SOURCE_RETENTION_DAYS": "-5"}):
            self.assertEqual(expire_media.retention(), {"output_days": 90, "source_days": 0})


class ExpiredMediaApiTests(unittest.TestCase):
    """成片过期之后，用户侧接口要明说"已过期"，不能给一个点了 404 的播放按钮"""

    def setUp(self):
        from fastapi.testclient import TestClient

        from app import auth
        from app.main import app

        self.auth = auth
        self.user = db.get_user_by_email("expired-media@example.com") or db.create_user(
            "expired-media@example.com", auth.hash_password("test123456"))
        self.task_id = f"exp{uuid.uuid4().hex[:9]}"   # 每轮一套临时库共用，ID 要唯一
        db.create_task_state(self.task_id)
        db.record_generation_task(self.task_id, self.user["id"], "过期测试文案", "big_text_flash")
        db.update_task_state(self.task_id, status="done", video_path=None)
        db.mark_media_expired(self.task_id)
        self.client = TestClient(app)
        self.headers = {"Authorization": f"Bearer {auth.create_token(self.user['id'], self.user['email'])}"}

    def test_task_detail_flags_expired_video(self):
        res = self.client.get(f"/api/tasks/{self.task_id}", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body["video_url"])
        self.assertTrue(body["media_expired"])
        self.assertIsNotNone(body["media_expired_at"])

    def test_history_flags_expired_video(self):
        res = self.client.get("/api/history", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        rows = [h for h in res.json()["history"] if h["task_id"] == self.task_id]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["media_expired"])
        self.assertIsNone(rows[0]["video_url"])


if __name__ == "__main__":
    unittest.main()
