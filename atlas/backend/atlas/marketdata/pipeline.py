"""Real-time ingestion pipeline.

    provider.stream() --> normalize --> validate --> persist (raw, normalized, quality)
                                              \\--> candles --> persist bars
                                               \\-> feed monitor --> registry (API) / WebSocket

Responsibilities: connection lifecycle with exponential backoff, heartbeat/silence watchdog
(STALE, forced reconnect on a stalled feed), sequence-gap recovery from the provider's history
when it offers one, contract roll re-subscription, bounded throttling of repetitive quality
events, and truthful status at every step. It never fabricates data.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from atlas.domain.instruments import contract_chain, session_at

from .candles import CandleBuilder
from .feed import Connection, FeedMonitor, describe
from .models import Bar, DataKind, EventKind, MarketEvent, ProviderEvent, QualityEvent, QualityIssue, Severity
from .normalize import Normalizer
from .provider import Capability, MarketDataProvider, ProviderConfigError, ProviderError, Subscription
from .providers.registry import sequence_scope
from .repository import MarketDataWriter
from .symbols import map_contract
from .validation import SequenceScope, StreamValidator

log = logging.getLogger("atlas.marketdata.pipeline")

THROTTLED = {
    QualityIssue.DELAYED_EVENT,
    QualityIssue.TIMESTAMP_REGRESSION,
    QualityIssue.LOCKED_QUOTE,
    QualityIssue.WIDE_SPREAD,
    QualityIssue.OUTSIDE_SESSION,
    QualityIssue.DUPLICATE,
    QualityIssue.LATE_TRADE,
    QualityIssue.ABNORMAL_VOLUME,
}


class _Reconnect(Exception):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


class MarketDataPipeline:
    def __init__(
        self,
        provider: MarketDataProvider,
        roots: list[str],
        writer: MarketDataWriter,
        registry=None,
        hub=None,
        *,
        scope: SequenceScope | None = None,
        stale_after_s: float = 10.0,
        no_data_after_s: float = 60.0,
        delayed_after_ms: float = 2000.0,
        bar_timeframe: str = "1m",
        clock: Callable[[], datetime] = utcnow,
        backoff_initial_s: float = 0.5,
        backoff_max_s: float = 30.0,
        housekeeping_s: float = 1.0,
        publish_interval_s: float = 1.0,
        stall_reconnect_factor: float = 3.0,
        gap_recovery_delay_s: float = 2.0,
        quality_throttle_s: float = 10.0,
        depth: bool = False,
        data_kind=None,  # override, e.g. HISTORICAL when importing a live provider's history
    ):
        self.provider = provider
        self.roots = roots
        self.writer = writer
        self.registry = registry
        self.hub = hub
        self.clock = clock
        self.stale_after_s = stale_after_s
        self.no_data_after_s = no_data_after_s
        self.delayed_after_ms = delayed_after_ms
        self.backoff_initial_s = backoff_initial_s
        self.backoff_max_s = backoff_max_s
        self.housekeeping_s = housekeeping_s
        self.publish_interval_s = publish_interval_s
        self.stall_reconnect_factor = stall_reconnect_factor
        self.gap_recovery_delay_s = gap_recovery_delay_s
        self.quality_throttle_s = quality_throttle_s
        self.depth = depth
        self._kind_override = data_kind is not None
        self.data_kind = data_kind or provider.data_kind
        self.expected_delay_s = None if self.data_kind == DataKind.HISTORICAL else provider.expected_delay_s
        self.normalizer = Normalizer(provider.name, self.data_kind, set(roots))
        self.validator = StreamValidator(
            provider.name,
            scope or sequence_scope(provider),
            expected_delay_ms=None if self.expected_delay_s is None else self.expected_delay_s * 1000,
        )
        self.candles = CandleBuilder(provider.name, self.data_kind, bar_timeframe)
        self.monitor = FeedMonitor(provider.name, self.data_kind, roots, self.expected_delay_s)
        for st in self.monitor.states.values():
            st.stale_after_s = stale_after_s
        self.stats: Counter = Counter()
        self.subscription_symbols: tuple[str, ...] = ()
        self._reconnect_reason: str | None = None
        self._stale: set[str] = set()
        self._last_msg_at: dict[str, datetime] = {}
        self._last_market_pub: dict[str, datetime] = {}
        self._last_health: dict[str, str] = {}
        self._last_feed_pub: datetime | None = None
        self._last_accepted_ts: datetime | None = None
        self._last_disconnect_at: datetime | None = None
        self._gap_pending_since: datetime | None = None
        self._throttle: dict[tuple, list] = {}

    # -- quality events ------------------------------------------------------------------------------
    def _emit(self, q: QualityEvent) -> None:
        self.monitor.on_issue(q)
        self.stats[f"issue:{q.issue.value}"] += 1
        if q.issue in THROTTLED:
            key = (q.root, q.issue)
            slot = self._throttle.get(key)
            if slot is not None and (q.ts - slot[0]).total_seconds() < self.quality_throttle_s:
                slot[1] += 1
                return
            suppressed = slot[1] if slot else 0
            self._throttle[key] = [q.ts, 0]
            if suppressed:
                q = QualityEvent(
                    q.ts,
                    q.provider,
                    q.issue,
                    q.severity,
                    q.root,
                    q.contract_symbol,
                    q.message,
                    {**q.details, "suppressed_since_last": suppressed},
                )
        if q.issue == QualityIssue.SEQUENCE_GAP and self._gap_pending_since is None:
            self._gap_pending_since = q.ts
        self.writer.add_quality(q)

    def _feed_event(self, issue: QualityIssue, severity: Severity, message: str, **details) -> None:
        self._emit(QualityEvent(self.clock(), self.provider.name, issue, severity, None, None, message, details))

    # -- licence / data kind ---------------------------------------------------------------------------
    def refresh_kind(self) -> None:
        """Called after every connect: the provider may have learnt what it is actually entitled to
        (IBKR reports live/delayed per request). The label follows the provider's report; open bars of
        the previous kind are closed as incomplete so no bar mixes two kinds of data."""
        if self._kind_override:
            return
        kind = self.provider.data_kind
        expected = None if kind == DataKind.HISTORICAL else self.provider.expected_delay_s
        if kind == self.data_kind and expected == self.expected_delay_s:
            return
        old = self.data_kind
        self.candles.mark_gap()
        for b in self.candles.flush_all():
            b.complete = False
            self.writer.add_bar(b)
        self.data_kind, self.expected_delay_s = kind, expected
        self.normalizer.data_kind = kind
        self.candles.data_kind = kind
        self.validator.expected_delay_ms = None if expected is None else expected * 1000
        self.monitor.set_kind(kind, expected)
        if kind != old:
            self._feed_event(
                QualityIssue.DATA_KIND_CHANGED,
                Severity.WARNING,
                f"{self.provider.name} now reports {kind.value} data (was {old.value})",
                old=old.value,
                new=kind.value,
                expected_delay_s=expected,
            )

    # -- subscription ----------------------------------------------------------------------------------
    def subscription(self, now: datetime) -> Subscription:
        """Front contract and the next one for each root: the next contract is recorded before it
        becomes front, so continuous series have both contracts around the roll.
        A finite replay subscribes to everything in it (its contracts may have expired since)."""
        if self.provider.finite:
            return Subscription((), trades=True, quotes=True)
        syms: list[str] = []
        for root in self.roots:
            td = session_at(root, now).trading_date
            chain = contract_chain(root, td, 2)
            self.monitor.set_front(root, chain[0].symbol)
            syms.extend(c.symbol for c in chain)
        return Subscription(
            tuple(syms),
            trades=True,
            quotes=Capability.QUOTES in self.provider.capabilities,
            depth=self.depth and Capability.DEPTH in self.provider.capabilities,
        )

    # -- per event --------------------------------------------------------------------------------------
    async def process(self, ev: ProviderEvent, recovering: bool = False) -> MarketEvent | None:
        if ev.kind == EventKind.HEARTBEAT:
            self.monitor.on_heartbeat(ev.ts_recv)
            for r in self.roots:
                self._last_msg_at[r] = ev.ts_recv
            return None
        self.stats["received"] += 1
        r = self.normalizer.normalize(ev)
        issues = list(r.issues)
        accepted: MarketEvent | None = None
        if r.event is not None:
            vr = self.validator.validate(r.event)
            issues += vr.issues
            accepted = vr.event
        self.writer.add_raw(ev, accepted is not None)
        for q in issues:
            self._emit(q)
        if accepted is None:
            self.stats["rejected"] += 1
            self.monitor.on_rejected(r.event.root if r.event else None)
            return None
        self.stats["accepted"] += 1
        if recovering:
            self.stats["recovered"] += 1
        if accepted.kind == EventKind.BAR:
            # A provider-supplied bar is stored as a bar of the provider's timeframe; it is never
            # turned into trades and never feeds the candle builder.
            self.writer.add_bar(
                Bar(
                    ts=accepted.ts_event,
                    timeframe=accepted.timeframe,
                    root=accepted.root,
                    contract_symbol=accepted.contract_symbol,
                    provider=self.provider.name,
                    data_kind=accepted.data_kind,
                    open=accepted.open,
                    high=accepted.high,
                    low=accepted.low,
                    close=accepted.close,
                    volume=accepted.volume or 0,
                    trade_count=int(accepted.size or 0),
                    trading_date=accepted.trading_date,
                )
            )
            self.stats["provider_bars"] += 1
        else:
            self.writer.add_event(accepted)
        self.monitor.on_event(accepted)
        self._last_msg_at[accepted.root] = accepted.ts_recv
        self._stale.discard(accepted.root)
        if self._last_accepted_ts is None or accepted.ts_event > self._last_accepted_ts:
            self._last_accepted_ts = accepted.ts_event
        if accepted.kind == EventKind.TRADE:
            bars, late = self.candles.on_trade(accepted)
            for b in bars:
                self.writer.add_bar(b)
                self.stats["bars"] += 1
            for q in late:
                self._emit(q)
        await self._publish_market(accepted)
        return accepted

    async def _publish_market(self, ev: MarketEvent) -> None:
        if self.hub is None or ev.contract_symbol != self.monitor.states[ev.root].contract_symbol:
            return
        last = self._last_market_pub.get(ev.root)
        if last is not None and (ev.ts_recv - last).total_seconds() < self.publish_interval_s:
            return
        self._last_market_pub[ev.root] = ev.ts_recv
        st = self.monitor.states[ev.root]
        await self.hub.publish(
            {
                "type": "market",
                "root": ev.root,
                "provider": self.provider.name,
                "contract_symbol": ev.contract_symbol,
                "data_kind": ev.data_kind.value,
                "last": st.last_trade_price,
                "bid": st.bid,
                "ask": st.ask,
                "bar_close": st.last_bar_close,
                "bar_at": st.last_bar_at.isoformat() if st.last_bar_at else None,
                "ts": ev.ts_event.isoformat(),
            }
        )

    # -- recovery ---------------------------------------------------------------------------------------
    async def recover(self, start: datetime, end: datetime, reason: str) -> int:
        """Ask the provider's history for what the stream lost. Returns events recovered."""
        if Capability.HISTORICAL_TRADES not in self.provider.capabilities:
            self._feed_event(
                QualityIssue.GAP_UNRECOVERED,
                Severity.WARNING,
                f"{reason}: provider has no history, gap {start.isoformat()} - {end.isoformat()} stays",
                start=start.isoformat(),
                end=end.isoformat(),
            )
            for st in self.monitor.states.values():
                st.last_unrecovered_gap_at = end
            return 0
        before = self.stats["recovered"]
        try:
            for sym in self.subscription_symbols:
                for ev in sorted(await self.provider.historical_trades(sym, start, end), key=lambda e: e.ts_event):
                    await self.process(ev, recovering=True)
        except (ProviderError, ProviderConfigError) as e:
            self._feed_event(
                QualityIssue.GAP_UNRECOVERED,
                Severity.ERROR,
                f"{reason}: history request failed ({e})",
                start=start.isoformat(),
                end=end.isoformat(),
            )
            for st in self.monitor.states.values():
                st.last_unrecovered_gap_at = end
            return 0
        n = self.stats["recovered"] - before
        still_missing = {s: self.validator.missing_count(s) for s in self.subscription_symbols}
        still_missing = {s: m for s, m in still_missing.items() if m}
        if still_missing:
            self._feed_event(
                QualityIssue.GAP_UNRECOVERED,
                Severity.WARNING,
                f"{reason}: {n} event(s) recovered, still missing {still_missing}",
                recovered=n,
                missing=still_missing,
            )
            for sym in still_missing:
                root = map_contract(sym, end.date()).root
                if root in self.monitor.states:
                    self.monitor.states[root].last_unrecovered_gap_at = end
        else:
            self._feed_event(
                QualityIssue.GAP_BACKFILLED,
                Severity.INFO,
                f"{reason}: {n} event(s) recovered",
                recovered=n,
                start=start.isoformat(),
                end=end.isoformat(),
            )
        return n

    # -- housekeeping --------------------------------------------------------------------------------------
    async def housekeeping(self) -> None:
        now = self.clock()
        for b in self.candles.flush(now):
            self.writer.add_bar(b)
            self.stats["bars"] += 1
        connected = any(st.connection == Connection.CONNECTED for st in self.monitor.states.values())
        if connected and not self.provider.finite:  # a replay has no wall-clock freshness
            for root in self.roots:
                if not session_at(root, now).is_open:
                    continue
                st = self.monitor.states[root]
                since = (
                    max(x for x in (self._last_msg_at.get(root), st.connected_since) if x is not None)
                    if (self._last_msg_at.get(root) or st.connected_since)
                    else None
                )
                last_data = st.last_event_at or st.connected_since
                silent = (now - since).total_seconds() if since else 0.0
                data_silent = (now - last_data).total_seconds() if last_data else 0.0
                if self.expected_delay_s is None:
                    data_silent = 0.0  # historical poller: no wall-clock data expectation, only liveness
                if silent > self.stale_after_s or data_silent > self.no_data_after_s:
                    if root not in self._stale:
                        self._stale.add(root)
                        self.candles.mark_gap()
                        self._emit(
                            QualityEvent(
                                now,
                                self.provider.name,
                                QualityIssue.FEED_STALE,
                                Severity.WARNING,
                                root,
                                st.contract_symbol,
                                f"no market data for {max(silent, data_silent):.1f} s while open",
                            )
                        )
                    if silent > self.stale_after_s * self.stall_reconnect_factor and self._reconnect_reason is None:
                        self._reconnect_reason = f"{root} feed stalled for {silent:.1f} s"
            new_syms = self.subscription(now).symbols
            if self.subscription_symbols and new_syms != self.subscription_symbols and self._reconnect_reason is None:
                self._reconnect_reason = f"contract roll: subscribe {new_syms}"
            if (
                self._gap_pending_since is not None
                and (now - self._gap_pending_since).total_seconds() >= self.gap_recovery_delay_s
            ):
                start = self._gap_pending_since - timedelta(minutes=5)
                self._gap_pending_since = None
                await self.recover(start, now, "sequence gap")
        await self.writer.flush()
        await self.publish_status(now)

    async def publish_status(self, now: datetime) -> None:
        raw = self.monitor.raw()
        if self.registry is not None:
            try:
                await self.registry.publish(raw, now, self.provider.name)
            except Exception:
                log.warning("feed_registry_publish_failed")
        if self.hub is None:
            return
        periodic = self._last_feed_pub is None or (now - self._last_feed_pub).total_seconds() >= 5
        for root, d in raw.items():
            view = describe(
                root,
                d,
                now,
                self.provider.name,
                stale_after_s=self.stale_after_s,
                delayed_after_ms=self.delayed_after_ms,
            )
            if periodic or self._last_health.get(root) != view["health"]:
                self._last_health[root] = view["health"]
                await self.hub.publish({"type": "feed", **view})  # same shape as GET /market/{root}/status
        if periodic:
            self._last_feed_pub = now

    @property
    def failed(self) -> bool:
        """True when the provider refused to start (configuration error): retrying cannot help."""
        return any(st.connection == Connection.ERROR for st in self.monitor.states.values())

    async def _housekeeping_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.housekeeping()
            except Exception:
                log.exception("market_data_housekeeping_failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.housekeeping_s)

    # -- lifecycle -----------------------------------------------------------------------------------------
    async def _stream(self, sub: Subscription, stop: asyncio.Event) -> bool:
        """Consume the provider stream until it ends (True), stop is requested (False) or a reconnect
        is needed (_Reconnect). A pump task decouples the provider generator from our timeouts."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=10_000)
        done = object()

        async def pump():
            try:
                async for ev in self.provider.stream(sub):
                    await queue.put(ev)
                await queue.put(done)
            except Exception as e:  # delivered to the consumer
                await queue.put(e)

        task = asyncio.create_task(pump())
        try:
            while True:
                if stop.is_set():
                    return False
                if self._reconnect_reason:
                    reason, self._reconnect_reason = self._reconnect_reason, None
                    raise _Reconnect(reason)
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=min(0.5, self.housekeeping_s))
                except TimeoutError:
                    continue
                if item is done:
                    return True
                if isinstance(item, BaseException):
                    raise item
                await self.process(item)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def run(self, stop: asyncio.Event | None = None, max_connections: int | None = None) -> None:
        stop = stop or asyncio.Event()
        hk = asyncio.create_task(self._housekeeping_loop(stop))
        backoff = self.backoff_initial_s
        connections = 0
        try:
            while not stop.is_set():
                if max_connections is not None and connections >= max_connections:
                    break
                connections += 1
                now = self.clock()
                self.monitor.set_connection(Connection.CONNECTING, now)
                received_before = self.stats["received"]
                try:
                    await self.provider.connect()
                    sub = self.subscription(now)
                    await self.provider.prepare(sub)
                    self.refresh_kind()
                    self.subscription_symbols = sub.symbols
                    self.monitor.set_connection(Connection.CONNECTED, self.clock())
                    self._feed_event(
                        QualityIssue.FEED_CONNECTED,
                        Severity.INFO,
                        f"connected to {self.provider.name}",
                        symbols=list(sub.symbols),
                    )
                    if self._last_disconnect_at is not None:
                        start = (self._last_accepted_ts or self._last_disconnect_at) - timedelta(seconds=1)
                        await self.recover(start, self.clock(), "reconnect")
                        self._last_disconnect_at = None
                    finished = await self._stream(sub, stop)
                    if finished and self.provider.finite:
                        for b in self.candles.flush_all():
                            self.writer.add_bar(b)
                            self.stats["bars"] += 1
                        self.monitor.set_connection(Connection.FINISHED, self.clock())
                        self._feed_event(
                            QualityIssue.FEED_DISCONNECTED, Severity.INFO, "replay finished", stats=dict(self.stats)
                        )
                        break
                    if not finished:
                        break  # stop requested
                    raise ProviderError("stream ended unexpectedly")
                except ProviderConfigError as e:
                    log.error("market_data_provider_config_error", extra={"error": str(e)})
                    self.monitor.set_connection(Connection.ERROR, self.clock(), str(e))
                    self._feed_event(QualityIssue.PROVIDER_ERROR, Severity.CRITICAL, f"configuration error: {e}")
                    break
                except (ProviderError, _Reconnect, OSError) as e:
                    self._disconnected(str(e) or type(e).__name__)
                except Exception as e:  # unexpected: never let the worker die silently
                    log.exception("market_data_pipeline_error")
                    self._disconnected(f"{type(e).__name__}: {e}")
                finally:
                    with contextlib.suppress(Exception):
                        await self.provider.close()
                if stop.is_set():
                    break
                if self.stats["received"] > received_before:
                    backoff = self.backoff_initial_s
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                backoff = min(backoff * 2, self.backoff_max_s)
        finally:
            stop.set()
            with contextlib.suppress(asyncio.CancelledError):
                await hk
            for _ in range(3):
                if await self.writer.flush():
                    break
                await asyncio.sleep(0.2)
            await self.publish_status(self.clock())

    def _disconnected(self, reason: str) -> None:
        now = self.clock()
        self._last_disconnect_at = now
        self.candles.mark_gap()
        self.monitor.set_connection(Connection.DISCONNECTED, now, reason)
        self._feed_event(QualityIssue.FEED_DISCONNECTED, Severity.ERROR, f"disconnected: {reason}")
        self.stats["disconnects"] += 1
