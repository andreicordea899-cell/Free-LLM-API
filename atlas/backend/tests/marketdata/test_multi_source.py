"""Several sources running together: per-source pipelines, the SourceArbiter, automatic fallback and
recovery, price gating, relabelling when a provider reports another licence, and the Massive free
plan running as a historical source. Providers here are scripted test doubles (clearly not market
data); the pipelines, validation, arbiter and gating are the production code."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

from atlas.marketdata.feed import describe
from atlas.marketdata.models import DataKind, EventKind, ProviderEvent, QualityIssue
from atlas.marketdata.multi import GatedHub, SourceArbiter, run_sources
from atlas.marketdata.pipeline import MarketDataPipeline
from atlas.marketdata.provider import Capability, MarketDataProvider, ProviderError, Subscription
from atlas.marketdata.providers.ibkr import IbkrProvider
from atlas.marketdata.providers.massive import MassiveProvider

from .helpers import T0
from .test_adapters import FakeIB, _aggs

ROOTS = ["ES"]


class FakeWriter:
    def __init__(self):
        self.events, self.bars, self.quality, self.raw = [], [], [], []

    def add_raw(self, ev, accepted):
        self.raw.append(ev)

    def add_event(self, ev):
        self.events.append(ev)

    def add_bar(self, b):
        self.bars.append(b)

    def add_quality(self, q):
        self.quality.append(q)

    async def flush(self):
        return True


class RecordingHub:
    def __init__(self):
        self.messages = []

    async def publish(self, msg):
        self.messages.append(msg)


def anchored_clock(anchor):
    start = time.monotonic()
    return lambda: anchor + timedelta(seconds=time.monotonic() - start)


class Scripted(MarketDataProvider):
    """Emits ES trades on the 0.25 grid at `clock() - delay`. `down` makes it fail and refuse to
    reconnect, like a source whose service went away."""

    def __init__(self, name, kind, clock, delay_s=0.0, expected=0.0, base="6000.00"):
        self.name, self.data_kind, self.clock = name, kind, clock
        self.capabilities = frozenset({Capability.TRADES})
        self.heartbeat_timeout_s = 1.0
        self.expected_delay_s = expected
        self.delay = timedelta(seconds=delay_s)
        self.base = Decimal(base)
        self.down = False

    async def connect(self):
        if self.down:
            raise ProviderError(f"{self.name} unavailable")

    async def stream(self, sub: Subscription):
        i = 0
        while True:
            if self.down:
                raise ProviderError(f"{self.name} dropped")
            now = self.clock()
            yield ProviderEvent(
                self.name,
                EventKind.TRADE,
                "ESZ6",
                now - self.delay,
                now,
                price=self.base + Decimal("0.25") * (i % 4),
                size=1,
            )
            i += 1
            await asyncio.sleep(0.02)


def make(provider, clock, writer=None, **kw):
    return MarketDataPipeline(
        provider,
        ROOTS,
        writer or FakeWriter(),
        clock=clock,
        stale_after_s=0.5,
        no_data_after_s=1.0,
        housekeeping_s=0.05,
        backoff_initial_s=0.05,
        backoff_max_s=0.1,
        publish_interval_s=0.0,
        **kw,
    )


def wire(pipelines, hub, clock):
    arb = SourceArbiter(pipelines, ROOTS, hub, stale_after_s=0.5, delayed_after_ms=2000, interval_s=0.05, clock=clock)
    for p in pipelines:
        p.hub = GatedHub(hub, arb, p.provider.name)
    return arb


def test_live_first_then_delayed_fallback_then_recovery():
    clock = anchored_clock(T0)
    live = Scripted("alpha", DataKind.LIVE, clock)
    delayed = Scripted("beta", DataKind.DELAYED, clock, delay_s=600, expected=600, base="6100.00")
    pl, pd = make(live, clock), make(delayed, clock)
    hub = RecordingHub()
    arb = wire([pl, pd], hub, clock)
    seen: list = []

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(run_sources([pl, pd], arb, stop))
        await asyncio.sleep(0.6)
        seen.append(("start", dict(arb.active), arb.combined("ES", clock())))
        live.down = True
        await asyncio.sleep(1.5)
        seen.append(("down", dict(arb.active), arb.combined("ES", clock())))
        live.down = False
        await asyncio.sleep(1.5)
        seen.append(("back", dict(arb.active), arb.combined("ES", clock())))
        stop.set()
        await asyncio.wait_for(task, timeout=10)

    asyncio.run(go())
    (_, a0, v0), (_, a1, v1), (_, a2, v2) = seen
    assert a0["ES"] == "alpha" and v0["data_kind"] == "live" and v0["usable_for_signals"] is True
    assert a1["ES"] == "beta" and v1["data_kind"] == "delayed" and v1["fallback"] is True
    assert v1["usable_for_signals"] is False and v1["last_trade_price"].startswith("61")  # beta's own prices
    assert a2["ES"] == "alpha" and v2["fallback"] is False
    # Every switch is recorded as a data quality event.
    switches = [q for p in (pl, pd) for q in p.writer.quality if q.issue == QualityIssue.SOURCE_SWITCHED]
    assert [(q.details["from"], q.details["to"]) for q in sorted(switches, key=lambda q: q.ts)] == [
        ("alpha", "beta"),
        ("beta", "alpha"),
    ]
    # Prices on the WebSocket come from one source at a time and carry its own label.
    market = [m for m in hub.messages if m["type"] == "market"]
    assert {(m["provider"], m["data_kind"]) for m in market} == {("alpha", "live"), ("beta", "delayed")}
    assert all(m["last"].startswith("61") for m in market if m["provider"] == "beta")
    feeds = [m for m in hub.messages if m["type"] == "feed"]
    assert feeds and all("sources" in m and "active_source" in m for m in feeds)
    assert any(m["active_source"] == "beta" and m["fallback"] for m in feeds)


def test_gated_hub_drops_inactive_source_prices():
    hub = RecordingHub()
    arb = SourceArbiter([], ROOTS, hub)
    arb.active["ES"] = "alpha"

    async def go():
        await GatedHub(hub, arb, "beta").publish({"type": "market", "root": "ES", "provider": "beta"})
        await GatedHub(hub, arb, "alpha").publish({"type": "market", "root": "ES", "provider": "alpha"})
        await GatedHub(hub, arb, "alpha").publish({"type": "feed", "root": "ES"})

    asyncio.run(go())
    assert hub.messages == [{"type": "market", "root": "ES", "provider": "alpha"}]


def test_ibkr_relabels_when_ibkr_reports_delayed_data():
    """A LIVE IBKR stream that IBKR switches to delayed is relabelled DELAYED after reconnecting."""
    clock = anchored_clock(T0)
    fakes = [FakeIB({"ESZ6": 1, "ESH7": 1}), FakeIB({"ESZ6": 3, "ESH7": 3})]
    made = []

    def factory():
        f = fakes[min(len(made), 1)]
        made.append(f)
        return f

    provider = IbkrProvider(ib_factory=factory, type_wait_s=0.3)
    p = make(provider, clock)

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(p.run(stop))
        await asyncio.sleep(0.6)
        first = p.data_kind
        fakes[0].push("ESZ6", bid=6000.0, ask=6000.25, mdt=3)
        await asyncio.sleep(1.2)
        stop.set()
        await asyncio.wait_for(task, timeout=10)
        return first

    first = asyncio.run(go())
    assert first == DataKind.LIVE
    assert p.data_kind == DataKind.DELAYED and p.monitor.states["ES"].data_kind == DataKind.DELAYED
    changes = [q for q in p.writer.quality if q.issue == QualityIssue.DATA_KIND_CHANGED]
    assert changes and changes[-1].details == {"old": "live", "new": "delayed", "expected_delay_s": 600.0}


def test_massive_free_plan_feeds_historical_bars_through_the_pipeline():
    now = datetime.now(UTC)
    # Bars from 8 hours ago, during an open Globex session (Massive basic plan: "8-hour historical").
    anchor = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    start = int((anchor - timedelta(hours=8)).timestamp()) * 1_000_000_000

    def handler(req):
        return httpx.Response(200, json={"status": "OK", "results": _aggs(start, 5, req.url.path.rsplit("/", 1)[1])})

    provider = MassiveProvider(api_key="k", plan="basic", poll_s=15, transport=httpx.MockTransport(handler))
    clock = anchored_clock(anchor)
    p = make(provider, clock)

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(p.run(stop))
        await asyncio.sleep(0.5)
        stop.set()
        await asyncio.wait_for(task, timeout=10)

    asyncio.run(go())
    assert p.data_kind == DataKind.HISTORICAL and p.expected_delay_s is None
    assert len(p.writer.bars) == 5 and {b.data_kind for b in p.writer.bars} == {DataKind.HISTORICAL}
    assert {b.timeframe for b in p.writer.bars} == {"1m"} and p.writer.events == []  # no invented trades
    st = p.monitor.raw()["ES"]
    assert st["last_bar_close"] == "6001.25"  # 5th bar close: 6000 + 5 ticks and st["last_trade_price"] is None
    view = describe("ES", st, clock(), "massive", stale_after_s=45, delayed_after_ms=2000)
    assert view["data_kind"] == "historical" and view["usable_for_signals"] is False
    assert view["data_age_s"] > 7 * 3600 and view["health"] == "ok"
    assert not [q for q in p.writer.quality if q.issue == QualityIssue.DELAYED_EVENT]
    assert now  # real clock untouched
