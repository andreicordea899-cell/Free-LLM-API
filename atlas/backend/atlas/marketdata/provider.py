"""Provider-independent interface. Every market data source (simulator, file import,
Databento, a broker feed...) implements MarketDataProvider; nothing else in ATLAS
knows which provider is in use."""

from __future__ import annotations

import abc
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .models import DataKind, ProviderEvent


class Capability(StrEnum):
    TRADES = "trades"
    QUOTES = "quotes"  # top of book (bid/ask)
    DEPTH = "depth"  # market depth / order book updates
    HISTORICAL_TRADES = "historical_trades"
    HISTORICAL_BARS = "historical_bars"
    SEQUENCE_NUMBERS = "sequence_numbers"
    HEARTBEATS = "heartbeats"
    CONTRACT_DEFINITIONS = "contract_definitions"


class ProviderError(Exception):
    """Recoverable provider failure (disconnect, timeout, rate limit). The pipeline reconnects."""


class ProviderConfigError(Exception):
    """Unrecoverable: missing credentials, missing SDK, unsupported request. The pipeline stops."""


@dataclass(frozen=True)
class Subscription:
    """What to stream. `symbols` are exchange contract symbols (ESH7), never continuous references."""

    symbols: tuple[str, ...]
    trades: bool = True
    quotes: bool = True
    depth: bool = False


@dataclass(frozen=True)
class ContractDefinition:
    """Exchange/provider-published contract metadata used to reconcile the computed calendar."""

    symbol: str
    root: str
    expiration: datetime | None = None
    last_trade_date: datetime | None = None
    tick_size: str | None = None
    multiplier: str | None = None
    source: str = ""


class MarketDataProvider(abc.ABC):
    name: str
    data_kind: DataKind
    capabilities: frozenset[Capability]
    heartbeat_timeout_s: float = 10.0  # silence longer than this while the market is open => stale
    finite: bool = False  # True for replays (file import): the stream ending is normal, not a disconnect
    # Delay implied by the source's licence/plan: 0 for live, e.g. 600 for 10-minute delayed data,
    # None for historical data (no wall-clock expectation). connect() may refine data_kind and this
    # value from what the provider itself reports (e.g. IBKR's market data type): the pipeline
    # re-reads both after every connect and never upgrades a label on its own.
    expected_delay_s: float | None = 0.0

    @abc.abstractmethod
    async def connect(self) -> None:
        """Open the connection (raise ProviderConfigError for credential problems, ProviderError otherwise)."""

    @abc.abstractmethod
    def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        """Yield events until the connection ends. Raise ProviderError on disconnect."""

    async def prepare(self, sub: Subscription) -> None:  # noqa: B027 - optional override
        """Called after connect() with the subscription, before anything is labelled: a provider that
        learns its entitlement from the subscription itself (IBKR) sets data_kind here."""

    async def close(self) -> None:  # noqa: B027 - optional override
        """Release resources."""

    async def historical_trades(self, symbol: str, start: datetime, end: datetime) -> list[ProviderEvent]:
        raise ProviderConfigError(f"{self.name} does not provide historical trades")

    async def historical_bars(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> list[ProviderEvent]:
        raise ProviderConfigError(f"{self.name} does not provide historical bars")

    async def contract_definitions(self, symbols: list[str]) -> list[ContractDefinition]:
        raise ProviderConfigError(f"{self.name} does not provide contract definitions")

    def describe(self) -> dict:
        return {
            "name": self.name,
            "data_kind": self.data_kind.value,
            "capabilities": sorted(c.value for c in self.capabilities),
            "heartbeat_timeout_s": self.heartbeat_timeout_s,
            "expected_delay_s": self.expected_delay_s,
        }
