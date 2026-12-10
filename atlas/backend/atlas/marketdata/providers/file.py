"""Historical import from files exported by an authorized data source.

CSV, header required, one event per row. Timestamps must be ISO-8601 WITH an offset (naive
timestamps are rejected by the normalizer, never assumed to be UTC or Chicago time).

    ts_event,symbol,kind,price,size,aggressor,bid,ask,bid_size,ask_size,seq,ts_recv
    2026-12-08T15:00:00.125+00:00,ESZ6,trade,6000.25,2,B,,,,,1001,2026-12-08T15:00:00.130+00:00
    2026-12-08T15:00:00.200+00:00,ESZ6,quote,,,,6000.00,6000.25,12,8,1002,

`kind` is trade | quote. `seq` and `ts_recv` are optional (ts_recv defaults to ts_event).
The file's licence is the user's responsibility; the data is tagged with the declared DataKind
(HISTORICAL by default) and never presented as live.
"""

from __future__ import annotations

import csv
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..models import Aggressor, DataKind, EventKind, ProviderEvent
from ..provider import Capability, MarketDataProvider, ProviderConfigError, Subscription

REQUIRED = {"ts_event", "symbol", "kind"}


class FileFormatError(ValueError):
    pass


def _dec(v: str, row: int, col: str) -> Decimal | None:
    if v is None or v.strip() == "":
        return None
    try:
        return Decimal(v.strip())
    except InvalidOperation as e:
        raise FileFormatError(f"row {row}: {col}={v!r} is not a number") from e


def _int(v: str, row: int, col: str) -> int | None:
    d = _dec(v, row, col)
    if d is None:
        return None
    if d != d.to_integral_value():
        raise FileFormatError(f"row {row}: {col}={v!r} is not an integer")
    return int(d)


def _ts(v: str, row: int, col: str) -> datetime:
    try:
        dt = datetime.fromisoformat(v.strip())
    except ValueError as e:
        raise FileFormatError(f"row {row}: {col}={v!r} is not ISO-8601") from e
    if dt.tzinfo is None:
        raise FileFormatError(f"row {row}: {col}={v!r} has no UTC offset; refusing to guess the time zone")
    return dt


def read_events(path: Path, provider: str = "file") -> list[ProviderEvent]:
    out: list[ProviderEvent] = []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = REQUIRED - set(reader.fieldnames or [])
        if missing:
            raise FileFormatError(f"missing columns: {sorted(missing)}")
        for i, r in enumerate(reader, start=2):
            kind = (r.get("kind") or "").strip().lower()
            if kind not in ("trade", "quote"):
                raise FileFormatError(f"row {i}: kind must be trade or quote, got {kind!r}")
            ts_event = _ts(r["ts_event"], i, "ts_event")
            ts_recv = _ts(r["ts_recv"], i, "ts_recv") if (r.get("ts_recv") or "").strip() else ts_event
            agg = (r.get("aggressor") or "N").strip().upper() or "N"
            if agg not in ("B", "S", "N"):
                raise FileFormatError(f"row {i}: aggressor must be B, S or N")
            out.append(
                ProviderEvent(
                    provider=provider,
                    kind=EventKind(kind),
                    provider_symbol=r["symbol"].strip(),
                    ts_event=ts_event,
                    ts_recv=ts_recv,
                    seq=_int(r.get("seq", ""), i, "seq"),
                    price=_dec(r.get("price", ""), i, "price"),
                    size=_int(r.get("size", ""), i, "size"),
                    aggressor=Aggressor(agg),
                    bid=_dec(r.get("bid", ""), i, "bid"),
                    ask=_dec(r.get("ask", ""), i, "ask"),
                    bid_size=_int(r.get("bid_size", ""), i, "bid_size"),
                    ask_size=_int(r.get("ask_size", ""), i, "ask_size"),
                    raw={"file": path.name, "row": i},
                )
            )
    return out


@dataclass
class FileProvider(MarketDataProvider):
    path: Path = field(default_factory=Path)
    declared_kind: DataKind = DataKind.HISTORICAL
    name: str = "file"

    def __post_init__(self):
        if self.declared_kind in (DataKind.LIVE,):
            raise ProviderConfigError("a file import can never be LIVE data")
        self.data_kind = self.declared_kind
        self.finite = True
        self.capabilities = frozenset(
            {Capability.TRADES, Capability.QUOTES, Capability.HISTORICAL_TRADES, Capability.SEQUENCE_NUMBERS}
        )
        self._events: list[ProviderEvent] | None = None

    async def connect(self) -> None:
        if not self.path.is_file():
            raise ProviderConfigError(f"file not found: {self.path}")
        self._events = read_events(self.path, self.name)

    async def stream(self, sub: Subscription) -> AsyncIterator[ProviderEvent]:
        """Replays the file in order (no wall-clock pacing)."""
        if self._events is None:
            await self.connect()
        wanted = {s.upper() for s in sub.symbols}
        for ev in self._events or []:
            if wanted and ev.provider_symbol.upper() not in wanted:
                continue
            if (ev.kind == EventKind.TRADE and sub.trades) or (ev.kind == EventKind.QUOTE and sub.quotes):
                yield ev

    async def historical_trades(self, symbol: str, start: datetime, end: datetime) -> list[ProviderEvent]:
        if self._events is None:
            await self.connect()
        return [
            e
            for e in self._events or []
            if e.provider_symbol.upper() == symbol.upper() and e.kind == EventKind.TRADE and start <= e.ts_event <= end
        ]
