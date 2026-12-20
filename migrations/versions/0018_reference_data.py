"""Pin annual and portfolio labels independently of subsequent edits."""
from alembic import op
import sqlalchemy as sa

revision = "0018_reference_data"
down_revision = "0017_project_applications"
branch_labels = None
depends_on = None

TABLES = ("editors", "versions", "plan_values", "achievement_values")


def upgrade():
    conn = op.get_bind()
    op.execute("LOCK TABLE hub.plans, hub.manual_achievements IN ACCESS EXCLUSIVE MODE")
    op.execute("CREATE SCHEMA taxonomy")
    op.execute("""
        CREATE TABLE taxonomy.editors (
            profile_id uuid PRIMARY KEY REFERENCES hub.profiles ON DELETE CASCADE
        );
        CREATE TABLE taxonomy.versions (
            category text NOT NULL CHECK (category IN ('track','kind','year')),
            code text NOT NULL,
            version integer NOT NULL CHECK (version > 0),
            name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
            active boolean NOT NULL DEFAULT true,
            starts_on date, ends_on date,
            author uuid REFERENCES hub.profiles,
            effective_on date NOT NULL DEFAULT CURRENT_DATE,
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (category, code, version),
            CHECK ((starts_on IS NULL) = (ends_on IS NULL)),
            CHECK (starts_on IS NULL OR (category = 'year' AND starts_on <= ends_on)),
            CHECK (category <> 'track' OR code <> 'learning' OR active)
        );
        CREATE VIEW taxonomy.latest AS
            SELECT DISTINCT ON (category, code) * FROM taxonomy.versions
            ORDER BY category, code, version DESC;
        CREATE TABLE taxonomy.plan_values (
            plan_id uuid REFERENCES hub.plans ON DELETE CASCADE,
            category text NOT NULL, code text NOT NULL, version integer NOT NULL,
            PRIMARY KEY (plan_id, category, code),
            FOREIGN KEY (category, code, version) REFERENCES taxonomy.versions
        );
        CREATE TABLE taxonomy.achievement_values (
            owner_id uuid, id uuid, revision integer,
            category text NOT NULL, code text NOT NULL, version integer NOT NULL,
            PRIMARY KEY (owner_id, id, revision, category),
            FOREIGN KEY (owner_id, id, revision) REFERENCES hub.manual_achievements ON DELETE CASCADE,
            FOREIGN KEY (category, code, version) REFERENCES taxonomy.versions
        )
    """)
    if conn.scalar(sa.text("SELECT to_regnamespace('taxonomy_saved_0018') IS NOT NULL")):
        for table in TABLES:
            op.execute(f"INSERT INTO taxonomy.{table} SELECT * FROM taxonomy_saved_0018.{table}")
            op.execute(f"DROP TABLE taxonomy_saved_0018.{table}")
        op.execute("DROP SCHEMA taxonomy_saved_0018")

    op.execute("""
        INSERT INTO taxonomy.versions (category, code, version, name)
        SELECT 'track', code, 1, name FROM hub.tracks ON CONFLICT DO NOTHING
    """)
    # Frozen copy of the original achievement_types.json for reproducible upgrades.
    kinds = {
        "publication": "Публикация",
        "mentoring": "Наставничество",
        "methodology": "Методическая работа",
        "training": "Повышение квалификации",
        "event": "Участие в мероприятии",
        "project": "Проект",
        "grant": "Грант",
        "award": "Награда"
    }
    conn.execute(sa.text("""
        INSERT INTO taxonomy.versions (category, code, version, name)
        VALUES ('kind', :code, 1, :name) ON CONFLICT DO NOTHING
    """), [dict(code=k, name=v) for k, v in kinds.items()])
    op.execute("""
        INSERT INTO taxonomy.versions (category, code, version, name)
        SELECT DISTINCT 'year', start_year::text, 1, start_year || '/' || (start_year + 1)
        FROM hub.plans WHERE start_year IS NOT NULL ON CONFLICT DO NOTHING;
        INSERT INTO taxonomy.plan_values
        SELECT p.id, v.category, v.code, 1 FROM hub.plans p JOIN taxonomy.versions v
          ON v.version = 1 AND (v.category = 'track' OR (v.category = 'year' AND v.code = p.start_year::text))
        ON CONFLICT DO NOTHING;
        INSERT INTO taxonomy.achievement_values
        SELECT owner_id, id, version, field, value, 1 FROM hub.manual_achievements a
        CROSS JOIN LATERAL (VALUES ('kind', a.kind), ('track', a.track)) AS labels(field, value)
        ON CONFLICT DO NOTHING;
        CREATE VIEW taxonomy.plan_labels AS
            SELECT p.plan_id, p.category, p.code, p.version, v.name, v.starts_on, v.ends_on, l.active
            FROM taxonomy.plan_values p JOIN taxonomy.versions v USING (category, code, version)
            JOIN taxonomy.latest l USING (category, code)
    """)
    # Bind inside the parent insert, including fixtures and concurrent ON CONFLICT writers.
    op.execute("""
        CREATE FUNCTION taxonomy.bind_plan() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF NEW.start_year IS NOT NULL THEN
                INSERT INTO taxonomy.versions (category, code, version, name)
                VALUES ('year', NEW.start_year::text, 1, NEW.start_year || '/' || (NEW.start_year + 1))
                ON CONFLICT DO NOTHING;
            END IF;
            INSERT INTO taxonomy.plan_values
            SELECT NEW.id, category, code, version FROM taxonomy.latest
            WHERE category = 'track' OR (category = 'year' AND code = NEW.start_year::text);
            RETURN NEW;
        END $$;
        CREATE TRIGGER bind_plan AFTER INSERT ON hub.plans
            FOR EACH ROW EXECUTE FUNCTION taxonomy.bind_plan();
        CREATE FUNCTION taxonomy.bind_achievement() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO taxonomy.achievement_values
            SELECT NEW.owner_id, NEW.id, NEW.version, l.category, l.code, coalesce(a.version,l.version)
            FROM taxonomy.latest l LEFT JOIN taxonomy.achievement_values a
              ON (a.owner_id, a.id, a.revision, a.category, a.code)
                 = (NEW.owner_id, NEW.id, NEW.version - 1, l.category, l.code)
            WHERE (l.category = 'track' AND l.code = NEW.track) OR (l.category = 'kind' AND l.code = NEW.kind);
            RETURN NEW;
        END $$;
        CREATE TRIGGER bind_achievement AFTER INSERT ON hub.manual_achievements
            FOR EACH ROW EXECUTE FUNCTION taxonomy.bind_achievement();
        REVOKE ALL ON ALL FUNCTIONS IN SCHEMA taxonomy FROM PUBLIC;
        GRANT USAGE ON SCHEMA taxonomy TO fttc_app;
        GRANT SELECT ON ALL TABLES IN SCHEMA taxonomy TO fttc_app;
        GRANT INSERT (category, code, version, name, active, starts_on, ends_on, author)
            ON taxonomy.versions TO fttc_app
    """)


def downgrade():
    op.execute("LOCK TABLE hub.plans, hub.manual_achievements, taxonomy.versions, taxonomy.editors IN ACCESS EXCLUSIVE MODE")
    op.execute("CREATE SCHEMA taxonomy_saved_0018")
    for table in TABLES:
        op.execute(f"CREATE TABLE taxonomy_saved_0018.{table} AS TABLE taxonomy.{table}")
    op.execute("DROP TRIGGER bind_plan ON hub.plans")
    op.execute("DROP TRIGGER bind_achievement ON hub.manual_achievements")
    op.execute("DROP SCHEMA taxonomy CASCADE")
