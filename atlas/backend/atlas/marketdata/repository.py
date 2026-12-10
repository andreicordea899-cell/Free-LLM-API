"""Persistence of market data with buffering and retry.

If the database is unavailable the writer keeps the batch in memory and retries with backoff;
nothing is dropped silently. The buffer is bounded: past the limit the oldest RAW messages are
discarded first (normalized data is kept longest) and a PERSISTENCE_ERROR quality event records
exactly how many.
"""

from __future__ import annotations

import json
import logging
from collections import deque
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from .models import Bar, EventKind, MarketEvent, ProviderEvent, QualityEvent, QualityIssue, Severity

log = logging.getLogger("atlas.marketdata.repository")


def _json_default(o):
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, frozenset | set):
        return sorted(str(x) for x in o)
    return str(o)


def _payload(ev: ProviderEvent) -> str:
    return json.dumps({k: v for k, v in asdict(ev).items() if v not in (None, {}, "")}, default=_json_default)


SQL = {
    "raw": text("""INSERT INTO market_events_raw (ts_recv, ts_event, provider, provider_symbol, kind, seq, accepted, payload)
        VALUES (:ts_recv, :ts_event, :provider, :provider_symbol, CAST(:kind AS market_event_kind), :seq, :accepted,
                CAST(:payload AS jsonb))"""),
    "tick": text("""INSERT INTO market_ticks (ts_event, ts_recv, provider, root, contract_symbol, trading_date, seq, price,
        size, aggressor, data_kind, flags) VALUES (:ts_event, :ts_recv, :provider, :root, :contract_symbol, :trading_date,
        :seq, :price, :size, :aggressor, CAST(:data_kind AS data_quality), :flags) ON CONFLICT DO NOTHING"""),
    "quote": text("""INSERT INTO market_quotes (ts_event, ts_recv, provider, root, contract_symbol, trading_date, seq, bid,
        ask, bid_size, ask_size, data_kind, flags) VALUES (:ts_event, :ts_recv, :provider, :root, :contract_symbol,
        :trading_date, :seq, :bid, :ask, :bid_size, :ask_size, CAST(:data_kind AS data_quality), :flags)
        ON CONFLICT DO NOTHING"""),
    "book": text("""INSERT INTO market_book_updates (ts_event, ts_recv, provider, root, contract_symbol, seq, side, level,
        action, price, size, data_kind) VALUES (:ts_event, :ts_recv, :provider, :root, :contract_symbol, :seq, :side,
        :level, :action, :price, :size, CAST(:data_kind AS data_quality))"""),
    "bar": text("""INSERT INTO market_bars (ts, root, series, contract_symbol, timeframe, provider, open, high, low, close,
        volume, quality, trading_date, trade_count, has_gaps, complete, source_contract)
        VALUES (:ts, :root, CAST(:series AS series_kind), :contract_symbol, :timeframe, :provider, :open, :high, :low,
        :close, :volume, CAST(:quality AS data_quality), :trading_date, :trade_count, :has_gaps, :complete,
        :source_contract) ON CONFLICT DO NOTHING"""),
    "quality": text("""INSERT INTO data_quality_events (ts, provider, root, contract_symbol, issue, severity, message,
        details) VALUES (:ts, :provider, :root, :contract_symbol, :issue, CAST(:severity AS quality_severity), :message,
        CAST(:details AS jsonb))"""),
}
ORDER = ["raw", "tick", "quote", "book", "bar", "quality"]


def raw_row(ev: ProviderEvent, accepted: bool) -> dict:
    return {
        "ts_recv": ev.ts_recv,
        "ts_event": ev.ts_event,
        "provider": ev.provider,
        "provider_symbol": ev.provider_symbol[:32],
        "kind": ev.kind.value,
        "seq": ev.seq,
        "accepted": accepted,
        "payload": _payload(ev),
    }


def event_row(ev: MarketEvent) -> tuple[str, dict]:
    base = {
        "ts_event": ev.ts_event,
        "ts_recv": ev.ts_recv,
        "provider": ev.provider,
        "root": ev.root,
        "contract_symbol": ev.contract_symbol,
        "seq": ev.seq,
        "data_kind": ev.data_kind.value,
    }
    if ev.kind == EventKind.TRADE:
        return "tick", {
            **base,
            "trading_date": ev.trading_date,
            "price": ev.price,
            "size": ev.size,
            "aggressor": ev.aggressor.value,
            "flags": sorted(f.value for f in ev.flags),
        }
    if ev.kind == EventKind.QUOTE:
        return "quote", {
            **base,
            "trading_date": ev.trading_date,
            "bid": ev.bid,
            "ask": ev.ask,
            "bid_size": ev.bid_size,
            "ask_size": ev.ask_size,
            "flags": sorted(f.value for f in ev.flags),
        }
    return "book", {
        **base,
        "side": ev.side,
        "level": ev.level,
        "action": ev.action.value if ev.action else "modify",
        "price": ev.price,
        "size": ev.size,
    }


def bar_row(b: Bar) -> dict:
    return {
        "ts": b.ts,
        "root": b.root,
        "series": b.series,
        "contract_symbol": b.contract_symbol,
        "timeframe": b.timeframe,
        "provider": b.provider,
        "open": b.open,
        "high": b.high,
        "low": b.low,
        "close": b.close,
        "volume": b.volume,
        "quality": b.data_kind.value,
        "trading_date": b.trading_date,
        "trade_count": b.trade_count,
        "has_gaps": b.has_gaps,
        "complete": b.complete,
        "source_contract": b.source_contract,
    }


def quality_row(q: QualityEvent) -> dict:
    return {
        "ts": q.ts,
        "provider": q.provider,
        "root": q.root,
        "contract_symbol": q.contract_symbol,
        "issue": q.issue.value,
        "severity": q.severity.value,
        "message": q.message[:2000],
        "details": json.dumps(q.details, default=_json_default),
    }


class MarketDataWriter:
    def __init__(self, sessionmaker, provider: str, max_buffer: int = 200_000):
        self.sessionmaker = sessionmaker
        self.provider = provider
        self.max_buffer = max_buffer
        self.buf: dict[str, deque] = {k: deque() for k in ORDER}
        self.failures = 0
        self.consecutive_failures = 0
        self.last_error: str | None = None
        self.dropped_raw = 0
        self.written = {k: 0 for k in ORDER}

    def size(self) -> int:
        return sum(len(q) for q in self.buf.values())

    def _add(self, kind: str, row: dict) -> None:
        self.buf[kind].append(row)
        if self.size() > self.max_buffer:
            dropped = 0
            while self.size() > self.max_buffer and self.buf["raw"]:
                self.buf["raw"].popleft()
                dropped += 1
            if dropped:
                self.dropped_raw += dropped
                self.buf["quality"].append(
                    quality_row(
                        QualityEvent(
                            ts=datetime.now(UTC),
                            provider=self.provider,
                            issue=QualityIssue.PERSISTENCE_ERROR,
                            severity=Severity.CRITICAL,
                            message=f"database unavailable: {dropped} raw message(s) discarded from the full buffer",
                            details={"dropped_raw": dropped, "total_dropped_raw": self.dropped_raw},
                        )
                    )
                )

    def add_raw(self, ev: ProviderEvent, accepted: bool) -> None:
        self._add("raw", raw_row(ev, accepted))

    def add_event(self, ev: MarketEvent) -> None:
        kind, row = event_row(ev)
        self._add(kind, row)

    def add_bar(self, b: Bar) -> None:
        self._add("bar", bar_row(b))

    def add_quality(self, q: QualityEvent) -> None:
        self._add("quality", quality_row(q))

    async def flush(self) -> bool:
        """Write everything buffered in one transaction. On failure nothing is lost; returns False."""
        if self.size() == 0:
            return True
        snapshot = {k: list(q) for k, q in self.buf.items()}
        try:
            async with self.sessionmaker() as s:
                for kind in ORDER:
                    rows = snapshot[kind]
                    if rows:
                        await s.execute(SQL[kind], rows)
                await s.commit()
        except Exception as e:  # database down, constraint bug... keep the data, report, retry later
            self.failures += 1
            self.consecutive_failures += 1
            self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
            log.warning("market_data_flush_failed", extra={"error": self.last_error, "buffered": self.size()})
            if self.consecutive_failures == 1:
                self.buf["quality"].append(
                    quality_row(
                        QualityEvent(
                            ts=datetime.now(UTC),
                            provider=self.provider,
                            issue=QualityIssue.PERSISTENCE_ERROR,
                            severity=Severity.ERROR,
                            message="database write failed; data buffered and retried",
                            details={"error": self.last_error},
                        )
                    )
                )
            return False
        for kind in ORDER:
            for _ in range(len(snapshot[kind])):
                self.buf[kind].popleft()
            self.written[kind] += len(snapshot[kind])
        self.consecutive_failures = 0
        return True
