from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import current_user, get_session
from atlas.api.schemas import ContractOut, InstrumentOut, MarketOverviewItem, SessionOut
from atlas.db.models import Instrument
from atlas.domain.instruments import INSTRUMENTS, Contract, contract_chain, session_at

router = APIRouter(prefix="/instruments", tags=["instruments"], dependencies=[Depends(current_user)])


def _contract_out(c: Contract) -> ContractOut:
    return ContractOut(
        root=c.root,
        symbol=c.symbol,
        long_symbol=c.long_symbol,
        year=c.year,
        month=c.month,
        last_trade_date=c.last_trade_date,
        first_notice_date=c.first_notice_date,
        roll_date=c.roll_date,
        source=c.source,
        executable=True,
    )


def _instrument_out(i: Instrument) -> InstrumentOut:
    return InstrumentOut(
        root=i.root,
        name=i.name,
        exchange=i.exchange,
        asset_class=i.asset_class,
        currency=i.currency,
        tick_size=i.tick_size,
        tick_value=i.tick_value,
        multiplier=i.multiplier,
        listed_months=i.listed_months,
        physically_delivered=i.physically_delivered,
    )


def _session_out(root: str, at: datetime) -> SessionOut:
    s = session_at(root, at)
    return SessionOut(
        root=root,
        at=at,
        session=s.session.value,
        is_open=s.is_open,
        trading_date=s.trading_date,
        reason=s.reason,
        source=s.source,
    )


async def _get(session: AsyncSession, root: str) -> Instrument:
    inst = await session.get(Instrument, root.upper())
    if inst is None or not inst.active or inst.root not in INSTRUMENTS:
        raise HTTPException(404, f"Unknown instrument '{root}'")
    return inst


@router.get("", response_model=list[InstrumentOut])
async def list_instruments(session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(Instrument).where(Instrument.active).order_by(Instrument.root))).scalars()
    return [_instrument_out(i) for i in rows if i.root in INSTRUMENTS]


@router.get("/overview", response_model=list[MarketOverviewItem])
async def overview(session: AsyncSession = Depends(get_session)):
    """Every active instrument with its current executable front contract and Globex session."""
    now = datetime.now(UTC)
    rows = (await session.execute(select(Instrument).where(Instrument.active).order_by(Instrument.root))).scalars()
    return [
        MarketOverviewItem(
            instrument=_instrument_out(i),
            front_contract=_contract_out(contract_chain(i.root, session_at(i.root, now).trading_date, 1)[0]),
            session=_session_out(i.root, now),
        )
        for i in rows
        if i.root in INSTRUMENTS
    ]


@router.get("/{root}", response_model=InstrumentOut)
async def get_instrument(root: str, session: AsyncSession = Depends(get_session)):
    return _instrument_out(await _get(session, root))


@router.get("/{root}/contracts", response_model=list[ContractOut])
async def contracts(
    root: str, on: date | None = None, count: int = Query(4, ge=1, le=12), session: AsyncSession = Depends(get_session)
):
    inst = await _get(session, root)
    on = on or session_at(inst.root, datetime.now(UTC)).trading_date  # Globex trade date, not the UTC date
    return [_contract_out(c) for c in contract_chain(inst.root, on, count)]


@router.get("/{root}/session", response_model=SessionOut)
async def session_status(root: str, at: datetime | None = None, session: AsyncSession = Depends(get_session)):
    inst = await _get(session, root)
    at = at or datetime.now(UTC)
    if at.tzinfo is None:
        raise HTTPException(422, "`at` must include a timezone offset")
    return _session_out(inst.root, at)
