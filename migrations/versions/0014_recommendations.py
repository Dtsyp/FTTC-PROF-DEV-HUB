"""Keep registration deadlines and private, reproducible v1 decisions."""
from alembic import op

revision = "0014_recommendations"
down_revision = "0013_catalog_review"
branch_labels = None
depends_on = None

TABLES = {
    "registration_deadlines": """
        card_id uuid NOT NULL,
        version bigint NOT NULL,
        registration_until date NOT NULL,
        PRIMARY KEY (card_id, version),
        FOREIGN KEY (card_id, version) REFERENCES hub.catalog_revisions ON DELETE CASCADE
    """,
    "recommendation_runs": """
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        plan_id uuid NOT NULL REFERENCES hub.plans ON DELETE CASCADE,
        fingerprint bytea NOT NULL,
        evidence jsonb NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (plan_id, fingerprint)
    """,
}


def upgrade() -> None:
    for table, columns in TABLES.items():
        op.execute(f"""
            DO $$ BEGIN
                IF to_regclass('hub.{table}_saved_0014') IS NOT NULL THEN
                    ALTER TABLE hub.{table}_saved_0014 RENAME TO {table};
                ELSE
                    CREATE TABLE hub.{table} ({columns});
                END IF;
            END $$
        """)
    op.execute("GRANT SELECT, INSERT ON hub.registration_deadlines TO fttc_app")
    op.execute("""
        GRANT SELECT, INSERT (plan_id, fingerprint, evidence) ON hub.recommendation_runs TO fttc_app
    """)


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"LOCK TABLE hub.{table} IN ACCESS EXCLUSIVE MODE")
        op.execute(f"REVOKE ALL ON hub.{table} FROM fttc_app")
        op.execute(f"""
            DO $$ BEGIN
                IF EXISTS (SELECT FROM hub.{table}) THEN
                    ALTER TABLE hub.{table} RENAME TO {table}_saved_0014;
                ELSE
                    DROP TABLE hub.{table};
                END IF;
            END $$
        """)
