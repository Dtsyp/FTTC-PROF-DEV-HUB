"""Owner-only manual portfolio revisions. Preserve populated history on rollback."""
from alembic import op

revision = "0012_manual_achievements"
down_revision = "0011_catalog_favorites"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF to_regclass('hub.achievements_saved_0012') IS NOT NULL THEN
                ALTER TABLE hub.achievements_saved_0012 RENAME TO manual_achievements;
            ELSE
                CREATE TABLE hub.manual_achievements (
                    owner_id uuid NOT NULL REFERENCES hub.profiles,
                    id uuid NOT NULL,
                    version integer NOT NULL CHECK (version > 0),
                    request_id uuid NOT NULL,
                    origin text NOT NULL DEFAULT 'manual' CHECK (origin = 'manual'),
                    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                    kind text NOT NULL CHECK (trim(kind) <> ''),
                    title text NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 300),
                    starts_on date NOT NULL,
                    ends_on date CHECK (ends_on >= starts_on),
                    organization text NOT NULL CHECK (length(trim(organization)) BETWEEN 1 AND 300),
                    role text NOT NULL CHECK (length(trim(role)) BETWEEN 1 AND 200),
                    track text NOT NULL REFERENCES hub.tracks,
                    link text CHECK (link ~ '^https?://'),
                    PRIMARY KEY (owner_id, id, version),
                    UNIQUE (owner_id, request_id)
                );
            END IF;
        END $$
    """)
    op.execute("""
        GRANT SELECT, INSERT (owner_id, id, version, request_id, kind, title, starts_on,
                              ends_on, organization, role, track, link)
        ON hub.manual_achievements TO fttc_app
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE hub.manual_achievements IN ACCESS EXCLUSIVE MODE")
    op.execute("REVOKE ALL ON hub.manual_achievements FROM fttc_app")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.manual_achievements) THEN
                ALTER TABLE hub.manual_achievements RENAME TO achievements_saved_0012;
            ELSE
                DROP TABLE hub.manual_achievements;
            END IF;
        END $$
    """)
