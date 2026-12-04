"""Rate limiter with two backends:

- REDIS_URL set  -> shared sliding-window counters in Redis, correct across
  workers/servers and restarts (required for multi-process deploys).
- REDIS_URL empty -> per-process in-memory deque (fine for one process; limits
  multiply by worker count and reset on restart).

Any Redis error falls back to the in-memory limiter so a cache outage never
takes the API down with it.
"""
import logging
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import Request

from app.core.config import get_settings

from app.core.errors import api_error

logger = logging.getLogger(__name__)


def client_ip(request: Request) -> str:
    """The caller's IP. X-Forwarded-For is trusted ONLY when TRUSTED_PROXY_HOPS says a proxy of ours sets it
    (otherwise anyone could forge the header and dodge rate limits)."""
    hops = get_settings().trusted_proxy_hops
    xff = request.headers.get("x-forwarded-for")
    if hops > 0 and xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return request.client.host if request.client else "unknown"


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()
        self._redis = None
        self._redis_failed = False

    # ------------------------------------------------------------ Redis backend
    def _get_redis(self):
        if self._redis is not None or self._redis_failed:
            return self._redis
        url = get_settings().redis_url
        if not url:
            self._redis_failed = True
            return None
        try:
            import redis
            self._redis = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
            self._redis.ping()
        except Exception:
            logger.warning("Redis unavailable — rate limiting falls back to per-process memory", exc_info=True)
            self._redis_failed = True
            self._redis = None
        return self._redis

    def _allow_redis(self, key: str, limit: int, window_seconds: int) -> bool:
        """Sorted-set sliding window: one ZREMRANGEBYSCORE + ZADD + ZCARD + EXPIRE per call."""
        r = self._get_redis()
        if r is None:
            return self._allow_memory(key, limit, window_seconds)
        try:
            now = time.time()
            member = f"{now}:{time.monotonic_ns()}"          # unique even for same-ms hits
            pipe = r.pipeline()
            pipe.zremrangebyscore(key, 0, now - window_seconds)
            pipe.zadd(key, {member: now})
            pipe.zcard(key)
            pipe.expire(key, window_seconds)
            count = pipe.execute()[2]
            return count <= limit
        except Exception:
            logger.warning("Redis rate-limit call failed — using memory fallback", exc_info=True)
            self._redis_failed = True
            self._redis = None
            return self._allow_memory(key, limit, window_seconds)

    # ------------------------------------------------------------ memory backend
    def _allow_memory(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window_seconds:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        if get_settings().redis_url:
            return self._allow_redis(key, limit, window_seconds)
        return self._allow_memory(key, limit, window_seconds)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def rate_limit(name: str, limit: int, window_seconds: int):
    """FastAPI dependency factory: Depends(rate_limit("login", 10, 300))."""

    def dependency(request: Request) -> None:
        if not limiter.allow(f"{name}:{client_ip(request)}", limit, window_seconds):
            raise api_error(429, "rate_limited", "Too many attempts. Please wait a few minutes and try again.")

    return dependency
