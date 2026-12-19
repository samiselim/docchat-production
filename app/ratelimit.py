"""Tiny in-process sliding-window rate limiter keyed by client IP.

Deliberately dependency-free: this service runs as a single replica, so in-memory state is correct.
For multiple replicas, swap the store for Redis (same interface). Traefik adds a second,
coarser limit at the edge in production.
"""

import re
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.config import get_settings
from app.observability import RATE_LIMITED

_PERIODS = {"second": 1, "minute": 60, "hour": 3600}


def parse_rate(spec: str) -> tuple[int, int]:
    """'60/minute' -> (60, 60)."""
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(second|minute|hour)\s*", spec)
    if not m:
        raise ValueError(f"Invalid rate limit spec: {spec!r} (expected e.g. '60/minute')")
    return int(m.group(1)), _PERIODS[m.group(2)]


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, period: int) -> tuple[bool, int]:
        """Record a hit. Returns (allowed, retry_after_seconds)."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - period:
                q.popleft()
            if len(q) >= limit:
                return False, max(1, int(q[0] + period - now) + 1)
            q.append(now)
            if len(self._hits) > 10_000:  # bound memory under IP churn
                for k in [k for k, v in self._hits.items() if not v][:5_000]:
                    del self._hits[k]
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit(bucket: str, setting: str):
    """FastAPI dependency factory: `Depends(rate_limit("chat", "rate_limit"))`."""

    def dependency(request: Request) -> None:
        limit, period = parse_rate(getattr(get_settings(), setting))
        allowed, retry_after = limiter.hit(f"{bucket}:{_client_ip(request)}", limit, period)
        if not allowed:
            RATE_LIMITED.labels(bucket).inc()
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many requests. Please slow down.",
                headers={"Retry-After": str(retry_after)},
            )

    return dependency
