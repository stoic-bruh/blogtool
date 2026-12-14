from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable

from fastapi import HTTPException, Request

DEFAULT_WEBHOOK_RATE_LIMIT_PER_MIN = 60
DEFAULT_PREVIEW_RATE_LIMIT_PER_MIN = 30
DEFAULT_WINDOW_SECONDS = 60.0


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client IP."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be at least 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> tuple[bool, int]:
        """Record a request for key. Returns (allowed, retry_after_seconds)."""
        now = self._clock()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_requests:
                oldest = bucket[0]
                retry_after = max(1, math.ceil(self._window_seconds - (now - oldest)))
                return False, retry_after

            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def _parse_positive_int_env(env_var: str, default: int) -> int:
    raw = os.getenv(env_var)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value > 0 else default


def _extract_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    if request.client is not None and request.client.host:
        return request.client.host
    return "unknown"


_webhook_limiter = SlidingWindowRateLimiter(
    max_requests=_parse_positive_int_env(
        "WEBHOOK_RATE_LIMIT_PER_MIN", DEFAULT_WEBHOOK_RATE_LIMIT_PER_MIN
    )
)
_preview_limiter = SlidingWindowRateLimiter(
    max_requests=_parse_positive_int_env(
        "PREVIEW_RATE_LIMIT_PER_MIN", DEFAULT_PREVIEW_RATE_LIMIT_PER_MIN
    )
)


def reset_rate_limiters(
    *,
    webhook_max_requests: int | None = None,
    preview_max_requests: int | None = None,
) -> None:
    """Reset in-memory rate limiters (and optionally reconfigure limits for tests)."""
    global _webhook_limiter, _preview_limiter
    if webhook_max_requests is not None:
        _webhook_limiter = SlidingWindowRateLimiter(max_requests=webhook_max_requests)
    else:
        _webhook_limiter.reset()

    if preview_max_requests is not None:
        _preview_limiter = SlidingWindowRateLimiter(max_requests=preview_max_requests)
    else:
        _preview_limiter.reset()


def enforce_webhook_rate_limit(request: Request) -> None:
    allowed, retry_after = _webhook_limiter.check(_extract_client_ip(request))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded for webhook endpoint",
            headers={"Retry-After": str(retry_after)},
        )


def enforce_preview_rate_limit(request: Request) -> None:
    allowed, retry_after = _preview_limiter.check(_extract_client_ip(request))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded for preview endpoint",
            headers={"Retry-After": str(retry_after)},
        )
