"""Next-year drafts keep provenance, never copies of meeting content."""
from alembic import op
import sqlalchemy as sa

revision = "0016_plan_drafts"
down_revision = "0015_meeting_outcomes"
branch_labels = None
depends_on = None

TABLES = ("outcome_line_keys", "plan_drafts", "plan_deliveries", "plan_choices", "plan_confirmations")


def upgrade():
    if op.get_bind().scalar(sa.text("SELECT to_regclass('plans_saved_0016.plan_deliveries')")):
        for table in TABLES:
            op.execute(f"ALTER TABLE plans_saved_0016.{table} SET SCHEMA hub")
        op.execute("DROP SCHEMA plans_saved_0016")
    else:
        op.execute("""
            CREATE TABLE hub.outcome_line_keys (
                meeting_id uuid, version integer, position integer CHECK (position BETWEEN 0 AND 29),
                line_id uuid NOT NULL DEFAULT gen_random_uuid(),
                PRIMARY KEY (meeting_id, version, position),
                UNIQUE (meeting_id, version, line_id),
                FOREIGN KEY (meeting_id, version) REFERENCES hub.outcome_drafts ON DELETE CASCADE
            )
        """)
        op.execute("""
            CREATE TABLE hub.plan_drafts (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                owner_id uuid NOT NULL REFERENCES hub.profiles,
                start_year integer NOT NULL CHECK (start_year BETWEEN 1000 AND 9998),
                note text NOT NULL DEFAULT '' CHECK (length(note) <= 2000),
                revision integer NOT NULL DEFAULT 0 CHECK (revision >= 0),
                UNIQUE (owner_id, start_year)
            )
        """)
        op.execute("""
            CREATE TABLE hub.plan_deliveries (
                release_id uuid PRIMARY KEY REFERENCES hub.outcome_releases ON DELETE CASCADE,
                draft_id uuid REFERENCES hub.plan_drafts,
                status text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','applied','error','conflict','offered')),
                CHECK ((status IN ('applied','offered')) = (draft_id IS NOT NULL))
            )
        """)
        op.execute("""
            CREATE TABLE hub.plan_choices (
                plan_id uuid REFERENCES hub.plans ON DELETE CASCADE,
                meeting_id uuid, line_id uuid,
                activity_id uuid UNIQUE NOT NULL REFERENCES hub.plan_activities ON DELETE CASCADE,
                release_id uuid NOT NULL REFERENCES hub.plan_deliveries ON DELETE CASCADE,
                revision integer NOT NULL CHECK (revision >= 0),
                accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY (plan_id, meeting_id, line_id)
            )
        """)
        op.execute("""
            CREATE TABLE hub.plan_confirmations (
                activity_id uuid REFERENCES hub.plan_choices(activity_id) ON DELETE CASCADE,
                release_id uuid REFERENCES hub.plan_deliveries ON DELETE CASCADE,
                revision integer CHECK (revision >= 0),
                accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY (activity_id, release_id, revision)
            )
        """)
        if op.get_bind().scalar(sa.text("SELECT to_regclass('plans_saved_0016.plan_drafts')")):
            op.execute("INSERT INTO hub.plan_drafts SELECT * FROM plans_saved_0016.plan_drafts")
            op.execute("DROP TABLE plans_saved_0016.plan_drafts")
            op.execute("DROP SCHEMA plans_saved_0016")
    # Backfill technical IDs only. Nothing is delivered retroactively.
    op.execute("""
        INSERT INTO hub.outcome_line_keys (meeting_id, version, position)
        SELECT meeting_id, version, pos FROM hub.outcome_drafts
        CROSS JOIN LATERAL generate_series(0, jsonb_array_length(lines)-1) pos
        ON CONFLICT DO NOTHING
    """)
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT ON hub.{table} TO fttc_app")
    op.execute("GRANT UPDATE (note, revision) ON hub.plan_drafts TO fttc_app")
    op.execute("GRANT UPDATE (draft_id, status) ON hub.plan_deliveries TO fttc_app")


def downgrade():
    op.execute("LOCK TABLE " + ", ".join("hub." + name for name in TABLES) + " IN ACCESS EXCLUSIVE MODE")
    # An independent note can outlive its source. In that case do not keep
    # empty foreign keys which would block a subsequent downgrade of 0015.
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM hub.outcome_line_keys) OR EXISTS (SELECT FROM hub.plan_deliveries)"
    )):
        preserve = TABLES
    elif op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM hub.plan_drafts)")):
        preserve = ("plan_drafts",)
    else:
        preserve = ()
    if preserve:
        op.execute("CREATE SCHEMA plans_saved_0016")
    for table in reversed(TABLES):
        if table in preserve:
            op.execute(f"REVOKE ALL ON hub.{table} FROM fttc_app")
            op.execute(f"ALTER TABLE hub.{table} SET SCHEMA plans_saved_0016")
        else:
            op.execute(f"DROP TABLE hub.{table}")
