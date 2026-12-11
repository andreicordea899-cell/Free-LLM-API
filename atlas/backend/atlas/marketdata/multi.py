"""Several market data sources at once: one pipeline per provider plus a SourceArbiter.

Each pipeline keeps its own connection lifecycle (backoff, heartbeats, reconnection, gap recovery),
validation and storage, so a failing source never disturbs the others. The arbiter decides, per
instrument, which source the app is shown (sources.combine: live > delayed > historical), records
every switch as a data quality event, publishes the combined view on the WebSocket and forwards
prices of the ACTIVE source only: a client never receives two sources' prices for one instrument.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from .feed import describe
from .models import QualityEvent, QualityIssue, Severity
from .pipeline import MarketDataPipeline
from .sources import combine

log = logging.getLogger("atlas.marketdata.multi")


def utcnow() -> datetime:
    return datetime.now(UTC)


class GatedHub:
    """Hub handed to each pipeline: its per-source feed views are dropped (the arbiter publishes
    the combined view) and its prices pass only while it is the instrument's active source."""

    def __init__(self, hub, arbiter: SourceArbiter, provider: str):
        self.hub, self.arbiter, self.provider = hub, arbiter, provider

    async def publish(self, msg: dict) -> None:
        if self.hub is None:
            return
        if msg.get("type") == "feed":
            return
        if msg.get("type") == "market" and self.arbiter.active.get(msg.get("root")) != self.provider:
            return
        await self.hub.publish(msg)


class SourceArbiter:
    def __init__(
        self,
        pipelines: list[MarketDataPipeline],
        roots: list[str],
        hub=None,
        *,
        stale_after_s: float = 10.0,
        delayed_after_ms: float = 2000.0,
        interval_s: float = 1.0,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.pipelines = pipelines
        self.roots = roots
        self.hub = hub
        self.stale_after_s = stale_after_s
        self.delayed_after_ms = delayed_after_ms
        self.interval_s = interval_s
        self.clock = clock
        self.active: dict[str, str | None] = {}
        self.switches = 0
        self._last_sig: dict[str, tuple] = {}
        self._last_pub: datetime | None = None
        self._had_source: set[str] = set()

    def views(self, root: str, now: datetime) -> list[dict]:
        out = []
        for p in self.pipelines:
            raw = p.monitor.raw().get(root)
            out.append(
                describe(
                    root,
                    raw,
                    now,
                    p.provider.name,
                    stale_after_s=max(self.stale_after_s, p.stale_after_s),
                    delayed_after_ms=self.delayed_after_ms,
                )
            )
        return out

    def combined(self, root: str, now: datetime) -> dict:
        return combine(self.views(root, now), now)

    async def tick(self) -> dict[str, dict]:
        now = self.clock()
        periodic = self._last_pub is None or (now - self._last_pub).total_seconds() >= 5
        result = {}
        for root in self.roots:
            view = self.combined(root, now)
            result[root] = view
            new = view.get("active_source")
            old = self.active.get(root, "__unset__")
            if new != old:
                self.active[root] = new
                # Startup (nothing active yet -> first source) is not a switch.
                if old not in ("__unset__", None) or (old is None and root in self._had_source):
                    self.switches += 1
                    self._record_switch(root, old, new, view, now)
                if new is not None:
                    self._had_source.add(root)
            sig = (new, view.get("health"), view.get("effective_kind"), view.get("fallback"))
            if self.hub is not None and (periodic or self._last_sig.get(root) != sig):
                self._last_sig[root] = sig
                await self.hub.publish({"type": "feed", **view})
        if periodic:
            self._last_pub = now
        return result

    def _record_switch(self, root: str, old, new, view: dict, now: datetime) -> None:
        owner = next((p for p in self.pipelines if p.provider.name == new), self.pipelines[0])
        sev = Severity.INFO if not view.get("fallback") else Severity.WARNING
        if new is None:
            sev = Severity.ERROR
        msg = f"{root}: active source {old or 'none'} -> {new or 'none'}"
        if view.get("fallback"):
            msg += f" (fallback to {view.get('effective_kind')} data)"
        q = QualityEvent(
            now,
            new or "arbiter",
            QualityIssue.SOURCE_SWITCHED,
            sev,
            root,
            view.get("contract_symbol"),
            msg,
            {"from": old, "to": new, "effective_kind": view.get("effective_kind"), "fallback": view.get("fallback")},
        )
        owner.writer.add_quality(q)
        log.info("market_data_source_switched", extra={"root": root, "from": old, "to": new})

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("source_arbiter_failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.interval_s)


async def run_sources(pipelines: list[MarketDataPipeline], arbiter: SourceArbiter, stop: asyncio.Event) -> None:
    """Run every pipeline and the arbiter until `stop`. Each pipeline has its own stop event, so one
    pipeline ending (configuration error, finished replay) does not stop the others."""
    stops = [asyncio.Event() for _ in pipelines]
    tasks = [asyncio.create_task(p.run(s)) for p, s in zip(pipelines, stops, strict=True)]
    arb = asyncio.create_task(arbiter.run(stop))
    try:
        await stop.wait()
    finally:
        for s in stops:
            s.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        stop.set()
        with contextlib.suppress(asyncio.CancelledError):
            await arb
        with contextlib.suppress(Exception):
            await arbiter.tick()
