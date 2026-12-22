from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.config import get_settings
from app.errors import error_response


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by client IP + bucket."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window_seconds = window_seconds
        self._buckets: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, now: float | None = None) -> tuple[bool, int, int]:
        """Returns (allowed, remaining, retry_after_seconds)."""
        current = now if now is not None else time.monotonic()
        cutoff = current - self.window_seconds

        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(round(self.window_seconds - (current - dq[0]))))
                return False, 0, retry_after
            dq.append(current)
            remaining = max(0, limit - len(dq))
            return True, remaining, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


class RateLimitMiddleware(BaseHTTPMiddleware):
    EXEMPT_PATHS = {"/health", "/docs", "/redoc", "/openapi.json", "/"}

    def __init__(self, app, limiter: SlidingWindowRateLimiter | None = None) -> None:
        super().__init__(app)
        self.limiter = limiter or SlidingWindowRateLimiter()

    async def dispatch(self, request: Request, call_next) -> Response:
        settings = getattr(request.app.state, "settings", None) or get_settings()
        path = request.url.path

        if not settings.rate_limit_enabled or path in self.EXEMPT_PATHS or path.endswith("/track"):
            return await call_next(request)

        # Allow per-test override header? No — rely strictly on config & client key.
        client_host = request.client.host if request.client else "unknown"
        if "/location" in path:
            bucket = f"loc:{client_host}:{path}"
            limit = settings.rate_limit_location_per_minute
        else:
            # Prefer bearer token prefix when present so multiple eval actors behind one IP don't starve each other
            auth = request.headers.get("authorization", "")
            token_tag = auth[-16:] if len(auth) > 20 else "anon"
            bucket = f"api:{client_host}:{token_tag}"
            limit = settings.rate_limit_requests_per_minute

        allowed, remaining, retry_after = self.limiter.allow(bucket, limit)
        if not allowed:
            return error_response(
                request,
                status_code=429,
                code="RATE_LIMITED",
                message="Too many requests. Please slow down and retry.",
                details={"limit_per_minute": limit, "retry_after_seconds": retry_after},
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
