"""Project the current reminder from the calendar, without a second delivery queue."""
from alembic import op

revision = "0022_event_reminders"
down_revision = "0021_personal_inbox"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT to_regnamespace('saved_reminders_0022')").scalar():
        op.execute("""
            ALTER TABLE saved_reminders_0022.reminder_settings SET SCHEMA hub;
            ALTER TABLE saved_reminders_0022.reminder_gate SET SCHEMA hub;
            DROP SCHEMA saved_reminders_0022
        """)
    else:
        op.execute("""
            CREATE TABLE hub.reminder_settings (
                owner_id uuid PRIMARY KEY REFERENCES hub.profiles ON DELETE CASCADE,
                enabled boolean NOT NULL, changed_at timestamptz NOT NULL
            );
            CREATE TABLE hub.reminder_gate (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                server_start timestamptz NOT NULL DEFAULT pg_postmaster_start_time(),
                database_id oid NOT NULL, relation_id oid NOT NULL
            );
            INSERT INTO hub.reminder_gate (database_id, relation_id)
            SELECT oid, 'hub.reminder_gate'::regclass FROM pg_database WHERE datname = current_database()
        """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (enabled, changed_at) ON hub.reminder_settings TO fttc_app;
        GRANT SELECT ON hub.reminder_gate TO fttc_app;

        CREATE VIEW hub.reminder_status WITH (security_invoker = true) AS
        SELECT NOT EXISTS (
            SELECT FROM hub.reminder_gate g JOIN pg_database d ON d.oid = g.database_id
            WHERE d.datname = current_database() AND g.server_start = pg_postmaster_start_time()
              AND g.relation_id = 'hub.reminder_gate'::regclass
        ) AS paused;
        GRANT SELECT ON hub.reminder_status TO fttc_app;

        CREATE FUNCTION hub.reminder_now() RETURNS timestamptz
            LANGUAGE sql STABLE AS 'SELECT statement_timestamp()';

        -- Row locks require UPDATE. Never grant that privilege on profiles or sessions.
        CREATE FUNCTION hub.lock_reminder_session(digest bytea) RETURNS void
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT 1 FROM hub.sessions s JOIN hub.profiles p ON p.id = s.profile_id
            WHERE s.token_hash = digest FOR SHARE OF s, p
        $$;
        REVOKE ALL ON FUNCTION hub.lock_reminder_session(bytea) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION hub.lock_reminder_session(bytea) TO fttc_app
    """)
    op.execute("""
        CREATE VIEW hub.reminder_jobs WITH (security_invoker = true) AS
        SELECT p.id, p.owner_id, p.plan_id, p.card_id, p.planning_version, c.version AS card_version,
               c.title, c.starts_on, to_char(c.starts_on, 'YYYYMMDD')::bigint AS deadline_version,
               d.due_at, c.starts_on::timestamp AT TIME ZONE 'Europe/Moscow' AS expires_at,
               (SELECT paused FROM hub.reminder_status) AS quarantined
        FROM hub.participation_state p
        JOIN hub.catalog_cards c ON c.id = p.card_id AND c.published AND c.starts_on IS NOT NULL
        LEFT JOIN hub.reminder_settings s ON s.owner_id = p.owner_id
        CROSS JOIN LATERAL (
            SELECT (c.starts_on - 1 + time '09:00') AT TIME ZONE 'Europe/Moscow' AS due_at
        ) d
        WHERE p.active AND NOT p.marked AND coalesce(s.enabled, true)
          AND (s.changed_at IS NULL OR s.changed_at <= d.due_at)
          AND p.planned_at <= d.due_at
          AND NOT EXISTS (SELECT FROM hub.planning_changes h WHERE h.participation_id = p.id
                          AND h.action = 'replan' AND h.changed_at > d.due_at)
          AND NOT EXISTS (SELECT FROM hub.participation_marks m WHERE m.participation_id = p.id
                          AND m.changed_at > d.due_at)
          AND NOT EXISTS (SELECT FROM evidence.current b WHERE b.participation_id = p.id
                          AND b.owner_id = p.owner_id AND b.state = 'confirmed')
          -- A later venue/title edit alone must not advance the start-date boundary.
          AND NOT EXISTS (
              SELECT FROM hub.catalog_revisions r
              LEFT JOIN hub.catalog_revisions prev ON prev.card_id = r.card_id AND prev.version = r.version - 1
              WHERE r.card_id = c.id AND r.version > p.planned_card_version
                AND r.recorded_at > d.due_at AND (r.action IN ('withdraw','publish')
                     OR r.starts_on IS DISTINCT FROM CASE WHEN prev.version IS NULL THEN p.starts_on ELSE prev.starts_on END)
          );
        GRANT SELECT ON hub.reminder_jobs TO fttc_app
    """)


def downgrade():
    op.execute("""
        LOCK TABLE hub.reminder_settings, hub.reminder_gate IN ACCESS EXCLUSIVE MODE;
        DROP VIEW hub.reminder_jobs, hub.reminder_status;
        DROP FUNCTION hub.lock_reminder_session(bytea), hub.reminder_now();
        REVOKE ALL ON hub.reminder_settings, hub.reminder_gate FROM fttc_app;
    """)
    if not op.get_bind().exec_driver_sql("""
        SELECT EXISTS (SELECT FROM hub.reminder_settings) OR EXISTS (SELECT FROM hub.catalog_participations)
    """).scalar():
        op.execute("DROP TABLE hub.reminder_settings, hub.reminder_gate")
        return
    op.execute("""
        CREATE SCHEMA saved_reminders_0022;
        ALTER TABLE hub.reminder_settings SET SCHEMA saved_reminders_0022;
        ALTER TABLE hub.reminder_gate SET SCHEMA saved_reminders_0022
    """)
