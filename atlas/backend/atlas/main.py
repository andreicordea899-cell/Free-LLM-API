from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from atlas.api.routes import auth, health, instruments, market, signals, strategies, system, ws
from atlas.core.config import Settings, get_settings
from atlas.core.errors import install_error_handlers
from atlas.core.logging import configure_logging, request_id_var
from atlas.core.ratelimit import RateLimiter
from atlas.db.session import Database
from atlas.marketdata.feed import MemoryFeedRegistry, RedisFeedRegistry
from atlas.services.contracts import sync_contract_calendar
from atlas.services.market_calendar import load_overrides
from atlas.services.pubsub import Hub
from atlas.services.signals import expiry_loop

log = logging.getLogger("atlas")
API_PREFIX = "/api/v1"
_RID = re.compile(r"[A-Za-z0-9._-]{1,64}")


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
        # Feed status is published by the market data worker; with Redis every API process sees it.
        app.state.feed_registry = RedisFeedRegistry(app.state.redis) if app.state.redis else MemoryFeedRegistry()
        try:
            async with app.state.db.sessionmaker() as s:
                await load_overrides(s)
                n = await sync_contract_calendar(s, datetime.now(UTC).date())
            log.info("contract_calendar_synced", extra={"contracts": n})
        except Exception:
            log.exception("contract_calendar_sync_failed")  # readiness endpoint will report the DB problem
        md_stop, md_task = asyncio.Event(), None
        if settings.market_data_in_process and settings.providers:
            # Development convenience: run the market data pipelines inside the API process.
            from atlas.marketdata.multi import run_sources
            from atlas.marketdata.worker import build_sources, prepare

            pipelines, arbiter = build_sources(settings, app.state.db, app.state.feed_registry, app.state.hub)
            try:
                await prepare(app.state.db)
            except Exception:
                log.exception("market_data_prepare_failed")  # the pipelines still run; readiness shows the DB
            md_task = asyncio.create_task(run_sources(pipelines, arbiter, md_stop))
        log.info(
            "startup",
            extra={
                "env": settings.env,
                "market_data": ",".join(settings.providers) or "none",
                "broker": settings.broker_adapter,
            },
        )
        expiry_task = asyncio.create_task(expiry_loop(app.state.db.sessionmaker))
        yield
        if md_task is not None:
            md_stop.set()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(md_task, timeout=10)
        expiry_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await expiry_task
        await app.state.hub.stop()
        if app.state.redis is not None:
            await app.state.redis.aclose()
        await app.state.db.dispose()

    app = FastAPI(
        title="ATLAS FUTURES AI",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs" if settings.env != "production" else None,
        openapi_url=f"{API_PREFIX}/openapi.json" if settings.env != "production" else None,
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
        rid = request.headers.get("X-Request-ID", "")
        if not _RID.fullmatch(rid):  # never log/echo arbitrary client input
            rid = uuid.uuid4().hex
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
            try:
                response = await call_next(request)
            except Exception:  # last resort; keeps the request id in the log line and the response
                log.exception("unhandled_error")
                response = JSONResponse(
                    {"error": {"code": "internal_error", "message": "Internal server error", "request_id": rid}},
                    status_code=500,
                )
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
        market.router,
        strategies.router,
        ws.router,
    ):
        app.include_router(r, prefix=API_PREFIX)
    return app


def app_factory() -> FastAPI:  # uvicorn --factory atlas.main:app_factory
    return create_app()
