"""Candle construction from validated trades, resampling and volume anomaly detection.

Rules:
  * bars are built only from ACCEPTED trades; a period without trades produces no bar (never a
    synthetic flat bar);
  * intraday bars are aligned to UTC epoch multiples of the timeframe; daily bars are the Globex
    trade date (18:00 ET -> 17:00 ET, holidays merged), so they match exchange settlement days;
  * a bar during which a sequence gap or a feed interruption happened carries has_gaps=True;
  * a trade for an already finalized bar is reported (LATE_TRADE) and does not rewrite the bar.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from atlas.domain.instruments import trading_day_schedule

from .models import Bar, DataKind, EventKind, MarketEvent, QualityEvent, QualityIssue, Severity

TIMEFRAME_SECONDS = {
    "1s": 1,
    "5s": 5,
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}
INTRADAY = [tf for tf in TIMEFRAME_SECONDS if tf != "1d"]


def bar_start(ts: datetime, timeframe: str) -> datetime:
    secs = TIMEFRAME_SECONDS[timeframe]
    epoch = int(ts.timestamp())
    return datetime.fromtimestamp(epoch - epoch % secs, tz=ts.tzinfo)


@dataclass
class _Open:
    bar: Bar
    end: datetime


class CandleBuilder:
    """Builds bars of one intraday timeframe from a stream of accepted trades (all contracts)."""

    def __init__(self, provider: str, data_kind: DataKind, timeframe: str = "1m", grace_s: float = 2.0):
        if timeframe not in INTRADAY:
            raise ValueError(f"unsupported builder timeframe {timeframe}")
        self.provider = provider
        self.data_kind = data_kind
        self.timeframe = timeframe
        self.span = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        self.grace = timedelta(seconds=grace_s)
        self._open: dict[str, _Open] = {}
        self._last_closed: dict[str, datetime] = {}

    def mark_gap(self, contract_symbol: str | None = None) -> None:
        """Called on a sequence gap or a feed interruption: the affected open bars are incomplete data."""
        for sym, ob in self._open.items():
            if contract_symbol is None or sym == contract_symbol:
                ob.bar.has_gaps = True

    def on_trade(self, ev: MarketEvent) -> tuple[list[Bar], list[QualityEvent]]:
        if ev.kind != EventKind.TRADE or ev.price is None or ev.size is None:
            return [], []
        start = bar_start(ev.ts_event, self.timeframe)
        done: list[Bar] = []
        ob = self._open.get(ev.contract_symbol)
        closed = self._last_closed.get(ev.contract_symbol)
        if (ob is not None and start < ob.bar.ts) or (ob is None and closed is not None and start <= closed):
            return [], [
                QualityEvent(
                    ts=ev.ts_recv,
                    provider=self.provider,
                    issue=QualityIssue.LATE_TRADE,
                    severity=Severity.WARNING,
                    root=ev.root,
                    contract_symbol=ev.contract_symbol,
                    message=f"trade at {ev.ts_event.isoformat()} arrived after its {self.timeframe} bar was closed",
                    details={"seq": ev.seq, "price": str(ev.price), "size": ev.size},
                )
            ]
        if ob is not None and start > ob.bar.ts:
            done.append(self._close(ev.contract_symbol))
            ob = None
        if ob is None:
            bar = Bar(
                ts=start,
                timeframe=self.timeframe,
                root=ev.root,
                contract_symbol=ev.contract_symbol,
                provider=self.provider,
                data_kind=self.data_kind,
                open=ev.price,
                high=ev.price,
                low=ev.price,
                close=ev.price,
                volume=ev.size,
                trade_count=1,
                trading_date=ev.trading_date,
                has_gaps=QualityIssue.SEQUENCE_GAP in ev.flags,
            )
            self._open[ev.contract_symbol] = _Open(bar, start + self.span)
        else:
            ob.bar.update(ev.price, ev.size)
            if QualityIssue.SEQUENCE_GAP in ev.flags:
                ob.bar.has_gaps = True
        return done, []

    def _close(self, sym: str) -> Bar:
        ob = self._open.pop(sym)
        self._last_closed[sym] = ob.bar.ts
        return ob.bar

    def flush(self, now: datetime) -> list[Bar]:
        """Close every bar whose period ended more than `grace` ago (call periodically)."""
        return [self._close(sym) for sym, ob in list(self._open.items()) if ob.end + self.grace <= now]

    def flush_all(self) -> list[Bar]:
        """End of stream (e.g. historical import): close everything that is still open."""
        out = []
        for sym in list(self._open):
            b = self._close(sym)
            b.complete = True
            out.append(b)
        return out

    def open_bars(self) -> list[Bar]:
        return [replace(ob.bar, complete=False) for ob in self._open.values()]


def bars_from_trades(events: list[MarketEvent], provider: str, data_kind: DataKind, timeframe: str = "1m") -> list[Bar]:
    b = CandleBuilder(provider, data_kind, timeframe)
    out: list[Bar] = []
    for ev in sorted(events, key=lambda e: (e.ts_event, e.seq or 0)):
        done, _ = b.on_trade(ev)
        out.extend(done)
    out.extend(b.flush_all())
    return sorted(out, key=lambda x: (x.contract_symbol, x.ts))


def resample(bars: list[Bar], timeframe: str, as_of: datetime | None = None) -> list[Bar]:
    """Aggregate finer bars of ONE series (same contract or same continuous series) into `timeframe`.
    A higher-timeframe bar is complete only when its whole period is in the past (`as_of`)."""
    if not bars:
        return []
    groups: dict[tuple, list[Bar]] = {}
    for b in sorted(bars, key=lambda x: x.ts):
        if timeframe == "1d":
            key = (b.contract_symbol, b.series, b.trading_date)
        else:
            if TIMEFRAME_SECONDS[timeframe] < TIMEFRAME_SECONDS[b.timeframe]:
                raise ValueError(f"cannot resample {b.timeframe} into finer {timeframe}")
            key = (b.contract_symbol, b.series, bar_start(b.ts, timeframe))
        groups.setdefault(key, []).append(b)
    out: list[Bar] = []
    for key, grp in groups.items():
        first = grp[0]
        if timeframe == "1d":
            sched = trading_day_schedule(first.root, first.trading_date)
            ts = sched.opens_at or first.ts
            end = sched.closes_at or (grp[-1].ts + timedelta(seconds=TIMEFRAME_SECONDS[grp[-1].timeframe]))
        else:
            ts = key[2]
            end = ts + timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        out.append(
            Bar(
                ts=ts,
                timeframe=timeframe,
                root=first.root,
                contract_symbol=first.contract_symbol,
                provider=first.provider,
                data_kind=first.data_kind,
                open=first.open,
                high=max(b.high for b in grp),
                low=min(b.low for b in grp),
                close=grp[-1].close,
                volume=sum(b.volume for b in grp),
                trade_count=sum(b.trade_count for b in grp),
                trading_date=first.trading_date,
                series=first.series,
                source_contract=grp[-1].source_contract,
                has_gaps=any(b.has_gaps for b in grp),
                complete=all(b.complete for b in grp) and (as_of is None or end <= as_of),
            )
        )
    return sorted(out, key=lambda x: x.ts)


def abnormal_volume(bars: list[Bar], window: int = 60, threshold: float = 6.0) -> list[int]:
    """Indices of bars whose volume is a robust outlier (median/MAD z-score) versus the previous
    `window` bars of the same series. Uses only past bars (no look-ahead)."""
    out = []
    for i in range(window, len(bars)):
        hist = [b.volume for b in bars[i - window : i]]
        med = statistics.median(hist)
        mad = statistics.median(abs(v - med) for v in hist) or 1.0
        if (bars[i].volume - med) / (1.4826 * mad) > threshold:
            out.append(i)
    return out
