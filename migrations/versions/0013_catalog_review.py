"""Record manual catalog revisions without inferring legacy publication history."""
from alembic import op

revision = "0013_catalog_review"
down_revision = "0012_manual_achievements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF to_regclass('hub.catalog_saved_0013') IS NOT NULL THEN
                ALTER TABLE hub.catalog_saved_0013 RENAME TO catalog_revisions;
            ELSE
                CREATE TABLE hub.catalog_revisions (
                    card_id uuid NOT NULL REFERENCES hub.catalog_cards ON DELETE CASCADE,
                    version bigint NOT NULL CHECK (version > 0),
                    action text NOT NULL CHECK (action IN ('create', 'edit', 'publish', 'withdraw')),
                    actor_id uuid NOT NULL REFERENCES hub.profiles,
                    edited_by uuid REFERENCES hub.profiles,
                    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                    state text NOT NULL CHECK (state IN ('draft', 'withdrawn', 'unknown', 'published')),
                    title text NOT NULL,
                    catalog_kind text,
                    starts_on date,
                    ends_on date,
                    source_url text,
                    card_type text,
                    tracks text[] NOT NULL,
                    PRIMARY KEY (card_id, version)
                );
            END IF;
        END $$
    """)
    op.execute("""
        GRANT SELECT, INSERT (card_id, version, action, actor_id, edited_by, state, title,
                              catalog_kind, starts_on, ends_on, source_url, card_type, tracks)
        ON hub.catalog_revisions TO fttc_app
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE hub.catalog_revisions IN ACCESS EXCLUSIVE MODE")
    op.execute("REVOKE ALL ON hub.catalog_revisions FROM fttc_app")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.catalog_revisions) THEN
                ALTER TABLE hub.catalog_revisions RENAME TO catalog_saved_0013;
            ELSE
                DROP TABLE hub.catalog_revisions;
            END IF;
        END $$
    """)
