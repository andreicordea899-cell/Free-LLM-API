"""Phase 3 on a real PostgreSQL: snapshots from stored bars (roll stitching, executable contract,
closed bars only), the replay journal (append-only, database rules), and the read-only API."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import asyncpg
import numpy as np
import pytest

from atlas.db.session import Database
from atlas.domain.instruments import session_at
from atlas.services.strategy_data import HistoryStore
from atlas.services.strategy_replay import replay
from tests.conftest import ADMIN, TEST_DB, login, raw_dsn, requires_db, run_sql

SPREAD = 40.0


def _minutes(start: datetime, end: datetime, seed: int):
    """Open-session minutes of ES between start and end with a deterministic random walk."""
    r = np.random.default_rng(seed)
    t = start
    out = []
    price = 6000.0
    while t < end:
        s = session_at("ES", t)
        if s.is_open:
            price = round((price + r.normal(0, 0.75)) * 4) / 4
            out.append((t, s.trading_date, price))
        t += timedelta(minutes=1)
    return out


def _rows(symbol, mins, shift=0.0):
    return [
        (
            ts,
            "ES",
            "contract",
            symbol,
            "1m",
            "massive",
            p + shift,
            p + shift + 0.5,
            p + shift - 0.5,
            p + shift,
            100,
            "historical",
            td,
            10,
        )
        for ts, td, p in mins
    ]


@pytest.fixture
def es_bars(migrated):
    run_sql("TRUNCATE strategy_evaluations, strategy_runs, market_bars RESTART IDENTITY CASCADE")
    mins = _minutes(datetime(2026, 2, 10, tzinfo=UTC), datetime(2026, 3, 20, tzinfo=UTC), seed=4)
    h6 = [m for m in mins if m[1] <= date(2026, 3, 11)]  # ESH6 front until 11 Mar
    m6 = [m for m in mins if m[1] >= date(2026, 2, 25)]  # ESM6 from its warm-up on, 40 points higher

    async def go():
        conn = await asyncpg.connect(raw_dsn())
        try:
            cols = [
                "ts",
                "root",
                "series",
                "contract_symbol",
                "timeframe",
                "provider",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "quality",
                "trading_date",
                "trade_count",
            ]
            for recs in (_rows("ESH6", h6), _rows("ESM6", m6, SPREAD)):
                await conn.copy_records_to_table("market_bars", records=recs, columns=cols)
        finally:
            await conn.close()

    asyncio.run(go())
    return mins


@requires_db
def test_snapshot_uses_the_executable_contract_and_back_adjusted_history(es_bars):
    async def go():
        db = Database(TEST_DB)
        try:
            store = HistoryStore(db, "massive", date(2026, 3, 16), date(2026, 3, 18))
            at = datetime(2026, 3, 16, 15, 0, tzinfo=UTC)
            snap = await store.snapshot("ES", at, references=())
            return snap, store.rolls
        finally:
            await db.dispose()

    snap, rolls = asyncio.run(go())
    assert snap.contract == "ESM6" and snap.data_kind == "historical" and snap.usable_for_signals is False
    assert snap.tick_size == pytest.approx(0.25)
    m5 = snap.bars["5m"]
    assert m5.last_close_time() <= snap.as_of
    # the last close is the REAL ESM6 price at 14:59 (not adjusted)
    last_minute = next(p for ts, td, p in es_bars if ts == datetime(2026, 3, 16, 14, 59, tzinfo=UTC))
    assert m5.close[-1] == pytest.approx(last_minute + SPREAD)
    # history before the roll is shifted by the measured spread: no false 40-point jump at the roll
    assert rolls[("ES", "ESM6")][0]["spread"] == pytest.approx(SPREAD)
    assert np.max(np.abs(np.diff(snap.bars["1h"].close))) < 20


@requires_db
def test_replay_journal_summary_and_api(client, es_bars):  # client cleans the DB first, then bars are inserted
    async def go():
        db = Database(TEST_DB)
        try:
            return await replay(
                db, "massive", ["ES"], datetime(2026, 3, 16, tzinfo=UTC), datetime(2026, 3, 18, tzinfo=UTC), 60
            )
        finally:
            await db.dispose()

    summary = asyncio.run(go())
    n = summary["instruments"]["ES"]["evaluations"]
    assert n >= 30 and summary["signals_generated"] == 0 and "NU este performanță" in summary["label"]
    assert summary["instruments"]["ES"]["contracts"] == ["ESM6"]
    rows = run_sql(
        "SELECT module, count(*) AS c, bool_or(usable_for_signals) AS u, min(data_kind::text) AS k "
        "FROM strategy_evaluations GROUP BY module"
    )
    assert len(rows) == 6 and all(r["c"] == n and r["u"] is False and r["k"] == "historical" for r in rows)
    run = run_sql("SELECT status, kind, data_kind::text AS k FROM strategy_runs")[0]
    assert (run["status"], run["kind"], run["k"]) == ("completed", "replay", "historical")
    # evaluation times are closed hours with data: never a time with a forming bar
    ts = run_sql("SELECT DISTINCT ts FROM strategy_evaluations ORDER BY ts")
    assert all(r["ts"].minute == 0 for r in ts)

    # --- append-only journal and database rules ---------------------------------------------------
    for stmt in ("UPDATE strategy_evaluations SET strength = 1", "DELETE FROM strategy_evaluations"):
        with pytest.raises(asyncpg.exceptions.RaiseError, match="append-only"):
            run_sql(stmt)
    base = (
        "INSERT INTO strategy_evaluations (run_id, ts, root, contract_symbol, module, strategy_version, "
        "params_hash, status, direction, strength, evidence, invalidation, data_kind, usable_for_signals, "
        "confidence_calibrated, setup) VALUES (1, '2026-03-01T00:00:00Z', 'ES', 'ESM6', {m}, '1', 'h', {st}, "
        "{d}, {s}, '[]', '[]', {k}, {u}, {c}, {setup})"
    )
    ok = dict(m="'breakout'", st="'ok'", d="'neutral'", s="0", k="'historical'", u="false", c="false", setup="NULL")
    run_sql(base.format(**ok))  # valid row
    for bad in (
        {"m": "'seventh_strategy'"},
        {"u": "true"},  # usable for signals on historical data
        {"c": "true"},  # calibrated probability claim
        {"s": "1.5"},
        {"st": "'error'", "d": "'bullish'"},  # not evaluated but directional
        {"setup": '\'{"side": "long"}\''},  # neutral with a setup
    ):
        with pytest.raises(asyncpg.exceptions.CheckViolationError):
            run_sql(base.format(**{**ok, **bad}))

    # --- API -------------------------------------------------------------------------------------
    assert client.get("/api/v1/strategies").status_code == 401
    client.post("/api/v1/auth/bootstrap", json=ADMIN)
    h = login(client, ADMIN["email"], ADMIN["password"])
    cat = client.get("/api/v1/strategies", headers=h).json()
    assert cat["count"] == 6 and all(s["executes_orders"] is False for s in cat["strategies"])
    assert cat["signal_gate"]["signals_enabled"] is False
    lt = client.get("/api/v1/strategies/es/latest", headers=h).json()
    assert len(lt["evaluations"]) == 6 and lt["contract"] == "ESM6" and lt["data_kind"] == "historical"
    assert lt["agreement"]["combined_decision"] is None and lt["signal_gate"]["signals_enabled"] is False
    assert [e["module"] for e in lt["evaluations"]][0] == "trend_following"
    assert all(e["strength_is_probability"] is False and e["usable_for_signals"] is False for e in lt["evaluations"])
    hist = client.get("/api/v1/strategies/ES/evaluations?module=breakout&limit=5", headers=h).json()
    assert len(hist["evaluations"]) == 5 and {e["module"] for e in hist["evaluations"]} == {"breakout"}
    assert client.get("/api/v1/strategies/CL/latest", headers=h).status_code == 404
    assert client.get("/api/v1/strategies/ES/evaluations?module=seventh", headers=h).status_code == 422
    runs = client.get("/api/v1/strategies/runs", headers=h).json()["runs"]
    assert runs[0]["status"] == "completed" and runs[0]["summary"]["signals_generated"] == 0
