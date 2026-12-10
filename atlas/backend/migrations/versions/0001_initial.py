"""Initial schema: users, instruments, contracts, market bars, signals, audit, settings.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-10
"""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

ENUMS = {
    "user_role": ("admin", "trader", "viewer"),
    "direction": ("LONG", "SHORT"),
    "signal_status": ("NEW", "ACTIVE", "MODIFIED", "INVALIDATED", "EXPIRED", "CLOSED"),
    "data_quality": ("live", "delayed", "historical", "simulated"),
    "series_kind": ("contract", "continuous_back_adjusted", "continuous_unadjusted"),
    "date_source": ("computed", "provider"),
}

# Static copy of CME contract terms at the time of this migration (migrations must not import app code).
INSTRUMENTS = [
    ("NQ", "E-mini Nasdaq-100", "CME", "equity_index", "USD", "0.25", "5.00", "20", [3, 6, 9, 12], False),
    ("ES", "E-mini S&P 500", "CME", "equity_index", "USD", "0.25", "12.50", "50", [3, 6, 9, 12], False),
    ("GC", "Gold (COMEX)", "COMEX", "metal", "USD", "0.10", "10.00", "100", [2, 4, 6, 8, 10, 12], True),
]


def E(name: str) -> pg.ENUM:
    return pg.ENUM(*ENUMS[name], name=name, create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    for name, values in ENUMS.items():
        pg.ENUM(*values, name=name).create(bind, checkfirst=True)

    op.create_table(
        "users",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", E("user_role"), nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_users_email", "users", ["email"])

    op.create_table(
        "instruments",
        sa.Column("root", sa.String(8), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("asset_class", sa.String(32), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("tick_size", sa.Numeric(18, 8), nullable=False),
        sa.Column("tick_value", sa.Numeric(18, 4), nullable=False),
        sa.Column("multiplier", sa.Numeric(18, 4), nullable=False),
        sa.Column("listed_months", pg.JSONB, nullable=False),
        sa.Column("physically_delivered", sa.Boolean, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("metadata", pg.JSONB, nullable=False, server_default="{}"),
        sa.CheckConstraint("tick_size > 0 AND tick_value > 0 AND multiplier > 0", name="ck_instrument_positive"),
    )

    op.create_table(
        "contracts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("year", sa.Integer, nullable=False),
        sa.Column("month", sa.Integer, nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("long_symbol", sa.String(16), nullable=False, unique=True),
        sa.Column("last_trade_date", sa.Date, nullable=False),
        sa.Column("first_notice_date", sa.Date),
        sa.Column("roll_date", sa.Date, nullable=False),
        sa.Column("date_source", E("date_source"), nullable=False),
        sa.UniqueConstraint("root", "year", "month", name="uq_contract_root_ym"),
        sa.CheckConstraint("month BETWEEN 1 AND 12", name="ck_contract_month"),
        sa.CheckConstraint("roll_date <= last_trade_date", name="ck_contract_roll_before_expiry"),
    )
    op.create_index("ix_contracts_root", "contracts", ["root"])

    op.create_table(
        "market_bars",
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("root", sa.String(8), nullable=False),
        sa.Column("series", E("series_kind"), nullable=False),
        sa.Column("contract_symbol", sa.String(16), nullable=False),
        sa.Column("timeframe", sa.String(8), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("open", sa.Numeric(18, 6), nullable=False),
        sa.Column("high", sa.Numeric(18, 6), nullable=False),
        sa.Column("low", sa.Numeric(18, 6), nullable=False),
        sa.Column("close", sa.Numeric(18, 6), nullable=False),
        sa.Column("volume", sa.BigInteger, nullable=False),
        sa.Column("quality", E("data_quality"), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("ts", "root", "series", "contract_symbol", "timeframe", "provider"),
        sa.CheckConstraint(
            "high >= low AND high >= open AND high >= close AND low <= open AND low <= close", name="ck_bar_ohlc"
        ),
        sa.CheckConstraint("volume >= 0", name="ck_bar_volume"),
        # Continuous series are never tied to an executable contract and vice versa.
        sa.CheckConstraint(
            "(series = 'contract' AND contract_symbol <> '') OR (series <> 'contract' AND contract_symbol = '')",
            name="ck_bar_series_contract",
        ),
    )
    op.create_index("ix_market_bars_lookup", "market_bars", ["root", "series", "timeframe", sa.text("ts DESC")])

    op.create_table(
        "signals",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("dedupe_key", sa.String(200), nullable=False, unique=True),
        sa.Column("supersedes_id", pg.UUID(as_uuid=True), sa.ForeignKey("signals.id")),
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("contract_symbol", sa.String(16), nullable=False),
        sa.Column("direction", E("direction"), nullable=False),
        sa.Column("timeframe", sa.String(8), nullable=False),
        sa.Column("entry_price", sa.Numeric(18, 6)),
        sa.Column("entry_zone_low", sa.Numeric(18, 6)),
        sa.Column("entry_zone_high", sa.Numeric(18, 6)),
        sa.Column("stop_loss", sa.Numeric(18, 6), nullable=False),
        sa.Column("take_profit_1", sa.Numeric(18, 6), nullable=False),
        sa.Column("take_profit_2", sa.Numeric(18, 6), nullable=False),
        sa.Column("take_profit_3", sa.Numeric(18, 6)),
        sa.Column("risk_reward", sa.Numeric(10, 4), nullable=False),
        sa.Column("quality_score", sa.Numeric(6, 3), nullable=False),
        sa.Column("probability", sa.Numeric(6, 5)),
        sa.Column("probability_calibrated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("supporting_strategies", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("contradicting_strategies", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("market_regime", sa.String(64), nullable=False),
        sa.Column("volatility", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("macro_context", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("news_context", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("explanation", sa.Text, nullable=False),
        sa.Column("invalidation", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("status", E("signal_status"), nullable=False, server_default="NEW"),
        sa.Column("data_quality", E("data_quality"), nullable=False),
        sa.Column("is_simulated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "entry_price IS NOT NULL OR (entry_zone_low IS NOT NULL AND entry_zone_high IS NOT NULL)",
            name="ck_signal_entry",
        ),
        sa.CheckConstraint("entry_zone_low IS NULL OR entry_zone_low <= entry_zone_high", name="ck_signal_zone"),
        sa.CheckConstraint("expires_at > created_at", name="ck_signal_expiry"),
        sa.CheckConstraint("quality_score BETWEEN 0 AND 100", name="ck_signal_score"),
        sa.CheckConstraint(
            "probability IS NULL OR probability_calibrated", name="ck_signal_probability_only_if_calibrated"
        ),
        # Simulated data can never produce a non-simulated signal.
        sa.CheckConstraint("data_quality <> 'simulated' OR is_simulated", name="ck_signal_simulated_flag"),
    )
    op.create_index("ix_signals_root_status", "signals", ["root", "status"])

    op.create_table(
        "signal_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("signal_id", pg.UUID(as_uuid=True), sa.ForeignKey("signals.id"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("from_status", E("signal_status")),
        sa.Column("to_status", E("signal_status"), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False, server_default="{}"),
    )
    op.create_index("ix_signal_events_signal", "signal_events", ["signal_id"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor_user_id", pg.UUID(as_uuid=True)),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(128)),
        sa.Column("details", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("ip", sa.String(64)),
        sa.Column("request_id", sa.String(64)),
    )
    op.create_index("ix_audit_log_ts", "audit_log", ["ts"])
    op.create_index("ix_audit_log_action", "audit_log", ["action"])

    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", pg.JSONB, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", pg.UUID(as_uuid=True)),
    )

    # --- Integrity triggers -------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION atlas_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '% on % is not allowed (append-only table)', TG_OP, TG_TABLE_NAME;
        END $$;
        """
    )
    for table in ("audit_log", "signal_events"):
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION atlas_forbid_mutation();"
        )
    # Historical signals cannot be rewritten: only status may change, never levels or context.
    op.execute(
        """
        CREATE FUNCTION atlas_signal_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'signals cannot be deleted';
          END IF;
          IF (to_jsonb(NEW) - 'status') IS DISTINCT FROM (to_jsonb(OLD) - 'status') THEN
            RAISE EXCEPTION 'signal % is immutable except for its status; create a new revision instead', OLD.id;
          END IF;
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER signals_immutable BEFORE UPDATE OR DELETE ON signals "
        "FOR EACH ROW EXECUTE FUNCTION atlas_signal_immutable();"
    )

    # --- TimescaleDB (optional: plain Postgres works, just without hypertables) ---
    has_ts = bind.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'")).scalar()
    if has_ts:
        op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
        op.execute("SELECT create_hypertable('market_bars', 'ts', chunk_time_interval => INTERVAL '7 days')")

    # --- Seed data --------------------------------------------------------------
    instruments = sa.table(
        "instruments",
        sa.column("root"),
        sa.column("name"),
        sa.column("exchange"),
        sa.column("asset_class"),
        sa.column("currency"),
        sa.column("tick_size"),
        sa.column("tick_value"),
        sa.column("multiplier"),
        sa.column("listed_months", pg.JSONB),
        sa.column("physically_delivered"),
    )
    op.bulk_insert(
        instruments,
        [
            dict(
                root=r,
                name=n,
                exchange=x,
                asset_class=a,
                currency=c,
                tick_size=ts,
                tick_value=tv,
                multiplier=m,
                listed_months=lm,
                physically_delivered=pd,
            )
            for r, n, x, a, c, ts, tv, m, lm, pd in INSTRUMENTS
        ],
    )
    settings = sa.table("system_settings", sa.column("key"), sa.column("value", pg.JSONB))
    op.bulk_insert(
        settings,
        [
            {"key": "trading_mode", "value": json.loads('{"mode": "SIGNAL_ONLY"}')},
            {"key": "emergency_stop", "value": json.loads('{"active": false}')},
        ],
    )


def downgrade() -> None:
    bind = op.get_bind()
    # The timescaledb extension, if installed, is left in place (it may be shared).
    for table in (
        "system_settings",
        "audit_log",
        "signal_events",
        "signals",
        "market_bars",
        "contracts",
        "instruments",
        "users",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION IF EXISTS atlas_signal_immutable()")
    op.execute("DROP FUNCTION IF EXISTS atlas_forbid_mutation()")
    for name in ENUMS:
        pg.ENUM(name=name).drop(bind, checkfirst=True)
