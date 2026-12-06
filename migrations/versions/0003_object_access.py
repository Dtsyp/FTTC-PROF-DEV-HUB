"""Pilot objects and their current access relations."""

from alembic import op

revision = "0003_object_access"
down_revision = "0002_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE hub.supervision (
            employee_id uuid PRIMARY KEY REFERENCES hub.profiles,
            supervisor_id uuid NOT NULL REFERENCES hub.profiles,
            CHECK (employee_id <> supervisor_id)
        )
    """)
    op.execute("CREATE INDEX ON hub.supervision (supervisor_id)")
    op.execute("""
        CREATE TABLE hub.plans (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id uuid NOT NULL REFERENCES hub.profiles,
            goal text NOT NULL
        )
    """)
    op.execute("CREATE INDEX ON hub.plans (owner_id)")
    op.execute("""
        CREATE TABLE hub.meetings (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            employee_id uuid NOT NULL REFERENCES hub.profiles,
            archived boolean NOT NULL DEFAULT false,
            staff_comment text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE hub.meeting_comment_readers (
            reader_id uuid REFERENCES hub.profiles,
            meeting_id uuid REFERENCES hub.meetings ON DELETE CASCADE,
            PRIMARY KEY (reader_id, meeting_id)
        )
    """)
    op.execute("""
        CREATE TABLE hub.projects (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            author_id uuid NOT NULL REFERENCES hub.profiles,
            title text NOT NULL,
            published boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE TABLE hub.catalog_cards (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            title text NOT NULL
        )
    """)
    op.execute("CREATE TABLE hub.catalog_editors (profile_id uuid PRIMARY KEY REFERENCES hub.profiles)")
    op.execute("""
        GRANT SELECT ON hub.supervision, hub.plans, hub.meetings, hub.meeting_comment_readers,
                        hub.projects, hub.catalog_editors TO fttc_app
    """)
    op.execute("GRANT SELECT (id, title), UPDATE (title) ON hub.catalog_cards TO fttc_app")
    op.execute("GRANT UPDATE (goal) ON hub.plans TO fttc_app")


def downgrade() -> None:
    for table in ("catalog_editors", "catalog_cards", "projects", "meeting_comment_readers",
                  "meetings", "plans", "supervision"):
        op.drop_table(table, schema="hub")
