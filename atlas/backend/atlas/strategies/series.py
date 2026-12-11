"""Bar series for the strategies: 1-minute contract bars resampled to the analysis timeframes, and
causal slicing at a point in time.

Each resampled bar has a CLOSE TIME (the end of its window, or the session close for daily bars).
`upto(as_of)` keeps the bars whose close time is <= as_of, so a strategy never sees a bar that was
still forming at as_of. Resampling uses only the 1-minute bars inside each window: a window with
missing minutes is still built from what exists and flagged in `gaps` (data is never invented).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np

TF_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60}


@dataclass(frozen=True)
class BarSeries:
    timeframe: str
    open_time: np.ndarray  # datetime64[s] UTC
    close_time: np.ndarray  # datetime64[s] UTC; a bar is known from this time
    trading_date: np.ndarray  # int: date.toordinal()
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    minutes: np.ndarray  # number of 1-minute bars inside (gaps = fewer than the window length)

    def __len__(self) -> int:
        return len(self.close)

    def upto(self, as_of: datetime) -> BarSeries:
        k = int(np.searchsorted(self.close_time, np.datetime64(_naive(as_of), "s"), side="right"))
        return self.head(k)

    def head(self, k: int) -> BarSeries:
        return BarSeries(
            self.timeframe,
            *(
                getattr(self, f)[:k]
                for f in (
                    "open_time",
                    "close_time",
                    "trading_date",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "minutes",
                )
            ),
        )

    def tail(self, k: int) -> BarSeries:
        k = min(k, len(self))
        return BarSeries(
            self.timeframe,
            *(
                getattr(self, f)[len(self) - k :]
                for f in (
                    "open_time",
                    "close_time",
                    "trading_date",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "minutes",
                )
            ),
        )

    def last_close_time(self) -> datetime | None:
        if not len(self):
            return None
        return self.close_time[-1].astype("datetime64[s]").astype(datetime).replace(tzinfo=UTC)


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(tzinfo=None)


def from_minute_rows(rows: list[tuple]) -> BarSeries:
    """rows: (ts_open: datetime UTC, trading_date: date, open, high, low, close, volume), oldest first,
    one per minute (as stored in market_bars)."""
    n = len(rows)
    ot = np.array([_naive(r[0]) for r in rows], dtype="datetime64[s]") if n else np.array([], "datetime64[s]")
    return BarSeries(
        "1m",
        ot,
        ot + np.timedelta64(60, "s"),
        np.array([r[1].toordinal() for r in rows], dtype=np.int64),
        np.array([float(r[2]) for r in rows]),
        np.array([float(r[3]) for r in rows]),
        np.array([float(r[4]) for r in rows]),
        np.array([float(r[5]) for r in rows]),
        np.array([float(r[6]) for r in rows]),
        np.ones(n, dtype=np.int64),
    )


def _aggregate(m: BarSeries, keys: np.ndarray, open_t: np.ndarray, close_t: np.ndarray, tf: str) -> BarSeries:
    if len(m) == 0:
        return BarSeries(
            tf,
            *(
                np.array([], dtype=a.dtype)
                for a in (
                    m.open_time,
                    m.close_time,
                    m.trading_date,
                    m.open,
                    m.high,
                    m.low,
                    m.close,
                    m.volume,
                    m.minutes,
                )
            ),
        )
    starts = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]])
    ends = np.r_[starts[1:], len(keys)]
    return BarSeries(
        tf,
        open_t[starts],
        close_t[starts],
        m.trading_date[ends - 1],
        m.open[starts],
        np.maximum.reduceat(m.high, starts),
        np.minimum.reduceat(m.low, starts),
        m.close[ends - 1],
        np.add.reduceat(m.volume, starts),
        np.add.reduceat(m.minutes, starts),
    )


def resample(m: BarSeries, tf: str) -> BarSeries:
    """1-minute bars -> `tf` bars aligned to UTC multiples of the window (CME sessions open on the
    hour, so 5m..1h windows never straddle a session open). A window never mixes trading dates."""
    if tf == "1m":
        return m
    mins = TF_MINUTES[tf]
    sec = mins * 60
    t = m.open_time.astype("int64")
    bucket = t // sec
    keys = bucket * 100_000 + (m.trading_date % 100_000)
    open_t = (bucket * sec).astype("datetime64[s]")
    return _aggregate(m, keys, open_t, open_t + np.timedelta64(sec, "s"), tf)


def daily(m: BarSeries, session_close) -> BarSeries:
    """1-minute bars -> one bar per trading date, known at the session close `session_close(date)`
    (a datetime UTC) - never earlier, even if the last minute of data came early."""
    if len(m) == 0:
        return _aggregate(m, m.trading_date, m.open_time, m.close_time, "1d")
    td = m.trading_date
    closes = {}
    for d in np.unique(td):
        c = session_close(date.fromordinal(int(d)))
        last_minute = m.close_time[td == d].max()
        # no scheduled close (should not happen for a date with bars): the day is known after its
        # last minute, and never before the scheduled close when there is one
        closes[int(d)] = max(np.datetime64(_naive(c), "s"), last_minute) if c else last_minute
    close_t = np.array([closes[int(d)] for d in td], dtype="datetime64[s]")
    return _aggregate(m, td, m.open_time, close_t, "1d")


def build_timeframes(m: BarSeries, session_close, tfs=("5m", "15m", "1h")) -> dict[str, BarSeries]:
    out = {tf: resample(m, tf) for tf in tfs}
    out["1d"] = daily(m, session_close)
    return out


def at(series: dict[str, BarSeries], as_of: datetime) -> dict[str, BarSeries]:
    return {tf: s.upto(as_of) for tf, s in series.items()}


def minutes_between(a: datetime, b: datetime) -> float:
    return (b - a) / timedelta(minutes=1)


def concat(parts: list[BarSeries]) -> BarSeries:
    fs = ("open_time", "close_time", "trading_date", "open", "high", "low", "close", "volume", "minutes")
    return BarSeries(parts[0].timeframe, *(np.concatenate([getattr(p, f) for p in parts]) for f in fs))


def _shift(s: BarSeries, d: float) -> BarSeries:
    return BarSeries(
        s.timeframe,
        s.open_time,
        s.close_time,
        s.trading_date,
        s.open + d,
        s.high + d,
        s.low + d,
        s.close + d,
        s.volume,
        s.minutes,
    )


def stitch(parts: list[tuple[str, BarSeries, date, date]]) -> tuple[BarSeries, list[dict]]:
    """Join the 1-minute bars of consecutive FRONT contracts into one series that ends in the last
    (executable) contract, back-adjusted by difference so that the last segment keeps its real
    prices. parts: (symbol, its 1m bars incl. warm-up, front_from, front_to) oldest first.

    Each segment keeps the bars whose trading date lies in its front period. At each roll the spread
    (new close - old close) is measured at the latest minute BOTH contracts traded before the new
    contract's first front date, and every older segment is shifted by it. If there is no common
    minute the series starts at the roll (history before it is dropped, never guessed).
    Differences between contracts are whole ticks, so shifted prices stay on the tick grid."""
    rolls: list[dict] = []
    segs: list[BarSeries] = []
    for _sym, s, a, b in parts:
        keep = (s.trading_date >= a.toordinal()) & (s.trading_date <= b.toordinal())
        segs.append(_sel(s, keep))
    out = segs[-1]
    for k in range(len(parts) - 2, -1, -1):
        old_sym, old, _, _ = parts[k]
        new_sym, new, new_from, _ = parts[k + 1]
        before = new_from.toordinal()
        o_m = old.trading_date < before
        n_m = new.trading_date < before
        common = np.intersect1d(old.open_time[o_m], new.open_time[n_m])
        if len(common) == 0:
            rolls.append({"from": old_sym, "to": new_sym, "spread": None, "note": "no common minute: history cut"})
            break
        t = common[-1]
        spread = float(new.close[new.open_time == t][0] - old.close[old.open_time == t][0])
        rolls.append({"from": old_sym, "to": new_sym, "at": str(t), "spread": spread})
        total = sum(r["spread"] for r in rolls)
        out = concat([_shift(segs[k], total), out]) if len(segs[k]) else out
    return out, rolls


def _sel(s: BarSeries, mask: np.ndarray) -> BarSeries:
    fs = ("open_time", "close_time", "trading_date", "open", "high", "low", "close", "volume", "minutes")
    return BarSeries(s.timeframe, *(getattr(s, f)[mask] for f in fs))
