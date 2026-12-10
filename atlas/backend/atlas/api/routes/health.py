from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    """Liveness: the process is up."""
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """Readiness: dependencies reachable. 503 if a required one is down."""
    checks: dict[str, str] = {}
    try:
        async with request.app.state.db.engine.connect() as c:
            await c.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as e:  # report, don't crash
        checks["database"] = f"error: {type(e).__name__}"
    redis = request.app.state.redis
    if redis is None:
        checks["redis"] = "not_configured"
    else:
        try:
            await redis.ping()
            checks["redis"] = "ok"
        except Exception as e:
            checks["redis"] = f"error: {type(e).__name__}"
    ok = checks["database"] == "ok" and checks["redis"] in ("ok", "not_configured")
    return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)
