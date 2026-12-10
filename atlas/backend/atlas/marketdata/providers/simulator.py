"""ATLAS SIMULATOR — generated prices, NOT market data.

Everything it produces is tagged DataKind.SIMULATED end to end (database rows, API, WebSocket,
Android badge) and can never produce a non-simulated signal (database constraint).

It exists so that the pipeline can be exercised without a paid licence: a seeded random walk on
the real tick grid, Globex session aware, with per-contract sequence numbers and an optional
fault plan (duplicates, gaps, reordering, bad prints, disconnects, stalls) for tests.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.domain.instruments import get_spec, session_at

from ..models import Aggressor, DataKind, EventKind, ProviderEvent
from ..provider import Capability, MarketDataProvider, ProviderError, Subscription
from ..symbols import map_contract

# Arbitrary starting levels for the random walk. They are NOT market prices.
SIM_START = {"ES": Decimal("6000.00"), "NQ": Decimal("21000.00"), "GC": Decimal("2650.00")}


@dataclass
class FaultPlan:
    duplicate_every: int = 0  # re-send every n-th event
    gap_every: int = 0  # silently skip (lose) every n-th event
    gap_trades_only: bool = False  # lose only trades (which the simulator's history can replay)
    reorder_every: int = 0  # swap every n-th event with the next one
    bad_print_every: int = 0  # every n-th trade printed 10% away
    off_tick_every: int = 0
    disconnect_after: int = 0  # raise ProviderError after n delivered events (once per connection)
    stall_after: int = 0  # stop sending (connection stays open) after n events
    late_ms: float = 0.0  # added delivery latency


@dataclass
class _Walk:
    price: Decimal
    seq: int = 0


@dataclass
class SimulatedProvider(MarketDataProvider):
    seed: int = 7
    interval_s: float = 0.25  # simulated time between events per contract
    realtime: bool = True  # sleep between events (False: as fast as possible, for tests)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    faults: FaultPlan = field(default_factory=FaultPlan)
    respect_sessions: bool = True
    heartbeat_s: float = 1.0
    name: str = "simulator"

    def __post_init__(self):
        self.data_kind = DataKind.SIMULATED
        self.capabilities = frozenset(
            {
                Capability.TRADES,
                Capability.QUOTES,
                Capability.HISTORICAL_TRADES,
                Capability.SEQUENCE_NUMBERS,
                Capability.HEARTBEATS,
            }
        )
        self.heartbeat_timeout_s = max(5.0, self.heartbeat_s * 5)
        self._rng = random.Random(self.seed)
        self._walks: dict[str, _Walk] = {}
        self.tape: list[ProviderEvent] = []  # every event that "happened", delivered or not
        self.connections = 0
        self._connected = False

    async def connect(self) -> None:
        self.connections += 1
        self._connected = True

    async def close(self) -> None:
        self._connected = False

    def _walk(self, symbol: str) -> _Walk:
        if symbol not in self._walks:
            root = map_contract(symbol, self.clock().date()).root
            self._walks[symbol] = _Walk(SIM_START[root])
        return self._walks[symbol]

    def _next(self, symbol: str, ts: datetime, kind: EventKind) -> ProviderEvent:
        root = map_contract(symbol, ts.date()).root
        spec = get_spec(root)
        w = self._walk(symbol)
        w.seq += 1
        if kind == EventKind.TRADE:
            w.price += spec.tick_size * self._rng.choice((-2, -1, -1, 0, 0, 0, 1, 1, 2))
            price = w.price
            if self.faults.bad_print_every and w.seq % self.faults.bad_print_every == 0:
                price = spec.round_to_tick(w.price * Decimal("1.10"))
            if self.faults.off_tick_every and w.seq % self.faults.off_tick_every == 0:
                price = w.price + spec.tick_size / 2
            return ProviderEvent(
                self.name,
                kind,
                symbol,
                ts,
                ts + timedelta(milliseconds=2 + self.faults.late_ms),
                w.seq,
                price=price,
                size=self._rng.choice((1, 1, 1, 2, 3, 5, 10)),
                aggressor=self._rng.choice((Aggressor.BUY, Aggressor.SELL)),
                raw={"sim": True},
            )
        bid = w.price - spec.tick_size * self._rng.choice((0, 1))
        return ProviderEvent(
            self.name,
            kind,
            symbol,
            ts,
            ts + timedelta(milliseconds=2 + self.faults.late_ms),
            w.seq,
            bid=bid,
            ask=bid + spec.tick_size,
            bid_size=self._rng.randint(1, 50),
            ask_size=self._rng.randint(1, 50),
            raw={"sim": True},
        )

    def _open(self, symbol: str, ts: datetime) -> bool:
        if not self.respect_sessions:
            return True
        return session_at(map_contract(symbol, ts.date()).root, ts).is_open

    async def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        if not self._connected:
            raise ProviderError("not connected")
        delivered = 0
        pending_swap: ProviderEvent | None = None
        n = 0
        last_beat = self.clock()
        while self._connected:
            now = self.clock()
            batch: list[ProviderEvent] = []
            for sym in sub.symbols:
                if not self._open(sym, now):
                    continue
                if sub.trades:
                    batch.append(self._next(sym, now, EventKind.TRADE))
                if sub.quotes:
                    batch.append(self._next(sym, now, EventKind.QUOTE))
            for ev in batch:
                self.tape.append(ev)
                n += 1
                f = self.faults
                if f.stall_after and delivered >= f.stall_after:
                    continue
                if f.gap_every and n % f.gap_every == 0 and (not f.gap_trades_only or ev.kind == EventKind.TRADE):
                    continue  # lost in transit
                if f.reorder_every and n % f.reorder_every == 0 and pending_swap is None:
                    pending_swap = ev
                    continue
                out = [ev] + ([pending_swap] if pending_swap is not None else [])
                pending_swap = None
                if f.duplicate_every and n % f.duplicate_every == 0:
                    out.append(ev)
                for o in out:
                    yield o
                    delivered += 1
                    if f.disconnect_after and delivered == f.disconnect_after:
                        self._connected = False
                        self.faults = FaultPlan(**{**f.__dict__, "disconnect_after": 0})
                        raise ProviderError("simulated disconnect")
            if not batch and (now - last_beat).total_seconds() >= self.heartbeat_s:
                last_beat = now
                yield ProviderEvent(self.name, EventKind.HEARTBEAT, "", now, now)
            if self.realtime:
                await asyncio.sleep(self.interval_s)
            else:
                await asyncio.sleep(0)

    async def historical_trades(self, symbol: str, start: datetime, end: datetime) -> list[ProviderEvent]:
        """Replays what the simulator 'printed' (including events lost in transit) — used for gap recovery."""
        return [
            e
            for e in self.tape
            if e.provider_symbol == symbol and e.kind == EventKind.TRADE and start <= e.ts_event <= end
        ]


def stepping_clock(start: datetime, step: timedelta) -> Callable[[], datetime]:
    """Deterministic clock for tests: advances `step` on every call."""
    state = {"t": start - step}

    def now() -> datetime:
        state["t"] += step
        return state["t"]

    return now
