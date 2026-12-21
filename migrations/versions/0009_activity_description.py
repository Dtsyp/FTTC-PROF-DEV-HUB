"""Optional descriptions for manually created development plan activities."""
from alembic import op

revision = "0009_activity_description"
down_revision = "0008_pilot_meetings"
branch_labels = None
depends_on = None


def annual_activities(with_description: bool) -> None:
    manual = ", a.description" if with_description else ""
    catalog = ", NULL::text AS description" if with_description else ""
    op.execute(f"""
        CREATE OR REPLACE VIEW hub.annual_activities WITH (security_invoker = true) AS
        SELECT a.id, a.plan_id, a.track, a.kind, a.title, a.due_date, a.result,
               'manual'::text AS source, a.result IS NOT NULL AS marked,
               NULL::uuid AS card_id, NULL::bigint AS version{manual}
        FROM hub.plan_activities a
        UNION ALL
        SELECT p.id, p.plan_id, p.track, p.kind, p.title, p.due_date,
               CASE WHEN p.marked THEN 'отмечено преподавателем' END,
               'catalog', p.marked, p.card_id, p.version{catalog}
        FROM hub.current_participations p
    """)
    op.execute("GRANT SELECT ON hub.annual_activities TO fttc_app")


def upgrade() -> None:
    op.execute("""
        ALTER TABLE hub.plan_activities ADD COLUMN description text
            CHECK (length(description) <= 2000 AND description ~ '[^[:space:]]')
    """)
    op.execute("GRANT INSERT (description), UPDATE (description) ON hub.plan_activities TO fttc_app")
    annual_activities(True)


def downgrade() -> None:
    op.execute("LOCK TABLE hub.plan_activities IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.plan_activities WHERE description IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard activity descriptions';
            END IF;
        END $$
    """)
    # PostgreSQL cannot remove a view column through CREATE OR REPLACE.
    op.execute("DROP VIEW hub.annual_activities")
    annual_activities(False)
    op.execute("ALTER TABLE hub.plan_activities DROP COLUMN description")
