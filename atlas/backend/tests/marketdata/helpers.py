"""Hand-built, reproducible market data for tests. Times are fixed instants during open sessions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.marketdata.models import Aggressor, DataKind, EventKind, ProviderEvent

# Tuesday 8 Dec 2026, 15:00 UTC = 10:00 ET: ES/NQ in RTH, GC in RTH. ESZ6 front, not yet rolled.
T0 = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


def trade(sym="ESZ6", price="6000.25", size=1, seq=None, t=0.0, recv_delay_ms=5.0, provider="test", side="B"):
    ts = T0 + timedelta(seconds=t)
    return ProviderEvent(
        provider=provider,
        kind=EventKind.TRADE,
        provider_symbol=sym,
        ts_event=ts,
        ts_recv=ts + timedelta(milliseconds=recv_delay_ms),
        seq=seq,
        price=Decimal(price),
        size=size,
        aggressor=Aggressor(side),
    )


def quote(sym="ESZ6", bid="6000.00", ask="6000.25", bs=10, asz=12, seq=None, t=0.0, provider="test"):
    ts = T0 + timedelta(seconds=t)
    return ProviderEvent(
        provider=provider,
        kind=EventKind.QUOTE,
        provider_symbol=sym,
        ts_event=ts,
        ts_recv=ts + timedelta(milliseconds=5),
        seq=seq,
        bid=Decimal(bid),
        ask=Decimal(ask),
        bid_size=bs,
        ask_size=asz,
    )


KIND = DataKind.HISTORICAL
