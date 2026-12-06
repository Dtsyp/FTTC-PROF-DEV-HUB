"""Personal catalog snapshots and an append-only history of self-reported attendance."""
from alembic import op

revision = "0007_catalog_participation"
down_revision = "0006_project_board"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE hub.plans ADD CONSTRAINT plan_owner_key UNIQUE (id, owner_id)")
    op.execute("""
        CREATE TABLE hub.catalog_participations (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id uuid NOT NULL,
            plan_id uuid NOT NULL,
            card_id uuid NOT NULL REFERENCES hub.catalog_cards,
            track text NOT NULL REFERENCES hub.tracks,
            kind text NOT NULL CHECK (kind IN ('training', 'event', 'project')),
            due_date date NOT NULL,
            title text NOT NULL,
            catalog_kind text NOT NULL CHECK (catalog_kind IN ('internal', 'external')),
            card_version bigint NOT NULL CHECK (card_version >= 1),
            source_url text NOT NULL,
            starts_on date,
            ends_on date,
            planned_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (plan_id, owner_id) REFERENCES hub.plans (id, owner_id),
            UNIQUE (owner_id, card_id)
        )
    """)
    op.execute("CREATE INDEX ON hub.catalog_participations (plan_id, track)")
    op.execute("""
        CREATE TABLE hub.participation_marks (
            participation_id uuid NOT NULL REFERENCES hub.catalog_participations,
            version bigint NOT NULL CHECK (version >= 1),
            marked boolean NOT NULL,
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (participation_id, version)
        )
    """)
    op.execute("""
        CREATE VIEW hub.current_participations WITH (security_invoker = true) AS
        SELECT p.*, coalesce(m.marked, false) AS marked, coalesce(m.version, 0) AS version
        FROM hub.catalog_participations p
        LEFT JOIN LATERAL (
            SELECT marked, version FROM hub.participation_marks
            WHERE participation_id = p.id ORDER BY version DESC LIMIT 1
        ) m ON true
    """)
    op.execute("""
        CREATE VIEW hub.annual_activities WITH (security_invoker = true) AS
        SELECT a.id, a.plan_id, a.track, a.kind, a.title, a.due_date, a.result,
               'manual'::text AS source, a.result IS NOT NULL AS marked,
               NULL::uuid AS card_id, NULL::bigint AS version
        FROM hub.plan_activities a
        UNION ALL
        SELECT p.id, p.plan_id, p.track, p.kind, p.title, p.due_date,
               CASE WHEN p.marked THEN 'отмечено преподавателем' END,
               'catalog', p.marked, p.card_id, p.version
        FROM hub.current_participations p
    """)
    op.execute("""
        GRANT SELECT, INSERT (owner_id, plan_id, card_id, track, kind, due_date, title,
                              catalog_kind, card_version, source_url, starts_on, ends_on)
        ON hub.catalog_participations TO fttc_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (participation_id, version, marked) ON hub.participation_marks TO fttc_app
    """)
    op.execute("GRANT SELECT ON hub.current_participations, hub.annual_activities TO fttc_app")


def downgrade() -> None:
    op.execute("LOCK TABLE hub.catalog_participations IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.catalog_participations) THEN
                RAISE EXCEPTION 'Downgrade would discard participation history';
            END IF;
        END $$
    """)
    op.execute("DROP VIEW hub.annual_activities, hub.current_participations")
    op.drop_table("participation_marks", schema="hub")
    op.drop_table("catalog_participations", schema="hub")
    op.execute("ALTER TABLE hub.plans DROP CONSTRAINT plan_owner_key")
