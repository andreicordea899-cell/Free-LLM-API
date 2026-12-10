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
    market_data_provider: str = Field(default="none", pattern="^(none|simulated|file|databento)$")
    market_data_roots: list[str] = ["NQ", "ES", "GC"]
    market_data_file: str | None = None
    market_data_in_process: bool = False  # run the ingestion pipeline inside the API process (single worker only)
    market_data_bar_timeframe: str = "1m"
    market_data_depth: bool = False
    simulator_seed: int = 7
    databento_api_key: SecretStr | None = None  # server-side only; never sent to the app
    databento_dataset: str = "GLBX.MDP3"
    feed_stale_after_s: float = 10.0  # silence while the market is open => STALE
    feed_delayed_after_ms: float = 2000.0  # median latency above this => DELAYED (lagging)
    broker_adapter: str = "none"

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
