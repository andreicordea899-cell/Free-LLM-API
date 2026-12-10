"""Database-level guarantees that must hold even if application code has a bug."""

import asyncpg
import pytest

from tests.conftest import requires_db, run_sql

pytestmark = requires_db

INSERT_SIGNAL = """INSERT INTO signals (id, dedupe_key, root, contract_symbol, direction, timeframe, entry_price,
    stop_loss, take_profit_1, take_profit_2, risk_reward, quality_score, expires_at, market_regime, explanation,
    data_quality, is_simulated {extra_cols})
  VALUES ('00000000-0000-0000-0000-000000000001', 'k', 'ES', 'ESH7', 'SHORT', '5m', 6000, 6010, 5990, 5980, 1.0,
    65, now() + interval '30 minutes', 'range', 'x', '{quality}', {sim} {extra_vals})"""


def insert_signal(quality="live", sim="false", extra_cols="", extra_vals=""):
    run_sql(INSERT_SIGNAL.format(quality=quality, sim=sim, extra_cols=extra_cols, extra_vals=extra_vals))


def test_signal_levels_are_immutable_but_status_can_change(clean):
    insert_signal()
    run_sql("UPDATE signals SET status = 'ACTIVE'")
    with pytest.raises(asyncpg.RaiseError, match="immutable"):
        run_sql("UPDATE signals SET stop_loss = 6020")
    with pytest.raises(asyncpg.RaiseError, match="cannot be deleted"):
        run_sql("DELETE FROM signals")
    assert run_sql("SELECT status, stop_loss FROM signals")[0]["stop_loss"] == 6010


def test_audit_log_is_append_only(clean):
    run_sql("INSERT INTO audit_log (action, entity) VALUES ('t', 'e')")
    with pytest.raises(asyncpg.RaiseError, match="append-only"):
        run_sql("UPDATE audit_log SET action = 'x'")
    with pytest.raises(asyncpg.RaiseError, match="append-only"):
        run_sql("DELETE FROM audit_log")


def test_simulated_data_cannot_make_a_real_signal(clean):
    with pytest.raises(asyncpg.CheckViolationError):
        insert_signal(quality="simulated", sim="false")


def test_probability_requires_calibration(clean):
    with pytest.raises(asyncpg.CheckViolationError):
        insert_signal(extra_cols=", probability", extra_vals=", 0.6")
    insert_signal(extra_cols=", probability, probability_calibrated", extra_vals=", 0.6, true")


def test_continuous_series_cannot_carry_a_contract(clean):
    # Since migration 0003 a continuous bar must also name the contract it was taken from (source_contract).
    bar = """INSERT INTO market_bars (ts, root, series, contract_symbol, timeframe, provider, open, high, low, close,
        volume, quality, source_contract) VALUES (now(), 'NQ', '{series}', '{sym}', '1m', 'sim', 1, 2, 0.5, 1.5, 10,
        'simulated', {src})"""
    run_sql(bar.format(series="continuous_back_adjusted", sym="", src="'NQH7'"))
    run_sql(bar.format(series="contract", sym="NQH7", src="NULL"))
    with pytest.raises(asyncpg.CheckViolationError):
        run_sql(bar.format(series="continuous_back_adjusted", sym="NQH7", src="'NQH7'"))
    with pytest.raises(asyncpg.CheckViolationError):
        run_sql(bar.format(series="contract", sym="", src="NULL"))
    with pytest.raises(asyncpg.CheckViolationError):  # continuous bar with no traceable source contract
        run_sql(bar.format(series="continuous_unadjusted", sym="", src="NULL"))


def test_ohlc_consistency_enforced(clean):
    with pytest.raises(asyncpg.CheckViolationError):
        run_sql("""INSERT INTO market_bars (ts, root, series, contract_symbol, timeframe, provider, open, high, low,
            close, volume, quality)
            VALUES (now(), 'ES', 'contract', 'ESH7', '1m', 'sim', 10, 9, 8, 9, 1, 'simulated')""")


def test_migration_roundtrip(migrated):
    from alembic import command

    command.downgrade(migrated, "base")
    assert run_sql("SELECT to_regclass('public.signals') AS t")[0]["t"] is None
    command.upgrade(migrated, "head")
    assert run_sql("SELECT count(*) AS n FROM instruments")[0]["n"] == 3
