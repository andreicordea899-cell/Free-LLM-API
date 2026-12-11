"""Connection probe: `python -m atlas.marketdata.probe [--providers massive,databento,ibkr,tradovate]
[--out report.json]`.

Makes REAL requests to each provider from where it runs and records what actually happened:
reachability of every host the adapter uses, whether credentials are configured, whether the
provider accepted them, and (when it did) what data came back and how old it is. Nothing is mocked:
the report is evidence of the connection status at that moment, from that machine.

Statuses (per provider):
  verified_data       credentials accepted and market data received (`observed` says how old)
  auth_failed         the provider rejected the credentials
  reachable_no_creds  the provider's servers answered, no credentials configured to go further
  unreachable         no answer (network policy, DNS, firewall, gateway not running...)
  refused_by_config   ATLAS refuses to start it (e.g. Tradovate without CME licensing confirmed)
Secrets are never written to the report.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import time
from datetime import UTC, date, datetime

from atlas.core.config import Settings, get_settings
from atlas.domain.instruments import contract_chain, session_at

ALL = ["massive", "databento", "ibkr", "tradovate"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def http_check(name: str, url: str, headers: dict | None = None, auth=None, params=None) -> dict:
    import httpx

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=20.0) as c:
            r = await c.get(url, headers=headers or {}, auth=auth, params=params)
        out = {
            "check": name,
            "url": url.split("?")[0],
            "reached": True,
            "http_status": r.status_code,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
            "server_date": r.headers.get("date"),
        }
        try:
            out["_json"] = r.json()
        except ValueError:
            out["body_start"] = r.text[:160]
        return out
    except Exception as e:
        return {
            "check": name,
            "url": url.split("?")[0],
            "reached": False,
            "error": f"{type(e).__name__}: {str(e)[:200]}",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }


def _strip(c: dict) -> dict:
    return {k: v for k, v in c.items() if not k.startswith("_")}


def _fronts(today: date) -> dict[str, str]:
    now = datetime.now(UTC)
    return {r: contract_chain(r, session_at(r, now).trading_date, 1)[0].symbol for r in ("ES", "NQ", "GC")}


# --- Massive ----------------------------------------------------------------------------------------------
async def probe_massive(settings: Settings) -> dict:
    base = settings.massive_rest_url.rstrip("/")
    key = settings.massive_api_key.get_secret_value() if settings.massive_api_key else ""
    checks = [await http_check("rest_host", base + "/futures/v1/contracts", params={"limit": 1})]
    for host in ("delayed.massive.com", "socket.massive.com"):
        checks.append(await http_check(f"websocket_host {host}", f"https://{host}/futures"))
    res = {"provider": "massive", "plan_configured": settings.massive_plan, "checks": checks}
    if not checks[0]["reached"]:
        res["status"] = "unreachable"
        return res
    if not key:
        res["status"] = "reachable_no_creds"
        res["detail"] = f"REST host answered HTTP {checks[0]['http_status']} without a key"
        return res
    h = {"Authorization": f"Bearer {key}"}
    fronts = _fronts(date.today())
    contracts = await http_check(
        "contracts",
        base + "/futures/v1/contracts",
        h,
        params={"ticker.any_of": ",".join(fronts.values()), "date": date.today().isoformat()},
    )
    checks.append(contracts)
    if contracts.get("http_status") in (401, 403):
        res["status"] = "auth_failed"
        return res
    from decimal import Decimal

    from atlas.domain.instruments import get_spec

    from .symbols import map_contract

    defs = []
    for r in (contracts.get("_json") or {}).get("results") or []:
        d = {k: r.get(k) for k in ("ticker", "last_trade_date", "trade_tick_size", "trading_venue")}
        try:
            m = map_contract(str(r.get("ticker")), date.today())
            atlas_ltd = m.contract.last_trade_date.isoformat()
            atlas_tick = get_spec(m.root).tick_size
            d["atlas_last_trade_date"] = atlas_ltd
            d["atlas_tick_size"] = str(atlas_tick)
            d["matches_atlas"] = atlas_ltd == r.get("last_trade_date") and Decimal(
                str(r.get("trade_tick_size"))
            ) == Decimal(str(atlas_tick))
        except Exception as e:  # report, never hide
            d["matches_atlas"] = f"not comparable: {e}"
        defs.append(d)
    res["contract_definitions"] = defs
    observed = {}
    for root, sym in fronts.items():
        c = await http_check(
            f"aggs {sym}",
            f"{base}/futures/v1/aggs/{sym}",
            h,
            params={"resolution": "1min", "sort": "window_start.desc", "limit": 1},
        )
        checks.append(c)
        rows = (c.get("_json") or {}).get("results") or []
        if rows:
            ws = int(rows[0]["window_start"])
            bar_end = datetime.fromtimestamp(ws / 1e9 + 60, tz=UTC)
            observed[root] = {
                "contract": sym,
                "newest_bar_start": datetime.fromtimestamp(ws / 1e9, tz=UTC).isoformat(),
                "newest_bar_close": rows[0].get("close"),
                "age_at_probe_s": round((datetime.now(UTC) - bar_end).total_seconds()),
                "market_open_now": session_at(root, datetime.now(UTC)).is_open,
            }
        else:
            observed[root] = {"contract": sym, "bars": 0, "http_status": c.get("http_status")}
        await asyncio.sleep(13)  # free plan: 5 requests per minute
    res["observed"] = observed
    got = [o for o in observed.values() if "newest_bar_start" in o]
    res["status"] = "verified_data" if got else "reachable_no_data"
    res["data_kind_assigned"] = {"basic": "historical", "starter": "delayed", "developer": "delayed"}.get(
        settings.massive_plan, "live"
    )
    return res


# --- Databento --------------------------------------------------------------------------------------------
async def probe_databento(settings: Settings) -> dict:
    key = settings.databento_api_key.get_secret_value() if settings.databento_api_key else ""
    url = "https://hist.databento.com/v0/metadata.list_datasets"
    checks = [await http_check("historical_host (no key)", url)]
    res = {"provider": "databento", "checks": checks}
    if not checks[0]["reached"]:
        res["status"] = "unreachable"
        return res
    res["live_gateway"] = "raw TCP (DBN protocol): not testable through this environment's HTTPS-only proxy"
    if not key:
        res["status"] = "reachable_no_creds"
        res["detail"] = f"historical API answered HTTP {checks[0]['http_status']} without a key"
        return res
    c = await http_check("list_datasets (key)", url, auth=(key, ""))
    checks.append(c)
    if c.get("http_status") in (401, 403):
        res["status"] = "auth_failed"
        return res
    res["datasets_include_glbx"] = "GLBX.MDP3" in (c.get("_json") or [])
    res["status"] = "verified_auth" if c.get("http_status") == 200 else "error"
    res["note"] = "authentication checked with a free metadata call; no data purchased"
    return res


# --- IBKR -------------------------------------------------------------------------------------------------
async def probe_ibkr(settings: Settings) -> dict:
    host, port = settings.ibkr_host, settings.ibkr_port
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=3):
            pass
        reached, err = True, None
    except OSError as e:
        reached, err = False, f"{type(e).__name__}: {e}"
    check = {
        "check": "tws_or_ib_gateway_socket",
        "target": f"{host}:{port}",
        "reached": reached,
        "error": err,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000),
    }
    res = {"provider": "ibkr", "checks": [check]}
    for name, url in (
        ("ibkr_web (public site, not the API)", "https://www.interactivebrokers.com/"),
        ("api_docs", "https://interactivebrokers.github.io/tws-api/market_data_type.html"),
    ):
        res["checks"].append(_strip(await http_check(name, url)))
    if not reached:
        res["status"] = "unreachable"
        res["detail"] = (
            "no TWS / IB Gateway listening: IBKR's API is served by the user's own logged-in TWS or "
            "IB Gateway (interactive login + 2FA), which cannot run in this container"
        )
        return res
    try:
        from .provider import Subscription
        from .providers.ibkr import IbkrProvider

        p = IbkrProvider(host=host, port=port, client_id=settings.ibkr_client_id + 100)
        await p.connect()
        syms = tuple(_fronts(date.today()).values())
        await p.prepare(Subscription(syms))
        res["reported_market_data_types"] = p.describe()["reported_market_data_types"]
        res["data_kind_assigned"] = p.data_kind.value
        res["status"] = "verified_data"
        await p.close()
    except Exception as e:
        res["status"] = "error"
        res["detail"] = f"{type(e).__name__}: {e}"
    return res


# --- Tradovate --------------------------------------------------------------------------------------------
async def probe_tradovate(settings: Settings) -> dict:
    from .providers.tradovate import HOSTS

    rest, md = HOSTS[settings.tradovate_env]
    checks = [
        _strip(await http_check("rest_host", rest + "/")),
        _strip(await http_check("md_websocket_host", md.replace("wss://", "https://"))),
    ]
    res = {"provider": "tradovate", "environment": settings.tradovate_env, "checks": checks}
    if not checks[0]["reached"]:
        res["status"] = "unreachable"
        return res
    if not settings.tradovate_username:
        res["status"] = "reachable_no_creds"
        res["detail"] = "hosts answered; no Tradovate account/API key configured"
        return res
    if not settings.tradovate_md_licensed:
        res["status"] = "refused_by_config"
        res["detail"] = "ATLAS_TRADOVATE_MD_LICENSED is false (CME licensing for API real-time data not confirmed)"
        return res
    from .providers.registry import create_provider

    p = create_provider(settings, "tradovate")
    try:
        await p.connect()
        res["status"] = "verified_auth"
    except Exception as e:
        res["status"] = "auth_failed" if "refused" in str(e) or "entitlement" in str(e) else "error"
        res["detail"] = f"{type(e).__name__}: {e}"
    finally:
        await p.close()
    return res


PROBES = {"massive": probe_massive, "databento": probe_databento, "ibkr": probe_ibkr, "tradovate": probe_tradovate}


async def run(settings: Settings, providers: list[str]) -> dict:
    started = _now()
    results = []
    for name in providers:
        r = await PROBES[name](settings)
        r["checks"] = [_strip(c) for c in r["checks"]]
        r["probed_at"] = _now()
        results.append(r)
    return {
        "report": "ATLAS market data provider probe",
        "started_at": started,
        "finished_at": _now(),
        "host": socket.gethostname(),
        "note": "real network requests from this machine; no mocked responses; secrets omitted",
        "results": results,
    }


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m atlas.marketdata.probe")
    ap.add_argument("--providers", default=",".join(ALL))
    ap.add_argument("--out", default="")
    a = ap.parse_args(sys.argv[1:])
    names = [n.strip() for n in a.providers.split(",") if n.strip()]
    bad = [n for n in names if n not in PROBES]
    if bad:
        raise SystemExit(f"unknown provider(s) {bad}; choose from {ALL}")
    report = asyncio.run(run(get_settings(), names))
    text = json.dumps(report, indent=2, default=str)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
