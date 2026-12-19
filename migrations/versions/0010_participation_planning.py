"""Keep the first catalog snapshot and project the latest planning decision."""
from alembic import op

revision = "0010_participation_planning"
down_revision = "0009_activity_description"
branch_labels = None
depends_on = None


def annual_activities(source: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE VIEW hub.annual_activities WITH (security_invoker = true) AS
        SELECT a.id, a.plan_id, a.track, a.kind, a.title, a.due_date, a.result,
               'manual'::text AS source, a.result IS NOT NULL AS marked,
               NULL::uuid AS card_id, NULL::bigint AS version, a.description
        FROM hub.plan_activities a
        UNION ALL
        SELECT p.id, p.plan_id, p.track, p.kind, p.title, p.due_date,
               CASE WHEN p.marked THEN 'отмечено преподавателем' END,
               'catalog', p.marked, p.card_id, p.version, NULL::text AS description
        FROM {source}
    """)


def upgrade() -> None:
    op.execute("ALTER TABLE hub.catalog_participations ADD CONSTRAINT participation_owner UNIQUE (id, owner_id)")
    op.execute("""
        CREATE TABLE hub.planning_changes (
            participation_id uuid NOT NULL,
            owner_id uuid NOT NULL,
            version bigint NOT NULL CHECK (version > 0),
            action text NOT NULL CHECK (action IN ('cancel', 'edit', 'replan')),
            plan_id uuid NOT NULL,
            track text NOT NULL REFERENCES hub.tracks,
            kind text NOT NULL CHECK (kind IN ('training', 'event', 'project')),
            due_date date NOT NULL,
            card_version bigint NOT NULL CHECK (card_version > 0),
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (participation_id, version),
            FOREIGN KEY (participation_id, owner_id) REFERENCES hub.catalog_participations (id, owner_id),
            FOREIGN KEY (plan_id, owner_id) REFERENCES hub.plans (id, owner_id)
        )
    """)
    op.execute("""
        GRANT SELECT, INSERT (participation_id, owner_id, version, action, plan_id, track,
                              kind, due_date, card_version) ON hub.planning_changes TO fttc_app
    """)
    # Existing participations are version zero, with no data copy or extra write on creation.
    op.execute("""
        CREATE VIEW hub.planning_history WITH (security_invoker = true) AS
        SELECT id AS participation_id, 0::bigint AS version, 'plan'::text AS action,
               plan_id, track, kind, due_date, card_version, planned_at AS changed_at
        FROM hub.catalog_participations
        UNION ALL
        SELECT participation_id, version, action, plan_id, track, kind, due_date, card_version, changed_at
        FROM hub.planning_changes
    """)
    op.execute("""
        CREATE VIEW hub.participation_state WITH (security_invoker = true) AS
        SELECT p.id, p.owner_id, p.card_id, p.title, p.catalog_kind, p.source_url, p.starts_on,
               p.ends_on, p.card_version, p.planned_at, p.marked, p.version,
               plan.id AS plan_id, coalesce(h.track, p.track) AS track, coalesce(h.kind, p.kind) AS kind,
               coalesce(h.due_date, p.due_date) AS due_date, coalesce(h.version, 0) AS planning_version,
               h.action IS DISTINCT FROM 'cancel' AS active,
               coalesce(h.card_version, p.card_version) AS planned_card_version
        FROM hub.current_participations p
        LEFT JOIN LATERAL (
            SELECT * FROM hub.planning_changes WHERE participation_id = p.id ORDER BY version DESC LIMIT 1
        ) h ON true
        -- Let a plan lookup restrict candidates by owner before reading their history.
        JOIN hub.plans plan ON plan.owner_id = p.owner_id AND plan.id = coalesce(h.plan_id, p.plan_id)
    """)
    op.execute("GRANT SELECT ON hub.planning_history, hub.participation_state TO fttc_app")
    annual_activities("hub.participation_state p WHERE p.active")


def downgrade() -> None:
    op.execute("LOCK TABLE hub.planning_changes IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.planning_changes) THEN
                RAISE EXCEPTION 'Downgrade would discard planning history';
            END IF;
        END $$
    """)
    annual_activities("hub.current_participations p")
    op.execute("DROP VIEW hub.participation_state, hub.planning_history")
    op.drop_table("planning_changes", schema="hub")
    op.execute("ALTER TABLE hub.catalog_participations DROP CONSTRAINT participation_owner")
