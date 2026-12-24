from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, get_settings
from app.dashboard import DASHBOARD_HTML
from app.db import Database
from app.dispatch import DispatchEngine
from app.errors import AppError, error_response
from app.geo import SpatialLocationStore
from app.rate_limit import RateLimitMiddleware, SlidingWindowRateLimiter
from app.realtime import RealtimeBroker
from app.routers import auth, eval as eval_router, orders, payments, riders, support

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("tomato.app")


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_path)
        locations = SpatialLocationStore(offline_seconds=settings.rider_offline_seconds)
        realtime = RealtimeBroker()
        dispatch = DispatchEngine(db=db, location_store=locations, realtime=realtime, settings=settings)

        app.state.settings = settings
        app.state.db = db
        app.state.locations = locations
        app.state.realtime = realtime
        app.state.dispatch = dispatch

        await dispatch.start()
        logger.info("Tomato Live started (eval_hooks=%s, db=%s)", settings.enable_eval_hooks, settings.database_path)
        try:
            yield
        finally:
            await dispatch.stop()
            db.close()

    app = FastAPI(
        title="Tomato Live API",
        description=(
            "High-concurrency order dispatch and live rider tracking backend.\n\n"
            "- **Auth**: JWT bearer auth (`customer`, `restaurant`, `rider`, `admin`).\n"
            "- **Dispatch**: Queue-driven async worker pool with atomic single-assignment guarantees, 30s offer timeouts, surge-aware scoring, and route batching.\n"
            "- **Locations**: O(1) spatial grid index with 60s offline detection.\n"
            "- **Realtime**: Server-Sent Events (`GET /api/orders/{id}/track`) and WebSocket (`WS /ws/orders/{id}/track`).\n"
            "- **Payments**: HMAC-SHA256 webhook verification with timestamp tolerance and replay deduplication.\n"
            "- **AI Support**: Tool-calling assistant grounded strictly in live order state."
        ),
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    limiter = SlidingWindowRateLimiter()
    app.state.rate_limiter = limiter
    app.add_middleware(RateLimitMiddleware, limiter=limiter)

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
        request.state.request_id = request_id
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = str(duration_ms)
        return response

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        return error_response(request, exc.status_code, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        safe_errors = [
            {
                "loc": [str(p) for p in err.get("loc", [])],
                "msg": err.get("msg", "Invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return error_response(request, 422, "VALIDATION_ERROR", "Request validation failed.", safe_errors)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException):
        code_map = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 401: "UNAUTHORIZED", 403: "FORBIDDEN"}
        return error_response(request, exc.status_code, code_map.get(exc.status_code, "HTTP_ERROR"), str(exc.detail))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return error_response(request, 500, "INTERNAL_ERROR", "An unexpected internal error occurred.")

    @app.get("/", tags=["Health"], response_class=HTMLResponse, include_in_schema=False)
    async def root():
        return HTMLResponse(content=DASHBOARD_HTML)

    @app.get("/health", tags=["Health"])
    async def health(request: Request):
        locations = request.app.state.locations
        return {
            "status": "healthy",
            "eval_hooks_enabled": request.app.state.settings.enable_eval_hooks,
            "locations": locations.stats(),
            "surge": request.app.state.dispatch.compute_surge_metrics(),
        }

    app.include_router(auth.router)
    app.include_router(orders.router)
    app.include_router(riders.router)
    app.include_router(payments.router)
    app.include_router(support.router)
    app.include_router(eval_router.router)
    return app


app = create_app()
