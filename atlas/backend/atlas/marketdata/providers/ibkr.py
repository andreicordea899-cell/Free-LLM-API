"""Interactive Brokers adapter, through a TWS or IB Gateway session that the USER runs and logs into
(IBKR's API is served by that local application; it needs the user's own login and 2-factor
authentication, so it cannot run inside a cloud container). Library: ib_async (optional dependency:
pip install 'atlas-backend[ibkr]').

What the data IS comes from IBKR itself, never from configuration:
  * ATLAS asks for market data type `requested_type` (default 3 = "delayed if not subscribed": IBKR
    then sends LIVE data when the account has the CME subscription and DELAYED data otherwise);
  * IBKR answers every request with its market data type (Ticker.marketDataType): 1 live,
    2 frozen (last live values, market closed), 3 delayed, 4 delayed-frozen;
  * the adapter labels the stream LIVE only if IBKR reports 1/2 for EVERY instrument, DELAYED
    otherwise. If IBKR changes the type while streaming, the stream is restarted and relabelled.
Facts from IBKR's documentation (interactivebrokers.github.io/tws-api/market_data_type.html, IBKR
FAQ "delayed market data timing"): delayed data is free where the exchange permits it, CME delay is
10 minutes, live CME data needs a paid subscription on a funded account; a paper account receives
the market data of its live account.

Events:
  * QUOTE from reqMktData (bid/ask/sizes). IBKR samples top of book; timestamps are TWS receive
    times (IBKR does not send the exchange time with these ticks).
  * TRADE only with LIVE data, from tick-by-tick "AllLast" (every print, exchange time). Delayed
    data has no tick-by-tick feed, and reqMktData's last-price ticks are samples whose sizes do not
    add up to the traded volume, so ATLAS builds no candles from them: with DELAYED IBKR data the
    instrument has quotes only.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from ..models import DataKind, EventKind, ProviderEvent
from ..provider import Capability, MarketDataProvider, ProviderConfigError, ProviderError, Subscription

EXCHANGE = {"ES": "CME", "NQ": "CME", "GC": "COMEX"}
LIVE_TYPES = {1, 2}
DELAYED_TYPES = {3, 4}
CME_DELAY_S = 600.0  # IBKR FAQ: CME delayed data is 10 minutes late
# IBKR error codes: no permission / subscription -> configuration problem; others -> retry.
CONFIG_ERRORS = {354, 10089, 10090, 10167, 10168, 10186, 200}
COMPETING_SESSION = 10197


def kind_from_types(types: dict[str, int | None]) -> tuple[DataKind, float]:
    """Least live type wins: one delayed instrument makes the whole stream DELAYED."""
    vals = [t for t in types.values() if t is not None]
    if vals and all(t in LIVE_TYPES for t in vals) and len(vals) == len(types):
        return DataKind.LIVE, 0.0
    return DataKind.DELAYED, CME_DELAY_S


def _num(v) -> Decimal | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f <= 0:  # NaN (no value) or IBKR's -1 placeholder
        return None
    return Decimal(str(v))


def _size(v) -> int | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f == f and f >= 0 else None


def _sdk():
    try:
        import ib_async  # noqa: PLC0415 - optional dependency
    except ImportError as e:
        raise ProviderConfigError("ib_async is not installed. Install with: pip install 'atlas-backend[ibkr]'") from e
    return ib_async


@dataclass
class IbkrProvider(MarketDataProvider):
    host: str = "127.0.0.1"
    port: int = 4002
    client_id: int = 17
    requested_type: int = 3
    type_wait_s: float = 8.0
    ib_factory: Callable | None = None  # tests inject a fake IB
    name: str = "ibkr"

    def __post_init__(self):
        # Until IBKR has answered (prepare), the stream is labelled DELAYED: never live unconfirmed.
        self.data_kind, self.expected_delay_s = DataKind.DELAYED, CME_DELAY_S
        self.capabilities = frozenset({Capability.TRADES, Capability.QUOTES, Capability.HEARTBEATS})
        self.heartbeat_timeout_s = 30.0
        self._ib = None
        self._tickers: dict[str, object] = {}
        self._types: dict[str, int | None] = {}
        self._errors: list[tuple[int, str]] = []
        self._queue: asyncio.Queue | None = None

    def _new_ib(self):
        if self.ib_factory is not None:
            return self.ib_factory()
        return _sdk().IB()

    def _contract(self, symbol: str):
        from atlas.marketdata.symbols import map_contract

        root = map_contract(symbol, datetime.now(UTC).date()).root
        if self.ib_factory is not None:
            return {"localSymbol": symbol, "exchange": EXCHANGE[root], "root": root}
        return _sdk().Future(localSymbol=symbol, exchange=EXCHANGE[root], currency="USD")

    async def connect(self) -> None:
        self._ib = self._new_ib()
        self._errors = []
        self._ib.errorEvent += self._on_error
        try:
            await self._ib.connectAsync(self.host, self.port, clientId=self.client_id, timeout=15, readonly=True)
        except ProviderConfigError:
            raise
        except Exception as e:
            raise ProviderError(
                f"IBKR: no TWS/IB Gateway answering at {self.host}:{self.port} ({type(e).__name__}). "
                "Start TWS or IB Gateway, log in, and enable API connections."
            ) from e
        self._ib.reqMarketDataType(self.requested_type)

    def _on_error(self, req_id, code, msg, *args) -> None:
        self._errors.append((int(code), str(msg)))
        if self._queue is not None:
            self._queue.put_nowait(("error", int(code), str(msg)))

    def _on_tickers(self, tickers) -> None:
        """Runs inside ib_async's update cycle: copy what we need NOW, because ib_async clears
        Ticker.tickByTicks when the cycle ends."""
        if self._queue is None:
            return
        sym_of = {id(t): s for s, t in self._tickers.items()}
        snaps = []
        for t in tickers:
            sym = sym_of.get(id(t))
            if sym is None:
                continue
            snaps.append(
                {
                    "sym": sym,
                    "mdt": getattr(t, "marketDataType", None),
                    "quote": (_num(t.bid), _num(t.ask), _size(t.bidSize), _size(t.askSize)),
                    "time": getattr(t, "time", None),
                    "ticks": [
                        (
                            getattr(tb, "time", None),
                            getattr(tb, "price", None),
                            getattr(tb, "size", None),
                            getattr(tb, "exchange", None),
                        )
                        for tb in (getattr(t, "tickByTicks", None) or [])
                    ],
                }
            )
        if snaps:
            self._queue.put_nowait(("tickers", snaps, None))

    async def _subscribe(self, symbols: tuple[str, ...]) -> None:
        contracts = [self._contract(s) for s in symbols]
        qualified = await self._ib.qualifyContractsAsync(*contracts)
        if len([c for c in qualified if c]) != len(contracts):
            raise ProviderConfigError(f"IBKR could not identify contracts {list(symbols)}")
        for sym, c in zip(symbols, qualified, strict=True):
            self._tickers[sym] = self._ib.reqMktData(c, "", False, False)
            self._types[sym] = None
        # Wait for IBKR to tell what each request returns.
        deadline = asyncio.get_running_loop().time() + self.type_wait_s
        while asyncio.get_running_loop().time() < deadline:
            self._check_errors()
            for sym, t in self._tickers.items():
                mdt = getattr(t, "marketDataType", None)
                self._types[sym] = int(mdt) if mdt else None
            if all(v is not None for v in self._types.values()):
                break
            await asyncio.sleep(0.2)
        self._check_errors()
        self.data_kind, self.expected_delay_s = kind_from_types(self._types)
        if self.data_kind == DataKind.LIVE:
            for c in qualified:
                self._ib.reqTickByTickData(c, "AllLast", 0, False)

    def _check_errors(self) -> None:
        for code, msg in self._errors:
            if code in CONFIG_ERRORS:
                raise ProviderConfigError(f"IBKR error {code}: {msg}")
            if code == COMPETING_SESSION:
                raise ProviderError(f"IBKR error {code}: {msg}")

    async def prepare(self, sub: Subscription) -> None:
        """Subscribe and learn the market data type BEFORE the pipeline labels anything."""
        self._queue = asyncio.Queue(maxsize=50_000)
        self._ib.pendingTickersEvent += self._on_tickers
        await self._subscribe(sub.symbols)

    async def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        if self._ib is None:
            raise ProviderError("not connected")
        if self._queue is None:
            await self.prepare(sub)
        last_quote: dict[str, tuple] = {}
        while True:
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout=5.0)
            except TimeoutError:
                if not self._ib.isConnected():
                    raise ProviderError("IBKR connection lost") from None
                now = datetime.now(UTC)
                yield ProviderEvent(self.name, EventKind.HEARTBEAT, "", now, now)
                continue
            tag, payload, msg = item
            if tag == "error":
                if payload in CONFIG_ERRORS:
                    raise ProviderConfigError(f"IBKR error {payload}: {msg}")
                if payload in (1100, 2110, COMPETING_SESSION):  # connectivity lost / competing session
                    raise ProviderError(f"IBKR error {payload}: {msg}")
                continue
            now = datetime.now(UTC)
            for snap in payload:
                sym, mdt = snap["sym"], snap["mdt"]
                if mdt and int(mdt) != self._types.get(sym):
                    old = self._types.get(sym)
                    self._types[sym] = int(mdt)
                    if kind_from_types(self._types)[0] != self.data_kind:
                        raise ProviderError(f"IBKR market data type for {sym} changed {old} -> {mdt}: relabelling")
                q = snap["quote"]
                if q != last_quote.get(sym) and (q[0] is not None or q[1] is not None):
                    last_quote[sym] = q
                    yield ProviderEvent(
                        self.name,
                        EventKind.QUOTE,
                        sym,
                        snap["time"] or now,
                        now,
                        bid=q[0],
                        ask=q[1],
                        bid_size=q[2],
                        ask_size=q[3],
                        raw={"market_data_type": self._types.get(sym)},
                    )
                if self.data_kind != DataKind.LIVE:
                    continue
                for ts, p, sz, exch in snap["ticks"]:
                    price, size = _num(p), _size(sz)
                    if price is None or not size or ts is None:
                        continue
                    yield ProviderEvent(
                        self.name,
                        EventKind.TRADE,
                        sym,
                        ts,
                        now,
                        price=price,
                        size=size,
                        raw={"exchange": exch, "tick_by_tick": True},
                    )

    async def close(self) -> None:
        if self._ib is not None:
            with contextlib.suppress(Exception):
                self._ib.pendingTickersEvent -= self._on_tickers
            with contextlib.suppress(Exception):
                self._ib.errorEvent -= self._on_error
            with contextlib.suppress(Exception):
                self._ib.disconnect()
        self._ib = None
        self._queue = None
        self._tickers, self._types = {}, {}

    def describe(self) -> dict:
        return {
            **super().describe(),
            "requested_market_data_type": self.requested_type,
            "reported_market_data_types": dict(self._types),
            "gateway": f"{self.host}:{self.port}",
        }


__all__ = ["IbkrProvider", "kind_from_types"]
