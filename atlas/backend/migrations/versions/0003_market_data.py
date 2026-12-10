"""Market data engine (Phase 2).

Separate storage for each stage of the pipeline:
  market_events_raw     - every message as received from the provider (accepted or not)
  market_ticks          - validated, normalized trades
  market_quotes         - validated top-of-book
  market_book_updates   - validated depth updates (when the provider offers depth)
  market_bars           - aggregated candles (existing table, extended)
  contracts             - contract metadata (existing table, extended with provider reconciliation)
  trading_sessions      - session metadata per instrument and Globex trade date
  calendar_overrides    - authoritative CME / provider calendar entries that override the computed calendar
  data_quality_events   - append-only log of every validation and feed event

Revision ID: 0003_market_data
Revises: 0002_signal_lifecycle
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0003_market_data"
down_revision = "0002_signal_lifecycle"
branch_labels = None
depends_on = None

NEW_ENUMS = {
    "market_event_kind": ("trade", "quote", "book", "bar", "heartbeat", "status"),
    "quality_severity": ("info", "warning", "error", "critical"),
    "day_kind": ("normal", "closed", "abbreviated", "early_close"),
}


def E(name: str, values=None) -> pg.ENUM:
    if values is None:
        values = NEW_ENUMS.get(name, ())
    return pg.ENUM(*values, name=name, create_type=False)


DQ = pg.ENUM("live", "delayed", "historical", "simulated", name="data_quality", create_type=False)
HYPERTABLES = {
    "market_events_raw": ("ts_recv", "1 day"),
    "market_ticks": ("ts_event", "1 day"),
    "market_quotes": ("ts_event", "1 day"),
    "market_book_updates": ("ts_event", "1 day"),
    "data_quality_events": ("ts", "7 days"),
}


def upgrade() -> None:
    bind = op.get_bind()
    for name, values in NEW_ENUMS.items():
        pg.ENUM(*values, name=name).create(bind, checkfirst=True)

    op.create_table(
        "market_events_raw",
        sa.Column("id", sa.BigInteger, sa.Identity(), nullable=False),
        sa.Column("ts_recv", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_event", sa.DateTime(timezone=True)),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_symbol", sa.String(32), nullable=False),
        sa.Column("kind", E("market_event_kind"), nullable=False),
        sa.Column("seq", sa.BigInteger),
        sa.Column("accepted", sa.Boolean, nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id", "ts_recv"),
    )
    op.create_index("ix_raw_provider_ts", "market_events_raw", ["provider", sa.text("ts_recv DESC")])

    op.create_table(
        "market_ticks",
        sa.Column("ts_event", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_recv", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("contract_symbol", sa.String(16), nullable=False),
        sa.Column("trading_date", sa.Date, nullable=False),
        sa.Column("seq", sa.BigInteger),
        sa.Column("price", sa.Numeric(18, 6), nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("aggressor", sa.String(1), nullable=False),
        sa.Column("data_kind", DQ, nullable=False),
        sa.Column("flags", pg.ARRAY(sa.String(48)), nullable=False, server_default="{}"),
        sa.CheckConstraint("price > 0", name="ck_tick_price"),
        sa.CheckConstraint("size > 0", name="ck_tick_size"),
        sa.CheckConstraint("aggressor IN ('B','S','N')", name="ck_tick_aggressor"),
    )
    op.create_index(
        "uq_ticks_event",
        "market_ticks",
        ["provider", "contract_symbol", "ts_event", sa.text("COALESCE(seq, -1)"), "price", "size"],
        unique=True,
    )
    op.create_index("ix_ticks_root_ts", "market_ticks", ["root", sa.text("ts_event DESC")])

    op.create_table(
        "market_quotes",
        sa.Column("ts_event", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_recv", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("contract_symbol", sa.String(16), nullable=False),
        sa.Column("trading_date", sa.Date, nullable=False),
        sa.Column("seq", sa.BigInteger),
        sa.Column("bid", sa.Numeric(18, 6)),
        sa.Column("ask", sa.Numeric(18, 6)),
        sa.Column("bid_size", sa.Integer),
        sa.Column("ask_size", sa.Integer),
        sa.Column("data_kind", DQ, nullable=False),
        sa.Column("flags", pg.ARRAY(sa.String(48)), nullable=False, server_default="{}"),
        sa.CheckConstraint("bid IS NULL OR ask IS NULL OR bid <= ask", name="ck_quote_not_crossed"),
        sa.CheckConstraint("COALESCE(bid_size, 0) >= 0 AND COALESCE(ask_size, 0) >= 0", name="ck_quote_sizes"),
    )
    op.create_index(
        "uq_quotes_event",
        "market_quotes",
        ["provider", "contract_symbol", "ts_event", sa.text("COALESCE(seq, -1)")],
        unique=True,
    )
    op.create_index("ix_quotes_root_ts", "market_quotes", ["root", sa.text("ts_event DESC")])

    op.create_table(
        "market_book_updates",
        sa.Column("ts_event", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_recv", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("contract_symbol", sa.String(16), nullable=False),
        sa.Column("seq", sa.BigInteger),
        sa.Column("side", sa.String(1), nullable=False),
        sa.Column("level", sa.SmallInteger, nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("price", sa.Numeric(18, 6)),
        sa.Column("size", sa.Integer),
        sa.Column("data_kind", DQ, nullable=False),
        sa.CheckConstraint("side IN ('B','A')", name="ck_book_side"),
        sa.CheckConstraint("level >= 0", name="ck_book_level"),
    )
    op.create_index("ix_book_contract_ts", "market_book_updates", ["contract_symbol", sa.text("ts_event DESC")])

    op.create_table(
        "data_quality_events",
        sa.Column("id", sa.BigInteger, sa.Identity(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("root", sa.String(8)),
        sa.Column("contract_symbol", sa.String(16)),
        sa.Column("issue", sa.String(48), nullable=False),
        sa.Column("severity", E("quality_severity"), nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("details", pg.JSONB, nullable=False, server_default="{}"),
        sa.PrimaryKeyConstraint("id", "ts"),
    )
    op.create_index("ix_quality_root_ts", "data_quality_events", ["root", sa.text("ts DESC")])
    op.create_index("ix_quality_issue_ts", "data_quality_events", ["issue", sa.text("ts DESC")])
    op.execute(
        "CREATE TRIGGER data_quality_events_append_only BEFORE UPDATE OR DELETE ON data_quality_events "
        "FOR EACH ROW EXECUTE FUNCTION atlas_forbid_mutation();"
    )

    op.create_table(
        "trading_sessions",
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("trading_date", sa.Date, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("opens_at", sa.DateTime(timezone=True)),
        sa.Column("closes_at", sa.DateTime(timezone=True)),
        sa.Column("segments", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("root", "trading_date"),
        sa.CheckConstraint("kind IN ('normal','early_close','holiday_closed')", name="ck_session_kind"),
        sa.CheckConstraint("opens_at IS NULL OR closes_at > opens_at", name="ck_session_order"),
    )

    op.create_table(
        "calendar_overrides",
        sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("root", sa.String(8), nullable=False),
        sa.Column("kind", E("day_kind"), nullable=False),
        sa.Column("halt_et", sa.Time),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("reference", sa.Text, nullable=False, server_default=""),
        sa.Column("created_by", pg.UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("day", "root", name="uq_calendar_override_day_root"),
        sa.CheckConstraint(
            "(kind IN ('abbreviated','early_close') AND halt_et IS NOT NULL) OR "
            "(kind IN ('normal','closed') AND halt_et IS NULL)",
            name="ck_override_halt",
        ),
        sa.CheckConstraint("source IN ('cme_official','provider','admin')", name="ck_override_source"),
    )

    # --- extend existing tables ----------------------------------------------------------------------
    op.add_column("market_bars", sa.Column("trading_date", sa.Date))
    op.add_column("market_bars", sa.Column("trade_count", sa.Integer, nullable=False, server_default="0"))
    op.add_column("market_bars", sa.Column("has_gaps", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("market_bars", sa.Column("complete", sa.Boolean, nullable=False, server_default=sa.true()))
    op.add_column("market_bars", sa.Column("source_contract", sa.String(16)))
    op.create_check_constraint(
        "ck_bar_source_contract",
        "market_bars",
        "(series = 'contract' AND source_contract IS NULL) OR (series <> 'contract' AND source_contract IS NOT NULL)",
    )

    op.add_column("contracts", sa.Column("provider_expiration", sa.DateTime(timezone=True)))
    op.add_column("contracts", sa.Column("provider_tick_size", sa.Numeric(18, 9)))
    op.add_column("contracts", sa.Column("reconciled_at", sa.DateTime(timezone=True)))
    op.add_column("contracts", sa.Column("reconciliation", pg.JSONB, nullable=False, server_default="{}"))

    # An executable contract symbol is ROOT + month code + year digits. Continuous references
    # (ES.c.0, @ES, ES1!) can therefore never be stored as the contract of a signal.
    op.create_check_constraint(
        "ck_signal_executable_symbol", "signals", "contract_symbol ~ '^[A-Z]{1,4}[FGHJKMNQUVXZ][0-9]{1,2}$'"
    )

    # --- TimescaleDB (optional) ------------------------------------------------------------------------
    has_ts = bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'")).scalar()
    if has_ts:
        for table, (col, chunk) in HYPERTABLES.items():
            op.execute(f"SELECT create_hypertable('{table}', '{col}', chunk_time_interval => INTERVAL '{chunk}')")


def downgrade() -> None:
    op.drop_constraint("ck_signal_executable_symbol", "signals", type_="check")
    for col in ("reconciliation", "reconciled_at", "provider_tick_size", "provider_expiration"):
        op.drop_column("contracts", col)
    op.drop_constraint("ck_bar_source_contract", "market_bars", type_="check")
    for col in ("source_contract", "complete", "has_gaps", "trade_count", "trading_date"):
        op.drop_column("market_bars", col)
    for t in (
        "calendar_overrides",
        "trading_sessions",
        "data_quality_events",
        "market_book_updates",
        "market_quotes",
        "market_ticks",
        "market_events_raw",
    ):
        op.drop_table(t)
    bind = op.get_bind()
    for name in NEW_ENUMS:
        pg.ENUM(name=name).drop(bind, checkfirst=True)
