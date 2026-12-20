"""Staff identities and credentials. Keep local fixtures in a separate realm."""
from alembic import op
import sqlalchemy as sa

revision = "0023_staff_login"
down_revision = "0022_event_reminders"
branch_labels = None
depends_on = None


def _take_project(owner_provider):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION hub.take_project(pid uuid, proposal uuid, digest bytea)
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
              AND u.provider = {owner_provider};
            IF NOT FOUND THEN RETURN false; END IF;
            UPDATE hub.project_transfers SET status = 'accepted' WHERE id = proposal;
            UPDATE hub.project_applications SET status = 'promoted' WHERE id = member;
            UPDATE hub.projects SET author_id = target, contact_url = NULL,
                published = false, version = version + 1 WHERE id = pid;
            RETURN true;
        END $$
    """)


def upgrade():
    op.execute("""
        CREATE TABLE hub.credentials (
            profile_id uuid PRIMARY KEY REFERENCES hub.profiles ON DELETE CASCADE,
            login text UNIQUE NOT NULL CHECK (login ~ '^[a-z0-9][a-z0-9_.@+-]{0,127}$'),
            password_hash text NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
            issuer text, subject text,
            UNIQUE (issuer, subject),
            CHECK ((issuer IS NULL AND subject IS NULL) OR
                   (issuer IS NOT NULL AND issuer <> '' AND subject IS NOT NULL AND subject <> '')),
            failures integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
            blocked_until timestamptz
        );
        GRANT SELECT, UPDATE (failures, blocked_until) ON hub.credentials TO fttc_app
    """)
    _take_project("(SELECT owner.provider FROM hub.profiles owner WHERE owner.id = p.author_id)")
    # Preserve custom names and every historical version referenced by a plan or result.
    op.execute("""
        UPDATE hub.tracks SET name = 'Дополнительный трек ' || right(code, 1)
        WHERE code IN ('extra_1','extra_2','extra_3') AND name = 'Тестовый трек ' || right(code, 1);
        UPDATE taxonomy.versions v SET name = t.name FROM hub.tracks t
        WHERE v.category = 'track' AND v.code = t.code AND v.version = 1 AND v.author IS NULL
          AND v.name = 'Тестовый трек ' || right(t.code, 1) AND t.code IN ('extra_1','extra_2','extra_3')
          AND NOT EXISTS (SELECT FROM taxonomy.plan_values WHERE category = 'track' AND code = v.code)
          AND NOT EXISTS (SELECT FROM taxonomy.achievement_values WHERE category = 'track' AND code = v.code)
          AND NOT EXISTS (SELECT FROM taxonomy.versions WHERE category = 'track' AND code = v.code AND version > 1);
        INSERT INTO taxonomy.versions (category, code, version, name)
        SELECT 'track', t.code, 2, t.name FROM hub.tracks t JOIN taxonomy.latest v ON v.code = t.code
        WHERE v.category = 'track' AND v.version = 1 AND v.author IS NULL
          AND v.name = 'Тестовый трек ' || right(t.code, 1) AND t.code IN ('extra_1','extra_2','extra_3')
    """)


def downgrade():
    op.execute("LOCK TABLE hub.credentials IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM hub.credentials)")):
        raise RuntimeError("Сначала сохраните и перенесите учётные записи сотрудников")
    _take_project("'local-synthetic'")
    op.drop_table("credentials", schema="hub")
    # Labels are data. Leave them intact, including any references made since upgrade.
