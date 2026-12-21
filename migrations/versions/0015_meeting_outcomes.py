"""Versioned outcomes. No grants or drafts inferred from old meeting notes."""
from alembic import op
import sqlalchemy as sa

revision = "0015_meeting_outcomes"
down_revision = "0014_recommendations"
branch_labels = None
depends_on = None

TABLES = ("outcome_sets", "outcome_drafts", "outcome_releases", "outcome_changes", "outcome_replies")


def upgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT to_regnamespace('outcomes_saved_0015')")):
        for table in TABLES:
            op.execute(f"ALTER TABLE outcomes_saved_0015.{table} SET SCHEMA hub")
        op.execute("DROP SCHEMA outcomes_saved_0015")
    else:
        op.execute("""
            CREATE TABLE hub.outcome_sets (
                meeting_id uuid PRIMARY KEY REFERENCES hub.meetings ON DELETE CASCADE
            )
        """)
        op.execute("""
            CREATE TABLE hub.outcome_drafts (
                meeting_id uuid REFERENCES hub.outcome_sets ON DELETE CASCADE,
                version integer CHECK (version > 0),
                lines jsonb NOT NULL CHECK (jsonb_array_length(lines) BETWEEN 1 AND 30),
                saved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY (meeting_id, version)
            )
        """)
        op.execute("""
            CREATE TABLE hub.outcome_releases (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                meeting_id uuid NOT NULL,
                version integer NOT NULL,
                selected integer[] NOT NULL CHECK (cardinality(selected) > 0),
                fields jsonb NOT NULL CHECK (jsonb_typeof(fields) = 'object'),
                card_versions jsonb NOT NULL CHECK (jsonb_typeof(card_versions) = 'object'),
                target_year integer NOT NULL CHECK (target_year BETWEEN 1000 AND 9998),
                employee_id uuid NOT NULL REFERENCES hub.profiles,
                author_id uuid NOT NULL REFERENCES hub.profiles,
                transfer_status text NOT NULL DEFAULT 'not_requested' CHECK (transfer_status = 'not_requested'),
                published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                FOREIGN KEY (meeting_id, version) REFERENCES hub.outcome_drafts ON DELETE CASCADE,
                UNIQUE (meeting_id, version)
            )
        """)
        op.execute("""
            CREATE TABLE hub.outcome_changes (
                release_id uuid REFERENCES hub.outcome_releases ON DELETE CASCADE,
                revision integer CHECK (revision > 0),
                line integer NOT NULL CHECK (line >= 0),
                action text NOT NULL CHECK (action IN ('withdraw', 'hide')),
                field text CHECK (field IN ('responsible', 'due_date', 'status', 'track', 'reason', 'card_id')),
                CHECK (field IS NULL OR action = 'hide'),
                changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY (release_id, revision),
                UNIQUE NULLS NOT DISTINCT (release_id, line, action, field)
            )
        """)
        op.execute("""
            CREATE TABLE hub.outcome_replies (
                release_id uuid REFERENCES hub.outcome_releases ON DELETE CASCADE,
                revision integer CHECK (revision >= 0),
                employee_id uuid NOT NULL REFERENCES hub.profiles,
                action text CHECK (action IN ('ack', 'feedback')),
                message text,
                sent_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                CHECK ((action = 'ack') = (message IS NULL)),
                PRIMARY KEY (release_id, revision, action)
            )
        """)
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT ON hub.{table} TO fttc_app")
    # Lock only this meeting and its live authority, without granting UPDATE to the app.
    op.execute("""
        CREATE FUNCTION hub.lock_outcome(target uuid, digest bytea)
        RETURNS uuid LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT m.id FROM hub.outcome_sets o
            JOIN hub.meetings m ON m.id = o.meeting_id
            JOIN hub.supervision s ON (s.employee_id, s.supervisor_id) = (m.employee_id, m.author_id)
            JOIN hub.meeting_comment_readers g ON (g.meeting_id, g.reader_id) = (m.id, m.author_id)
            JOIN hub.profiles a ON a.id = m.author_id
            JOIN hub.profiles e ON e.id = m.employee_id
            JOIN hub.sessions t ON t.profile_id IN (a.id, e.id)
            WHERE m.id = target AND t.token_hash = digest
            FOR UPDATE OF o FOR SHARE OF m, s, g, a, e, t
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION hub.lock_outcome(uuid, bytea) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION hub.lock_outcome(uuid, bytea) TO fttc_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION hub.lock_outcome(uuid, bytea)")
    op.execute("LOCK TABLE hub.outcome_sets IN ACCESS EXCLUSIVE MODE")
    populated = op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM hub.outcome_sets)"))
    if populated:
        op.execute("CREATE SCHEMA outcomes_saved_0015")
    for table in reversed(TABLES):
        if populated:
            op.execute(f"REVOKE ALL ON hub.{table} FROM fttc_app")
            op.execute(f"ALTER TABLE hub.{table} SET SCHEMA outcomes_saved_0015")
        else:
            op.execute(f"DROP TABLE hub.{table}")
