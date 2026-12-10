"""Feed health: freshness, latency, connection state and data quality per instrument.

The ingestion worker keeps a FeedState per root and publishes it (raw facts) to a registry; the
API turns raw facts into a health verdict at read time, so freshness is always computed against
the current clock, even if the worker died.
"""

from __future__ import annotations

import json
import statistics
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from atlas.domain.instruments import front_contract_at, session_at

from .models import DataKind, EventKind, MarketEvent, QualityEvent, QualityIssue


class Connection(StrEnum):
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ERROR = "error"  # configuration problem: will not retry
    FINISHED = "finished"  # finite replay (file import) completed


class Health(StrEnum):
    OK = "ok"
    LAGGING = "lagging"  # data flowing but late (median latency over threshold)
    STALE = "stale"  # market open, no data for longer than the heartbeat timeout
    MARKET_CLOSED = "market_closed"
    DISCONNECTED = "disconnected"
    ERROR = "error"
    NOT_RUNNING = "not_running"  # provider configured but no worker is publishing
    NOT_CONFIGURED = "not_configured"
    REPLAY_FINISHED = "replay_finished"


COUNTED = {
    QualityIssue.DUPLICATE: "duplicates",
    QualityIssue.SEQUENCE_GAP: "gaps",
    QualityIssue.OUT_OF_ORDER: "out_of_order",
    QualityIssue.DELAYED_EVENT: "delayed",
}


@dataclass
class FeedState:
    root: str
    provider: str
    data_kind: DataKind
    connection: Connection = Connection.CONNECTING
    contract_symbol: str | None = None
    last_event_at: datetime | None = None  # receive time of the last accepted event
    last_heartbeat_at: datetime | None = None
    last_trade_price: str | None = None
    last_trade_at: datetime | None = None
    bid: str | None = None
    ask: str | None = None
    quote_at: datetime | None = None
    latencies_ms: deque = field(default_factory=lambda: deque(maxlen=500))
    counts: dict = field(
        default_factory=lambda: {
            "accepted": 0,
            "rejected": 0,
            "duplicates": 0,
            "gaps": 0,
            "missing_events": 0,
            "out_of_order": 0,
            "delayed": 0,
        }
    )
    last_issue: dict | None = None
    last_unrecovered_gap_at: datetime | None = None
    error: str | None = None
    connected_since: datetime | None = None
    reconnects: int = 0

    def to_dict(self) -> dict:
        def iso(x):
            return x.isoformat() if x else None

        lat = list(self.latencies_ms)
        return {
            "root": self.root,
            "provider": self.provider,
            "data_kind": self.data_kind.value,
            "connection": self.connection.value,
            "contract_symbol": self.contract_symbol,
            "last_event_at": iso(self.last_event_at),
            "last_heartbeat_at": iso(self.last_heartbeat_at),
            "last_trade_price": self.last_trade_price,
            "last_trade_at": iso(self.last_trade_at),
            "bid": self.bid,
            "ask": self.ask,
            "quote_at": iso(self.quote_at),
            "latency_p50_ms": round(statistics.median(lat), 1) if lat else None,
            "latency_p95_ms": round(sorted(lat)[int(len(lat) * 0.95) - 1 if len(lat) > 1 else 0], 1) if lat else None,
            "latency_samples": len(lat),
            "counts": dict(self.counts),
            "last_issue": self.last_issue,
            "last_unrecovered_gap_at": iso(self.last_unrecovered_gap_at),
            "error": self.error,
            "connected_since": iso(self.connected_since),
            "reconnects": self.reconnects,
        }


class FeedMonitor:
    def __init__(self, provider: str, data_kind: DataKind, roots: list[str]):
        self.states = {r: FeedState(r, provider, data_kind) for r in roots}

    def set_connection(self, conn: Connection, now: datetime, error: str | None = None) -> None:
        for st in self.states.values():
            if conn == Connection.CONNECTED and st.connection != Connection.CONNECTED:
                st.connected_since = now
                if st.last_event_at is not None or st.reconnects or st.connection == Connection.DISCONNECTED:
                    st.reconnects += 1
            st.connection = conn
            st.error = error

    def on_heartbeat(self, now: datetime) -> None:
        for st in self.states.values():
            st.last_heartbeat_at = now

    def on_event(self, ev: MarketEvent) -> None:
        st = self.states.get(ev.root)
        if st is None:
            return
        st.counts["accepted"] += 1
        st.last_event_at = ev.ts_recv
        st.latencies_ms.append(ev.latency_ms)
        # Prices shown for an instrument always belong to ONE contract (the front contract being
        # tracked); events of other subscribed contracts (e.g. the next one) count for freshness only.
        if st.contract_symbol is None:
            st.contract_symbol = ev.contract_symbol
        if ev.contract_symbol != st.contract_symbol:
            return
        if ev.kind == EventKind.TRADE:
            st.last_trade_price, st.last_trade_at = str(ev.price), ev.ts_event
        elif ev.kind == EventKind.QUOTE:
            st.bid = str(ev.bid) if ev.bid is not None else None
            st.ask = str(ev.ask) if ev.ask is not None else None
            st.quote_at = ev.ts_event

    def on_rejected(self, root: str | None) -> None:
        if root in self.states:
            self.states[root].counts["rejected"] += 1

    def on_issue(self, q: QualityEvent) -> None:
        targets = [self.states[q.root]] if q.root in self.states else list(self.states.values())
        for st in targets:
            key = COUNTED.get(q.issue)
            if key:
                st.counts[key] += 1
            if q.issue == QualityIssue.SEQUENCE_GAP:
                st.counts["missing_events"] += int(q.details.get("missing", 0))
            if q.issue == QualityIssue.GAP_UNRECOVERED:
                st.last_unrecovered_gap_at = q.ts
            if q.severity.value in ("warning", "error", "critical"):
                st.last_issue = {
                    "issue": q.issue.value,
                    "severity": q.severity.value,
                    "ts": q.ts.isoformat(),
                    "message": q.message,
                }

    def set_front(self, root: str, symbol: str) -> None:
        st = self.states.get(root)
        if st is not None and st.contract_symbol != symbol:
            st.contract_symbol = symbol  # contract changed (roll): never show the old contract's prices
            st.last_trade_price = st.last_trade_at = st.bid = st.ask = st.quote_at = None

    def raw(self) -> dict[str, dict]:
        return {r: st.to_dict() for r, st in self.states.items()}


def _dt(x: str | None) -> datetime | None:
    return datetime.fromisoformat(x) if x else None


def describe(
    root: str,
    raw: dict | None,
    now: datetime,
    provider_configured: str,
    *,
    stale_after_s: float,
    delayed_after_ms: float,
    registry_age_s: float | None = None,
) -> dict:
    """API view of one instrument's feed. `raw` is FeedState.to_dict() as published by the worker."""
    sess = session_at(root, now)
    front = front_contract_at(root, now)
    base = {
        "root": root,
        "front_contract": front.symbol,
        "front_contract_executable": True,
        "session": {
            "session": sess.session.value,
            "is_open": sess.is_open,
            "trading_date": sess.trading_date.isoformat(),
            "reason": sess.reason,
            "source": sess.source,
        },
    }
    if provider_configured == "none":
        return {
            **base,
            "provider": None,
            "data_kind": None,
            "health": Health.NOT_CONFIGURED.value,
            "connection": None,
            "freshness_s": None,
            "usable_for_signals": False,
            "reasons": ["no market data provider configured"],
        }
    if raw is None:
        return {
            **base,
            "provider": provider_configured,
            "data_kind": None,
            "health": Health.NOT_RUNNING.value,
            "connection": None,
            "freshness_s": None,
            "usable_for_signals": False,
            "reasons": ["market data worker is not running"],
        }
    last = _dt(raw.get("last_event_at"))
    freshness = (now - last).total_seconds() if last else None
    conn = raw.get("connection")
    p50 = raw.get("latency_p50_ms")
    if conn == Connection.ERROR.value:
        health = Health.ERROR
    elif conn == Connection.FINISHED.value:
        health = Health.REPLAY_FINISHED
    elif conn != Connection.CONNECTED.value:
        health = Health.DISCONNECTED
    elif not sess.is_open:
        health = Health.MARKET_CLOSED
    elif freshness is None or freshness > stale_after_s:
        health = Health.STALE
    elif p50 is not None and p50 > delayed_after_ms:
        health = Health.LAGGING
    else:
        health = Health.OK
    if (
        registry_age_s is not None
        and registry_age_s > max(5.0, stale_after_s)
        and health not in (Health.ERROR, Health.REPLAY_FINISHED)
    ):
        health = Health.NOT_RUNNING
    view = {
        **base,
        **{
            k: raw.get(k)
            for k in (
                "provider",
                "data_kind",
                "connection",
                "contract_symbol",
                "last_event_at",
                "last_trade_price",
                "last_trade_at",
                "bid",
                "ask",
                "quote_at",
                "latency_p50_ms",
                "latency_p95_ms",
                "latency_samples",
                "counts",
                "last_issue",
                "error",
                "connected_since",
                "reconnects",
                "last_unrecovered_gap_at",
            )
        },
        "health": health.value,
        "freshness_s": round(freshness, 3) if freshness is not None else None,
    }
    usable, reasons = assess(view, now)
    view["usable_for_signals"], view["reasons"] = usable, reasons
    return view


def assess(view: dict, now: datetime, gap_quarantine_s: float = 60.0) -> tuple[bool, list[str]]:
    """The data gate: may a LIVE signal be generated from this feed right now?
    (Signals do not exist yet; Phase 3+ must call this before producing any.)"""
    reasons = []
    if view.get("data_kind") != DataKind.LIVE.value:
        reasons.append(f"data is {view.get('data_kind') or 'unavailable'}, not live")
    if view.get("health") != Health.OK.value:
        reasons.append(f"feed health is {view.get('health')}")
    gap = _dt(view.get("last_unrecovered_gap_at"))
    if gap and (now - gap).total_seconds() < gap_quarantine_s:
        reasons.append("unrecovered data gap in the last minute")
    return (not reasons), reasons


class MemoryFeedRegistry:
    def __init__(self):
        self._data: dict[str, tuple[datetime, dict]] = {}

    async def publish(self, raw: dict[str, dict], now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        for root, d in raw.items():
            self._data[root] = (now, d)

    async def get(self, root: str) -> tuple[dict | None, float | None]:
        item = self._data.get(root)
        if item is None:
            return None, None
        return item[1], (datetime.now(UTC) - item[0]).total_seconds()


class RedisFeedRegistry:
    """Shared between the worker and every API process. Keys expire if the worker stops."""

    PREFIX = "atlas:feed:"

    def __init__(self, redis, ttl_s: int = 120):
        self.redis = redis
        self.ttl_s = ttl_s

    async def publish(self, raw: dict[str, dict], now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        async with self.redis.pipeline(transaction=False) as p:
            for root, d in raw.items():
                p.set(self.PREFIX + root, json.dumps({"published_at": now.isoformat(), "state": d}), ex=self.ttl_s)
            await p.execute()

    async def get(self, root: str) -> tuple[dict | None, float | None]:
        v = await self.redis.get(self.PREFIX + root)
        if v is None:
            return None, None
        d = json.loads(v)
        return d["state"], (datetime.now(UTC) - datetime.fromisoformat(d["published_at"])).total_seconds()
