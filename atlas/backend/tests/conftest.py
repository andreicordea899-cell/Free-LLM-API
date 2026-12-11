from __future__ import annotations

import asyncio
import os
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from atlas.core.config import Settings

TEST_DB = os.environ.get("ATLAS_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(not TEST_DB, reason="set ATLAS_TEST_DATABASE_URL to run database tests")
SECRET = "test-secret-" + "x" * 40


def make_settings(**kw) -> Settings:
    base = dict(
        env="test",
        database_url=TEST_DB or "postgresql+asyncpg://invalid/invalid",
        jwt_secret=SECRET,
        redis_url=os.environ.get("ATLAS_TEST_REDIS_URL"),
        login_rate_limit_per_minute=1000,
        api_rate_limit_per_minute=100000,
    )
    base.update(kw)
    return Settings(**base)


def _alembic(url: str) -> Config:
    cfg = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "migrations"))
    cfg.attributes["url"] = url
    return cfg


def raw_dsn() -> str:
    return TEST_DB.replace("postgresql+asyncpg://", "postgresql://")


def run_sql(*statements: str):
    async def go():
        conn = await asyncpg.connect(raw_dsn())
        try:
            out = None
            for s in statements:
                out = await conn.fetch(s)
            return out
        finally:
            await conn.close()

    return asyncio.run(go())


@pytest.fixture(scope="session")
def migrated():
    if not TEST_DB:
        pytest.skip("no test database")
    cfg = _alembic(TEST_DB)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield cfg


@pytest.fixture
def clean(migrated):
    run_sql(
        "TRUNCATE strategy_evaluations, strategy_runs, "
        "users, audit_log, signal_events, signals, market_bars, contracts, market_events_raw, market_ticks, "
        "market_quotes, market_book_updates, data_quality_events, trading_sessions, calendar_overrides "
        "RESTART IDENTITY CASCADE",
        """UPDATE system_settings SET value = '{"mode": "SIGNAL_ONLY"}' WHERE key = 'trading_mode'""",
        """UPDATE system_settings SET value = '{"active": false}' WHERE key = 'emergency_stop'""",
    )
    if os.environ.get("ATLAS_TEST_REDIS_URL"):
        import redis

        redis.Redis.from_url(os.environ["ATLAS_TEST_REDIS_URL"]).flushdb()


@pytest.fixture
def client(clean):
    from atlas.main import create_app

    with TestClient(create_app(make_settings())) as c:
        yield c


ADMIN = {"email": "admin@example.com", "password": "correct horse battery staple"}


def login(client: TestClient, email: str, password: str) -> dict:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def admin_headers(client) -> dict:
    assert client.post("/api/v1/auth/bootstrap", json=ADMIN).status_code == 201
    return login(client, ADMIN["email"], ADMIN["password"])


def make_user(client: TestClient, admin_headers: dict, role: str) -> dict:
    email, pw = f"{role}@example.com", "another long password 123"
    r = client.post("/api/v1/users", json={"email": email, "password": pw, "role": role}, headers=admin_headers)
    assert r.status_code == 201, r.text
    return login(client, email, pw)
