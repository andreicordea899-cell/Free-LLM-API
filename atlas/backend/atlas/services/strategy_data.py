"""Builds strategy snapshots from stored bars (the bridge between the market data engine and the
strategies, which themselves never touch the database).

For an instrument at time t:
  * the executable contract is the front contract on t's Globex trade date (never a continuous
    series);
  * its 1-minute bars are joined with the previous front contracts' bars, back-adjusted by the spread
    measured at each roll that had ALREADY happened (`series.stitch`), so indicators see no false jump
    at a roll and the latest prices are the executable contract's real prices;
  * the analysis timeframes are resampled from those minutes and cut at t: only bars whose close
    time is <= t are visible, and each series is limited to a fixed tail (TAILS);
  * related markets (the other instruments and the ZN reference, when stored) are built the same way
    and passed as references.
Only bars labelled HISTORICAL are read here (this is the research path); a snapshot is never usable
for signals unless its data is LIVE.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import text

from atlas.domain.instruments import INSTRUMENTS, front_contract, get_spec, session_at, trading_day_schedule
from atlas.marketdata.history import plan_windows
from atlas.marketdata.reference import REFERENCE, reference_front
from atlas.strategies.contracts import MarketSnapshot
from atlas.strategies.series import BarSeries, build_timeframes, from_minute_rows, stitch

TAILS = {"5m": 1500, "15m": 600, "1h": 700, "1d": 150}
REF_TAILS = {"1h": 700, "1d": 150}
HISTORY_PARTS = 4  # current front contract + 3 previous ones
LOOKBACK_DAYS = 200  # history planned before the first evaluation


# ZN (CBOT) trades the same Globex week as the CME equity index futures: Sunday 18:00 ET to Friday
# 17:00 ET with the 17:00-18:00 ET daily halt and the CME holiday calendar. Its trade dates and
# daily closes are therefore taken from the ES schedule (a CONTEXT series; it is never traded).
SCHEDULE_OF = {"ZN": "ES"}


def _close_fn(root: str):
    sched = SCHEDULE_OF.get(root, root)
    return lambda d: trading_day_schedule(sched, d).closes_at


def trade_date(root: str, at: datetime) -> date:
    return session_at(SCHEDULE_OF.get(root, root), at).trading_date


def front_symbol(root: str, at: datetime) -> str:
    d = trade_date(root, at)
    return reference_front(root, d).symbol if root in REFERENCE else front_contract(root, d).symbol


@dataclass
class HistoryStore:
    """Loads and caches 1-minute contract bars and stitched timeframes per (root, front contract)."""

    db: object
    provider: str
    start: date
    end: date
    quality: str = "historical"
    _minutes: dict = field(default_factory=dict)
    _frames: dict = field(default_factory=dict)
    _windows: dict = field(default_factory=dict)
    rolls: dict = field(default_factory=dict)

    def windows(self, root: str):
        if root not in self._windows:
            self._windows[root] = plan_windows([root], self.start - timedelta(days=LOOKBACK_DAYS), self.end)
        return self._windows[root]

    async def minutes(self, root: str, symbol: str) -> BarSeries:
        key = (root, symbol)
        if key not in self._minutes:
            async with self.db.sessionmaker() as s:
                res = await s.execute(
                    text(
                        """SELECT ts, trading_date, open, high, low, close, volume FROM market_bars
                           WHERE provider = :p AND root = :r AND contract_symbol = :c AND timeframe = '1m'
                             AND series = 'contract' AND quality = :q
                           ORDER BY ts"""
                    ),
                    {"p": self.provider, "r": root, "c": symbol, "q": self.quality},
                )
                self._minutes[key] = from_minute_rows([tuple(r) for r in res.all()])
        return self._minutes[key]

    async def frames(self, root: str, symbol: str) -> dict[str, BarSeries] | None:
        """Stitched timeframes ending in `symbol` (None when that contract has no stored bars)."""
        key = (root, symbol)
        if key in self._frames:
            return self._frames[key]
        ws = self.windows(root)
        idx = next((i for i, w in enumerate(ws) if w.symbol == symbol), None)
        if idx is None:
            self._frames[key] = None
            return None
        parts = []
        for w in ws[max(0, idx - HISTORY_PARTS + 1) : idx + 1]:
            parts.append((w.symbol, await self.minutes(root, w.symbol), w.front_from, w.front_to))
        if len(parts[-1][1]) == 0:
            self._frames[key] = None
            return None
        m, rolls = stitch(parts)
        self.rolls[key] = rolls
        self._frames[key] = build_timeframes(m, _close_fn(root)) if root in INSTRUMENTS else _ref_frames(m, root)
        return self._frames[key]

    async def snapshot(self, root: str, at: datetime, references=("NQ", "ES", "GC", "ZN")) -> MarketSnapshot | None:
        sym = front_symbol(root, at)
        fr = await self.frames(root, sym)
        if fr is None:
            return None
        bars = {tf: s.upto(at).tail(TAILS[tf]) for tf, s in fr.items() if tf in TAILS}
        refs = {}
        for r in references:
            if r == root:
                continue
            rf = await self.frames(r, front_symbol(r, at))
            if rf is not None:
                refs[r] = {tf: rf[tf].upto(at).tail(n) for tf, n in REF_TAILS.items() if tf in rf}
        return MarketSnapshot(
            root=root,
            contract=sym,
            as_of=at,
            tick_size=get_spec(root).tick_size,
            data_kind=self.quality,
            usable_for_signals=False,  # research path: never usable for signals (HISTORICAL)
            bars=bars,
            references=refs,
        )


def _ref_frames(m: BarSeries, root: str) -> dict[str, BarSeries]:
    from atlas.strategies.series import daily, resample

    return {"1h": resample(m, "1h"), "1d": daily(m, _close_fn(root))}
