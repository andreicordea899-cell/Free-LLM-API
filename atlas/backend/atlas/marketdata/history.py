"""Historical bar import (Phase 3): the bars the strategies are developed and replayed on.

For every tradable root the importer walks the executable-contract calendar over [start, end] and,
for each contract, fetches its 1-minute bars for the days it was the FRONT contract plus a warm-up
window before that (the next contract trades for weeks before the roll, so indicators on the new
contract start warm without any back-adjustment). Bars pass through the Phase 2 pipeline unchanged:
normalisation (contract mapping, session, expiry), validation (tick grid, OHLC, volume, duplicates,
ordering) and the writer (raw events, bars, quality events). They are labelled HISTORICAL.

Properties:
  * resumable: a contract window restarts after the newest bar already stored for it;
  * idempotent: bars are inserted with ON CONFLICT DO NOTHING;
  * length is a parameter (`months`, or explicit dates): 12 months now, 24 later, same code;
  * rate-limited by the provider (Massive Basic: 5 requests/minute).

Reference instruments (ZN) are imported here too, but outside the tradable pipeline: see
`reference.py` for why and for what is validated.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import text

from atlas.domain.instruments import INSTRUMENTS, Contract, front_contract

from .candles import TIMEFRAME_SECONDS
from .models import Bar, DataKind, ProviderEvent
from .pipeline import MarketDataPipeline
from .reference import REFERENCE, ReferenceContract, reference_front
from .repository import MarketDataWriter

log = logging.getLogger("atlas.marketdata.history")


@dataclass(frozen=True)
class FetchWindow:
    root: str
    symbol: str
    front_from: date  # first trading date as front contract
    front_to: date  # last trading date as front contract
    fetch_from: datetime  # UTC, includes warm-up
    fetch_to: datetime  # UTC, exclusive
    reference: bool = False


def _utc_midnight(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=UTC)


def _windows(root: str, start: date, end: date, warmup_days: int, front_of, reference: bool) -> list[FetchWindow]:
    """Group consecutive dates by their front contract. A Globex trading date starts the evening
    before, so each window opens one calendar day early and closes one day late."""
    out: list[FetchWindow] = []
    d, cur, first = start, None, start
    while d <= end:
        c = front_of(root, d)
        if cur is None:
            cur, first = c, d
        elif c.symbol != cur.symbol:
            out.append(_window(root, cur, first, d - timedelta(days=1), warmup_days, reference))
            cur, first = c, d
        d += timedelta(days=1)
    if cur is not None:
        out.append(_window(root, cur, first, end, warmup_days, reference))
    return out


def _window(root, c: Contract | ReferenceContract, first: date, last: date, warmup_days: int, ref: bool) -> FetchWindow:
    return FetchWindow(
        root=root,
        symbol=c.symbol,
        front_from=first,
        front_to=last,
        fetch_from=_utc_midnight(first - timedelta(days=warmup_days + 1)),
        fetch_to=_utc_midnight(last + timedelta(days=1)),
        reference=ref,
    )


def plan_windows(roots: list[str], start: date, end: date, warmup_days: int = 14) -> list[FetchWindow]:
    out: list[FetchWindow] = []
    for r in roots:
        if r in INSTRUMENTS:
            out += _windows(r, start, end, warmup_days, front_contract, False)
        elif r in REFERENCE:
            out += _windows(r, start, end, warmup_days, reference_front, True)
        else:
            raise ValueError(f"unknown root {r}: tradable {sorted(INSTRUMENTS)}, reference {sorted(REFERENCE)}")
    return out


def period(months: int, end: date) -> tuple[date, date]:
    """[start, end] covering `months` calendar months back from `end` (inclusive)."""
    if not 1 <= months <= 60:
        raise ValueError("months must be between 1 and 60")
    y, m = end.year, end.month - months
    while m <= 0:
        y, m = y - 1, m + 12
    day = min(end.day, 28)
    return date(y, m, day), end


@dataclass
class ImportReport:
    provider: str
    start: date
    end: date
    windows: list[dict] = field(default_factory=list)
    requests: int = 0

    def as_dict(self) -> dict:
        tot = {k: sum(w.get(k, 0) for w in self.windows) for k in ("received", "accepted", "rejected", "sent_to_db")}
        return {
            "provider": self.provider,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "data_kind": DataKind.HISTORICAL.value,
            "requests": self.requests,
            "totals": tot,
            "windows": self.windows,
        }


async def _stored_range(db, provider: str, w: FetchWindow) -> tuple[datetime | None, datetime | None]:
    async with db.sessionmaker() as s:
        r = await s.execute(
            text(
                """SELECT min(ts), max(ts) FROM market_bars WHERE provider = :p AND root = :root
                   AND contract_symbol = :c AND timeframe = '1m' AND series = 'contract'
                   AND ts >= :a AND ts < :b"""
            ),
            {"p": provider, "root": w.root, "c": w.symbol, "a": w.fetch_from, "b": w.fetch_to},
        )
        lo, hi = r.one()
        return lo, hi


def _segments(
    w: FetchWindow, lo: datetime | None, hi: datetime | None, step: timedelta
) -> list[tuple[datetime, datetime]]:
    """What may still be missing from a window, given the oldest and newest bar already stored: the
    head (a later run that starts earlier, 12 months extended to 24) and the tail (an interrupted
    run). Either costs at most one request when nothing is actually missing (weekend, after hours);
    no tolerance is applied, because a tolerance could skip real trading days."""
    if lo is None or hi is None:
        return [(w.fetch_from, w.fetch_to)]
    out = []
    if lo > w.fetch_from:
        out.append((w.fetch_from, lo))
    if hi + step < w.fetch_to:
        out.append((hi + step, w.fetch_to))
    return out


def _check_reference_bar(ev: ProviderEvent, root: str) -> str | None:
    spec = REFERENCE[root]
    o, h, lo, c = ev.open, ev.high, ev.low, ev.close
    if None in (o, h, lo, c) or min(o, h, lo, c) <= 0:
        return "missing or non-positive price"
    if not all(spec.is_valid_price(v) for v in (o, h, lo, c)):
        return f"price off the {spec.tick_size} grid"
    if h < max(o, c, lo) or lo > min(o, c, h):
        return "inconsistent OHLC"
    if ev.volume is None or ev.volume < 0:
        return "invalid volume"
    return None


async def import_history(
    db,
    provider,
    roots: list[str],
    start: date,
    end: date,
    *,
    warmup_days: int = 14,
    timeframe: str = "1m",
    resume: bool = True,
) -> dict:
    """Fetch and store the bars of every front-contract window. Returns a JSON-able report."""
    if timeframe not in TIMEFRAME_SECONDS:
        raise ValueError(f"unsupported timeframe {timeframe}")
    windows = plan_windows(roots, start, end, warmup_days)
    # the session check of every bar must see the authoritative / observed calendar entries
    from atlas.services.market_calendar import load_overrides

    async with db.sessionmaker() as s:
        await load_overrides(s)
    tradable = [r for r in roots if r in INSTRUMENTS]
    writer = MarketDataWriter(db.sessionmaker, provider.name)
    pipe = MarketDataPipeline(provider, tradable or list(INSTRUMENTS), writer, data_kind=DataKind.HISTORICAL)
    report = ImportReport(provider.name, start, end)
    step = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
    for w in windows:
        lo, hi = await _stored_range(db, provider.name, w) if resume else (None, None)
        segments = _segments(w, lo, hi, step)
        info = {
            "root": w.root,
            "contract": w.symbol,
            "reference": w.reference,
            "front_from": w.front_from.isoformat(),
            "front_to": w.front_to.isoformat(),
            "fetch_from": w.fetch_from.isoformat(),
            "fetch_to": w.fetch_to.isoformat(),
            "segments": [[a.isoformat(), b.isoformat()] for a, b in segments],
            "received": 0,
            "accepted": 0,
            "rejected": 0,
            "sent_to_db": 0,
            "pages": 0,
            "first_bar": None,
            "last_bar": None,
            "rejections": {},
        }
        report.windows.append(info)
        if not segments:
            info["skipped"] = "already stored"
            continue
        for seg_from, seg_to in segments:
            await _fetch_segment(provider, pipe, writer, w, info, report, timeframe, seg_from, seg_to)
    out = report.as_dict()
    out["quality_issues"] = {k[6:]: v for k, v in sorted(pipe.stats.items()) if k.startswith("issue:")}
    return out


async def _fetch_segment(provider, pipe, writer, w, info, report, timeframe, since, until) -> None:
    async for page in provider.historical_bar_pages(w.symbol, timeframe, since, until):
        info["pages"] += 1
        report.requests += 1
        for ev in page:
            info["received"] += 1
            if w.reference:
                why = _check_reference_bar(ev, w.root)
                if why is not None:
                    info["rejected"] += 1
                    info["rejections"][why] = info["rejections"].get(why, 0) + 1
                    continue
                writer.add_bar(_reference_bar(ev, w.root, provider.name))
                info["accepted"] += 1
            else:
                before = pipe.stats["rejected"]
                if await pipe.process(ev) is None and pipe.stats["rejected"] > before:
                    info["rejected"] += 1
                else:
                    info["accepted"] += 1
            ts = ev.ts_event.isoformat()
            info["first_bar"] = info["first_bar"] or ts
            info["last_bar"] = ts
        n_bars = len(writer.buf["bar"])
        if not await writer.flush():
            raise RuntimeError(f"database write failed: {writer.last_error}")
        info["sent_to_db"] += n_bars
        log.info("history_page", extra={"contract": w.symbol, "bars": len(page), "pages": info["pages"]})


def _reference_bar(ev: ProviderEvent, root: str, provider: str) -> Bar:
    session_end = (ev.raw or {}).get("session_end_date")
    td = date.fromisoformat(session_end) if session_end else ev.ts_event.date()
    return Bar(
        ts=ev.ts_event,
        timeframe=ev.timeframe or "1m",
        root=root,
        contract_symbol=ev.provider_symbol,
        provider=provider,
        data_kind=DataKind.HISTORICAL,
        open=ev.open,
        high=ev.high,
        low=ev.low,
        close=ev.close,
        volume=ev.volume or 0,
        trade_count=int(ev.size or 0),
        trading_date=td,
    )


__all__ = ["FetchWindow", "import_history", "period", "plan_windows"]
