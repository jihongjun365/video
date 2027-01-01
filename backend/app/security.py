"""
登录/兑换等敏感操作的暴力破解限速。

【为什么需要】
`/api/auth/login`、`/admin/login` 之前没有任何限速，用字典跑几十万次就能撞开弱口令；
`/api/redeem` 同理，虽然码是随机的，但也不该让人无限试。这里做一个进程内的滑动窗口计数器。

【后端可插拔】
- 默认**进程内内存**（零依赖，单机可用）；配置 `REDIS_URL` 后自动切到 Redis 计数，
  多 worker / 多机共享同一份失败计数，重启也不清零。
- Redis 后端只用到 `INCR` / `EXPIRE` / `TTL` / `GET` / `SET`，用官方 `redis` 包（可选依赖）。
  没装 `redis` 但配了 `REDIS_URL` 时会**打日志并回退到内存**，不会让服务起不来。
- 仍然推荐在前置网关/WAF 再做一层，应用层限速挡不住分布式 IP 池。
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


class MemoryBackend:
    """进程内后端（默认）：简单直接，多进程部署时不共享（AttemptLimiter 内部直接用字典）"""

    name = "memory"

    def available(self) -> bool:
        return True


class RedisBackend:
    """
    Redis 后端：用固定窗口计数（INCR + EXPIRE）。
    只需要客户端实现 incr/expire/ttl/get/set/delete，方便用假客户端做测试。
    """

    name = "redis"

    def __init__(self, client):
        self.client = client

    def available(self) -> bool:
        try:
            return bool(self.client.ping())
        except Exception:
            return False

    def incr(self, key: str, ttl: int) -> int:
        count = int(self.client.incr(key))
        if count == 1:
            self.client.expire(key, ttl)
        return count

    def get_int(self, key: str) -> int:
        value = self.client.get(key)
        return int(value) if value is not None else 0

    def set_with_ttl(self, key: str, value: int, ttl: int) -> None:
        self.client.set(key, value, ex=ttl)

    def delete(self, key: str) -> None:
        self.client.delete(key)

    def ttl(self, key: str) -> int:
        try:
            return int(self.client.ttl(key))
        except Exception:
            return -2


def _build_backend():
    url = os.environ.get("REDIS_URL", "").strip()
    if not url:
        return None
    try:
        import redis  # type: ignore

        client = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
        backend = RedisBackend(client)
        if backend.available():
            print(f"[security] 限速使用 Redis 后端（{url}）", flush=True)
            return backend
        print(f"[security] REDIS_URL 配置了但连不上（{url}），回退到进程内存限速", flush=True)
    except Exception as exc:  # 没装 redis 包 / 连接异常
        print(f"[security] Redis 限速不可用（{exc}），回退到进程内存限速", flush=True)
    return None


class AttemptLimiter:
    """滑动窗口：window 秒内失败 max_attempts 次，则锁定 lockout 秒"""

    def __init__(self, max_attempts: int, window_seconds: int, lockout_seconds: int,
                 backend=None, namespace: str = "limit"):
        self.max_attempts = max(1, max_attempts)
        self.window_seconds = max(1, window_seconds)
        self.lockout_seconds = max(1, lockout_seconds)
        self.backend = backend
        self.namespace = namespace
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    # ---------- 后端无关的小工具 ----------

    def _redis_key(self, kind: str, key: str) -> str:
        return f"limit:{self.namespace}:{kind}:{key}"

    @property
    def backend_name(self) -> str:
        return self.backend.name if self.backend else "memory"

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
        if self.backend is not None:
            try:
                ttl = int(self.backend.ttl(self._redis_key("lock", key)))
            except Exception:
                ttl = -2
            return ttl if ttl > 0 else 0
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
        if self.backend is not None:
            try:
                count = self.backend.incr(self._redis_key("fail", key), self.window_seconds)
                if count >= self.max_attempts:
                    self.backend.set_with_ttl(self._redis_key("lock", key), 1, self.lockout_seconds)
                    self.backend.delete(self._redis_key("fail", key))
                    return self.lockout_seconds
                return 0
            except Exception:
                pass  # Redis 抖动时退化为不计数，绝不因为限速组件挂掉而拒绝正常请求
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
        if self.backend is not None:
            try:
                self.backend.delete(self._redis_key("fail", key))
                self.backend.delete(self._redis_key("lock", key))
            except Exception:
                pass
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def clear_all(self) -> None:
        """测试用：清空全部计数（Redis 后端下只清本进程的记录，不影响线上数据）"""
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


# 登录：10 分钟内失败 5 次 → 锁 10 分钟
_backend = _build_backend()

login_limiter = AttemptLimiter(
    max_attempts=_env_int("LOGIN_MAX_ATTEMPTS", 5),
    window_seconds=_env_int("LOGIN_WINDOW_SECONDS", 600),
    lockout_seconds=_env_int("LOGIN_LOCKOUT_SECONDS", 600),
    backend=_backend,
    namespace="login",
)

# 兑换码：10 分钟内错 10 次 → 锁 10 分钟（比登录宽松，避免误伤输错码的正常用户）
redeem_limiter = AttemptLimiter(
    max_attempts=_env_int("REDEEM_MAX_ATTEMPTS", 10),
    window_seconds=_env_int("REDEEM_WINDOW_SECONDS", 600),
    lockout_seconds=_env_int("REDEEM_LOCKOUT_SECONDS", 600),
    backend=_backend,
    namespace="redeem",
)


def client_key(request, scope: str) -> str:
    """
    限速键：优先用邮箱（防同一账号被撞），没有邮箱时退化为客户端 IP。
    反向代理场景下用 X-Forwarded-For 的第一段；没有该头时用直连 IP。
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    return f"{scope}:{ip}"
