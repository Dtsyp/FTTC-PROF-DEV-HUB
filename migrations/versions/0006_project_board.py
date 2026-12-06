"""Author-owned drafts and a contact link on the pilot project board."""
from alembic import op

revision = "0006_project_board"
down_revision = "0005_pilot_catalogs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NOT VALID preserves published #31 rows, while enforcing the rule on future writes.
    op.execute("""
        ALTER TABLE hub.projects
            ADD COLUMN description text,
            ADD COLUMN contact_url text CHECK (contact_url ~ '^https://[^[:space:]]+$'),
            ADD COLUMN version bigint NOT NULL DEFAULT 1 CHECK (version >= 1),
            ADD CONSTRAINT project_publication CHECK (
                NOT published OR (title ~ '[^[:space:]]' AND description IS NOT NULL
                    AND description ~ '[^[:space:]]' AND contact_url IS NOT NULL)
            ) NOT VALID
    """)
    op.execute("""
        GRANT INSERT (author_id, title, description, contact_url),
              UPDATE (title, description, contact_url, published, version)
        ON hub.projects TO fttc_app
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE hub.projects IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.projects WHERE description IS NOT NULL
                       OR contact_url IS NOT NULL OR version <> 1) THEN
                RAISE EXCEPTION 'Downgrade would discard project data';
            END IF;
        END $$
    """)
    op.execute("REVOKE INSERT (author_id, title), UPDATE (title, published) ON hub.projects FROM fttc_app")
    op.execute("""
        ALTER TABLE hub.projects DROP CONSTRAINT project_publication,
            DROP COLUMN version, DROP COLUMN contact_url, DROP COLUMN description
    """)
