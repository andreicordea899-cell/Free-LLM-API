"""Strategy evaluations (Phase 3).

  strategy_runs         - one row per evaluation run (a historical replay or an on-demand evaluation):
                          what was evaluated, on which data, with which strategy versions/parameters
  strategy_evaluations  - APPEND-ONLY journal: one row per (run, instrument, time, strategy). Rows are
                          never updated or deleted (trigger), so results cannot be edited afterwards.

Database rules that mirror the strategy contract:
  * only the six approved strategies can be written (no seventh strategy, even by mistake);
  * strength is a score in [0, 1] and confidence_calibrated is always false;
  * an output is usable for signals only when it was computed on LIVE data;
  * a non-evaluated output (insufficient data, data unavailable, error) is neutral, strength 0, no setup;
  * a neutral output carries no setup.

Revision ID: 0004_strategy_evaluations
Revises: 0003_market_data
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0004_strategy_evaluations"
down_revision = "0003_market_data"
branch_labels = None
depends_on = None

DQ = pg.ENUM("live", "delayed", "historical", "simulated", name="data_quality", create_type=False)
SIX = (
    "trend_following",
    "mean_reversion",
    "breakout",
    "liquidity_order_flow",
    "statistical_momentum",
    "macro_intermarket",
)


def _in(col: str, values) -> str:
    return f"{col} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.create_table(
        "strategy_runs",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("data_kind", DQ, nullable=False),
        sa.Column("roots", pg.ARRAY(sa.String(8)), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("step_minutes", sa.Integer, nullable=False),
        sa.Column("strategies", pg.JSONB, nullable=False),  # name -> version, params, params_hash
        sa.Column("status", sa.String(16), nullable=False, server_default="running"),
        sa.Column("summary", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("kind", ("replay", "evaluate")), name="ck_run_kind"),
        sa.CheckConstraint(_in("status", ("running", "completed", "failed")), name="ck_run_status"),
        sa.CheckConstraint("period_end >= period_start", name="ck_run_period"),
        sa.CheckConstraint("step_minutes > 0", name="ck_run_step"),
    )

    op.create_table(
        "strategy_evaluations",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("run_id", sa.BigInteger, sa.ForeignKey("strategy_runs.id"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),  # snapshot as_of
        sa.Column("root", sa.String(8), sa.ForeignKey("instruments.root"), nullable=False),
        sa.Column("contract_symbol", sa.String(16), nullable=False),
        sa.Column("module", sa.String(32), nullable=False),
        sa.Column("strategy_version", sa.String(16), nullable=False),
        sa.Column("params_hash", sa.String(16), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("direction", sa.String(8), nullable=False),
        sa.Column("strength", sa.Numeric(5, 4), nullable=False),
        sa.Column("confidence_calibrated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("regime", sa.String(48)),
        sa.Column("setup", pg.JSONB),
        sa.Column("evidence", pg.JSONB, nullable=False),
        sa.Column("invalidation", pg.JSONB, nullable=False),
        sa.Column("data_kind", DQ, nullable=False),
        sa.Column("usable_for_signals", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "root", "ts", "module", name="uq_evaluation"),
        sa.CheckConstraint(_in("module", SIX), name="ck_eval_six_strategies"),
        sa.CheckConstraint(
            _in("status", ("ok", "partial", "insufficient_data", "data_unavailable", "error")), name="ck_eval_status"
        ),
        sa.CheckConstraint(_in("direction", ("bullish", "bearish", "neutral")), name="ck_eval_direction"),
        sa.CheckConstraint("strength >= 0 AND strength <= 1", name="ck_eval_strength"),
        sa.CheckConstraint("confidence_calibrated = false", name="ck_eval_not_calibrated"),
        sa.CheckConstraint("NOT usable_for_signals OR data_kind = 'live'", name="ck_eval_signals_need_live"),
        sa.CheckConstraint(
            "status IN ('ok','partial') OR (direction = 'neutral' AND strength = 0 AND setup IS NULL)",
            name="ck_eval_not_evaluated_is_neutral",
        ),
        sa.CheckConstraint("direction <> 'neutral' OR setup IS NULL", name="ck_eval_neutral_no_setup"),
    )
    op.create_index("ix_eval_root_ts", "strategy_evaluations", ["root", sa.text("ts DESC")])
    op.create_index("ix_eval_run_root_module_ts", "strategy_evaluations", ["run_id", "root", "module", "ts"])
    op.execute(
        "CREATE TRIGGER strategy_evaluations_append_only BEFORE UPDATE OR DELETE ON strategy_evaluations "
        "FOR EACH ROW EXECUTE FUNCTION atlas_forbid_mutation();"
    )


def downgrade() -> None:
    op.drop_table("strategy_evaluations")
    op.drop_table("strategy_runs")
