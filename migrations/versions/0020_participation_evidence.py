"""Independent, versioned attendance evidence and a single annual contribution."""
from alembic import op

revision = "0020_participation_evidence"
down_revision = "0019_track_suggestions"
branch_labels = None
depends_on = None


def activities(enabled):
    source = "hub.participation_state p"
    result = "CASE WHEN p.marked THEN 'отмечено преподавателем' END"
    if enabled:
        # Preserve every plan and every mark. Credit just one active plan row for
        # an edition, preferring an actual confirmation, even across two years.
        source = """(
            SELECT p.*,
                row_number() OVER (PARTITION BY p.owner_id, e.edition_id IS NULL, coalesce(e.edition_id, p.id)
                    ORDER BY (e.state = 'confirmed') DESC NULLS LAST, p.marked DESC, p.id) AS priority,
                e.state = 'confirmed' AS verified
            FROM hub.participation_state p
            LEFT JOIN evidence.current e ON e.participation_id = p.id
            WHERE p.active
        ) p"""
        result = """CASE WHEN p.priority = 1 THEN
            CASE WHEN p.verified THEN 'подтверждено независимо'
                 WHEN p.marked THEN 'отмечено преподавателем' END END"""
    op.execute(f"""
        CREATE OR REPLACE VIEW hub.annual_activities WITH (security_invoker = true) AS
        SELECT a.id, a.plan_id, a.track, a.kind, a.title, a.due_date, a.result,
               'manual'::text AS source, a.result IS NOT NULL AS marked,
               NULL::uuid AS card_id, NULL::bigint AS version, a.description
        FROM hub.plan_activities a
        UNION ALL
        SELECT p.id, p.plan_id, p.track, p.kind, p.title, p.due_date, {result},
               'catalog', ({result}) IS NOT NULL, p.card_id, p.version, NULL::text AS description
        FROM {source} WHERE p.active
    """)


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT to_regnamespace('saved_evidence_0020')").scalar():
        op.execute("ALTER SCHEMA saved_evidence_0020 RENAME TO evidence")
    else:
        create_schema()
    op.execute("GRANT USAGE ON SCHEMA evidence TO fttc_app")
    op.execute("GRANT SELECT ON evidence.current, evidence.history, evidence.grants TO fttc_app")
    op.execute("GRANT SELECT, INSERT ON evidence.reviews, evidence.results, evidence.links TO fttc_app")
    activities(True)


def create_schema():
    op.execute("CREATE SCHEMA evidence")
    op.execute("""
        CREATE TABLE evidence.sources (
            id uuid PRIMARY KEY, owner_id uuid NOT NULL, participation_id uuid NOT NULL UNIQUE,
            FOREIGN KEY (participation_id, owner_id) REFERENCES hub.catalog_participations(id,owner_id),
            UNIQUE (id, owner_id)
        );
        CREATE TABLE evidence.results (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(), owner_id uuid NOT NULL REFERENCES hub.profiles,
            edition_id uuid NOT NULL, role text NOT NULL,
            UNIQUE (owner_id, edition_id, role), UNIQUE (owner_id, edition_id),
            UNIQUE (id, owner_id)
        );
        CREATE TABLE evidence.links (
            result_id uuid NOT NULL, owner_id uuid NOT NULL, manual_id uuid NOT NULL,
            manual_version integer NOT NULL, PRIMARY KEY (result_id,manual_version), UNIQUE (owner_id,manual_id,manual_version),
            FOREIGN KEY (result_id,owner_id) REFERENCES evidence.results(id,owner_id),
            FOREIGN KEY (owner_id,manual_id,manual_version) REFERENCES hub.manual_achievements
        );
        CREATE TABLE evidence.history (
            basis_id uuid NOT NULL, owner_id uuid NOT NULL, version bigint NOT NULL CHECK (version > 0),
            edition_id uuid, role text, manual_id uuid, manual_version integer,
            state text NOT NULL CHECK (state IN ('confirmed','review','missing','refused','revoked')),
            disputed boolean NOT NULL, field text, result_id uuid, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (basis_id, version),
            FOREIGN KEY (basis_id,owner_id) REFERENCES evidence.sources(id,owner_id),
            FOREIGN KEY (result_id,owner_id) REFERENCES evidence.results(id,owner_id),
            FOREIGN KEY (owner_id,manual_id,manual_version) REFERENCES hub.manual_achievements,
            CHECK ((manual_id IS NULL) = (manual_version IS NULL)),
            CHECK (state <> 'confirmed' OR result_id IS NOT NULL)
        );
        CREATE TABLE evidence.deliveries (
            id uuid PRIMARY KEY, basis_id uuid NOT NULL, version bigint NOT NULL,
            payload jsonb NOT NULL, outcome text NOT NULL, received_at timestamptz DEFAULT clock_timestamp()
        );
        CREATE INDEX ON evidence.deliveries (basis_id, version);
        CREATE TABLE evidence.grants (
            basis_id uuid NOT NULL, version bigint NOT NULL, reviewer uuid NOT NULL REFERENCES hub.profiles,
            PRIMARY KEY (basis_id,version,reviewer),
            FOREIGN KEY (basis_id,version) REFERENCES evidence.history
        );
        CREATE TABLE evidence.reviews (
            basis_id uuid NOT NULL, version bigint NOT NULL, reviewer uuid NOT NULL REFERENCES hub.profiles,
            accepted boolean NOT NULL, result_id uuid REFERENCES evidence.results,
            decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (basis_id,version), FOREIGN KEY (basis_id,version) REFERENCES evidence.history,
            CHECK (accepted = (result_id IS NOT NULL))
        );
        CREATE TABLE evidence.outbox (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(), event_type text NOT NULL,
            schema_version integer NOT NULL DEFAULT 1, basis_id uuid NOT NULL, version bigint NOT NULL,
            correlation_id uuid NOT NULL, occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (basis_id, version), FOREIGN KEY (basis_id,version) REFERENCES evidence.history
        )
    """)
    op.execute("""
        CREATE VIEW evidence.current AS
        SELECT s.id, s.owner_id, s.participation_id, h.version, h.field, h.role, h.disputed,
               coalesce(h.edition_id, prior.edition_id) AS edition_id,
               coalesce(r.result_id,h.result_id,prior.result_id) AS result_id,
               h.manual_id, h.manual_version,
               CASE WHEN r.accepted THEN 'confirmed' WHEN NOT r.accepted THEN 'refused'
                    ELSE h.state END AS state
        FROM evidence.sources s
        JOIN LATERAL (SELECT * FROM evidence.history WHERE basis_id=s.id
                      ORDER BY version DESC LIMIT 1) h ON true
        LEFT JOIN evidence.reviews r ON (r.basis_id,r.version)=(s.id,h.version)
        LEFT JOIN LATERAL (
            SELECT v.edition_id, coalesce(d.result_id,v.result_id) AS result_id
            FROM evidence.history v LEFT JOIN evidence.reviews d USING (basis_id,version)
            WHERE v.basis_id=s.id AND coalesce(d.result_id,v.result_id) IS NOT NULL
            ORDER BY version DESC LIMIT 1
        ) prior ON true
    """)


def downgrade():
    activities(False)
    op.execute("LOCK TABLE evidence.sources, evidence.history, evidence.reviews, evidence.results, "
               "evidence.deliveries, evidence.links, evidence.grants, evidence.outbox IN ACCESS EXCLUSIVE MODE")
    op.execute("REVOKE ALL ON SCHEMA evidence FROM fttc_app")
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA evidence FROM fttc_app")
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM evidence.sources)").scalar():
        op.execute("ALTER SCHEMA evidence RENAME TO saved_evidence_0020")
    else:
        op.execute("DROP SCHEMA evidence CASCADE")
