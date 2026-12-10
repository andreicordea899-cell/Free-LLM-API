from __future__ import annotations

import uuid

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import client_ip, current_user, get_session, get_settings_dep, require_role
from atlas.api.schemas import LoginIn, RefreshIn, TokenPair, UserCreate, UserOut
from atlas.core.config import Settings
from atlas.core.security import Role, create_token, decode_token, hash_password, verify_password
from atlas.db.models import User, UserRole
from atlas.services.audit import audit

router = APIRouter(prefix="/auth", tags=["auth"])
users_router = APIRouter(prefix="/users", tags=["users"])

# Constant-time-ish defence against user enumeration: always run one hash verification.
_DUMMY_HASH = hash_password("dummy-password-for-timing")


def _pair(settings: Settings, user: User) -> TokenPair:
    access, aexp = create_token(settings, user_id=str(user.id), role=user.role.value, kind="access")
    refresh, rexp = create_token(settings, user_id=str(user.id), role=user.role.value, kind="refresh")
    return TokenPair(access_token=access, refresh_token=refresh, access_expires_at=aexp, refresh_expires_at=rexp)


async def _limit(request: Request, key: str, limit: int) -> None:
    if not await request.app.state.limiter.hit(key, limit):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts, try again later", headers={"Retry-After": "60"}
        )


@router.post("/bootstrap", response_model=UserOut, status_code=201)
async def bootstrap_admin(body: UserCreate, request: Request, session: AsyncSession = Depends(get_session)):
    """Create the first admin. Works only while the user table is empty."""
    await _limit(request, f"bootstrap:{client_ip(request)}", 5)
    # Serialize concurrent bootstrap attempts.
    await session.execute(select(func.pg_advisory_xact_lock(424242)))
    if (await session.execute(select(func.count()).select_from(User))).scalar_one() > 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Already bootstrapped")
    user = User(email=body.email.lower(), password_hash=hash_password(body.password), role=UserRole.ADMIN)
    session.add(user)
    await session.flush()
    await audit(session, "user.bootstrap_admin", "user", entity_id=str(user.id), actor=user.id, ip=client_ip(request))
    await session.commit()
    return user


@router.post("/login", response_model=TokenPair)
async def login(
    body: LoginIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
):
    await _limit(request, f"login:{client_ip(request)}", settings.login_rate_limit_per_minute)
    # Per-account limit too, so credential stuffing spread over many IPs is still throttled.
    await _limit(request, f"login-account:{body.email.lower()}", settings.login_rate_limit_per_minute)
    user = (await session.execute(select(User).where(User.email == body.email.lower()))).scalar_one_or_none()
    ok = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not ok or not user.is_active:
        await audit(session, "auth.login_failed", "user", details={"email": body.email.lower()}, ip=client_ip(request))
        await session.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    await audit(session, "auth.login", "user", entity_id=str(user.id), actor=user.id, ip=client_ip(request))
    await session.commit()
    return _pair(settings, user)


@router.post("/refresh", response_model=TokenPair)
async def refresh(
    body: RefreshIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
):
    await _limit(request, f"refresh:{client_ip(request)}", settings.login_rate_limit_per_minute * 3)
    try:
        payload = decode_token(settings, body.refresh_token, expected_kind="refresh")
        user = await session.get(User, uuid.UUID(payload["sub"]))
    except (jwt.InvalidTokenError, ValueError, KeyError) as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token") from e
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found or disabled")
    return _pair(settings, user)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)):
    return user


@users_router.post("", response_model=UserOut, status_code=201)
async def create_user(
    body: UserCreate,
    request: Request,
    admin: User = Depends(require_role(Role.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    user = User(email=body.email.lower(), password_hash=hash_password(body.password), role=body.role)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered") from e
    await audit(
        session,
        "user.create",
        "user",
        entity_id=str(user.id),
        actor=admin.id,
        details={"role": body.role.value},
        ip=client_ip(request),
    )
    await session.commit()
    return user


@users_router.get("", response_model=list[UserOut])
async def list_users(_: User = Depends(require_role(Role.ADMIN)), session: AsyncSession = Depends(get_session)):
    return list((await session.execute(select(User).order_by(User.created_at))).scalars())
