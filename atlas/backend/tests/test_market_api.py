"""Market data API + WebSocket (Phase 2)."""

import asyncio
import time
from pathlib import Path

from fastapi.testclient import TestClient

from atlas.db.session import Database
from atlas.marketdata.ingest import import_file
from tests.conftest import TEST_DB, make_settings, make_user, requires_db

DATA = Path(__file__).parent / "data"
API = "/api/v1/market"


def _import_sample():
    async def go():
        db = Database(TEST_DB)
        try:
            return await import_file(db, DATA / "es_nq_sample.csv")
        finally:
            await db.dispose()

    return asyncio.run(go())


@requires_db
def test_market_endpoints_require_auth(client):
    for path in ("/status", "/providers", "/ES/status", "/ES/bars", "/ES/ticks", "/quality", "/ES/sessions"):
        assert client.get(API + path).status_code == 401, path


@requires_db
def test_status_without_provider_is_honest(client, admin_headers):
    st = client.get(API + "/status", headers=admin_headers).json()
    assert st["state"] == "not_configured" and st["provider"]["name"] == "none"
    assert [v["root"] for v in st["instruments"]] == ["NQ", "ES", "GC"]
    for v in st["instruments"]:
        assert v["health"] == "not_configured" and v["usable_for_signals"] is False
        assert v["front_contract_executable"] is True and v["data_kind"] is None
    es = client.get(API + "/es/status", headers=admin_headers).json()
    assert es["root"] == "ES" and es["front_contract"].startswith("ES")
    assert client.get(API + "/XX/status", headers=admin_headers).status_code == 404
    provs = {p["name"]: p for p in client.get(API + "/providers", headers=admin_headers).json()}
    assert provs["databento"]["verified"] is False and provs["databento"]["status"] == "implemented_unverified"
    assert provs["none"]["configured"] is True


@requires_db
def test_configured_provider_but_no_worker_is_reported_not_running(clean):
    from atlas.main import create_app

    with TestClient(create_app(make_settings(market_data_provider="databento"))) as c:
        c.post("/api/v1/auth/bootstrap", json={"email": "a@example.com", "password": "correct horse battery staple"})
        tok = c.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "correct horse battery staple"})
        h = {"Authorization": f"Bearer {tok.json()['access_token']}"}
        st = c.get(API + "/status", headers=h).json()
        assert st["state"] == "disconnected"
        assert {v["health"] for v in st["instruments"]} == {"not_running"}
        sysst = c.get("/api/v1/system/status", headers=h).json()["market_data"]
        assert sysst["state"] == "disconnected" and sysst["instruments"]["ES"] == "not_running"


@requires_db
def test_bars_ticks_and_quality_after_historical_import(client, admin_headers):
    _import_sample()
    q = {"contract": "ESZ6", "start": "2026-12-08T14:00:00Z", "end": "2026-12-08T16:00:00Z"}
    b = client.get(API + "/ES/bars", params={**q, "timeframe": "1m"}, headers=admin_headers).json()
    assert b["executable"] is True and b["contract_symbol"] == "ESZ6" and b["provider"] == "file"
    assert b["data_kinds"] == ["historical"]
    assert [(x["ts"], x["open"], x["close"], x["volume"], x["has_gaps"]) for x in b["bars"]] == [
        ("2026-12-08T15:00:00+00:00", "6000.250000", "6000.000000", 7, True),
        ("2026-12-08T15:01:00+00:00", "5999.750000", "5999.750000", 3, False),
    ]
    b5 = client.get(API + "/ES/bars", params={**q, "timeframe": "5m"}, headers=admin_headers).json()
    assert b5["source_timeframe"] == "1m" and len(b5["bars"]) == 1
    x = b5["bars"][0]
    assert (x["open"], x["high"], x["low"], x["close"], x["volume"], x["has_gaps"]) == (
        "6000.250000",
        "6000.500000",
        "5999.750000",
        "5999.750000",
        10,
        True,
    )
    # unknown symbols / continuous references are refused for contract series
    r = client.get(API + "/ES/bars", params={**q, "contract": "ES.c.0"}, headers=admin_headers)
    assert r.status_code == 422 and "continuous" in r.text
    assert client.get(API + "/ES/bars", params={**q, "contract": "NQZ6"}, headers=admin_headers).status_code == 422
    assert client.get(API + "/ES/bars", params={**q, "timeframe": "7m"}, headers=admin_headers).status_code == 422
    cont = client.get(API + "/ES/bars", params={"series": "continuous_back_adjusted", **q}, headers=admin_headers)
    assert cont.status_code == 422  # continuous series take no contract
    q2 = {k: v for k, v in q.items() if k != "contract"}
    cont = client.get(API + "/ES/bars", params={"series": "continuous_back_adjusted", **q2}, headers=admin_headers)
    assert cont.json()["executable"] is False and "never executable" in cont.json()["note"]

    t = client.get(
        API + "/ES/ticks", params={"contract": "ESZ6", "before": "2026-12-09T00:00:00Z"}, headers=admin_headers
    ).json()
    assert t["contract_symbol"] == "ESZ6"
    assert [e["seq"] for e in t["events"]] == [9, 7, 3, 2]  # newest first, rejected prints absent
    assert t["events"][1]["flags"] == ["sequence_gap"] and t["events"][0]["data_kind"] == "historical"
    qt = client.get(
        API + "/ES/ticks", params={"kind": "quote", "before": "2026-12-09T00:00:00Z"}, headers=admin_headers
    ).json()
    assert len(qt["events"]) == 1 and qt["events"][0]["bid"] == "6000.000000"

    ql = client.get(
        API + "/quality", params={"since": "2026-12-08T00:00:00Z", "root": "ES"}, headers=admin_headers
    ).json()
    issues = {e["issue"] for e in ql["events"]}
    assert {"duplicate", "sequence_gap", "off_tick", "crossed_quote"} <= issues
    assert "outside_session" not in issues  # that one was NQ
    sev = client.get(
        API + "/quality", params={"since": "2026-12-08T00:00:00Z", "severity": "error"}, headers=admin_headers
    ).json()
    assert sev["events"] and all(e["severity"] == "error" for e in sev["events"])


@requires_db
def test_bars_refuse_to_mix_providers(client, admin_headers):
    _import_sample()
    from tests.conftest import run_sql

    run_sql(
        "INSERT INTO market_bars (ts, root, series, contract_symbol, timeframe, provider, open, high, low, close, "
        "volume, quality, trading_date) VALUES ('2026-12-08T15:02:00Z', 'ES', 'contract', 'ESZ6', '1m', "
        "'simulator', 1, 1, 1, 1, 1, 'simulated', '2026-12-08')"
    )
    q = {"contract": "ESZ6", "start": "2026-12-08T14:00:00Z", "end": "2026-12-08T16:00:00Z"}
    r = client.get(API + "/ES/bars", params=q, headers=admin_headers)
    assert r.status_code == 422 and "several providers" in r.text
    sim = client.get(API + "/ES/bars", params={**q, "provider": "simulator"}, headers=admin_headers).json()
    assert sim["data_kinds"] == ["simulated"] and len(sim["bars"]) == 1


@requires_db
def test_sessions_and_calendar_endpoints(client, admin_headers):
    s = client.get(
        API + "/ES/sessions", params={"start": "2026-11-23", "end": "2026-11-27"}, headers=admin_headers
    ).json()
    days = {d["trading_date"]: d for d in s["days"]}
    assert days["2026-11-27"]["kind"] == "early_close"
    assert days["2026-11-27"]["closes_at"] == "2026-11-27T18:15:00+00:00"  # 13:15 ET
    assert days["2026-11-23"]["opens_at"] == "2026-11-22T23:00:00+00:00"  # Sunday 18:00 ET (EST)
    cal = client.get(API + "/GC/calendar", params={"year": 2026}, headers=admin_headers).json()
    special = {d["day"]: d for d in cal["computed_special_days"]}
    assert special["2026-12-25"]["kind"] == "closed"
    assert special["2026-11-27"]["halt_et"] == "14:45:00"  # metals: observed in Massive GC bars (Phase 3)
    assert cal["overrides"] == [] and cal["differences"] == []

    # Admin records an authoritative CME notice; it wins over the computed calendar and stays visible.
    body = {
        "day": "2026-12-24",
        "root": "*",
        "kind": "early_close",
        "halt_et": "13:15",
        "source": "cme_official",
        "reference": "CME holiday notice (test)",
    }
    trader = make_user(client, admin_headers, "trader")
    assert client.post(API + "/calendar/overrides", json=body, headers=trader).status_code == 403
    bad = {**body, "halt_et": None}
    assert client.post(API + "/calendar/overrides", json=bad, headers=admin_headers).status_code == 422
    r = client.post(API + "/calendar/overrides", json=body, headers=admin_headers)
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    assert client.post(API + "/calendar/overrides", json=body, headers=admin_headers).status_code == 409
    cal = client.get(API + "/ES/calendar", params={"year": 2026}, headers=admin_headers).json()
    assert cal["overrides"][0]["source"] == "cme_official"
    assert any(d["day"] == "2026-12-24" for d in cal["differences"])
    s = client.get(
        API + "/ES/sessions", params={"start": "2026-12-24", "end": "2026-12-24"}, headers=admin_headers
    ).json()
    assert s["days"][0]["source"] == "cme_official" and s["days"][0]["closes_at"] == "2026-12-24T18:15:00+00:00"
    assert client.delete(f"{API}/calendar/overrides/{oid}", headers=admin_headers).status_code == 204
    from tests.conftest import run_sql

    acts = [r["action"] for r in run_sql("SELECT action FROM audit_log ORDER BY id")]
    assert "market.calendar_override.add" in acts and "market.calendar_override.delete" in acts
    from atlas.domain import calendar as domcal

    assert domcal.active_overrides() == []


@requires_db
def test_in_process_simulator_streams_feed_over_websocket(clean):
    """The simulated feed must reach the app labelled SIMULATED and never usable for signals."""
    from atlas.main import create_app

    settings = make_settings(market_data_provider="simulated", market_data_in_process=True)
    with TestClient(create_app(settings)) as c:
        c.post("/api/v1/auth/bootstrap", json={"email": "a@example.com", "password": "correct horse battery staple"})
        tok = c.post(
            "/api/v1/auth/login", json={"email": "a@example.com", "password": "correct horse battery staple"}
        ).json()
        h = {"Authorization": f"Bearer {tok['access_token']}"}
        with c.websocket_connect("/api/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": tok["access_token"]})
            assert ws.receive_json()["type"] == "hello"
            ws.send_json({"type": "subscribe", "channels": ["feed", "market"]})
            assert "feed" in ws.receive_json()["channels"]
            feed = None
            deadline = time.time() + 15
            while time.time() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "feed":
                    feed = msg
                    break
        assert feed is not None
        assert feed["data_kind"] == "simulated" and feed["usable_for_signals"] is False
        assert feed["provider"] == "simulator" and feed["front_contract"]
        assert any("not live" in r for r in feed["reasons"])
        st = c.get(API + "/status", headers=h).json()
        assert st["state"] == "simulated"
        assert all(v["data_kind"] == "simulated" for v in st["instruments"])
        sysst = c.get("/api/v1/system/status", headers=h).json()
        assert sysst["market_data"]["state"] == "simulated"


def test_aggregate_state_precedence():
    from atlas.services.market_status import aggregate_state

    def v(kind, health):
        return {"data_kind": kind, "health": health}

    assert aggregate_state("none", []) == "not_configured"
    assert aggregate_state("simulated", [v("simulated", "ok")] * 3) == "simulated"
    # a stopped simulator is reported as disconnected, not as "simulated"
    assert aggregate_state("simulated", [v("simulated", "not_running")] * 3) == "disconnected"
    assert aggregate_state("file", [v("historical", "replay_finished")]) == "historical"
    assert aggregate_state("databento", [v("live", "ok"), v("live", "market_closed")]) == "live"
    assert aggregate_state("databento", [v("live", "ok"), v("live", "lagging")]) == "delayed"
    assert aggregate_state("databento", [v("live", "ok"), v("live", "stale")]) == "stale"
    assert aggregate_state("databento", [v("live", "ok"), v("live", "error")]) == "disconnected"
    assert aggregate_state("databento", [v("live", "ok"), v(None, "not_running")]) == "disconnected"


@requires_db
def test_two_sources_api_shows_fallback_honestly(clean):
    """ibkr configured but not running, massive (free plan) publishing historical bars: the API shows
    massive's HISTORICAL data, says it is a fallback, and never makes it usable for signals."""
    from datetime import UTC, datetime, timedelta

    from fastapi.testclient import TestClient

    from atlas.main import create_app
    from atlas.marketdata.feed import FeedState
    from atlas.marketdata.models import DataKind

    settings = make_settings(market_data_providers="ibkr,massive")
    with TestClient(create_app(settings)) as c:
        c.post("/api/v1/auth/bootstrap", json={"email": "a@example.com", "password": "correct horse battery staple"})
        tok = c.post(
            "/api/v1/auth/login", json={"email": "a@example.com", "password": "correct horse battery staple"}
        ).json()
        h = {"Authorization": f"Bearer {tok['access_token']}"}
        now = datetime.now(UTC)
        raws = {}
        for root in ("NQ", "ES", "GC"):
            st = FeedState(root, "massive", DataKind.HISTORICAL, expected_delay_s=None)
            d = st.to_dict()
            d.update(
                connection="connected",
                last_event_at=now.isoformat(),
                last_bar_close="6001.25",
                last_bar_at=(now - timedelta(hours=8)).isoformat(),
            )
            raws[root] = d
        c.portal.call(c.app.state.feed_registry.publish, raws, now, "massive")
        st = c.get(API + "/status", headers=h).json()
        assert st["provider"]["names"] == ["ibkr", "massive"] and st["provider"]["verified"] is False
        es = next(v for v in st["instruments"] if v["root"] == "ES")
        assert es["data_kind"] == "historical" and es["active_source"] == "massive" and es["fallback"] is True
        assert es["usable_for_signals"] is False and es["last_bar_close"] == "6001.25"
        assert es["data_age_s"] >= 8 * 3600 - 5
        assert {s["provider"]: s["health"] for s in es["sources"]} == {"ibkr": "not_running", "massive": "ok"}
        assert st["state"] == "historical"
        provs = {p["name"]: p for p in c.get(API + "/providers", headers=h).json()}
        assert provs["ibkr"]["configured"] and provs["massive"]["configured"] and not provs["none"]["configured"]
        # Massive is verified only for the free Basic plan (real connection in docs/proof); IBKR is not.
        srcs = {s["name"]: s for s in st["provider"]["sources"]}
        assert srcs["massive"]["verified"] is True and srcs["massive"]["plan"] == "basic"
        assert srcs["ibkr"]["verified"] is False
        assert provs["massive"]["verified"] is True and provs["massive"]["proof"].startswith("docs/proof/")
        sysst = c.get("/api/v1/system/status", headers=h).json()
        assert sysst["market_data"]["state"] == "historical" and sysst["market_data"]["provider"] == "ibkr+massive"


def test_simulated_is_isolated_by_configuration():
    import pytest as _pytest

    for bad in ("simulated,massive", "ibkr,simulated"):
        with _pytest.raises(ValueError, match="simulated"):
            make_settings(market_data_providers=bad)
    with _pytest.raises(ValueError, match="production"):
        make_settings(
            env="production", database_url="postgresql+asyncpg://u:p@db/atlas", market_data_provider="simulated"
        )
