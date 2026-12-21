"""Project collaboration, opt-in discovery and private notifications."""
from alembic import op
import sqlalchemy as sa

revision = "0017_project_applications"
down_revision = "0016_plan_drafts"
branch_labels = None
depends_on = None

TABLES = ("project_specs", "project_applications", "project_transfers", "colleague_profiles",
          "shared_achievements", "notifications")


def create_tables():
    op.execute("""
        CREATE TABLE hub.project_specs (
            project_id uuid PRIMARY KEY REFERENCES hub.projects ON DELETE CASCADE,
            goal text, roles text, deadline date, track text REFERENCES hub.tracks,
            archived boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE TABLE hub.project_applications (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            position bigint GENERATED ALWAYS AS IDENTITY,
            project_id uuid NOT NULL REFERENCES hub.projects,
            applicant_id uuid NOT NULL REFERENCES hub.profiles,
            kind text NOT NULL DEFAULT 'application' CHECK (kind IN ('application','invitation')),
            request_id uuid UNIQUE,
            CHECK ((kind = 'invitation') = (request_id IS NOT NULL)),
            message text CHECK (length(message) BETWEEN 1 AND 1000),
            status text NOT NULL DEFAULT 'pending' CHECK (status IN
                ('pending','accepted','rejected','withdrawn','closed','left','removed','promoted'))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX project_active_application ON hub.project_applications
            (project_id, applicant_id) WHERE status IN ('pending','accepted')
    """)
    op.execute("""
        CREATE INDEX project_application_history ON hub.project_applications
            (project_id, applicant_id, position DESC)
    """)
    op.execute("""
        CREATE TABLE hub.project_transfers (
            id uuid PRIMARY KEY,
            project_id uuid NOT NULL REFERENCES hub.projects ON DELETE CASCADE,
            author_id uuid NOT NULL REFERENCES hub.profiles,
            membership_id uuid NOT NULL REFERENCES hub.project_applications ON DELETE CASCADE,
            version bigint NOT NULL,
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','accepted','rejected','closed'))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX project_open_transfer ON hub.project_transfers (project_id)
        WHERE status = 'pending'
    """)
    op.execute("""
        CREATE TABLE hub.colleague_profiles (
            id uuid PRIMARY KEY REFERENCES hub.profiles,
            visible boolean NOT NULL DEFAULT false,
            version bigint NOT NULL DEFAULT 1,
            skills text[] NOT NULL DEFAULT '{}'
        )
    """)
    op.execute("""
        CREATE TABLE hub.shared_achievements (
            owner_id uuid NOT NULL REFERENCES hub.colleague_profiles,
            id uuid NOT NULL, version integer NOT NULL, skills text[] NOT NULL,
            PRIMARY KEY (owner_id, id),
            FOREIGN KEY (owner_id, id, version) REFERENCES hub.manual_achievements ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE hub.notifications (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            recipient_id uuid NOT NULL REFERENCES hub.profiles,
            event_id uuid NOT NULL, kind text NOT NULL,
            project_id uuid NOT NULL REFERENCES hub.projects ON DELETE CASCADE,
            for_owner boolean NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            seen boolean NOT NULL DEFAULT false,
            UNIQUE (recipient_id, event_id, kind)
        )
    """)
    op.execute("CREATE INDEX notification_recipient ON hub.notifications (recipient_id, created_at DESC)")


def upgrade():
    op.execute("LOCK TABLE hub.projects IN SHARE ROW EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT to_regclass('projects_saved_0017.project_applications')")):
        if op.get_bind().scalar(sa.text("SELECT to_regclass('projects_saved_0017.project_specs')")):
            for table in TABLES:
                op.execute(f"ALTER TABLE projects_saved_0017.{table} SET SCHEMA hub")
        else:
            # An earlier local patch saved only applications on downgrade to 0016.
            create_tables()
            op.execute("""
                INSERT INTO hub.project_applications (id, position, project_id, applicant_id, message, status)
                OVERRIDING SYSTEM VALUE
                SELECT id, position, project_id, applicant_id, message, status
                FROM projects_saved_0017.project_applications
            """)
            op.execute("""
                SELECT setval(pg_get_serial_sequence('hub.project_applications','position'), max(position))
                FROM hub.project_applications
            """)
            op.execute("DROP TABLE projects_saved_0017.project_applications")
        op.execute("""
            UPDATE hub.projects p SET published = false, version = version + 1
            FROM hub.project_specs s WHERE p.id = s.project_id AND s.archived AND p.published
        """)
        op.execute("""
            UPDATE hub.project_applications a SET status = 'closed'
            FROM hub.projects p JOIN projects_saved_0017.versions v ON v.id = p.id
            WHERE a.project_id = p.id AND a.status = 'pending'
              AND (NOT p.published OR p.version <> v.version)
        """)
        op.execute("""
            UPDATE hub.project_transfers t SET status = 'closed' FROM hub.projects p
            WHERE t.project_id = p.id AND t.status = 'pending'
              AND (NOT p.published OR p.version <> t.version OR p.author_id <> t.author_id)
        """)
        op.execute("DROP TABLE projects_saved_0017.versions")
        op.execute("DROP SCHEMA projects_saved_0017")
    else:
        create_tables()
    grants = {
        "project_specs": "INSERT, UPDATE (goal, roles, deadline, track, archived)",
        "project_applications": "INSERT (project_id, applicant_id, message, kind, request_id), UPDATE (status)",
        "project_transfers": "INSERT (id, project_id, author_id, membership_id, version), UPDATE (status)",
        "colleague_profiles": "INSERT, UPDATE (version, visible, skills)",
        "shared_achievements": "INSERT, DELETE",
        "notifications": "INSERT (recipient_id, event_id, kind, project_id, for_owner), UPDATE (seen)",
    }
    for table, rights in grants.items():
        op.execute(f"GRANT SELECT, {rights} ON hub.{table} TO fttc_app")
    op.execute("""
        CREATE VIEW hub.project_members AS
        SELECT project_id, applicant_id AS member_id FROM hub.project_applications
        WHERE status = 'accepted'
    """)
    op.execute("GRANT SELECT ON hub.project_members TO fttc_app")
    op.execute("""
        CREATE FUNCTION hub.close_project_applications() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT NEW.published THEN
                UPDATE hub.project_applications SET status = 'closed'
                WHERE project_id = NEW.id AND status = 'pending';
            END IF;
            UPDATE hub.project_transfers SET status = 'closed'
            WHERE project_id = NEW.id AND status = 'pending';
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER close_project_applications AFTER UPDATE OF published, version ON hub.projects
        FOR EACH ROW WHEN (OLD.published AND (NOT NEW.published OR OLD.version <> NEW.version))
        EXECUTE FUNCTION hub.close_project_applications()
    """)
    # No general UPDATE(author_id) grant. Only the exact recipient can consume
    # a live proposal, and no caller can supply the new owner or contact.
    op.execute("""
        CREATE FUNCTION hub.take_project(pid uuid, proposal uuid, digest bytea)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE target uuid; member uuid;
        BEGIN
            PERFORM 1 FROM hub.projects WHERE id = pid FOR UPDATE;
            SELECT u.id, a.id INTO target, member
            FROM hub.projects p JOIN hub.project_transfers t ON t.project_id = p.id
            JOIN hub.project_applications a ON a.id = t.membership_id AND a.project_id = p.id
            JOIN hub.profiles u ON u.id = a.applicant_id
            JOIN hub.sessions s ON s.profile_id = u.id
            WHERE p.id = pid AND p.published AND t.id = proposal AND p.version = t.version
              AND p.author_id = t.author_id AND u.id <> p.author_id AND a.status = 'accepted'
              AND t.status = 'pending' AND u.active AND 'teacher' = ANY(u.roles)
              AND s.token_hash = digest AND s.expires_at > clock_timestamp()
              AND u.provider = 'local-synthetic';
            IF NOT FOUND THEN RETURN false; END IF;
            UPDATE hub.project_transfers SET status = 'accepted' WHERE id = proposal;
            UPDATE hub.project_applications SET status = 'promoted' WHERE id = member;
            UPDATE hub.projects SET author_id = target, contact_url = NULL,
                published = false, version = version + 1 WHERE id = pid;
            RETURN true;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION hub.take_project(uuid,uuid,bytea) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION hub.take_project(uuid,uuid,bytea) TO fttc_app")


def downgrade():
    op.execute("LOCK TABLE hub.projects, " + ", ".join("hub." + t for t in TABLES) + " IN ACCESS EXCLUSIVE MODE")
    op.execute("DROP FUNCTION hub.take_project(uuid,uuid,bytea)")
    op.execute("DROP TRIGGER close_project_applications ON hub.projects")
    op.execute("DROP FUNCTION hub.close_project_applications()")
    op.execute("DROP VIEW hub.project_members")
    if any(op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT FROM hub.{t})")) for t in TABLES):
        op.execute("CREATE SCHEMA projects_saved_0017")
        op.execute("""
            CREATE TABLE projects_saved_0017.versions AS
            SELECT id, version FROM hub.projects WHERE id IN (
                SELECT project_id FROM hub.project_applications WHERE status = 'pending'
            )
        """)
        for table in TABLES:
            op.execute(f"REVOKE ALL ON hub.{table} FROM fttc_app")
            op.execute(f"ALTER TABLE hub.{table} SET SCHEMA projects_saved_0017")
    else:
        for table in reversed(TABLES):
            op.execute(f"DROP TABLE hub.{table}")
