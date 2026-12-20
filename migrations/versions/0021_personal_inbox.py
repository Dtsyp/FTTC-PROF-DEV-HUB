"""Versioned catalog logistics and transactional personal inbox."""
from alembic import op

revision = "0021_personal_inbox"
down_revision = "0020_participation_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE hub.notifications ALTER COLUMN project_id DROP NOT NULL")
    if op.get_bind().exec_driver_sql("SELECT to_regnamespace('saved_inbox_0021')").scalar():
        op.execute("""
            ALTER TABLE saved_inbox_0021.catalog_logistics SET SCHEMA hub;
            ALTER TABLE saved_inbox_0021.notification_events SET SCHEMA hub;
            INSERT INTO hub.notifications SELECT * FROM saved_inbox_0021.receipts;
            DROP TABLE saved_inbox_0021.receipts;
            DROP SCHEMA saved_inbox_0021
        """)
    else:
        op.execute("""
            CREATE TABLE hub.catalog_logistics (
                card_id uuid NOT NULL, version bigint NOT NULL,
                venue text CHECK (length(venue) BETWEEN 1 AND 300),
                event_format text CHECK (length(event_format) BETWEEN 1 AND 100),
                PRIMARY KEY (card_id, version),
                FOREIGN KEY (card_id, version) REFERENCES hub.catalog_revisions ON DELETE CASCADE
            );
            CREATE TABLE hub.notification_events (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                recipient_id uuid NOT NULL REFERENCES hub.profiles,
                kind text NOT NULL, object_id uuid NOT NULL,
                version bigint NOT NULL CHECK (version > 0),
                occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                UNIQUE (recipient_id, kind, object_id, version)
            )
        """)
    op.execute("""
        GRANT SELECT, INSERT ON hub.catalog_logistics TO fttc_app;
        GRANT SELECT, INSERT (recipient_id, kind, object_id, version) ON hub.notification_events TO fttc_app
    """)


def downgrade():
    op.execute("""
        LOCK TABLE hub.notification_events, hub.catalog_logistics, hub.notifications IN ACCESS EXCLUSIVE MODE;
        REVOKE ALL ON hub.notification_events, hub.catalog_logistics FROM fttc_app
    """)
    # Keep the pre-existing project inbox online. An older app cannot read or
    # reset the new receipts, even if it publishes more project notifications.
    if op.get_bind().exec_driver_sql("""
        SELECT EXISTS (SELECT FROM hub.notification_events)
            OR EXISTS (SELECT FROM hub.catalog_logistics)
            OR EXISTS (SELECT FROM hub.notifications WHERE project_id IS NULL)
    """).scalar():
        op.execute("""
            CREATE SCHEMA saved_inbox_0021;
            ALTER TABLE hub.catalog_logistics SET SCHEMA saved_inbox_0021;
            ALTER TABLE hub.notification_events SET SCHEMA saved_inbox_0021;
            CREATE TABLE saved_inbox_0021.receipts AS SELECT * FROM hub.notifications WHERE project_id IS NULL;
            DELETE FROM hub.notifications WHERE project_id IS NULL
        """)
    else:
        op.execute("DROP TABLE hub.notification_events, hub.catalog_logistics")
    op.execute("ALTER TABLE hub.notifications ALTER COLUMN project_id SET NOT NULL")
