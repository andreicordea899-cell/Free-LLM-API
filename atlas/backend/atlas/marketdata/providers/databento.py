"""Databento adapter (CME Globex MDP 3.0 dataset GLBX.MDP3) — STATUS: IMPLEMENTED, NOT VERIFIED.

No Databento account/key was available while building ATLAS and databento.com was not reachable
from the build environment, so this adapter has never connected to Databento. It must not be
described as working until it has been run against a real subscription (see docs/MARKET-DATA.md,
"Verifying a provider").

What it relies on (from Databento's public documentation, checked via search on 2026-12-10):
  * the official `databento` Python SDK (optional dependency: pip install 'atlas-backend[databento]');
  * dataset "GLBX.MDP3"; schemas "trades", "mbp-1", "definition";
  * stype_in "raw_symbol" (exchange symbols such as ESH7). Continuous symbology ("ES.c.0") exists at
    Databento but is deliberately not used for live/executable streams;
  * DBN records: integer prices with a fixed 1e-9 scale, nanosecond UNIX timestamps (ts_event,
    ts_recv), `sequence`, `instrument_id`; a sentinel for undefined prices.
The translation from records to ATLAS events is a pure function covered by unit tests with records
shaped as above; if Databento's field names differ, those tests document exactly what to change.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from ..models import Aggressor, DataKind, EventKind, ProviderEvent
from ..provider import (
    Capability,
    ContractDefinition,
    MarketDataProvider,
    ProviderConfigError,
    ProviderError,
    Subscription,
)

PRICE_SCALE = Decimal("1e-9")
UNDEF_PRICE = 2**63 - 1
DATASET = "GLBX.MDP3"


def ns_to_dt(ns: int) -> datetime:
    return datetime.fromtimestamp(ns // 1_000_000_000, tz=UTC).replace(microsecond=(ns % 1_000_000_000) // 1000)


def px(v) -> Decimal | None:
    if v is None or v == UNDEF_PRICE:
        return None
    return (Decimal(int(v)) * PRICE_SCALE).normalize()


def _side_to_aggressor(side: str | None) -> Aggressor:
    # DBN trade `side` = side of the aggressing order: 'B' buy aggressor, 'A' sell aggressor, 'N' none.
    s = (side or "N").upper()
    return Aggressor.BUY if s == "B" else Aggressor.SELL if s == "A" else Aggressor.NONE


def record_to_event(rec, symbol: str, provider: str = "databento") -> ProviderEvent | None:
    """Translate one DBN record (trades / mbp-1 schema) into a ProviderEvent. Returns None for
    record types ATLAS does not consume (system, error, symbol mapping...)."""
    name = type(rec).__name__
    side = getattr(rec, "side", None)
    side = side.decode() if isinstance(side, bytes) else (str(side) if side is not None else None)
    common = dict(
        provider=provider,
        provider_symbol=symbol,
        ts_event=ns_to_dt(int(rec.ts_event)),
        ts_recv=ns_to_dt(int(getattr(rec, "ts_recv", rec.ts_event))),
        seq=int(rec.sequence) if getattr(rec, "sequence", None) is not None else None,
        raw={"instrument_id": getattr(rec, "instrument_id", None), "rtype": name},
    )
    if name == "TradeMsg":
        return ProviderEvent(
            kind=EventKind.TRADE, price=px(rec.price), size=int(rec.size), aggressor=_side_to_aggressor(side), **common
        )
    if name == "MBP1Msg":
        lvl = rec.levels[0]
        return ProviderEvent(
            kind=EventKind.QUOTE,
            bid=px(lvl.bid_px),
            ask=px(lvl.ask_px),
            bid_size=int(lvl.bid_sz),
            ask_size=int(lvl.ask_sz),
            **common,
        )
    return None


def definition_to_contract(rec, symbol: str) -> ContractDefinition:
    from atlas.marketdata.symbols import map_contract

    exp = getattr(rec, "expiration", None)
    inc = px(getattr(rec, "min_price_increment", None))
    root = map_contract(symbol, datetime.now(UTC).date()).root
    return ContractDefinition(
        symbol=symbol,
        root=root,
        expiration=ns_to_dt(int(exp)) if exp not in (None, UNDEF_PRICE) else None,
        tick_size=str(inc) if inc is not None else None,
        source="databento",
    )


def _sdk():
    try:
        import databento  # noqa: PLC0415 - optional dependency
    except ImportError as e:
        raise ProviderConfigError(
            "The databento SDK is not installed. Install with: pip install 'atlas-backend[databento]'"
        ) from e
    return databento


@dataclass
class DatabentoProvider(MarketDataProvider):
    api_key: str = field(default="", repr=False)
    dataset: str = DATASET
    name: str = "databento"

    def __post_init__(self):
        self.data_kind = DataKind.LIVE
        self.capabilities = frozenset(
            {
                Capability.TRADES,
                Capability.QUOTES,
                Capability.HISTORICAL_TRADES,
                Capability.SEQUENCE_NUMBERS,
                Capability.HEARTBEATS,
                Capability.CONTRACT_DEFINITIONS,
            }
        )
        self.heartbeat_timeout_s = 45.0  # gateway heartbeats are periodic; tune after verification
        self._live = None

    def _key(self) -> str:
        if not self.api_key:
            raise ProviderConfigError("ATLAS_DATABENTO_API_KEY is not set")
        return self.api_key

    async def connect(self) -> None:
        db = _sdk()
        try:
            self._live = db.Live(key=self._key())
        except Exception as e:  # SDK raises its own exception types
            raise ProviderError(f"databento connect failed: {type(e).__name__}") from e

    async def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        if self._live is None:
            raise ProviderError("not connected")
        live = self._live
        try:
            if sub.trades:
                live.subscribe(dataset=self.dataset, schema="trades", stype_in="raw_symbol", symbols=list(sub.symbols))
            if sub.quotes:
                live.subscribe(dataset=self.dataset, schema="mbp-1", stype_in="raw_symbol", symbols=list(sub.symbols))
            async for rec in live:
                symbol = live.symbology_map.get(getattr(rec, "instrument_id", None), "")
                ev = record_to_event(rec, str(symbol), self.name)
                if ev is not None:
                    yield ev
                else:
                    now = datetime.now(UTC)
                    yield ProviderEvent(self.name, EventKind.HEARTBEAT, "", now, now)
        except ProviderConfigError:
            raise
        except Exception as e:
            raise ProviderError(f"databento stream ended: {type(e).__name__}") from e

    async def close(self) -> None:
        if self._live is not None:
            try:
                self._live.stop()
            except Exception:  # noqa: S110 - best effort
                pass
            self._live = None

    async def historical_trades(self, symbol: str, start: datetime, end: datetime) -> list[ProviderEvent]:
        db = _sdk()
        key = self._key()

        def fetch() -> list[ProviderEvent]:
            client = db.Historical(key=key)
            store = client.timeseries.get_range(
                dataset=self.dataset,
                schema="trades",
                symbols=[symbol],
                stype_in="raw_symbol",
                start=start.isoformat(),
                end=end.isoformat(),
            )
            return [e for e in (record_to_event(r, symbol, self.name) for r in store) if e is not None]

        try:
            return await asyncio.to_thread(fetch)
        except ProviderConfigError:
            raise
        except Exception as e:
            raise ProviderError(f"databento historical request failed: {type(e).__name__}") from e

    async def contract_definitions(self, symbols: list[str]) -> list[ContractDefinition]:
        db = _sdk()
        key = self._key()

        def fetch() -> list[ContractDefinition]:
            client = db.Historical(key=key)
            now = datetime.now(UTC)
            store = client.timeseries.get_range(
                dataset=self.dataset,
                schema="definition",
                symbols=symbols,
                stype_in="raw_symbol",
                start=(now.replace(hour=0, minute=0)).isoformat(),
            )
            out = []
            for r in store:
                sym = getattr(r, "raw_symbol", "")
                sym = sym.decode() if isinstance(sym, bytes) else str(sym)
                if sym:
                    out.append(definition_to_contract(r, sym))
            return out

        try:
            return await asyncio.to_thread(fetch)
        except Exception as e:
            raise ProviderError(f"databento definition request failed: {type(e).__name__}") from e
