"""
管理端测试辅助：带 CSRF token 的 TestClient。

运营管理端现在所有写请求都要带 CSRF（见 app/csrf.py）：
- GET 页面时下发 `admin_csrf` Cookie，并给每个 POST 表单注入同名隐藏字段；
- 提交时表单 token 必须与 Cookie 一致，否则 403。

测试里用这个子类自动补 token，避免每个用例手写一遍；同时它也能验证"真的接入了 CSRF"。
"""
import re

from fastapi.testclient import TestClient

_TOKEN_RE = re.compile(r'name="csrf" value="([^"]+)"')


class CsrfTestClient(TestClient):
    """给 /admin 写请求自动带上 csrf 字段（默认从登录页/任意页面读取）"""

    csrf_token: str = ""

    def fetch_csrf_token(self, path: str = "/admin/login") -> str:
        page = self.get(path)
        match = _TOKEN_RE.search(page.text)
        self.csrf_token = match.group(1) if match else (
            self.cookies.get("admin_csrf") or ""
        )
        return self.csrf_token

    def post(self, url, *args, **kwargs):  # type: ignore[override]
        if str(url).startswith("/admin"):
            if not self.csrf_token:
                self.fetch_csrf_token("/admin/login")
            data = kwargs.get("data")
            if isinstance(data, dict) or data is None:
                payload = dict(data or {})
                payload.setdefault("csrf", self.csrf_token)
                kwargs["data"] = payload
        return super().post(url, *args, **kwargs)


def login_admin(client: CsrfTestClient, email: str, password: str, path: str = "/admin/login"):
    """先取 token 再登录（登录接口本身也受 CSRF 保护）"""
    token = client.fetch_csrf_token(path)
    return client.post(path, data={"email": email, "password": password, "csrf": token},
                       follow_redirects=False)
