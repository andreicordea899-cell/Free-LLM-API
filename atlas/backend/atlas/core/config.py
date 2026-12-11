from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration comes from environment variables (prefix ATLAS_).
    No secret has a usable default: the app refuses to start without them."""

    model_config = SettingsConfigDict(env_prefix="ATLAS_", env_file=".env", extra="ignore")

    env: str = Field(default="development", pattern="^(development|test|production)$")
    database_url: str = "postgresql+asyncpg://atlas:atlas@localhost:5432/atlas"
    redis_url: str | None = None
    jwt_secret: str = Field(min_length=32)
    jwt_issuer: str = "atlas-futures-ai"
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    cors_origins: list[str] = []
    login_rate_limit_per_minute: int = 10
    api_rate_limit_per_minute: int = 300
    log_level: str = "INFO"
    # Market data / broker adapters are configured in later phases; none is
    # enabled by default and the system reports that state truthfully.
    market_data_provider: str = Field(
        default="none", pattern="^(none|simulated|file|databento|massive|ibkr|tradovate)$"
    )
    # Several sources at once, comma separated, e.g. "ibkr,massive". Each runs its own pipeline; per
    # instrument the API shows the best AVAILABLE one: live > delayed > historical (docs/MARKET-DATA.md).
    # When set it replaces market_data_provider.
    market_data_providers: str = ""
    market_data_roots: list[str] = ["NQ", "ES", "GC"]
    market_data_file: str | None = None
    market_data_in_process: bool = False  # run the ingestion pipeline inside the API process (single worker only)
    market_data_bar_timeframe: str = "1m"
    market_data_depth: bool = False
    simulator_seed: int = 7
    databento_api_key: SecretStr | None = None  # server-side only; never sent to the app
    databento_dataset: str = "GLBX.MDP3"
    # Massive (formerly Polygon.io). The plan decides what the data IS: basic = free, 8-hour-old
    # historical bars over REST; starter/developer = 10-minute delayed WebSocket; advanced = real time.
    massive_api_key: SecretStr | None = None
    massive_plan: str = Field(default="basic", pattern="^(basic|starter|developer|advanced)$")
    massive_rest_url: str = "https://api.massive.com"
    massive_poll_s: float = Field(default=60.0, ge=15.0)  # basic plan: 5 requests/minute for all roots
    # Interactive Brokers through a TWS / IB Gateway session that the user runs and logs into.
    ibkr_host: str = "127.0.0.1"
    ibkr_port: int = 4002
    ibkr_client_id: int = 17
    # 3 = "delayed if not subscribed": IBKR sends live data when the account is entitled, delayed
    # otherwise, and says which; ATLAS labels the data with what IBKR reports.
    ibkr_market_data_type: int = Field(default=3, ge=1, le=4)
    # Tradovate / NinjaTrader Market Data API (credentials of the user's own account; server side only).
    tradovate_env: str = Field(default="demo", pattern="^(demo|live)$")
    tradovate_username: str | None = None
    tradovate_password: SecretStr | None = None
    tradovate_cid: int | None = None
    tradovate_sec: SecretStr | None = None
    tradovate_app_id: str = "ATLAS"
    tradovate_app_version: str = "0.1"
    tradovate_device_id: str | None = None
    # Real-time CME data through the API requires the user's CME licensing (Tradovate warns that a
    # sub-vendor registration is needed). ATLAS will not stream it until the operator confirms it.
    tradovate_md_licensed: bool = False
    feed_stale_after_s: float = 10.0  # silence while the market is open => STALE
    feed_delayed_after_ms: float = 2000.0  # median latency above this => DELAYED (lagging)
    broker_adapter: str = "none"

    @property
    def providers(self) -> list[str]:
        """Configured market data sources, in the operator's order ([] = none)."""
        if self.market_data_providers.strip():
            return [p.strip().lower() for p in self.market_data_providers.split(",") if p.strip()]
        return [] if self.market_data_provider == "none" else [self.market_data_provider]

    @model_validator(mode="after")
    def _providers_valid(self) -> Settings:
        names = self.providers
        known = {"simulated", "file", "databento", "massive", "ibkr", "tradovate"}
        bad = [n for n in names if n not in known]
        if bad:
            raise ValueError(f"unknown market data provider(s) {bad}; known: {sorted(known)}")
        if len(set(names)) != len(names):
            raise ValueError("a market data provider is listed twice")
        # SIMULATED data is isolated: never next to market data, never in production.
        if "simulated" in names and len(names) > 1:
            raise ValueError("the simulated provider cannot run together with market data providers")
        if "simulated" in names and self.env == "production":
            raise ValueError("the simulated provider is not allowed in production")
        if "file" in names and len(names) > 1:
            raise ValueError("the file provider is an import/replay and cannot be combined with live sources")
        return self

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.env == "production":
            if "atlas:atlas@" in self.database_url:
                raise ValueError("ATLAS_DATABASE_URL uses the development default credentials")
            if self.database_url.startswith("sqlite"):
                raise ValueError("production requires PostgreSQL")
        return self

    @field_validator("jwt_secret")
    @classmethod
    def _no_placeholder_secret(cls, v: str) -> str:
        if "change-me" in v.lower():
            raise ValueError("ATLAS_JWT_SECRET still contains the example placeholder")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
