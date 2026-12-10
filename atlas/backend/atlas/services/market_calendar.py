"""Calendar and contract metadata services: authoritative overrides, session metadata table and
reconciliation of the computed calendar / contract dates with exchange or provider data."""

from __future__ import annotations

import json
import time as time_mod
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.db.models import CalendarOverrideRow
from atlas.domain import calendar as cal
from atlas.domain.instruments import INSTRUMENTS, computed_day_schedule, contract_for, trading_day_schedule
from atlas.marketdata.provider import ContractDefinition
from atlas.marketdata.symbols import map_contract

_loaded_at: float | None = None
OVERRIDES_MAX_AGE_S = 60.0


async def load_overrides(session: AsyncSession) -> int:
    global _loaded_at
    rows = (await session.execute(select(CalendarOverrideRow))).scalars().all()
    cal.set_overrides(
        [cal.CalendarOverride(r.day, r.root, cal.DayKind(r.kind), r.halt_et, r.source, r.reference) for r in rows]
    )
    _loaded_at = time_mod.monotonic()
    return len(rows)


async def ensure_overrides(session: AsyncSession, max_age_s: float = OVERRIDES_MAX_AGE_S) -> None:
    """API processes reload authoritative calendar overrides at most every `max_age_s`, so a change
    made through one process (or the CLI) reaches every process within that time."""
    if _loaded_at is None or time_mod.monotonic() - _loaded_at > max_age_s:
        await load_overrides(session)


async def sync_trading_sessions(session: AsyncSession, start: date, end: date, roots: list[str] | None = None) -> int:
    """(Re)generate session metadata rows from the calendar (overrides included)."""
    n = 0
    d = start
    rows = []
    while d <= end:
        if d.weekday() < 5:
            for root in roots or list(INSTRUMENTS):
                s = trading_day_schedule(root, d)
                rows.append(
                    {
                        "root": root,
                        "trading_date": d,
                        "kind": s.kind,
                        "opens_at": s.opens_at,
                        "closes_at": s.closes_at,
                        "segments": json.dumps(
                            [
                                {"start": g.start.isoformat(), "end": g.end.isoformat(), "session": g.session.value}
                                for g in s.segments
                            ]
                        ),
                        "source": s.source,
                    }
                )
        d += timedelta(days=1)
    if rows:
        await session.execute(
            text("""INSERT INTO trading_sessions (root, trading_date, kind, opens_at, closes_at, segments, source)
                    VALUES (:root, :trading_date, :kind, :opens_at, :closes_at, CAST(:segments AS jsonb), :source)
                    ON CONFLICT (root, trading_date) DO UPDATE SET kind = EXCLUDED.kind, opens_at = EXCLUDED.opens_at,
                    closes_at = EXCLUDED.closes_at, segments = EXCLUDED.segments, source = EXCLUDED.source,
                    generated_at = now()"""),
            rows,
        )
        n = len(rows)
    await session.commit()
    return n


def calendar_differences(root: str, start: date, end: date) -> list[dict]:
    """Where the loaded authoritative overrides disagree with the computed calendar."""
    out = []
    for o in cal.active_overrides():
        if not (start <= o.day <= end) or o.root not in (root, "*"):
            continue
        c = computed_day_schedule(root, o.day)
        if (c.kind, c.halt_et) != (o.kind, o.halt_et):
            out.append(
                {
                    "day": o.day.isoformat(),
                    "root": root,
                    "computed": {"kind": c.kind.value, "halt_et": c.halt_et.isoformat() if c.halt_et else None},
                    "authoritative": {
                        "kind": o.kind.value,
                        "halt_et": o.halt_et.isoformat() if o.halt_et else None,
                        "source": o.source,
                        "reference": o.reference,
                    },
                }
            )
    return out


async def reconcile_contracts(session: AsyncSession, defs: list[ContractDefinition], provider: str) -> list[dict]:
    """Compare provider contract definitions with the computed contract calendar and specs.
    Provider values are stored on the contract row (date_source becomes 'provider' for the expiry)
    and every disagreement is returned (and should be logged as a quality event by the caller)."""
    mismatches = []
    now = datetime.now(UTC)
    for d in defs:
        try:
            c = map_contract(d.symbol, now.date()).contract
        except ValueError:
            mismatches.append({"symbol": d.symbol, "field": "symbol", "computed": None, "provider": d.symbol})
            continue
        spec = INSTRUMENTS[c.root]
        diffs = {}
        if d.expiration is not None and d.expiration.date() != c.last_trade_date:
            diffs["last_trade_date"] = {
                "computed": c.last_trade_date.isoformat(),
                "provider": d.expiration.date().isoformat(),
            }
        if d.tick_size is not None and str(spec.tick_size.normalize()) != str(
            type(spec.tick_size)(d.tick_size).normalize()
        ):
            diffs["tick_size"] = {"computed": str(spec.tick_size), "provider": d.tick_size}
        await session.execute(
            text("""UPDATE contracts SET provider_expiration = :exp, provider_tick_size = :tick, reconciled_at = now(),
                    reconciliation = CAST(:rec AS jsonb) WHERE root = :root AND year = :y AND month = :m"""),
            {
                "exp": d.expiration,
                "tick": d.tick_size,
                "rec": json.dumps({"provider": provider, "differences": diffs}),
                "root": c.root,
                "y": c.year,
                "m": c.month,
            },
        )
        for field, v in diffs.items():
            mismatches.append({"symbol": c.symbol, "field": field, **v})
    await session.commit()
    return mismatches


def contract_metadata(root: str, symbol: str) -> dict:
    c = map_contract(symbol, datetime.now(UTC).date()).contract
    spec = INSTRUMENTS[root]
    return {
        "symbol": c.symbol,
        "last_trade_date": c.last_trade_date.isoformat(),
        "roll_date": c.roll_date.isoformat(),
        "first_notice_date": c.first_notice_date.isoformat() if c.first_notice_date else None,
        "tick_size": str(spec.tick_size),
        "tick_value": str(spec.tick_value),
        "multiplier": str(spec.multiplier),
        "executable": True,
        "source": contract_for(root, c.year, c.month).source,
    }
