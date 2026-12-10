import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from atlas.marketdata.models import Aggressor, DataKind, EventKind
from atlas.marketdata.provider import ProviderConfigError, ProviderError, Subscription
from atlas.marketdata.providers.databento import UNDEF_PRICE, ns_to_dt, px, record_to_event
from atlas.marketdata.providers.file import FileFormatError, FileProvider, read_events
from atlas.marketdata.providers.simulator import FaultPlan, SimulatedProvider, stepping_clock

from .helpers import T0

DATA = Path(__file__).parent.parent / "data"


async def take(provider, sub, n):
    out = []
    async for ev in provider.stream(sub):
        out.append(ev)
        if len(out) >= n:
            break
    return out


def sim(**kw):
    return SimulatedProvider(realtime=False, clock=stepping_clock(T0, timedelta(milliseconds=250)), **kw)


# --- simulator -----------------------------------------------------------------------------------------
def test_simulator_is_labelled_and_deterministic():
    async def run(seed):
        p = sim(seed=seed)
        await p.connect()
        return await take(p, Subscription(("ESZ6",)), 20)

    a, b = asyncio.run(run(1)), asyncio.run(run(1))
    assert [(e.price, e.bid, e.size) for e in a] == [(e.price, e.bid, e.size) for e in b]
    assert sim().data_kind == DataKind.SIMULATED


def test_simulator_respects_sessions():
    async def run():
        p = SimulatedProvider(
            realtime=False,
            clock=stepping_clock(datetime(2026, 12, 12, 15, 0, tzinfo=UTC), timedelta(seconds=1)),
            heartbeat_s=1,
        )
        await p.connect()
        return await take(p, Subscription(("ESZ6",)), 3)

    evs = asyncio.run(run())  # Saturday: only heartbeats
    assert {e.kind for e in evs} == {EventKind.HEARTBEAT}


def test_simulator_faults():
    async def run():
        p = sim(faults=FaultPlan(duplicate_every=5, disconnect_after=12))
        await p.connect()
        out = []
        with pytest.raises(ProviderError):
            async for ev in p.stream(Subscription(("ESZ6",), quotes=False)):
                out.append(ev)
        return out, p

    out, p = asyncio.run(run())
    assert len(out) == 12
    seqs = [e.seq for e in out]
    assert len(seqs) != len(set(seqs))  # duplicates present


def test_simulator_tape_keeps_lost_events_for_recovery():
    async def run():
        p = sim(faults=FaultPlan(gap_every=3))
        await p.connect()
        got = await take(p, Subscription(("ESZ6",), quotes=False), 10)
        hist = await p.historical_trades("ESZ6", T0 - timedelta(seconds=1), T0 + timedelta(hours=1))
        return got, hist

    got, hist = asyncio.run(run())
    assert len(hist) > len(got)  # the tape has the events that were lost in transit
    assert {e.seq for e in got} < {e.seq for e in hist}


# --- file import ------------------------------------------------------------------------------------------
def test_file_reader_parses_sample():
    evs = read_events(DATA / "es_nq_sample.csv")
    assert len(evs) == 12
    assert evs[1].kind == EventKind.TRADE and evs[1].price == Decimal("6000.25") and evs[1].aggressor == Aggressor.BUY
    assert evs[0].bid == Decimal("6000.00") and evs[0].ts_event.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "line,msg",
    [
        ("2026-12-08T15:00:00,ESZ6,trade,6000.25,1,B,,,,,1,", "no UTC offset"),
        ("2026-12-08T15:00:00+00:00,ESZ6,trade,abc,1,B,,,,,1,", "not a number"),
        ("2026-12-08T15:00:00+00:00,ESZ6,bar,6000,1,B,,,,,1,", "kind must be"),
        ("2026-12-08T15:00:00+00:00,ESZ6,trade,6000,1.5,B,,,,,1,", "not an integer"),
    ],
)
def test_file_reader_refuses_to_guess(tmp_path, line, msg):
    f = tmp_path / "x.csv"
    f.write_text("ts_event,symbol,kind,price,size,aggressor,bid,ask,bid_size,ask_size,seq,ts_recv\n" + line + "\n")
    with pytest.raises(FileFormatError, match=msg):
        read_events(f)


def test_file_provider_never_live(tmp_path):
    with pytest.raises(ProviderConfigError):
        FileProvider(path=tmp_path / "x.csv", declared_kind=DataKind.LIVE)


def test_file_provider_missing_file(tmp_path):
    with pytest.raises(ProviderConfigError):
        asyncio.run(FileProvider(path=tmp_path / "missing.csv").connect())


# --- databento record translation (shape per public docs; adapter not verified live) -----------------
class TradeMsg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Level:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class MBP1Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class SymbolMappingMsg:
    ts_event = 0


NS = 1_765_206_000_123_456_789  # 2025-12-08T15:00:00.123456789Z


def test_databento_fixed_point_and_timestamps():
    assert px(6000250000000) == Decimal("6000.25")
    assert px(UNDEF_PRICE) is None
    assert ns_to_dt(NS) == datetime(2025, 12, 8, 15, 0, 0, 123456, tzinfo=UTC)


def test_databento_trade_record():
    rec = TradeMsg(
        ts_event=NS, ts_recv=NS + 2_000_000, price=6000250000000, size=3, side="A", sequence=42, instrument_id=123
    )
    ev = record_to_event(rec, "ESZ6")
    assert (ev.kind, ev.price, ev.size, ev.aggressor, ev.seq) == (
        EventKind.TRADE,
        Decimal("6000.25"),
        3,
        Aggressor.SELL,
        42,
    )
    assert (ev.ts_recv - ev.ts_event) == timedelta(milliseconds=2)


def test_databento_mbp1_record():
    rec = MBP1Msg(
        ts_event=NS,
        ts_recv=NS,
        sequence=1,
        instrument_id=1,
        levels=[_Level(bid_px=6000000000000, ask_px=6000250000000, bid_sz=10, ask_sz=7)],
    )
    ev = record_to_event(rec, "ESZ6")
    assert (ev.kind, ev.bid, ev.ask, ev.bid_size, ev.ask_size) == (
        EventKind.QUOTE,
        Decimal("6000"),
        Decimal("6000.25"),
        10,
        7,
    )


def test_databento_other_records_ignored():
    assert record_to_event(SymbolMappingMsg(), "ESZ6") is None


def test_databento_without_sdk_or_key_is_a_config_error():
    from atlas.marketdata.providers.databento import DatabentoProvider

    with pytest.raises(ProviderConfigError):
        asyncio.run(DatabentoProvider(api_key="").connect())


# --- feed monitor ----------------------------------------------------------------------------------------
def test_monitor_never_mixes_prices_of_different_contracts():
    from atlas.marketdata.feed import FeedMonitor
    from atlas.marketdata.models import DataKind
    from atlas.marketdata.normalize import Normalizer

    from .helpers import quote, trade

    n = Normalizer("test", DataKind.HISTORICAL, {"ES"})
    m = FeedMonitor("test", DataKind.HISTORICAL, ["ES"])
    m.set_front("ES", "ESZ6")
    for ev in (
        trade("ESZ6", "6000.25"),
        quote("ESZ6", "6000.00", "6000.25"),
        trade("ESH7", "6050.00", t=1),
        quote("ESH7", "6049.75", "6050.00", t=1),
    ):
        m.on_event(n.normalize(ev).event)
    st = m.raw()["ES"]
    assert (st["contract_symbol"], st["last_trade_price"], st["bid"], st["ask"]) == (
        "ESZ6",
        "6000.25",
        "6000.00",
        "6000.25",
    )
    assert st["counts"]["accepted"] == 4  # the next contract still counts for freshness
    m.set_front("ES", "ESH7")  # roll: the old contract's prices disappear instead of showing under ESH7
    st = m.raw()["ES"]
    assert (st["contract_symbol"], st["last_trade_price"], st["bid"]) == ("ESH7", None, None)
