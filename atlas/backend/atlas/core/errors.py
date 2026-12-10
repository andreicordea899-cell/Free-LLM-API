from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .logging import request_id_var

log = logging.getLogger("atlas.errors")


class AtlasError(Exception):
    """Domain error with a stable machine-readable code."""

    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None, details=None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.details = details


def _body(code: str, message: str, details=None) -> dict:
    return {"error": {"code": code, "message": message, "details": details, "request_id": request_id_var.get()}}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AtlasError)
    async def _atlas(_: Request, exc: AtlasError):
        return JSONResponse(_body(exc.code, exc.message, exc.details), status_code=exc.status_code)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code = {
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
            429: "rate_limited",
        }
        return JSONResponse(
            _body(code.get(exc.status_code, "http_error"), str(exc.detail)),
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        details = [{"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()]
        return JSONResponse(_body("validation_error", "Request validation failed", details), status_code=422)

    @app.exception_handler(DBAPIError)
    async def _db(_: Request, exc: DBAPIError):
        if exc.connection_invalidated or isinstance(exc.orig, OSError) or "connect" in type(exc.orig).__name__.lower():
            log.error("database_unavailable", extra={"error": type(exc.orig).__name__})
            return JSONResponse(_body("service_unavailable", "Database unavailable, retry later"), status_code=503)
        log.exception("database_error")
        return JSONResponse(_body("internal_error", "Internal server error"), status_code=500)

    @app.exception_handler(OSError)
    async def _os(_: Request, exc: OSError):  # e.g. ConnectionRefusedError before SQLAlchemy wraps it
        log.error("dependency_unavailable", extra={"error": type(exc).__name__})
        return JSONResponse(_body("service_unavailable", "A backend dependency is unavailable"), status_code=503)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("unhandled_error")
        return JSONResponse(_body("internal_error", "Internal server error"), status_code=500)
