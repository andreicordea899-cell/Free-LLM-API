"""Signal lifecycle integrity (audit 1).

- Status transitions follow a state machine; terminal states are final.
- A signal whose expiry has passed can never be (re)activated or inserted as live.
- Every status change is written to signal_events by the database itself, so the
  history cannot be skipped by application code.
- Price levels must sit on the correct side of the entry for the direction, and the
  contract symbol must belong to the instrument.

Revision ID: 0002_signal_lifecycle
Revises: 0001_initial
"""

from alembic import op

revision = "0002_signal_lifecycle"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

LEVELS = """
(direction = 'LONG'
   AND stop_loss < COALESCE(entry_price, entry_zone_low)
   AND take_profit_1 > COALESCE(entry_price, entry_zone_high)
   AND take_profit_2 >= take_profit_1
   AND (take_profit_3 IS NULL OR take_profit_3 >= take_profit_2))
OR
(direction = 'SHORT'
   AND stop_loss > COALESCE(entry_price, entry_zone_high)
   AND take_profit_1 < COALESCE(entry_price, entry_zone_low)
   AND take_profit_2 <= take_profit_1
   AND (take_profit_3 IS NULL OR take_profit_3 <= take_profit_2))
"""


def upgrade() -> None:
    op.create_check_constraint("ck_signal_levels", "signals", LEVELS)
    op.create_check_constraint("ck_signal_rr_positive", "signals", "risk_reward > 0")
    op.create_check_constraint("ck_signal_contract_root", "signals", "left(contract_symbol, length(root)) = root")

    op.execute(
        """
        CREATE FUNCTION atlas_signal_lifecycle() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          allowed text[];
        BEGIN
          IF TG_OP = 'INSERT' THEN
            IF NEW.status <> 'NEW' THEN
              RAISE EXCEPTION 'a signal must be created with status NEW, not %', NEW.status;
            END IF;
            IF NEW.expires_at <= now() THEN
              RAISE EXCEPTION 'cannot create signal %: already expired at %', NEW.id, NEW.expires_at;
            END IF;
            RETURN NEW;
          END IF;
          IF NEW.status = OLD.status THEN
            RETURN NEW;
          END IF;
          allowed := CASE OLD.status
            WHEN 'NEW'    THEN ARRAY['ACTIVE', 'MODIFIED', 'INVALIDATED', 'EXPIRED']
            WHEN 'ACTIVE' THEN ARRAY['MODIFIED', 'INVALIDATED', 'CLOSED']
            ELSE ARRAY[]::text[]  -- MODIFIED, INVALIDATED, EXPIRED, CLOSED are terminal
          END;
          IF NOT (NEW.status::text = ANY (allowed)) THEN
            RAISE EXCEPTION 'illegal signal status transition % -> % for signal %', OLD.status, NEW.status, OLD.id;
          END IF;
          IF NEW.status = 'ACTIVE' AND OLD.expires_at <= now() THEN
            RAISE EXCEPTION 'signal % expired at % and cannot be activated', OLD.id, OLD.expires_at;
          END IF;
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER signals_lifecycle BEFORE INSERT OR UPDATE OF status ON signals "
        "FOR EACH ROW EXECUTE FUNCTION atlas_signal_lifecycle();"
    )

    # The reason can be supplied per transaction: SET LOCAL atlas.status_reason = '...'.
    op.execute(
        """
        CREATE FUNCTION atlas_signal_record_event() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          INSERT INTO signal_events (signal_id, from_status, to_status, reason)
          VALUES (
            NEW.id,
            CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE OLD.status END,
            NEW.status,
            COALESCE(NULLIF(current_setting('atlas.status_reason', true), ''),
                     CASE WHEN TG_OP = 'INSERT' THEN 'created' ELSE 'status change' END)
          );
          RETURN NULL;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER signals_record_insert AFTER INSERT ON signals "
        "FOR EACH ROW EXECUTE FUNCTION atlas_signal_record_event();"
    )
    op.execute(
        "CREATE TRIGGER signals_record_status AFTER UPDATE OF status ON signals "
        "FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION atlas_signal_record_event();"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS signals_record_status ON signals")
    op.execute("DROP TRIGGER IF EXISTS signals_record_insert ON signals")
    op.execute("DROP TRIGGER IF EXISTS signals_lifecycle ON signals")
    op.execute("DROP FUNCTION IF EXISTS atlas_signal_record_event()")
    op.execute("DROP FUNCTION IF EXISTS atlas_signal_lifecycle()")
    for name in ("ck_signal_contract_root", "ck_signal_rr_positive", "ck_signal_levels"):
        op.drop_constraint(name, "signals", type_="check")
