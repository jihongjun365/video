"""
测试公共夹具：**整轮测试用一份临时数据库**，不再连开发库 `backend/storage/app.db`。

## 为什么必须有这个

以前测试直接连开发库，于是：

1. 跑完一轮，开发库里多出几百条 `pending`/`running` 的任务行；
2. 这些行带着刚写的心跳，不算「卡死」，于是**占满渲染队列** ——
   本地手动点「生成」直接 429「队列已满」，得先手动清库才能冒烟；
3. 测试之间的数据互相可见，同一个邮箱重复注册就 Unique 报错，排查时经常怀疑代码、
   其实是上一轮测试留下的脏数据。

现在测试跑在自己的临时库上，开发库只留给手动冒烟。

## 为什么是 session 作用域、而不是每条测试一份

不少测试在 `setUpClass` 里建用户/任务（unittest 的类级夹具在 pytest 里拿不到函数级夹具），
每条测试换库会让类级准备的数据和测试里的请求落在两个库上（典型症状：明明建了用户却 401）。
所以整轮用一份临时库，语义与以前一致，只是落点从开发库换成了临时文件。
需要更严格隔离的测试（如 `test_dynamic_pricing` 的几个）本来就自己 patch 了 `db.DB_PATH`，嵌套生效。

## 仍然不隔离的东西（如实说明）

`backend/storage/` 下的视频/音频文件仍写在真实目录里（`pipeline.STORAGE_DIR` 是模块级常量，
牵扯静态挂载与签名 URL）。所以测试跑久了 storage 里会堆测试视频 ——
用 `python -m app.expire_media --dry-run` 看占用，或设 `OUTPUT_RETENTION_DAYS` 让它自己过期。
"""
import pytest

from app import db


@pytest.fixture(scope="session", autouse=True)
def isolated_db(tmp_path_factory):
    """整轮测试共用一个临时库：patch 掉 db.DB_PATH，并把 schema 迁到最新版本"""
    path = tmp_path_factory.mktemp("db") / "test.db"
    original = db.DB_PATH
    db.DB_PATH = str(path)
    db.init_db()
    try:
        yield path
    finally:
        db.DB_PATH = original
