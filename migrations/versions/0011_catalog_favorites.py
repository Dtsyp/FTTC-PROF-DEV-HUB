"""Personal bookmarks are independent of participation and card revisions."""
from alembic import op

revision = "0011_catalog_favorites"
down_revision = "0010_participation_planning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE hub.catalog_favorites (
            owner_id uuid REFERENCES hub.profiles,
            card_id uuid REFERENCES hub.catalog_cards,
            PRIMARY KEY (owner_id, card_id)
        )
    """)
    op.execute("GRANT SELECT, INSERT, DELETE ON hub.catalog_favorites TO fttc_app")


def downgrade() -> None:
    op.execute("LOCK TABLE hub.catalog_favorites IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.catalog_favorites) THEN
                RAISE EXCEPTION 'Downgrade would discard catalog favorites';
            END IF;
        END $$
    """)
    op.drop_table("catalog_favorites", schema="hub")
