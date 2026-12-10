"""Regression tests written during the Phase-1 audit. Each one reproduced a defect before its fix."""

import asyncio
import time
from datetime import UTC, datetime

import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from atlas.core.ratelimit import RateLimiter
from atlas.core.security import create_token
from tests.conftest import make_settings, requires_db, run_sql

INSERT = """INSERT INTO signals (id, dedupe_key, root, contract_symbol, direction, timeframe, entry_price, stop_loss,
    take_profit_1, take_profit_2, risk_reward, quality_score, created_at, expires_at, market_regime, explanation,
    data_quality, is_simulated)
  VALUES ('{id}', '{key}', 'NQ', 'NQH7', 'LONG', '15m', 21000, 20950, 21050, 21100, 1.0, 70,
    now() - interval '2 hours', now() {exp}, 'trend', 'x', 'live', false)"""
ID = "00000000-0000-0000-0000-0000000000a1"


def insert(key="k1", exp="+ interval '1 hour'", id_=ID):
    run_sql(INSERT.format(id=id_, key=key, exp=exp))


# --- D1: evening session must map to the NEXT trading date's front contract ----------------------
def test_front_contract_uses_globex_trading_date():
    from atlas.domain.instruments import front_contract_at

    # 18:30 ET on Dec 9 2026 (= 23:30 UTC, still Dec 9 in UTC) belongs to trade date Dec 10 = ESZ6 roll date.
    assert front_contract_at("ES", datetime(2026, 12, 9, 23, 30, tzinfo=UTC)).symbol == "ESH7"
    assert front_contract_at("ES", datetime(2026, 12, 9, 20, 0, tzinfo=UTC)).symbol == "ESZ6"


# --- D2/D3: production hardening ----------------------------------------------------------------
def test_openapi_hidden_in_production():
    from atlas.main import create_app

    app = create_app(make_settings(env="production", database_url="postgresql+asyncpg://u:p@db/atlas"))
    assert app.openapi_url is None and app.docs_url is None


def test_default_database_credentials_rejected_in_production():
    with pytest.raises(ValueError):
        make_settings(env="production", database_url="postgresql+asyncpg://atlas:atlas@localhost:5432/atlas")


# --- D4: unbounded memory in the in-process rate limiter -----------------------------------------
def test_local_rate_limiter_forgets_idle_keys():
    rl = RateLimiter(None)

    async def go():
        for i in range(5000):
            await rl.hit(f"ip-{i}", 10, window_s=0.01)
        await asyncio.sleep(0.02)
        await rl.hit("fresh", 10, window_s=0.01)

    asyncio.run(go())
    assert len(rl._local) < 100


# --- D5: algorithm confusion ----------------------------------------------------------------------
def test_unsigned_token_rejected(client):
    s = make_settings()
    forged = jwt.encode(
        {
            "sub": "00000000-0000-0000-0000-000000000000",
            "typ": "access",
            "iss": s.jwt_issuer,
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
            "role": "admin",
        },
        key="",
        algorithm="none",
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


# --- D6: WebSocket robustness -----------------------------------------------------------------------
@requires_db
def test_ws_rejects_non_object_messages_without_crashing(client, admin_headers):
    token = admin_headers["Authorization"].split()[1]
    with client.websocket_connect("/api/v1/ws") as ws:
        ws.send_json({"type": "auth", "token": token})
        ws.receive_json()
        ws.send_text("[1,2,3]")
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "subscribe", "channels": "signals"})
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


# --- D7: WebSocket must not outlive the access token -------------------------------------------
@requires_db
def test_ws_closes_when_token_expires(clean):
    from atlas.main import create_app

    settings = make_settings()
    with TestClient(create_app(settings)) as c:
        c.post("/api/v1/auth/bootstrap", json={"email": "a@example.com", "password": "correct horse battery staple"})
        uid = run_sql("SELECT id FROM users")[0]["id"]
        now = int(time.time())
        short = jwt.encode(
            {
                "sub": str(uid),
                "typ": "access",
                "iss": settings.jwt_issuer,
                "iat": now,
                "exp": now + 2,
                "role": "admin",
                "jti": "x",
            },
            settings.jwt_secret,
            algorithm="HS256",
        )
        with c.websocket_connect("/api/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": short})
            assert ws.receive_json()["type"] == "hello"
            with pytest.raises(WebSocketDisconnect) as exc:
                for _ in range(10):
                    ws.receive_json()
            assert exc.value.code == 4401


# --- D8: signal lifecycle integrity -------------------------------------------------------------
@requires_db
def test_duplicate_signal_rejected(clean):
    import asyncpg

    insert()
    with pytest.raises(asyncpg.UniqueViolationError):
        insert(id_="00000000-0000-0000-0000-0000000000a2")


@requires_db
def test_expired_signal_cannot_be_activated(clean):
    import asyncpg

    insert(exp="+ interval '1 second'")
    run_sql("SELECT pg_sleep(1.2)")
    with pytest.raises(asyncpg.RaiseError, match="expired"):
        run_sql("UPDATE signals SET status = 'ACTIVE'")
    run_sql("UPDATE signals SET status = 'EXPIRED'")


@requires_db
def test_terminal_signal_status_is_final(clean):
    import asyncpg

    insert()
    run_sql("UPDATE signals SET status = 'ACTIVE'", "UPDATE signals SET status = 'CLOSED'")
    with pytest.raises(asyncpg.RaiseError, match="transition"):
        run_sql("UPDATE signals SET status = 'ACTIVE'")
    with pytest.raises(asyncpg.RaiseError, match="transition"):
        run_sql("UPDATE signals SET status = 'NEW'")


@requires_db
def test_status_changes_are_recorded_as_events(clean):
    insert()
    run_sql("UPDATE signals SET status = 'ACTIVE'")
    ev = run_sql("SELECT from_status, to_status FROM signal_events ORDER BY id")
    assert [(e["from_status"], e["to_status"]) for e in ev] == [(None, "NEW"), ("NEW", "ACTIVE")]


@requires_db
@pytest.mark.parametrize(
    "direction,entry,sl,tp1,tp2",
    [
        ("LONG", 100, 101, 102, 103),
        ("LONG", 100, 99, 98, 103),
        ("SHORT", 100, 99, 98, 97),
        ("SHORT", 100, 101, 99, 99.5),
    ],
)
def test_levels_on_wrong_side_rejected(clean, direction, entry, sl, tp1, tp2):
    import asyncpg

    sql = INSERT.format(id=ID, key="lv", exp="+ interval '1 hour'")
    sql = sql.replace("'LONG', '15m', 21000, 20950, 21050, 21100", f"'{direction}', '15m', {entry}, {sl}, {tp1}, {tp2}")
    with pytest.raises(asyncpg.CheckViolationError, match="ck_signal_levels"):
        run_sql(sql)


@requires_db
def test_contract_must_belong_to_instrument(clean):
    import asyncpg

    with pytest.raises(asyncpg.CheckViolationError, match="ck_signal_contract_root"):
        run_sql(INSERT.format(id=ID, key="c", exp="+ interval '1 hour'").replace("'NQH7'", "'ESH7'"))


@requires_db
def test_cannot_insert_already_expired_signal(clean):
    import asyncpg

    with pytest.raises(asyncpg.RaiseError, match="already expired"):
        insert(exp="- interval '1 minute'")


# --- D9: error envelope code for conflicts ----------------------------------------------------------
@requires_db
def test_conflict_has_specific_error_code(client, admin_headers):
    r = client.post("/api/v1/auth/bootstrap", json={"email": "z@example.com", "password": "another long password"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"


# --- D10: Redis relay must survive a dropped pub/sub connection ---------------------------------
def test_hub_relay_reconnects_after_redis_drop():
    import os

    url = os.environ.get("ATLAS_TEST_REDIS_URL")
    if not url:
        pytest.skip("needs redis")
    from redis.asyncio import Redis

    from atlas.services.pubsub import Hub

    async def go():
        r = Redis.from_url(url)
        hub = Hub(r)
        got: list[dict] = []
        hub.subscribe(got.append)
        await hub.start()
        await asyncio.sleep(0.3)
        await r.execute_command("CLIENT", "KILL", "TYPE", "pubsub")
        for _ in range(40):  # give the relay time to reconnect, then publish until delivered
            await hub.publish({"type": "status", "n": 1})
            await asyncio.sleep(0.1)
            if got:
                break
        await hub.stop()
        await r.aclose()
        return got

    assert asyncio.run(go()), "event never delivered after the pub/sub connection was dropped"


def test_token_helper_still_works():
    s = make_settings()
    tok, exp = create_token(s, user_id="u", role="viewer", kind="access")
    assert exp > datetime.now(UTC)


# --- D11: an expired NEW signal must not stay listed as NEW ------------------------------------
@requires_db
def test_expiry_sweep_moves_stale_signals_to_expired(clean):
    from atlas.db.session import Database
    from atlas.services.signals import expire_stale_signals
    from tests.conftest import TEST_DB

    insert(exp="+ interval '1 second'")
    insert(key="k2", id_="00000000-0000-0000-0000-0000000000a2")
    run_sql("SELECT pg_sleep(1.2)")

    async def go():
        db = Database(TEST_DB)
        async with db.sessionmaker() as s:
            n = await expire_stale_signals(s)
        await db.dispose()
        return n

    assert asyncio.run(go()) == 1
    rows = run_sql("SELECT id::text, status::text FROM signals ORDER BY id")
    assert [r["status"] for r in rows] == ["EXPIRED", "NEW"]
    ev = run_sql("SELECT reason FROM signal_events WHERE to_status = 'EXPIRED'")
    assert ev[0]["reason"].startswith("expired")


# --- D12: a Redis outage after commit must not return 500 for a change that was saved -------------
def test_publish_failure_is_not_fatal():
    from atlas.services.pubsub import Hub

    class Broken:
        async def publish(self, *a):
            raise ConnectionError("redis down")

    assert asyncio.run(Hub(Broken()).publish({"type": "status"})) is False  # type: ignore[arg-type]


# --- D13: login throttled per account, not only per IP ------------------------------------------
@requires_db
def test_login_rate_limited_per_account(clean):
    from atlas.main import create_app

    app = create_app(make_settings(login_rate_limit_per_minute=3))
    body = {"email": "victim@example.com", "password": "wrong password!!"}
    codes = []
    with TestClient(app, client=("10.0.0.1", 1000)) as first:
        codes.append(first.post("/api/v1/auth/login", json=body).status_code)
    for n in range(2, 6):  # every attempt from a different IP: the per-IP limit never trips
        with TestClient(app, client=(f"10.0.0.{n}", 1000)) as c:
            codes.append(c.post("/api/v1/auth/login", json=body).status_code)
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]


# --- D14: database outage -> 503 with a request id, not an anonymous 500 ---------------------------
def test_database_outage_returns_503_with_request_id():
    from atlas.main import create_app

    app = create_app(make_settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none", redis_url=None))
    with TestClient(app, raise_server_exceptions=False) as c:
        tok, _ = create_token(
            make_settings(), user_id="00000000-0000-0000-0000-000000000001", role="admin", kind="access"
        )
        r = c.get("/api/v1/signals", headers={"Authorization": f"Bearer {tok}", "X-Request-ID": "probe-1"})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "service_unavailable"
    assert r.json()["error"]["request_id"] == "probe-1"


def test_unhandled_error_keeps_request_id():
    from atlas.main import create_app

    app = create_app(make_settings(redis_url=None))

    @app.get("/boom")
    async def boom():
        raise RuntimeError("x")

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/boom", headers={"X-Request-ID": "probe-2"})
    assert r.status_code == 500 and r.json()["error"]["request_id"] == "probe-2"
    assert "RuntimeError" not in r.text  # no internals leaked


# --- D15: no settlement on holidays -> the Globex trade date skips them --------------------------
def test_trade_date_skips_abbreviated_holiday():
    from datetime import date
    from zoneinfo import ZoneInfo

    from atlas.domain.instruments import session_at

    et = ZoneInfo("America/New_York")
    mlk_morning = datetime(2027, 1, 18, 10, 0, tzinfo=et)  # MLK Day 2027, abbreviated session
    s = session_at("ES", mlk_morning)
    assert s.is_open and s.trading_date == date(2027, 1, 19)
    sunday_evening = datetime(2027, 1, 17, 19, 0, tzinfo=et)
    assert session_at("ES", sunday_evening).trading_date == date(2027, 1, 19)


def test_closed_before_full_holiday_still_detected():
    from zoneinfo import ZoneInfo

    from atlas.domain.instruments import session_at

    et = ZoneInfo("America/New_York")
    s = session_at("NQ", datetime(2027, 3, 25, 19, 0, tzinfo=et))  # Thursday evening before Good Friday 2027
    assert not s.is_open
