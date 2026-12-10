from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .config import Settings

_hasher = PasswordHasher()
ALGORITHM = "HS256"


class Role(StrEnum):
    ADMIN = "admin"  # manage users, trading mode, emergency stop
    TRADER = "trader"  # confirm executions (when enabled), manage own settings
    VIEWER = "viewer"  # read-only

    @property
    def rank(self) -> int:
        return {"viewer": 0, "trader": 1, "admin": 2}[self.value]


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


def create_token(settings: Settings, *, user_id: str, role: str, kind: str) -> tuple[str, datetime]:
    now = datetime.now(UTC)
    ttl = (
        timedelta(minutes=settings.access_token_minutes)
        if kind == "access"
        else timedelta(days=settings.refresh_token_days)
    )
    exp = now + ttl
    payload = {
        "sub": user_id,
        "role": role,
        "typ": kind,
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM), exp


def decode_token(settings: Settings, token: str, *, expected_kind: str) -> dict:
    """Raises jwt.InvalidTokenError on any problem (signature, expiry, issuer, type)."""
    payload = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[ALGORITHM],
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iat", "sub", "typ", "iss"]},
    )
    if payload.get("typ") != expected_kind:
        raise jwt.InvalidTokenError("wrong token type")
    return payload
