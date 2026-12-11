"""Builds the configured provider. `none` means: no market data, reported truthfully everywhere."""

from __future__ import annotations

from pathlib import Path

from atlas.core.config import Settings

from ..models import DataKind
from ..provider import MarketDataProvider, ProviderConfigError
from ..validation import SequenceScope

SEQUENCE_SCOPE = {
    "simulator": SequenceScope.INSTRUMENT,
    "file": SequenceScope.INSTRUMENT,
    "databento": SequenceScope.FEED,
    "massive": SequenceScope.FEED,  # trade `q` is unique and increasing per ticker but not contiguous
    "ibkr": SequenceScope.NONE,
    "tradovate": SequenceScope.NONE,
}

# Configuration name -> the name the adapter publishes and stores data under.
RUNTIME_NAME = {"simulated": "simulator"}


def runtime_name(config_name: str) -> str:
    return RUNTIME_NAME.get(config_name, config_name)


# What this build contains and how far each adapter was verified against the real service.
# "verified" is set only from an actual connection recorded in docs/proof/ (see probe.py); a mocked
# or recorded-frame test never sets it.
KNOWN = {
    "none": {"status": "not_configured", "data_kind": None, "verified": False},
    "simulated": {
        "status": "available",
        "data_kind": DataKind.SIMULATED.value,
        "verified": True,
        "note": "generated data for development and tests, never market data; refused in production",
    },
    "file": {
        "status": "available",
        "data_kind": DataKind.HISTORICAL.value,
        "verified": True,
        "note": "imports CSV files exported by an authorized source",
    },
    "databento": {
        "status": "implemented_unverified",
        "data_kind": DataKind.LIVE.value,
        "verified": False,
        "cost": "paid (live from $179/month); $125 free credits for historical requests",
        "note": "adapter written against public docs; never connected (no subscription)",
    },
    "massive": {
        "status": "implemented_unverified",
        "data_kind": "per plan: basic=historical (8 h old), starter/developer=delayed (10 min), advanced=live",
        "verified": False,
        "cost": "Futures Basic $0 (historical only); delayed from $29/month; real time $199/month",
        "note": "REST poller and WebSocket client written against massive.com docs",
        # Only the plan a real connection was recorded for. Starter/Developer/Advanced (WebSocket)
        # were never connected: no subscription, and their hosts are not reachable from the build host.
        "verified_plans": {"basic": "docs/proof/provider-probe-2026-12-11.json"},
    },
    "ibkr": {
        "status": "implemented_unverified",
        "data_kind": "reported by IBKR per request: live if subscribed, otherwise delayed (CME: 10 min)",
        "verified": False,
        "cost": "delayed free; live CME needs a funded account + subscription (non-pro ~$1.55-$15/month)",
        "note": "needs TWS / IB Gateway running and logged in on the user's machine",
    },
    "tradovate": {
        "status": "implemented_unverified",
        "data_kind": DataKind.LIVE.value,
        "verified": False,
        "cost": "API add-on + market data subscription; real-time API data needs CME sub-vendor licensing",
        "note": "refuses to start until ATLAS_TRADOVATE_MD_LICENSED=true",
    },
}


def describe_known(name: str, settings: Settings) -> dict:
    """KNOWN entry for `name`, with verification resolved for the configured plan."""
    entry = dict(KNOWN.get(name, {"status": "unknown", "verified": False}))
    plans = entry.pop("verified_plans", None)
    if plans is not None:
        plan = getattr(settings, f"{name}_plan", None)
        if plan in plans:
            entry.update(status="verified", verified=True, proof=plans[plan], plan=plan)
        else:
            entry.update(plan=plan, verified_plans=sorted(plans))
    return entry


def create_provider(settings: Settings, name: str | None = None) -> MarketDataProvider | None:
    """Build the adapter `name` (default: the first configured source)."""
    if name is None:
        names = settings.providers
        name = names[0] if names else "none"
    if name == "none":
        return None
    if name == "simulated":
        from .simulator import SimulatedProvider

        return SimulatedProvider(seed=settings.simulator_seed)
    if name == "file":
        from .file import FileProvider

        if not settings.market_data_file:
            raise ProviderConfigError("ATLAS_MARKET_DATA_FILE is required for the file provider")
        return FileProvider(path=Path(settings.market_data_file))
    if name == "databento":
        from .databento import DatabentoProvider

        key = settings.databento_api_key.get_secret_value() if settings.databento_api_key else ""
        return DatabentoProvider(api_key=key, dataset=settings.databento_dataset)
    if name == "massive":
        from .massive import MassiveProvider

        key = settings.massive_api_key.get_secret_value() if settings.massive_api_key else ""
        return MassiveProvider(
            api_key=key, plan=settings.massive_plan, rest_url=settings.massive_rest_url, poll_s=settings.massive_poll_s
        )
    if name == "ibkr":
        from .ibkr import IbkrProvider

        return IbkrProvider(
            host=settings.ibkr_host,
            port=settings.ibkr_port,
            client_id=settings.ibkr_client_id,
            requested_type=settings.ibkr_market_data_type,
        )
    if name == "tradovate":
        from .tradovate import TradovateCredentials, TradovateProvider

        creds = TradovateCredentials(
            username=settings.tradovate_username or "",
            password=settings.tradovate_password.get_secret_value() if settings.tradovate_password else "",
            cid=settings.tradovate_cid,
            sec=settings.tradovate_sec.get_secret_value() if settings.tradovate_sec else "",
            app_id=settings.tradovate_app_id,
            app_version=settings.tradovate_app_version,
            device_id=settings.tradovate_device_id or "",
        )
        return TradovateProvider(creds=creds, env=settings.tradovate_env, md_licensed=settings.tradovate_md_licensed)
    raise ProviderConfigError(f"unknown market data provider '{name}'")


def sequence_scope(provider: MarketDataProvider) -> SequenceScope:
    return SEQUENCE_SCOPE.get(provider.name, SequenceScope.NONE)
