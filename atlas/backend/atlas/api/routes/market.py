"""Market data API (Phase 2): feed status, bars, ticks, data quality, sessions and calendar.

Every response says what kind of data it is (live / delayed / historical / simulated) and whether
the series is executable. Continuous series are analysis-only and are labelled as such.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import client_ip, current_user, get_session, get_settings_dep, require_role
from atlas.core.config import Settings
from atlas.core.security import Role
from atlas.db.models import CalendarOverrideRow, Contract, MarketBar, SeriesKind, User
from atlas.domain import calendar as cal
from atlas.domain.instruments import INSTRUMENTS, computed_day_schedule, front_contract_at, trading_day_schedule
from atlas.marketdata.candles import TIMEFRAME_SECONDS, resample
from atlas.marketdata.models import Bar, DataKind
from atlas.marketdata.providers.registry import KNOWN, describe_known
from atlas.marketdata.symbols import SymbolError, map_contract
from atlas.services.audit import audit
from atlas.services.market_calendar import calendar_differences, ensure_overrides, load_overrides
from atlas.services.market_status import aggregate_state, configured_name, feed_view, feed_views, provider_info

router = APIRouter(prefix="/market", tags=["market"], dependencies=[Depends(current_user)])

MAX_BARS = 5000
MAX_TICKS = 1000
MAX_RANGE_DAYS = 120


def _root(root: str) -> str:
    r = root.upper()
    if r not in INSTRUMENTS:
        raise HTTPException(404, f"Unknown instrument '{root}'")
    return r


def _registry(request: Request):
    return getattr(request.app.state, "feed_registry", None)


def _utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    if d.tzinfo is None:
        raise HTTPException(422, "timestamps must include a UTC offset (e.g. 2026-12-08T15:00:00Z)")
    return d.astimezone(UTC)


# --- feed status ------------------------------------------------------------------------------------------
@router.get("/status")
async def market_status(
    request: Request, session: AsyncSession = Depends(get_session), settings: Settings = Depends(get_settings_dep)
):
    """Feed state for every configured instrument. `usable_for_signals` is the data gate that signal
    generation (Phase 3+) must respect: only LIVE data, healthy feed, no recent unrecovered gap."""
    await ensure_overrides(session)
    views = await feed_views(_registry(request), settings)
    return {
        "time": datetime.now(UTC).isoformat(),
        "state": aggregate_state(configured_name(settings), views),
        "provider": provider_info(settings),
        "instruments": views,
    }


@router.get("/providers")
async def providers(settings: Settings = Depends(get_settings_dep)):
    """Adapters this build contains and how far each was verified. See docs/PROVIDERS.md."""
    configured = set(settings.providers) or {"none"}
    return [{"name": n, "configured": n in configured, **describe_known(n, settings)} for n in KNOWN]


@router.get("/{root}/status")
async def instrument_status(
    root: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
):
    r = _root(root)
    await ensure_overrides(session)
    return await feed_view(_registry(request), settings, r)


# --- bars ---------------------------------------------------------------------------------------------------
def _to_bar(m: MarketBar) -> Bar:
    return Bar(
        ts=m.ts,
        timeframe=m.timeframe,
        root=m.root,
        contract_symbol=m.contract_symbol,
        provider=m.provider,
        data_kind=DataKind(m.quality.value),
        open=m.open,
        high=m.high,
        low=m.low,
        close=m.close,
        volume=m.volume,
        trade_count=m.trade_count or 0,
        trading_date=m.trading_date or m.ts.date(),
        series=m.series.value,
        source_contract=m.source_contract,
        has_gaps=m.has_gaps,
        complete=m.complete,
    )


def _bar_out(b: Bar) -> dict:
    return {
        "ts": b.ts.isoformat(),
        "trading_date": b.trading_date.isoformat(),
        "open": str(b.open),
        "high": str(b.high),
        "low": str(b.low),
        "close": str(b.close),
        "volume": b.volume,
        "trade_count": b.trade_count,
        "has_gaps": b.has_gaps,
        "complete": b.complete,
        "data_kind": b.data_kind.value,
        "source_contract": b.source_contract,
    }


@router.get("/{root}/bars")
async def bars(
    root: str,
    timeframe: str = Query("1m"),
    series: SeriesKind = Query(SeriesKind.CONTRACT),
    contract: str | None = Query(None, description="contract symbol, e.g. ESZ6 (default: current front contract)"),
    provider: str | None = Query(None, description="required when bars from several providers exist"),
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = Query(500, ge=1, le=MAX_BARS),
    session: AsyncSession = Depends(get_session),
):
    """OHLCV bars. Bars are built only from accepted trades; minutes without trades have no bar
    (gaps are never filled). Higher timeframes are aggregated from the finest stored timeframe."""
    r = _root(root)
    if timeframe not in TIMEFRAME_SECONDS:
        raise HTTPException(422, f"timeframe must be one of {list(TIMEFRAME_SECONDS)}")
    end = _utc(end) or datetime.now(UTC)
    start = _utc(start) or end - timedelta(seconds=TIMEFRAME_SECONDS[timeframe] * limit)
    if start >= end or end - start > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(422, f"start must be before end and the range at most {MAX_RANGE_DAYS} days")

    if series is SeriesKind.CONTRACT:
        try:
            symbol = (
                map_contract(contract, end.date()).contract.symbol if contract else front_contract_at(r, end).symbol
            )
        except SymbolError as e:
            raise HTTPException(422, f"'{contract}' is not an executable contract ({e.reason})") from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        if not symbol.startswith(r):
            raise HTTPException(422, f"{symbol} is not a {r} contract")
    else:
        if contract:
            raise HTTPException(422, "continuous series have no contract; omit 'contract'")
        symbol = ""

    base = select(MarketBar).where(MarketBar.root == r, MarketBar.series == series, MarketBar.contract_symbol == symbol)
    avail = (
        await session.execute(
            select(MarketBar.provider, MarketBar.timeframe)
            .where(MarketBar.root == r, MarketBar.series == series, MarketBar.contract_symbol == symbol)
            .where(MarketBar.ts >= start - timedelta(days=1), MarketBar.ts < end)
            .distinct()
        )
    ).all()
    providers = sorted({p for p, _ in avail})
    if provider is None:
        if len(providers) > 1:
            raise HTTPException(422, f"bars from several providers exist ({providers}); choose one with 'provider'")
        provider = providers[0] if providers else None
    tfs = sorted(
        {tf for p, tf in avail if p == provider and TIMEFRAME_SECONDS[tf] <= TIMEFRAME_SECONDS[timeframe]},
        key=lambda t: TIMEFRAME_SECONDS[t],
    )
    out = {
        "root": r,
        "series": series.value,
        "contract_symbol": symbol or None,
        "executable": series is SeriesKind.CONTRACT,
        "provider": provider,
        "timeframe": timeframe,
        "source_timeframe": None,
        "bars": [],
    }
    if series is not SeriesKind.CONTRACT:
        out["note"] = "continuous series: for analysis only, never executable"
    if provider is None or not tfs:
        return out
    src_tf = timeframe if timeframe in tfs else tfs[-1]  # coarsest stored timeframe that divides the request
    out["source_timeframe"] = src_tf
    q = base.where(MarketBar.provider == provider, MarketBar.timeframe == src_tf)
    if src_tf == timeframe:
        rows = (
            await session.execute(
                q.where(MarketBar.ts >= start, MarketBar.ts < end).order_by(MarketBar.ts.desc()).limit(limit)
            )
        ).scalars()
        result = sorted((_to_bar(m) for m in rows), key=lambda b: b.ts)
    else:
        # Fetch whole aggregation periods so the first and last bars are not silently truncated.
        if timeframe == "1d":
            q = q.where(MarketBar.trading_date >= start.date(), MarketBar.trading_date <= end.date())
        else:
            q = q.where(MarketBar.ts >= start - timedelta(seconds=TIMEFRAME_SECONDS[timeframe]), MarketBar.ts < end)
        rows = (await session.execute(q.order_by(MarketBar.ts).limit(MAX_BARS * 60))).scalars()
        result = [b for b in resample([_to_bar(m) for m in rows], timeframe, as_of=datetime.now(UTC)) if b.ts < end][
            -limit:
        ]
    kinds = sorted({b.data_kind.value for b in result})
    out["data_kinds"] = kinds
    out["bars"] = [_bar_out(b) for b in result]
    return out


# --- ticks --------------------------------------------------------------------------------------------------
@router.get("/{root}/ticks")
async def ticks(
    root: str,
    contract: str | None = None,
    kind: Literal["trade", "quote"] = "trade",
    limit: int = Query(200, ge=1, le=MAX_TICKS),
    before: datetime | None = None,
    session: AsyncSession = Depends(get_session),
):
    """Latest validated trades (or top-of-book quotes), newest first. Rejected events are not here;
    they are in market_events_raw and the quality log."""
    r = _root(root)
    before = _utc(before) or datetime.now(UTC) + timedelta(days=1)
    try:
        # Default: the executable front contract at that time (never a mix of contracts).
        symbol = (
            map_contract(contract, before.date()).contract.symbol
            if contract
            else front_contract_at(r, min(before, datetime.now(UTC))).symbol
        )
    except SymbolError as e:
        raise HTTPException(422, f"'{contract}' is not an executable contract ({e.reason})") from e
    if not symbol.startswith(r):
        raise HTTPException(422, f"{symbol} is not a {r} contract")
    params = {"root": r, "before": before, "limit": limit, "sym": symbol}
    where = "root = :root AND ts_event < :before AND contract_symbol = :sym"
    if kind == "trade":
        sql = f"""SELECT ts_event, ts_recv, provider, contract_symbol, seq, price, size, aggressor,
                  data_kind::text AS data_kind, flags FROM market_ticks WHERE {where}
                  ORDER BY ts_event DESC LIMIT :limit"""
    else:
        sql = f"""SELECT ts_event, ts_recv, provider, contract_symbol, seq, bid, ask, bid_size, ask_size,
                  data_kind::text AS data_kind, flags FROM market_quotes WHERE {where}
                  ORDER BY ts_event DESC LIMIT :limit"""
    rows = (await session.execute(text(sql), params)).mappings().all()
    out = []
    for row in rows:
        d = dict(row)
        for k in ("ts_event", "ts_recv"):
            d[k] = d[k].isoformat()
        for k in ("price", "bid", "ask"):
            if d.get(k) is not None:
                d[k] = str(d[k])
        d["flags"] = list(d["flags"] or [])
        out.append(d)
    return {"root": r, "contract_symbol": symbol, "kind": kind, "events": out}


# --- data quality -------------------------------------------------------------------------------------------
@router.get("/quality")
async def quality(
    root: str | None = None,
    severity: Literal["info", "warning", "error", "critical"] | None = None,
    issue: str | None = Query(None, max_length=48),
    since: datetime | None = None,
    limit: int = Query(100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
):
    """Quality log (append-only), newest first, plus counts per issue over the same window."""
    since = _utc(since) or datetime.now(UTC) - timedelta(hours=24)
    cond = ["ts >= :since"]
    params: dict = {"since": since, "limit": limit}
    if root:
        cond.append("root = :root")
        params["root"] = _root(root)
    if severity:
        cond.append("severity = :sev")
        params["sev"] = severity
    if issue:
        cond.append("issue = :issue")
        params["issue"] = issue
    where = " AND ".join(cond)
    rows = (
        await session.execute(
            text(f"""SELECT id, ts, provider, root, contract_symbol, issue, severity, message, details
                     FROM data_quality_events WHERE {where} ORDER BY ts DESC, id DESC LIMIT :limit"""),
            params,
        )
    ).mappings()
    counts = (
        await session.execute(
            text(f"SELECT issue, severity, count(*) AS n FROM data_quality_events WHERE {where} GROUP BY 1, 2"),
            params,
        )
    ).mappings()
    return {
        "since": since.isoformat(),
        "counts": [dict(c) for c in counts],
        "events": [{**dict(r), "ts": r["ts"].isoformat()} for r in rows],
    }


# --- sessions and calendar ------------------------------------------------------------------------------------
def _schedule_out(root: str, d: date) -> dict:
    s = trading_day_schedule(root, d)
    return {
        "trading_date": d.isoformat(),
        "kind": s.kind,
        "source": s.source,
        "opens_at": s.opens_at.isoformat() if s.opens_at else None,
        "closes_at": s.closes_at.isoformat() if s.closes_at else None,
        "segments": [
            {"start": g.start.isoformat(), "end": g.end.isoformat(), "session": g.session.value} for g in s.segments
        ],
    }


@router.get("/{root}/sessions")
async def sessions(
    root: str,
    start: date | None = None,
    end: date | None = None,
    session: AsyncSession = Depends(get_session),
):
    """Globex trade dates with their open segments (UTC): ETH, RTH, maintenance excluded,
    weekends/holidays closed, early closes. `source` says whether a day comes from the computed
    calendar or an authoritative override."""
    r = _root(root)
    await ensure_overrides(session)
    start = start or datetime.now(UTC).date()
    end = end or start + timedelta(days=7)
    if end < start or (end - start).days > 62:
        raise HTTPException(422, "end must be after start and the range at most 62 days")
    days = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            days.append(_schedule_out(r, d))
        d += timedelta(days=1)
    return {"root": r, "timezone": "UTC", "exchange_timezone": "America/New_York", "days": days}


@router.get("/{root}/calendar")
async def calendar(
    root: str,
    year: int = Query(None, ge=2020, le=2035),
    session: AsyncSession = Depends(get_session),
):
    """Authoritative overrides, where they differ from the computed calendar, and the contract
    reconciliation with provider metadata."""
    r = _root(root)
    await load_overrides(session)
    year = year or datetime.now(UTC).year
    start, end = date(year, 1, 1), date(year, 12, 31)
    overrides = (
        await session.execute(
            select(CalendarOverrideRow)
            .where(CalendarOverrideRow.root.in_([r, "*"]), CalendarOverrideRow.day.between(start, end))
            .order_by(CalendarOverrideRow.day)
        )
    ).scalars()
    contracts = (
        await session.execute(select(Contract).where(Contract.root == r).order_by(Contract.last_trade_date).limit(12))
    ).scalars()
    return {
        "root": r,
        "year": year,
        "computed_special_days": [
            {
                "day": d.isoformat(),
                "kind": (c := computed_day_schedule(r, d)).kind.value,
                "halt_et": c.halt_et.isoformat() if c.halt_et else None,
                "source": "computed",
            }
            for d in sorted(
                cal.full_closure_holidays(year) | cal.abbreviated_session_holidays(year) | cal.early_close_dates(year)
            )
        ],
        "overrides": [
            {
                "id": o.id,
                "day": o.day.isoformat(),
                "root": o.root,
                "kind": o.kind.value,
                "halt_et": o.halt_et.isoformat() if o.halt_et else None,
                "source": o.source,
                "reference": o.reference,
            }
            for o in overrides
        ],
        "differences": calendar_differences(r, start, end),
        "contracts": [
            {
                "symbol": c.symbol,
                "last_trade_date": c.last_trade_date.isoformat(),
                "first_notice_date": c.first_notice_date.isoformat() if c.first_notice_date else None,
                "roll_date": c.roll_date.isoformat(),
                "date_source": c.date_source.value,
                "provider_expiration": c.provider_expiration.isoformat() if c.provider_expiration else None,
                "reconciled_at": c.reconciled_at.isoformat() if c.reconciled_at else None,
                "reconciliation": c.reconciliation or None,
            }
            for c in contracts
        ],
    }


class OverrideIn(BaseModel):
    day: date
    root: str = Field(pattern=r"^([A-Z]{1,4}|\*)$")
    kind: Literal["closed", "abbreviated", "early_close", "normal"]
    halt_et: time | None = None
    source: Literal["cme_official", "provider", "admin"]
    reference: str = Field(min_length=3, max_length=500, description="notice URL or document name")

    @model_validator(mode="after")
    def _check(self):
        if self.root != "*" and self.root not in INSTRUMENTS:
            raise ValueError(f"unknown root {self.root}")
        if self.kind in ("abbreviated", "early_close") and self.halt_et is None:
            raise ValueError("halt_et (ET wall clock) is required for abbreviated / early_close days")
        if self.kind in ("closed", "normal") and self.halt_et is not None:
            raise ValueError("halt_et only applies to abbreviated / early_close days")
        return self


@router.post("/calendar/overrides", status_code=201)
async def add_override(
    body: OverrideIn,
    request: Request,
    admin: User = Depends(require_role(Role.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    """Record an authoritative calendar entry (e.g. from a CME holiday notice). It wins over the
    computed calendar for that day; the difference stays visible in /calendar."""
    row = CalendarOverrideRow(
        day=body.day,
        root=body.root,
        kind=cal.DayKind(body.kind),
        halt_et=body.halt_et,
        source=body.source,
        reference=body.reference,
        created_by=admin.id,
    )
    exists = await session.scalar(
        select(CalendarOverrideRow.id).where(CalendarOverrideRow.day == body.day, CalendarOverrideRow.root == body.root)
    )
    if exists is not None:
        raise HTTPException(409, f"an override for {body.root} on {body.day} already exists (id {exists})")
    session.add(row)
    await session.flush()
    await audit(
        session,
        "market.calendar_override.add",
        "calendar_overrides",
        entity_id=str(row.id),
        actor=admin.id,
        details=body.model_dump(mode="json"),
        ip=client_ip(request),
    )
    await session.commit()
    await load_overrides(session)
    return {"id": row.id, **body.model_dump(mode="json")}


@router.delete("/calendar/overrides/{override_id}", status_code=204)
async def delete_override(
    override_id: int,
    request: Request,
    admin: User = Depends(require_role(Role.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(CalendarOverrideRow, override_id)
    if row is None:
        raise HTTPException(404, "override not found")
    details = {"day": row.day.isoformat(), "root": row.root, "kind": row.kind.value, "source": row.source}
    await session.execute(delete(CalendarOverrideRow).where(CalendarOverrideRow.id == override_id))
    await audit(
        session,
        "market.calendar_override.delete",
        "calendar_overrides",
        entity_id=str(override_id),
        actor=admin.id,
        details=details,
        ip=client_ip(request),
    )
    await session.commit()
    await load_overrides(session)
