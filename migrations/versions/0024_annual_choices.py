"""Configurable tracks, academic-year directories and personal planning notes."""
from alembic import op
import sqlalchemy as sa

revision = "0024_annual_choices"
down_revision = "0023_staff_login"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE taxonomy.versions
            DROP CONSTRAINT versions_category_check,
            ADD CONSTRAINT versions_category_check CHECK
                (category IN ('track','year','kind','fostering','autumn','spring','conference')),
            ADD COLUMN year integer CHECK (year BETWEEN 1000 AND 9998),
            ADD COLUMN description text NOT NULL DEFAULT '',
            ADD COLUMN staffing text NOT NULL DEFAULT '',
            ADD COLUMN capacity integer CHECK (capacity IS NULL OR
                (category='fostering' AND capacity BETWEEN 1 AND 10000)),
            ADD COLUMN section text NOT NULL DEFAULT '',
            ADD CONSTRAINT directory_period CHECK
                ((category IN ('track','year','kind')) = (year IS NULL));
        CREATE OR REPLACE VIEW taxonomy.latest AS
            SELECT DISTINCT ON (category, code) * FROM taxonomy.versions
            ORDER BY category, code, version DESC;
        GRANT INSERT (year,description,staffing,section,capacity) ON taxonomy.versions TO fttc_app;

        CREATE FUNCTION taxonomy.register_track() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO hub.tracks(code,name) VALUES (NEW.code,NEW.name);
            RETURN NEW;
        END $$;
        CREATE TRIGGER register_track AFTER INSERT ON taxonomy.versions
            FOR EACH ROW WHEN (NEW.category='track' AND NEW.version=1)
            EXECUTE FUNCTION taxonomy.register_track();
        CREATE FUNCTION taxonomy.pin_new_track() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO taxonomy.plan_values(plan_id,category,code,version)
            SELECT NEW.plan_id, category, code, version FROM taxonomy.latest
            WHERE category='track' AND code=NEW.code ON CONFLICT DO NOTHING;
            RETURN NEW;
        END $$;
        CREATE TRIGGER pin_new_track AFTER INSERT ON hub.plan_tracks
            FOR EACH ROW EXECUTE FUNCTION taxonomy.pin_new_track();
        REVOKE ALL ON FUNCTION taxonomy.register_track(), taxonomy.pin_new_track() FROM PUBLIC;

        CREATE TABLE taxonomy.annual_details (
            plan_id uuid REFERENCES hub.plans ON DELETE CASCADE,
            version integer NOT NULL CHECK(version > 0),
            author uuid NOT NULL REFERENCES hub.profiles,
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            data jsonb NOT NULL CHECK(jsonb_typeof(data) = 'object'),
            PRIMARY KEY(plan_id,version)
        );
        GRANT SELECT, INSERT(plan_id,version,author,data) ON taxonomy.annual_details TO fttc_app;

        CREATE TABLE taxonomy.task_decisions (
            plan_id uuid NOT NULL REFERENCES hub.plans ON DELETE CASCADE,
            category text NOT NULL DEFAULT 'fostering' CHECK (category='fostering'),
            code text NOT NULL,
            task_version integer NOT NULL,
            revision integer NOT NULL CHECK (revision > 0),
            status text NOT NULL CHECK (status IN ('pending','approved','declined','withdrawn','removed')),
            actor_id uuid NOT NULL REFERENCES hub.profiles,
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (plan_id,code,revision),
            FOREIGN KEY (category,code,task_version) REFERENCES taxonomy.versions
        );
        CREATE INDEX task_by_code ON taxonomy.task_decisions(code,plan_id,revision DESC);
        CREATE VIEW taxonomy.current_decisions AS
            SELECT DISTINCT ON (code,plan_id) * FROM taxonomy.task_decisions
            ORDER BY code,plan_id,revision DESC;
        CREATE VIEW taxonomy.task_places AS
            SELECT code, count(*) AS occupied FROM taxonomy.current_decisions
            WHERE status='approved' GROUP BY code;
        GRANT SELECT ON taxonomy.task_decisions, taxonomy.current_decisions, taxonomy.task_places TO fttc_app;
        GRANT INSERT(plan_id,code,task_version,revision,status,actor_id)
            ON taxonomy.task_decisions TO fttc_app
    """)


def downgrade():
    op.execute("LOCK TABLE taxonomy.versions, taxonomy.annual_details, taxonomy.task_decisions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS(SELECT FROM taxonomy.annual_details)
            OR EXISTS(SELECT FROM taxonomy.task_decisions)
            OR EXISTS(SELECT FROM taxonomy.versions WHERE year IS NOT NULL
                OR (category='track' AND code NOT IN ('learning','extra_1','extra_2','extra_3')))
    """)):
        raise RuntimeError("Сохраните годовые справочники и сведения ИПР перед откатом")
    op.execute("""
        DROP VIEW taxonomy.task_places, taxonomy.current_decisions;
        DROP TABLE taxonomy.task_decisions, taxonomy.annual_details;
        DROP TRIGGER pin_new_track ON hub.plan_tracks;
        DROP TRIGGER register_track ON taxonomy.versions;
        DROP FUNCTION taxonomy.pin_new_track(), taxonomy.register_track();
        DROP VIEW taxonomy.plan_labels;
        DROP VIEW taxonomy.latest;
        ALTER TABLE taxonomy.versions DROP CONSTRAINT versions_category_check,
            DROP COLUMN year, DROP COLUMN capacity, DROP COLUMN description, DROP COLUMN staffing, DROP COLUMN section,
            ADD CONSTRAINT versions_category_check CHECK (category IN ('track','kind','year'));
        CREATE VIEW taxonomy.latest AS SELECT DISTINCT ON (category, code) * FROM taxonomy.versions
            ORDER BY category, code, version DESC;
        CREATE VIEW taxonomy.plan_labels AS
            SELECT p.plan_id, p.category, p.code, p.version, v.name, v.starts_on, v.ends_on, l.active
            FROM taxonomy.plan_values p JOIN taxonomy.versions v USING (category, code, version)
            JOIN taxonomy.latest l USING (category, code);
        GRANT SELECT ON taxonomy.latest, taxonomy.plan_labels TO fttc_app
    """)
