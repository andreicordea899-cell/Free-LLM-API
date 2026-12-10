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
}

KNOWN = {
    "none": {"status": "not_configured", "data_kind": None, "verified": False},
    "simulated": {
        "status": "available",
        "data_kind": DataKind.SIMULATED.value,
        "verified": True,
        "note": "generated data for development and tests, never market data",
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
        "note": "adapter written against public docs; never connected (no subscription)",
    },
}


def create_provider(settings: Settings) -> MarketDataProvider | None:
    name = settings.market_data_provider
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
    raise ProviderConfigError(f"unknown market data provider '{name}'")


def sequence_scope(provider: MarketDataProvider) -> SequenceScope:
    return SEQUENCE_SCOPE.get(provider.name, SequenceScope.NONE)
