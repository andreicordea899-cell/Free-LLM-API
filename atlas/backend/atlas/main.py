from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from atlas.api.routes import auth, health, instruments, signals, system, ws
from atlas.core.config import Settings, get_settings
from atlas.core.errors import install_error_handlers
from atlas.core.logging import configure_logging, request_id_var
from atlas.core.ratelimit import RateLimiter
from atlas.db.session import Database
from atlas.services.contracts import sync_contract_calendar
from atlas.services.pubsub import Hub

log = logging.getLogger("atlas")
API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.db = Database(settings.database_url)
        app.state.redis = Redis.from_url(settings.redis_url) if settings.redis_url else None
        app.state.limiter = RateLimiter(app.state.redis)
        app.state.hub = Hub(app.state.redis)
        await app.state.hub.start()
        try:
            async with app.state.db.sessionmaker() as s:
                n = await sync_contract_calendar(s, datetime.now(UTC).date())
            log.info("contract_calendar_synced", extra={"contracts": n})
        except Exception:
            log.exception("contract_calendar_sync_failed")  # readiness endpoint will report the DB problem
        log.info(
            "startup",
            extra={
                "env": settings.env,
                "market_data": settings.market_data_provider,
                "broker": settings.broker_adapter,
            },
        )
        yield
        await app.state.hub.stop()
        if app.state.redis is not None:
            await app.state.redis.aclose()
        await app.state.db.dispose()

    app = FastAPI(
        title="ATLAS FUTURES AI",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs" if settings.env != "production" else None,
        openapi_url=f"{API_PREFIX}/openapi.json",
    )
    install_error_handlers(app)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["Authorization", "Content-Type"],
        )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            ip = request.client.host if request.client else "unknown"
            limiter = getattr(request.app.state, "limiter", None)
            if limiter and not request.url.path.endswith(("/health", "/ready")):
                if not await limiter.hit(f"api:{ip}", settings.api_rate_limit_per_minute):
                    return JSONResponse(
                        {"error": {"code": "rate_limited", "message": "Too many requests", "request_id": rid}},
                        status_code=429,
                        headers={"Retry-After": "60"},
                    )
            response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Cache-Control"] = "no-store"
            log.info(
                "request",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "ms": round((time.perf_counter() - start) * 1000, 1),
                },
            )
            return response
        finally:
            request_id_var.reset(token)

    for r in (
        health.router,
        auth.router,
        auth.users_router,
        instruments.router,
        system.router,
        signals.router,
        ws.router,
    ):
        app.include_router(r, prefix=API_PREFIX)
    return app


def app_factory() -> FastAPI:  # uvicorn --factory atlas.main:app_factory
    return create_app()
