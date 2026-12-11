"""Integration tests: pipeline + real PostgreSQL (+ Redis where noted)."""

import asyncio
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from atlas.db.session import Database
from atlas.domain import calendar as cal
from atlas.marketdata.feed import MemoryFeedRegistry, RedisFeedRegistry, describe
from atlas.marketdata.ingest import build_continuous_series, import_file
from atlas.marketdata.models import DataKind
from atlas.marketdata.pipeline import MarketDataPipeline
from atlas.marketdata.providers.databento import DatabentoProvider
from atlas.marketdata.providers.file import read_events
from atlas.marketdata.providers.simulator import FaultPlan, SimulatedProvider
from atlas.marketdata.repository import MarketDataWriter
from atlas.services.pubsub import Hub
from tests.conftest import TEST_DB, requires_db, run_sql

from .helpers import T0

DATA = Path(__file__).parent.parent / "data"
ROOTS = ["NQ", "ES", "GC"]


def anchored_clock(anchor: datetime):
    start = time.monotonic()
    return lambda: anchor + timedelta(seconds=time.monotonic() - start)


def count(table: str, where: str = "true") -> int:
    return run_sql(f"SELECT count(*) AS n FROM {table} WHERE {where}")[0]["n"]


def issues() -> dict:
    return {r["issue"]: r["n"] for r in run_sql("SELECT issue, count(*) AS n FROM data_quality_events GROUP BY issue")}


async def run_for(pipeline: MarketDataPipeline, seconds: float):
    stop = asyncio.Event()
    task = asyncio.create_task(pipeline.run(stop))
    await asyncio.sleep(seconds)
    stop.set()
    await asyncio.wait_for(task, timeout=10)


def sim_pipeline(db, clock, faults=None, **kw):
    provider = SimulatedProvider(seed=3, interval_s=0.01, clock=clock, faults=faults or FaultPlan())
    writer = MarketDataWriter(db.sessionmaker, provider.name)
    defaults = dict(clock=clock, bar_timeframe="1s", housekeeping_s=0.1, backoff_initial_s=0.05, backoff_max_s=0.2)
    defaults.update(kw)
    return MarketDataPipeline(provider, ROOTS, writer, **defaults), provider, writer


# --- historical import ----------------------------------------------------------------------------------------
@requires_db
def test_file_import_end_to_end(clean):
    async def go():
        db = Database(TEST_DB)
        try:
            return await import_file(db, DATA / "es_nq_sample.csv")
        finally:
            await db.dispose()

    rep = asyncio.run(go())
    assert (rep["received"], rep["accepted"], rep["rejected"]) == (12, 7, 5)
    assert rep["data_kind"] == "historical"
    for issue in (
        "duplicate",
        "sequence_gap",
        "off_tick",
        "crossed_quote",
        "continuous_not_executable",
        "outside_session",
    ):
        assert rep["issues"][issue] == 1, issue
    assert count("market_ticks") == 6 and count("market_quotes") == 1
    assert count("market_events_raw") == 12 and count("market_events_raw", "accepted") == 7
    bars = run_sql(
        "SELECT contract_symbol, ts, open, high, low, close, volume, has_gaps, quality::text AS q "
        "FROM market_bars ORDER BY contract_symbol, ts"
    )
    es0 = bars[0]
    assert (es0["contract_symbol"], es0["ts"]) == ("ESZ6", T0)
    assert (es0["open"], es0["high"], es0["low"], es0["close"], es0["volume"]) == (
        Decimal("6000.25"),
        Decimal("6000.50"),
        Decimal("6000.00"),
        Decimal("6000.00"),
        7,
    )
    assert es0["has_gaps"] is True and es0["q"] == "historical"
    assert [(b["contract_symbol"], b["volume"]) for b in bars] == [("ESZ6", 7), ("ESZ6", 3), ("NQZ6", 3)]
    assert set(issues()) >= {"duplicate", "sequence_gap", "off_tick", "crossed_quote", "outside_session"}

    # Re-importing the same file does not duplicate normalized data.
    asyncio.run(go())
    assert count("market_ticks") == 6 and count("market_bars") == 3


# --- live loop with the simulator --------------------------------------------------------------------------------
@requires_db
def test_simulated_live_loop_persists_and_reports(clean):
    events = []

    async def go():
        db = Database(TEST_DB)
        clock = anchored_clock(T0)
        hub = Hub(None)
        hub.subscribe(events.append)
        registry = MemoryFeedRegistry()
        p, provider, _ = sim_pipeline(db, clock, registry=registry, hub=hub)
        await run_for(p, 2.0)
        raw, age = await registry.get("ES", "simulator")
        await db.dispose()
        return p, raw, age, clock()

    p, raw, age, now = asyncio.run(go())
    assert count("market_ticks", "data_kind = 'simulated'") > 50
    assert count("market_quotes") > 50 and count("market_bars", "quality = 'simulated'") > 0
    assert count("market_ticks", "data_kind <> 'simulated'") == 0
    assert {r["contract_symbol"] for r in run_sql("SELECT DISTINCT contract_symbol FROM market_ticks")} == {
        "ESZ6",
        "ESH7",
        "NQZ6",
        "NQH7",
        "GCG7",
        "GCJ7",
    }
    view = describe("ES", raw, now, "simulated", stale_after_s=10, delayed_after_ms=2000)
    assert view["data_kind"] == "simulated" and view["front_contract"] == "ESZ6"
    assert view["usable_for_signals"] is False and "not live" in view["reasons"][0]
    assert {e["type"] for e in events} == {"market", "feed"}
    assert all(e["data_kind"] == "simulated" for e in events if e["type"] == "market")


@requires_db
def test_disconnect_reconnect_and_gap_recovery(clean):
    async def go():
        db = Database(TEST_DB)
        clock = anchored_clock(T0)
        p, provider, _ = sim_pipeline(
            db, clock, FaultPlan(gap_every=9, gap_trades_only=True, disconnect_after=400), gap_recovery_delay_s=0.2
        )
        await run_for(p, 3.0)
        await db.dispose()
        return p, provider

    p, provider = asyncio.run(go())
    assert provider.connections >= 2
    found = issues()
    assert found.get("feed_disconnected", 0) >= 1 and found.get("feed_connected", 0) >= 2
    assert found.get("sequence_gap", 0) >= 1
    assert found.get("gap_backfilled", 0) >= 1 and p.stats["recovered"] > 0
    assert count("market_ticks", "'out_of_order' = ANY(flags)") > 0  # recovered trades, flagged as late
    st = p.monitor.states["ES"]
    assert st.reconnects >= 1


@requires_db
def test_stalled_feed_goes_stale_and_reconnects(clean):
    async def go():
        db = Database(TEST_DB)
        clock = anchored_clock(T0)
        p, provider, _ = sim_pipeline(
            db, clock, FaultPlan(stall_after=60), stale_after_s=0.3, stall_reconnect_factor=2.0
        )
        provider.heartbeat_s = 1000  # a stalled connection sends nothing at all
        await run_for(p, 2.5)
        await db.dispose()
        return p, provider

    p, provider = asyncio.run(go())
    assert issues().get("feed_stale", 0) >= 1
    assert provider.connections >= 2


@requires_db
def test_provider_configuration_error_is_reported_not_retried(clean):
    async def go():
        db = Database(TEST_DB)
        p = MarketDataPipeline(
            DatabentoProvider(api_key=""), ROOTS, MarketDataWriter(db.sessionmaker, "databento"), housekeeping_s=0.1
        )
        await asyncio.wait_for(p.run(), timeout=5)
        await db.dispose()
        return p

    p = asyncio.run(go())
    assert p.monitor.states["ES"].connection.value == "error"
    assert issues().get("provider_error") == 1
    view = describe(
        "ES", p.monitor.raw()["ES"], datetime.now(UTC), "databento", stale_after_s=10, delayed_after_ms=2000
    )
    assert view["health"] == "error" and not view["usable_for_signals"]


# --- database outage -----------------------------------------------------------------------------------------
class FlakySessions:
    """Session factory that fails the first `n` times (like a database that is down), then works."""

    def __init__(self, real, n):
        self.real, self.n = real, n

    def __call__(self):
        if self.n > 0:
            self.n -= 1
            raise ConnectionRefusedError("database down")
        return self.real()


@requires_db
def test_database_outage_buffers_then_writes_everything_once(clean):
    async def go():
        db = Database(TEST_DB)
        writer = MarketDataWriter(FlakySessions(db.sessionmaker, 2), "file")
        p = MarketDataPipeline(SimulatedProvider(), ROOTS, writer, data_kind=DataKind.HISTORICAL)
        for ev in read_events(DATA / "es_nq_sample.csv"):
            await p.process(ev)
        results = [await writer.flush() for _ in range(3)]
        await db.dispose()
        return results, writer

    results, writer = asyncio.run(go())
    assert results == [False, False, True]
    assert writer.size() == 0 and writer.failures == 2
    assert count("market_ticks") == 6 and count("market_events_raw") == 12
    assert issues().get("persistence_error") == 1


def test_buffer_overflow_is_reported_not_silent():
    w = MarketDataWriter(None, "x", max_buffer=10)
    for ev in read_events(DATA / "es_nq_sample.csv"):
        w.add_raw(ev, True)
    assert w.dropped_raw > 0 and w.size() <= 11
    assert any(q["issue"] == "persistence_error" for q in w.buf["quality"])


# --- feed registry in Redis -----------------------------------------------------------------------------------
def test_redis_feed_registry_roundtrip_and_expiry():
    import os

    url = os.environ.get("ATLAS_TEST_REDIS_URL")
    if not url:
        pytest.skip("needs redis")
    from redis.asyncio import Redis

    async def go():
        r = Redis.from_url(url)
        reg = RedisFeedRegistry(r, ttl_s=1)
        await reg.publish({"ES": {"connection": "connected", "data_kind": "live"}})
        first = await reg.get("ES")
        await asyncio.sleep(1.2)
        second = await reg.get("ES")
        await r.aclose()
        return first, second

    first, second = asyncio.run(go())
    assert first[0]["connection"] == "connected" and first[1] < 1
    assert second == (None, None)  # worker gone => key expired => API reports not_running


# --- sessions, overrides, continuous, constraints ------------------------------------------------------------
@requires_db
def test_session_metadata_and_overrides(clean):
    from atlas.services.market_calendar import calendar_differences, load_overrides, sync_trading_sessions

    run_sql(
        "INSERT INTO calendar_overrides (day, root, kind, halt_et, source, reference) VALUES "
        "('2026-12-24', 'ES', 'early_close', '13:15', 'cme_official', 'test notice')"
    )

    async def go():
        db = Database(TEST_DB)
        try:
            async with db.sessionmaker() as s:
                n_over = await load_overrides(s)
                n = await sync_trading_sessions(s, date(2026, 12, 21), date(2026, 12, 31), ["ES"])
            return n_over, n
        finally:
            await db.dispose()

    try:
        n_over, n = asyncio.run(go())
        diffs = calendar_differences("ES", date(2026, 12, 1), date(2026, 12, 31))
    finally:
        cal.set_overrides([])
    assert n_over == 1 and n == 9  # weekdays Dec 21-31
    rows = {r["trading_date"]: r for r in run_sql("SELECT * FROM trading_sessions WHERE root = 'ES'")}
    assert rows[date(2026, 12, 24)]["kind"] == "early_close" and rows[date(2026, 12, 24)]["source"] == "cme_official"
    assert rows[date(2026, 12, 25)]["kind"] == "holiday_closed" and rows[date(2026, 12, 25)]["opens_at"] is None
    assert rows[date(2026, 12, 28)]["opens_at"] == datetime(2026, 12, 27, 23, 0, tzinfo=UTC)
    assert diffs and diffs[0]["computed"]["kind"] == "normal" and diffs[0]["authoritative"]["kind"] == "early_close"


@requires_db
def test_continuous_series_from_database_is_not_executable(clean):
    import asyncpg

    from .test_candles_continuous import roll_dataset

    async def go():
        db = Database(TEST_DB)
        w = MarketDataWriter(db.sessionmaker, "t")
        for b in roll_dataset():
            w.add_bar(b)
        assert await w.flush()
        rep = await build_continuous_series(db, "ES", "1h", "t", "back_adjusted")
        await db.dispose()
        return rep

    rep = asyncio.run(go())
    assert rep["output_bars"] == 4 and rep["executable"] is False and Decimal(rep["rolls"][0]["adjustment"]) == 50
    rows = run_sql("SELECT contract_symbol, source_contract FROM market_bars WHERE series = 'continuous_back_adjusted'")
    assert all(r["contract_symbol"] == "" and r["source_contract"] for r in rows)
    with pytest.raises(asyncpg.CheckViolationError):
        run_sql(
            "INSERT INTO market_bars (ts, root, series, contract_symbol, timeframe, provider, open, high, low, "
            "close, volume, quality, source_contract) VALUES (now(), 'ES', 'continuous_back_adjusted', 'ESH7', '1h',"
            " 't', 1, 1, 1, 1, 1, 'historical', 'ESH7')"
        )


@requires_db
def test_signal_can_never_reference_a_continuous_contract(clean):
    import asyncpg

    with pytest.raises(asyncpg.CheckViolationError, match="ck_signal_executable_symbol"):
        run_sql("""INSERT INTO signals (id, dedupe_key, root, contract_symbol, direction, timeframe, entry_price,
            stop_loss, take_profit_1, take_profit_2, risk_reward, quality_score, expires_at, market_regime,
            explanation, data_quality, is_simulated) VALUES (gen_random_uuid(), 'c', 'ES', 'ES.c.0', 'LONG', '1m',
            100, 99, 101, 102, 1, 50, now() + interval '1 hour', 'x', 'x', 'live', false)""")


def test_ingest_cli_help_needs_no_configuration():
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if not k.startswith("ATLAS_")}
    r = subprocess.run(
        [sys.executable, "-m", "atlas.marketdata.ingest", "provider", "--help"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=Path(__file__).parents[2],
    )
    assert r.returncode == 0 and "--symbols" in r.stdout, r.stderr


@requires_db
def test_provider_bars_are_persisted_as_historical_bars(clean):
    """Massive free plan (8-hour-old 1-minute bars) through the real pipeline and database."""
    import httpx

    from atlas.marketdata.providers.massive import MassiveProvider

    from .test_adapters import _aggs

    start = int((T0 - timedelta(hours=8)).timestamp()) * 1_000_000_000

    def handler(req):
        return httpx.Response(200, json={"status": "OK", "results": _aggs(start, 4, req.url.path.rsplit("/", 1)[1])})

    async def go():
        db = Database(TEST_DB)
        provider = MassiveProvider(api_key="k", plan="basic", poll_s=15, transport=httpx.MockTransport(handler))
        writer = MarketDataWriter(db.sessionmaker, provider.name)
        p = MarketDataPipeline(provider, ROOTS, writer, clock=anchored_clock(T0), housekeeping_s=0.1)
        await run_for(p, 1.0)
        await db.dispose()
        return p

    p = asyncio.run(go())
    rows = run_sql("SELECT root, contract_symbol, timeframe, provider, quality, open, close, volume FROM market_bars")
    assert len(rows) == 12  # 4 bars x NQ, ES, GC front contracts
    assert {r["quality"] for r in rows} == {"historical"} and {r["provider"] for r in rows} == {"massive"}
    assert {r["contract_symbol"] for r in rows} == {"ESZ6", "NQZ6", "GCG7"} and {r["timeframe"] for r in rows} == {"1m"}
    assert count("market_ticks") == 0 and count("market_quotes") == 0  # bars are never turned into trades
    assert p.stats["provider_bars"] == 12
