from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import current_user, get_session
from atlas.api.schemas import SignalOut
from atlas.db.models import Signal, SignalEvent, SignalStatus

router = APIRouter(prefix="/signals", tags=["signals"], dependencies=[Depends(current_user)])


@router.get("", response_model=list[SignalOut])
async def list_signals(
    root: str | None = None,
    status: list[SignalStatus] | None = Query(None),
    include_simulated: bool = False,
    limit: int = Query(50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
):
    q = select(Signal).order_by(Signal.created_at.desc()).limit(limit)
    if root:
        q = q.where(Signal.root == root.upper())
    if status:
        q = q.where(Signal.status.in_(status))
    if not include_simulated:
        q = q.where(Signal.is_simulated.is_(False))
    return list((await session.execute(q)).scalars())


@router.get("/{signal_id}", response_model=SignalOut)
async def get_signal(signal_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    sig = await session.get(Signal, signal_id)
    if sig is None:
        raise HTTPException(404, "Signal not found")
    return sig


@router.get("/{signal_id}/events")
async def signal_events(signal_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    rows = await session.execute(select(SignalEvent).where(SignalEvent.signal_id == signal_id).order_by(SignalEvent.id))
    return [
        {"ts": e.ts, "from": e.from_status, "to": e.to_status, "reason": e.reason, "payload": e.payload}
        for e in rows.scalars()
    ]
