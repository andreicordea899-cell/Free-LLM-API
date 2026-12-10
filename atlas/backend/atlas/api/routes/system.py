from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import client_ip, current_user, get_session, get_settings_dep, require_role
from atlas.api.schemas import EmergencyStopIn, TradingModeIn, TradingModeOut
from atlas.core.config import Settings
from atlas.core.security import Role
from atlas.db.models import TradingMode, User
from atlas.services import system as sysvc
from atlas.services.audit import audit

router = APIRouter(prefix="/system", tags=["system"])
ENABLE_PHRASE = "ENABLE CONFIRM & EXECUTE"


@router.get("/status")
async def status(
    request: Request,
    _: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
):
    return await sysvc.system_status(session, settings, getattr(request.app.state, "feed_registry", None))


@router.get("/trading-mode", response_model=TradingModeOut)
async def get_mode(_: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return TradingModeOut(mode=await sysvc.trading_mode(session))


@router.put("/trading-mode", response_model=TradingModeOut)
async def set_mode(
    body: TradingModeIn,
    request: Request,
    admin: User = Depends(require_role(Role.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    """SIGNAL_ONLY is the default. Switching to CONFIRM_AND_EXECUTE needs an admin AND the exact
    confirmation phrase; even then every order still needs a per-trade confirmation."""
    if body.mode is TradingMode.CONFIRM_AND_EXECUTE and body.confirmation != ENABLE_PHRASE:
        raise HTTPException(422, f"To enable execution mode send confirmation='{ENABLE_PHRASE}'")
    previous = await sysvc.trading_mode(session)
    await sysvc.set_setting(session, "trading_mode", {"mode": body.mode.value}, actor=admin.id)
    await audit(
        session,
        "system.trading_mode",
        "system_settings",
        entity_id="trading_mode",
        actor=admin.id,
        details={"from": previous.value, "to": body.mode.value},
        ip=client_ip(request),
    )
    await session.commit()
    await request.app.state.hub.publish({"type": "status", "trading_mode": body.mode.value})
    return TradingModeOut(mode=body.mode)


@router.put("/emergency-stop")
async def emergency_stop(
    body: EmergencyStopIn,
    request: Request,
    user: User = Depends(require_role(Role.TRADER)),
    session: AsyncSession = Depends(get_session),
):
    """Any trader can ACTIVATE the emergency stop; only an admin can release it."""
    if not body.active and user.role.value != Role.ADMIN.value:
        raise HTTPException(403, "Only an admin can release the emergency stop")
    await sysvc.set_setting(session, "emergency_stop", {"active": body.active, "reason": body.reason}, actor=user.id)
    await audit(
        session,
        "system.emergency_stop",
        "system_settings",
        entity_id="emergency_stop",
        actor=user.id,
        details={"active": body.active, "reason": body.reason},
        ip=client_ip(request),
    )
    await session.commit()
    await request.app.state.hub.publish({"type": "status", "emergency_stop": body.active})
    return {"active": body.active}
