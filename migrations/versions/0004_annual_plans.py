"""Annual development plans, manual activities and self-reported results."""
from alembic import op

revision = "0004_annual_plans"
down_revision = "0003_object_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # #31 stored no evidence of a year. NULL preserves every undated original.
    op.execute("""
        ALTER TABLE hub.plans ADD COLUMN start_year integer
            CHECK (start_year BETWEEN 1000 AND 9998),
            ADD UNIQUE (owner_id, start_year)
    """)
    op.execute("""
        CREATE TABLE hub.tracks (
            code text PRIMARY KEY,
            name text NOT NULL
        )
    """)
    op.execute("""
        INSERT INTO hub.tracks VALUES ('learning', 'Learning'),
            ('extra_1', 'Тестовый трек 1'), ('extra_2', 'Тестовый трек 2'),
            ('extra_3', 'Тестовый трек 3')
    """)
    op.execute("""
        CREATE TABLE hub.plan_tracks (
            plan_id uuid NOT NULL REFERENCES hub.plans ON DELETE CASCADE,
            code text NOT NULL REFERENCES hub.tracks CHECK (code <> 'learning'),
            PRIMARY KEY (plan_id, code)
        )
    """)
    op.execute("""
        CREATE TABLE hub.plan_activities (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            plan_id uuid NOT NULL REFERENCES hub.plans ON DELETE CASCADE,
            track text NOT NULL REFERENCES hub.tracks,
            kind text NOT NULL CHECK (kind IN ('training','event','project')),
            title text NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 300),
            due_date date NOT NULL,
            result text CHECK (length(trim(result)) BETWEEN 1 AND 2000)
        )
    """)
    op.execute("CREATE INDEX ON hub.plan_activities (plan_id, track)")
    op.execute("GRANT INSERT (owner_id, start_year, goal) ON hub.plans TO fttc_app")
    op.execute("GRANT SELECT ON hub.tracks TO fttc_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON hub.plan_tracks TO fttc_app")
    op.execute("""
        GRANT SELECT, INSERT (plan_id, track, kind, title, due_date), UPDATE (result)
        ON hub.plan_activities TO fttc_app
    """)


def downgrade() -> None:
    # An automatic downgrade cannot represent annual data in the #31 schema.
    op.execute("LOCK TABLE hub.plans IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.plans WHERE start_year IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard annual plan data';
            END IF;
        END $$
    """)
    op.execute("REVOKE INSERT (owner_id, start_year, goal) ON hub.plans FROM fttc_app")
    for table in ("plan_activities", "plan_tracks", "tracks"):
        op.drop_table(table, schema="hub")
    op.drop_column("plans", "start_year", schema="hub")
