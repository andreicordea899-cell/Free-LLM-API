"""Phase 3 historical import: Massive paging and rate limits, front-contract windows, the ZN
reference series, and a resumable import into PostgreSQL. No real Massive data is used: every
response comes from a local mock transport with synthetic bars."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from atlas.db.session import Database
from atlas.domain.instruments import INSTRUMENTS, front_contract
from atlas.marketdata.history import import_history, period, plan_windows
from atlas.marketdata.provider import ProviderError
from atlas.marketdata.providers.massive import MassiveProvider
from atlas.marketdata.reference import REFERENCE, reference_contract, reference_front
from tests.conftest import TEST_DB, requires_db, run_sql

NS = 1_000_000_000
BASE = "https://api.massive.com"


# --- periods and windows ------------------------------------------------------------------------------------------
def test_period_12_and_24_months_use_the_same_code():
    assert period(12, date(2026, 12, 10)) == (date(2025, 12, 10), date(2026, 12, 10))
    assert period(24, date(2026, 12, 10)) == (date(2024, 12, 10), date(2026, 12, 10))
    assert period(1, date(2026, 3, 31)) == (date(2026, 2, 28), date(2026, 3, 31))
    with pytest.raises(ValueError):
        period(0, date(2026, 1, 1))


def test_windows_follow_the_executable_front_contract_with_warmup():
    ws = plan_windows(["ES", "GC"], date(2026, 3, 2), date(2026, 4, 30), warmup_days=14)
    got = [(w.symbol, w.front_from, w.front_to) for w in ws]
    assert got == [
        ("ESH6", date(2026, 3, 2), date(2026, 3, 11)),  # ES rolls 8 days before the 3rd Friday (20 Mar)
        ("ESM6", date(2026, 3, 12), date(2026, 4, 30)),
        ("GCJ6", date(2026, 3, 2), date(2026, 3, 26)),  # GC rolls 2 business days before first notice
        ("GCM6", date(2026, 3, 27), date(2026, 4, 30)),
    ]
    esm6 = ws[1]
    assert esm6.fetch_from == datetime(2026, 2, 25, tzinfo=UTC)  # 14 days warm-up + the Globex evening before
    assert esm6.fetch_to == datetime(2026, 5, 1, tzinfo=UTC)
    for w in ws:  # every date in a window really has that contract as front
        d = w.front_from
        while d <= w.front_to:
            assert front_contract(w.root, d).symbol == w.symbol
            d += timedelta(days=1)
    assert not any(w.reference for w in ws)


def test_windows_cover_the_period_without_gaps_or_overlap_for_24_months():
    ws = plan_windows(["NQ", "ES", "GC"], date(2024, 12, 11), date(2026, 12, 10))
    for root in ("NQ", "ES", "GC"):
        mine = [w for w in ws if w.root == root]
        assert mine[0].front_from == date(2024, 12, 11) and mine[-1].front_to == date(2026, 12, 10)
        for a, b in zip(mine, mine[1:], strict=False):
            assert b.front_from == a.front_to + timedelta(days=1)
            assert a.symbol != b.symbol


def test_unknown_root_is_refused():
    with pytest.raises(ValueError, match="unknown root"):
        plan_windows(["CL"], date(2026, 1, 1), date(2026, 1, 2))


# --- ZN reference ------------------------------------------------------------------------------------------------
def test_zn_is_reference_only_and_never_tradable():
    assert "ZN" in REFERENCE and "ZN" not in INSTRUMENTS


def test_zn_contract_dates_match_the_provider_definitions():
    # Massive's contract definitions (2026-12-11): ZNZ6 last trade 2026-12-21, ZNH7 2027-03-19.
    z6, h7 = reference_contract("ZN", 2026, 12), reference_contract("ZN", 2027, 3)
    assert (z6.symbol, z6.last_trade_date) == ("ZNZ6", date(2026, 12, 21))
    assert (h7.symbol, h7.last_trade_date) == ("ZNH7", date(2027, 3, 19))  # Good Friday 26 Mar is a holiday
    assert z6.first_notice_date == date(2026, 11, 30)
    assert z6.switch_date == date(2026, 11, 25)  # 2 business days before; Thanksgiving (26 Nov) skipped
    with pytest.raises(ValueError):
        reference_contract("ZN", 2026, 11)


def test_zn_front_switches_before_first_notice():
    assert reference_front("ZN", date(2026, 11, 24)).symbol == "ZNZ6"
    assert reference_front("ZN", date(2026, 11, 25)).symbol == "ZNH7"
    ws = plan_windows(["ZN"], date(2026, 11, 20), date(2026, 11, 30))
    assert [(w.symbol, w.reference) for w in ws] == [("ZNZ6", True), ("ZNH7", True)]


def test_zn_tick_grid_is_one_64th():
    spec = REFERENCE["ZN"]
    assert spec.is_valid_price(Decimal("112.515625"))
    assert not spec.is_valid_price(Decimal("112.51"))


# --- Massive paging and rate limits ---------------------------------------------------------------------------
def _bar(ticker: str, ns: int, i: int = 0, price: float | None = None):
    tick = {"GC": 0.1, "ZN": 0.015625}.get(ticker[:2], 0.25)
    p = price if price is not None else {"GC": 2900.0, "ZN": 112.0}.get(ticker[:2], 6000.0) + (i % 8) * tick
    return {
        "ticker": ticker,
        "window_start": ns,
        "open": p,
        "high": p + 2 * tick,
        "low": p - tick,
        "close": p + tick,
        "volume": 50 + i,
        "transactions": 5,
        "session_end_date": None,
    }


def paged_transport(bars_for, log: list, page_size: int = 3, fail_first: int = 0, next_host: str = BASE):
    """Serves `bars_for(ticker, gte_ns, lt_ns)` in pages of `page_size` with Massive-style next_url
    cursors. The first `fail_first` requests answer 429."""
    state = {"fails": fail_first}

    def handler(req: httpx.Request) -> httpx.Response:
        log.append(req)
        if state["fails"] > 0:
            state["fails"] -= 1
            return httpx.Response(429, json={"status": "ERROR"})
        q = {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}
        ticker = req.url.path.rsplit("/", 1)[-1]
        rows = bars_for(ticker, int(q["window_start.gte"]), int(q["window_start.lt"]))
        off = int(q.get("cursor", 0))
        page = rows[off : off + page_size]
        body = {"status": "OK", "results": page}
        if off + page_size < len(rows):
            body["next_url"] = (
                f"{next_host}/futures/v1/aggs/{ticker}?cursor={off + page_size}"
                f"&window_start.gte={q['window_start.gte']}&window_start.lt={q['window_start.lt']}"
            )
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def _minutes(start: datetime, n: int) -> list[int]:
    return [int((start + timedelta(minutes=i)).timestamp()) * NS for i in range(n)]


def test_pages_follow_next_url_and_stay_inside_the_window():
    t0 = datetime(2026, 3, 3, 14, 30, tzinfo=UTC)
    log: list = []
    rows = lambda tk, a, b: [_bar(tk, ns, i) for i, ns in enumerate(_minutes(t0, 8)) if a <= ns < b]  # noqa: E731
    p = MassiveProvider(api_key="k", plan="advanced", request_pause_s=0, transport=paged_transport(rows, log))

    async def go():
        return [pg async for pg in p.historical_bar_pages("ESH6", "1m", t0, t0 + timedelta(minutes=7))]

    pages = asyncio.run(go())
    assert [len(pg) for pg in pages] == [3, 3, 1]
    assert len(log) == 3
    ts = [e.ts_event for pg in pages for e in pg]
    assert ts == sorted(ts) and ts[0] == t0 and ts[-1] == t0 + timedelta(minutes=6)
    first = parse_qs(urlparse(str(log[0].url)).query)
    assert first["sort"] == ["window_start.asc"] and first["resolution"] == ["1min"]
    assert all(r.headers["authorization"] == "Bearer k" for r in log)


def test_next_url_to_another_host_is_refused():
    t0 = datetime(2026, 3, 3, 14, 30, tzinfo=UTC)
    rows = lambda tk, a, b: [_bar(tk, ns) for ns in _minutes(t0, 6)]  # noqa: E731
    p = MassiveProvider(
        api_key="k",
        plan="advanced",
        request_pause_s=0,
        transport=paged_transport(rows, [], next_host="https://evil.example"),
    )
    with pytest.raises(ProviderError, match="another host"):
        asyncio.run(p.historical_bars("ESH6", "1m", t0, t0 + timedelta(hours=1)))


def test_rate_limit_is_retried_then_gives_up(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr("atlas.marketdata.providers.massive.asyncio.sleep", fake_sleep)
    t0 = datetime(2026, 3, 3, 14, 30, tzinfo=UTC)
    rows = lambda tk, a, b: [_bar(tk, ns) for ns in _minutes(t0, 2)]  # noqa: E731
    log: list = []
    transport = paged_transport(rows, log, fail_first=2)
    p = MassiveProvider(api_key="k", plan="basic", rate_limit_wait_s=60, transport=transport)
    assert len(asyncio.run(p.historical_bars("ESH6", "1m", t0, t0 + timedelta(hours=1)))) == 2
    assert len(log) == 3
    # no pause before the first request; each 429 waits 60 s; each retry keeps the 12.5 s pacing
    assert sleeps == [60, 12.5, 60, 12.5]

    log2: list = []
    p2 = MassiveProvider(api_key="k", plan="basic", max_retries=1, transport=paged_transport(rows, log2, fail_first=5))
    with pytest.raises(ProviderError, match="429"):
        asyncio.run(p2.historical_bars("ESH6", "1m", t0, t0 + timedelta(hours=1)))
    assert len(log2) == 2


def test_pause_between_requests_depends_on_the_plan():
    assert MassiveProvider(api_key="k", plan="basic").request_pause_s == 12.5  # 5 requests / minute
    assert MassiveProvider(api_key="k", plan="advanced").request_pause_s == 0.2
    assert MassiveProvider(api_key="k", plan="basic", request_pause_s=30).request_pause_s == 30


# --- import into PostgreSQL ------------------------------------------------------------------------------------
def _rth_minutes(a_ns: int, b_ns: int) -> list[int]:
    """Weekday bars 14:30–14:39 UTC (inside every root's session) between a and b."""
    out = []
    d = datetime.fromtimestamp(a_ns / NS, UTC).date()
    end = datetime.fromtimestamp(b_ns / NS, UTC).date()
    while d <= end:
        if d.weekday() < 5:
            for ns in _minutes(datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC), 10):
                if a_ns <= ns < b_ns:
                    out.append(ns)
        d += timedelta(days=1)
    return out


def _synthetic(bad_es_at: int | None = None, bad_zn_at: int | None = None):
    def rows(ticker, a, b):
        out = []
        for i, ns in enumerate(_rth_minutes(a, b)):
            r = _bar(ticker, ns, i)
            if ticker.startswith("ES") and ns == bad_es_at:
                r = _bar(ticker, ns, i, price=6000.1)  # off the 0.25 tick grid
            if ticker.startswith("ZN") and ns == bad_zn_at:
                r = _bar(ticker, ns, i, price=112.01)  # off the 1/64 grid
            out.append(r)
        return out

    return rows


@pytest.fixture
def market_clean(migrated):
    run_sql("TRUNCATE market_bars, market_events_raw, data_quality_events RESTART IDENTITY CASCADE")


@requires_db
def test_import_stores_front_contract_bars_resumes_and_keeps_zn_apart(market_clean):
    bad_es = int(datetime(2026, 3, 16, 14, 33, tzinfo=UTC).timestamp()) * NS
    bad_zn = int(datetime(2026, 3, 17, 14, 31, tzinfo=UTC).timestamp()) * NS
    rows = _synthetic(bad_es, bad_zn)
    log: list = []
    start, end = date(2026, 3, 9), date(2026, 3, 20)

    async def run(resume=True, start=start):
        db = Database(TEST_DB)
        transport = paged_transport(rows, log, page_size=40)
        p = MassiveProvider(api_key="k", plan="advanced", request_pause_s=0, page_limit=40, transport=transport)
        try:
            return await import_history(db, p, ["ES", "ZN"], start, end, warmup_days=3, resume=resume)
        finally:
            await db.dispose()

    rep = asyncio.run(run())
    assert rep["data_kind"] == "historical"
    windows = {w["contract"]: w for w in rep["windows"]}
    assert set(windows) == {"ESH6", "ESM6", "ZNM6"}
    for sym in ("ESH6", "ESM6", "ZNM6"):
        w = windows[sym]
        a, b = (int(datetime.fromisoformat(w[k]).timestamp()) * NS for k in ("fetch_from", "fetch_to"))
        expected = len(_rth_minutes(a, b))
        assert w["received"] == expected > 0
    assert windows["ESM6"]["rejected"] == 1 and windows["ESH6"]["rejected"] == 0
    assert windows["ZNM6"]["rejected"] == 1 and "price off the 0.015625 grid" in windows["ZNM6"]["rejections"]
    assert rep["quality_issues"] == {"off_tick": 1}  # the off-grid ES bar, logged by the Phase 2 validator

    db_rows = run_sql(
        "SELECT root, contract_symbol, quality, count(*) AS n FROM market_bars GROUP BY 1,2,3 ORDER BY 1,2"
    )
    got = {(r["root"], r["contract_symbol"], r["quality"]): r["n"] for r in db_rows}
    assert got == {
        ("ES", "ESH6", "historical"): windows["ESH6"]["accepted"],
        ("ES", "ESM6", "historical"): windows["ESM6"]["accepted"],
        ("ZN", "ZNM6", "historical"): windows["ZNM6"]["accepted"],
    }
    # ZN never goes through the tradable pipeline: no raw events, no quality events for it
    assert run_sql("SELECT count(*) AS n FROM market_events_raw WHERE provider_symbol LIKE 'ZN%'")[0]["n"] == 0
    assert run_sql("SELECT count(*) AS n FROM market_events_raw WHERE provider_symbol LIKE 'ES%'")[0]["n"] > 0
    off_grid = datetime.fromtimestamp(bad_es / NS, UTC)
    q = f"SELECT count(*) AS n FROM market_bars WHERE ts = '{off_grid.isoformat()}' AND root = 'ES'"
    assert run_sql(q)[0]["n"] == 0

    # second run resumes after the newest stored bar: nothing new is received or written
    before = run_sql("SELECT count(*) AS n FROM market_bars")[0]["n"]
    rep2 = asyncio.run(run())
    assert sum(w["received"] for w in rep2["windows"]) == 0
    assert run_sql("SELECT count(*) AS n FROM market_bars")[0]["n"] == before

    # without resume everything is fetched again and the insert stays idempotent
    rep3 = asyncio.run(run(resume=False))
    assert sum(w["received"] for w in rep3["windows"]) == sum(w["received"] for w in rep["windows"])
    assert run_sql("SELECT count(*) AS n FROM market_bars")[0]["n"] == before

    # extending the period backwards (12 -> 24 months) fetches the older head of a contract already
    # partly stored, not only the tail
    oldest_esh6 = run_sql("SELECT min(ts) AS t FROM market_bars WHERE contract_symbol = 'ESH6'")[0]["t"]
    rep4 = asyncio.run(run(start=date(2026, 2, 23)))
    w4 = {w["contract"]: w for w in rep4["windows"]}
    assert w4["ESH6"]["segments"][0][0] == "2026-02-19T00:00:00+00:00" and w4["ESH6"]["received"] > 0
    assert run_sql("SELECT min(ts) AS t FROM market_bars WHERE contract_symbol = 'ESH6'")[0]["t"] < oldest_esh6
    assert w4["ESM6"]["received"] == 0  # already complete
    # ZN switches to ZNM6 on 25 Feb, so its window now starts earlier and only that head is fetched
    assert w4["ZNH6"]["received"] > 0
    zn_head = w4["ZNM6"]["segments"]
    assert zn_head[0] == ["2026-02-21T00:00:00+00:00", windows["ZNM6"]["first_bar"]]
