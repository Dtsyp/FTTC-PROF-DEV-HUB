"""Publication and calendar dates for manually curated pilot catalogs."""
from alembic import op

revision = "0005_pilot_catalogs"
down_revision = "0004_annual_plans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # #31 recorded only a title. Every existing card stays at its UUID as a draft.
    op.execute("""
        ALTER TABLE hub.catalog_cards
            ADD COLUMN catalog_kind text CHECK (catalog_kind IN ('internal', 'external')),
            ADD COLUMN starts_on date,
            ADD COLUMN ends_on date,
            ADD COLUMN source_url text CHECK (source_url ~ '^https?://[^[:space:]]+$'),
            ADD COLUMN version bigint NOT NULL DEFAULT 1 CHECK (version >= 1),
            ADD COLUMN published boolean NOT NULL DEFAULT false,
            ADD CONSTRAINT catalog_period CHECK (
                ends_on IS NULL OR (starts_on IS NOT NULL AND ends_on >= starts_on)
            ),
            ADD CONSTRAINT catalog_publication CHECK (
                NOT published OR (
                    length(title) <= 300 AND title ~ '[^[:space:]]'
                    AND catalog_kind IS NOT NULL AND source_url IS NOT NULL
                )
            )
    """)
    op.execute("""
        GRANT SELECT (catalog_kind, starts_on, ends_on, source_url, published, version),
              INSERT (title, catalog_kind, starts_on, ends_on, source_url),
              UPDATE (catalog_kind, starts_on, ends_on, source_url, published, version)
        ON hub.catalog_cards TO fttc_app
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE hub.catalog_cards IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.catalog_cards WHERE version > 1 OR published OR catalog_kind IS NOT NULL
                       OR starts_on IS NOT NULL OR ends_on IS NOT NULL OR source_url IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard catalog data';
            END IF;
        END $$
    """)
    op.execute("REVOKE INSERT (title) ON hub.catalog_cards FROM fttc_app")
    op.execute("""
        ALTER TABLE hub.catalog_cards DROP COLUMN version, DROP COLUMN published, DROP COLUMN source_url,
            DROP COLUMN ends_on, DROP COLUMN starts_on, DROP COLUMN catalog_kind
    """)
