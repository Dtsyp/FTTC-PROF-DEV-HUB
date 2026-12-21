"""Attach private decision snapshots to immutable revisions, including their authors."""
from alembic import op

revision = "0019_track_suggestions"
down_revision = "0018_reference_data"
branch_labels = None
depends_on = None

TABLES = ("achievement_decisions", "catalog_decisions")


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF to_regclass('hub.achievement_decisions_saved_0019') IS NOT NULL THEN
                ALTER TABLE hub.achievement_decisions_saved_0019 RENAME TO achievement_decisions;
            ELSE
                CREATE TABLE hub.achievement_decisions (
                    owner_id uuid NOT NULL, id uuid NOT NULL, version integer NOT NULL,
                    decision jsonb NOT NULL,
                    PRIMARY KEY (owner_id, id, version),
                    FOREIGN KEY (owner_id, id, version)
                        REFERENCES hub.manual_achievements ON DELETE CASCADE
                );
            END IF;
            IF to_regclass('hub.catalog_decisions_saved_0019') IS NOT NULL THEN
                ALTER TABLE hub.catalog_decisions_saved_0019 RENAME TO catalog_decisions;
            ELSE
                CREATE TABLE hub.catalog_decisions (
                    card_id uuid NOT NULL, version bigint NOT NULL,
                    decision jsonb NOT NULL,
                    PRIMARY KEY (card_id, version),
                    FOREIGN KEY (card_id, version) REFERENCES hub.catalog_revisions ON DELETE CASCADE
                );
            END IF;
        END $$
    """)
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT ON hub.{table} TO fttc_app")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"LOCK TABLE hub.{table} IN ACCESS EXCLUSIVE MODE")
        op.execute(f"REVOKE ALL ON hub.{table} FROM fttc_app")
        op.execute(f"""
            DO $$ BEGIN
                IF EXISTS (SELECT FROM hub.{table}) THEN
                    ALTER TABLE hub.{table} RENAME TO {table}_saved_0019;
                ELSE
                    DROP TABLE hub.{table};
                END IF;
            END $$
        """)
