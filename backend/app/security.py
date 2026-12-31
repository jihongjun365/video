"""
登录/兑换等敏感操作的暴力破解限速。

【为什么需要】
`/api/auth/login`、`/admin/login` 之前没有任何限速，用字典跑几十万次就能撞开弱口令；
`/api/redeem` 同理，虽然码是随机的，但也不该让人无限试。这里做一个进程内的滑动窗口计数器。

【如实说明边界】
- **进程内内存**：多 worker / 多机部署时每个进程各算各的，重启即清零；
  真要抗分布式撞库得放 Redis 或网关层（WAF）做，这里只是最低成本的兜底。
- 只在**失败**时计数，登录成功后清零，正常用户基本无感。
- 被锁后返回 429 + `Retry-After`，错误信息会说明还要等多久。
"""
from __future__ import annotations

import os
import threading
import time


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


class AttemptLimiter:
    """滑动窗口：window 秒内失败 max_attempts 次，则锁定 lockout 秒"""

    def __init__(self, max_attempts: int, window_seconds: int, lockout_seconds: int):
        self.max_attempts = max(1, max_attempts)
        self.window_seconds = max(1, window_seconds)
        self.lockout_seconds = max(1, lockout_seconds)
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    # ---------- 内部 ----------

    def _prune(self, key: str, now: float) -> list[float]:
        attempts = [t for t in self._failures.get(key, []) if now - t < self.window_seconds]
        if attempts:
            self._failures[key] = attempts
        else:
            self._failures.pop(key, None)
        return attempts

    # ---------- 对外 ----------

    def retry_after(self, key: str) -> int:
        """被锁定时返回还需等待的秒数，未锁定返回 0"""
        now = time.time()
        with self._lock:
            until = self._locked_until.get(key)
            if until and until > now:
                return int(until - now) + 1
            if until:
                self._locked_until.pop(key, None)
        return 0

    def record_failure(self, key: str) -> int:
        """记录一次失败；达到阈值时开始锁定并返回锁定秒数（0 表示还没锁）"""
        now = time.time()
        with self._lock:
            attempts = self._prune(key, now)
            attempts.append(now)
            self._failures[key] = attempts
            if len(attempts) >= self.max_attempts:
                self._locked_until[key] = now + self.lockout_seconds
                self._failures.pop(key, None)
                return self.lockout_seconds
        return 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def clear_all(self) -> None:
        """测试用：清空全部计数"""
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


# 登录：10 分钟内失败 5 次 → 锁 10 分钟
login_limiter = AttemptLimiter(
    max_attempts=_env_int("LOGIN_MAX_ATTEMPTS", 5),
    window_seconds=_env_int("LOGIN_WINDOW_SECONDS", 600),
    lockout_seconds=_env_int("LOGIN_LOCKOUT_SECONDS", 600),
)

# 兑换码：10 分钟内错 10 次 → 锁 10 分钟（比登录宽松，避免误伤输错码的正常用户）
redeem_limiter = AttemptLimiter(
    max_attempts=_env_int("REDEEM_MAX_ATTEMPTS", 10),
    window_seconds=_env_int("REDEEM_WINDOW_SECONDS", 600),
    lockout_seconds=_env_int("REDEEM_LOCKOUT_SECONDS", 600),
)


def client_key(request, scope: str) -> str:
    """
    限速键：优先用邮箱（防同一账号被撞），没有邮箱时退化为客户端 IP。
    反向代理场景下用 X-Forwarded-For 的第一段；没有该头时用直连 IP。
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    return f"{scope}:{ip}"
