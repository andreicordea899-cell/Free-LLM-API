from datetime import date

import pytest

from tests.conftest import ADMIN, make_user, requires_db, run_sql

pytestmark = requires_db


def test_health_and_ready(client):
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    r = client.get("/api/v1/ready")
    assert r.status_code == 200
    assert r.json()["checks"]["database"] == "ok"
    assert r.headers["X-Request-ID"]


def test_bootstrap_only_once(client):
    assert client.post("/api/v1/auth/bootstrap", json=ADMIN).status_code == 201
    r = client.post("/api/v1/auth/bootstrap", json={**ADMIN, "email": "x@example.com"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "http_error"


def test_password_policy(client):
    r = client.post("/api/v1/auth/bootstrap", json={"email": "a@example.com", "password": "short"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_login_failures_are_uniform_and_audited(client, admin_headers):
    r1 = client.post("/api/v1/auth/login", json={"email": ADMIN["email"], "password": "wrong"})
    r2 = client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong"})
    assert r1.status_code == r2.status_code == 401
    assert r1.json()["error"]["message"] == r2.json()["error"]["message"]
    rows = run_sql("SELECT action FROM audit_log WHERE action = 'auth.login_failed'")
    assert len(rows) == 2


def test_auth_required(client):
    assert client.get("/api/v1/instruments").status_code == 401
    assert client.get("/api/v1/instruments", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_me_and_refresh(client, admin_headers):
    me = client.get("/api/v1/auth/me", headers=admin_headers).json()
    assert me["role"] == "admin"
    tokens = client.post("/api/v1/auth/login", json=ADMIN).json()
    r = client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    # An access token cannot be used as a refresh token.
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["access_token"]}).status_code == 401


def test_instruments(client, admin_headers):
    roots = [i["root"] for i in client.get("/api/v1/instruments", headers=admin_headers).json()]
    assert roots == ["ES", "GC", "NQ"]
    nq = client.get("/api/v1/instruments/nq", headers=admin_headers).json()
    assert nq["tick_size"] == "0.25000000" and nq["exchange"] == "CME"
    assert client.get("/api/v1/instruments/ZZ", headers=admin_headers).status_code == 404


def test_contracts_endpoint_maps_executable_contracts(client, admin_headers):
    r = client.get("/api/v1/instruments/NQ/contracts", params={"on": "2026-12-10", "count": 2}, headers=admin_headers)
    data = r.json()
    assert [c["symbol"] for c in data] == ["NQH7", "NQM7"]
    assert all(c["executable"] and c["source"] == "computed" for c in data)
    gc = client.get("/api/v1/instruments/GC/contracts", params={"on": "2026-12-10", "count": 1}, headers=admin_headers)
    assert gc.json()[0]["first_notice_date"] == "2027-01-29"


def test_overview_and_session(client, admin_headers):
    ov = client.get("/api/v1/instruments/overview", headers=admin_headers).json()
    assert {o["instrument"]["root"] for o in ov} == {"NQ", "ES", "GC"}
    assert all(o["front_contract"]["executable"] for o in ov)
    s = client.get(
        "/api/v1/instruments/ES/session", params={"at": "2026-12-25T15:00:00Z"}, headers=admin_headers
    ).json()
    assert s["session"] == "closed" and not s["is_open"]
    assert (
        client.get(
            "/api/v1/instruments/ES/session", params={"at": "2026-12-10T15:00:00"}, headers=admin_headers
        ).status_code
        == 422
    )


def test_contract_calendar_synced_on_startup(client):
    rows = run_sql("SELECT root, count(*) AS n FROM contracts GROUP BY root ORDER BY root")
    assert [(r["root"], r["n"]) for r in rows] == [("ES", 4), ("GC", 4), ("NQ", 4)]


def test_system_status_is_truthful_by_default(client, admin_headers):
    st = client.get("/api/v1/system/status", headers=admin_headers).json()
    assert st["trading_mode"] == "SIGNAL_ONLY"
    assert st["market_data"]["state"] == "not_configured"
    assert st["broker"]["state"] == "not_configured"
    assert st["execution_available"] is False


def test_trading_mode_requires_admin_and_phrase(client, admin_headers):
    viewer = make_user(client, admin_headers, "viewer")
    trader = make_user(client, admin_headers, "trader")
    body = {"mode": "CONFIRM_AND_EXECUTE", "confirmation": "ENABLE CONFIRM & EXECUTE"}
    assert client.put("/api/v1/system/trading-mode", json=body, headers=viewer).status_code == 403
    assert client.put("/api/v1/system/trading-mode", json=body, headers=trader).status_code == 403
    r = client.put("/api/v1/system/trading-mode", json={"mode": "CONFIRM_AND_EXECUTE"}, headers=admin_headers)
    assert r.status_code == 422
    assert client.get("/api/v1/system/trading-mode", headers=viewer).json()["mode"] == "SIGNAL_ONLY"
    r = client.put("/api/v1/system/trading-mode", json=body, headers=admin_headers)
    assert r.status_code == 200
    st = client.get("/api/v1/system/status", headers=viewer).json()
    assert st["trading_mode"] == "CONFIRM_AND_EXECUTE"
    # No broker connected -> execution is still unavailable.
    assert st["execution_available"] is False
    audit = run_sql("SELECT details FROM audit_log WHERE action = 'system.trading_mode'")
    assert len(audit) == 1


def test_emergency_stop_permissions(client, admin_headers):
    trader = make_user(client, admin_headers, "trader")
    assert (
        client.put(
            "/api/v1/system/emergency-stop", json={"active": True, "reason": "test halt"}, headers=trader
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/v1/system/emergency-stop", json={"active": False, "reason": "resume"}, headers=trader
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/v1/system/emergency-stop", json={"active": False, "reason": "resume"}, headers=admin_headers
        ).status_code
        == 200
    )


def test_signals_listing_excludes_simulated_by_default(client, admin_headers):
    run_sql(
        """INSERT INTO signals (id, dedupe_key, root, contract_symbol, direction, timeframe, entry_price, stop_loss,
             take_profit_1, take_profit_2, risk_reward, quality_score, expires_at, market_regime, explanation,
             data_quality, is_simulated)
           VALUES (gen_random_uuid(), 'k1', 'NQ', 'NQH7', 'LONG', '15m', 21000, 20950, 21050, 21100, 1.0, 72,
             now() + interval '1 hour', 'trend', 'test', 'simulated', true)"""
    )
    assert client.get("/api/v1/signals", headers=admin_headers).json() == []
    sims = client.get("/api/v1/signals", params={"include_simulated": True}, headers=admin_headers).json()
    assert len(sims) == 1 and sims[0]["is_simulated"] is True


def test_login_rate_limit(clean):
    from fastapi.testclient import TestClient

    from atlas.main import create_app
    from tests.conftest import make_settings

    with TestClient(create_app(make_settings(login_rate_limit_per_minute=3))) as c:
        codes = [
            c.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "x"}).status_code for _ in range(5)
        ]
    assert codes[:3] == [401, 401, 401]
    assert codes[3:] == [429, 429]


def test_websocket_auth_and_events(client, admin_headers):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/api/v1/ws") as ws:
        ws.send_json({"type": "auth", "token": "bad"})
        ws.receive_json()
    assert exc.value.code == 4401
    token = admin_headers["Authorization"].split()[1]
    with client.websocket_connect("/api/v1/ws") as ws:
        ws.send_json({"type": "auth", "token": token})
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["status"]["trading_mode"] == "SIGNAL_ONLY"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"type": "subscribe", "channels": ["signals", "bogus"]})
        assert ws.receive_json()["channels"] == ["signals", "status"]
        client.put("/api/v1/system/emergency-stop", json={"active": True, "reason": "ws test"}, headers=admin_headers)
        assert ws.receive_json() == {"type": "status", "emergency_stop": True}


def test_today_is_used_by_default(client, admin_headers):
    data = client.get("/api/v1/instruments/ES/contracts", headers=admin_headers).json()
    assert date.fromisoformat(data[0]["roll_date"]) > date.today()
