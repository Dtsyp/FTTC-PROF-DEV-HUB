import subprocess
import sys
import time
import unittest

from psycopg.errors import InsufficientPrivilege
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from app.achievements import KINDS
from app.database import database_url


def alembic(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "alembic", *args], check=True)


class MigrationTest(unittest.TestCase):
    def test_empty_database_repeat_upgrade_and_privileges(self):
        migrator = create_engine(database_url("fttc_migrator"))
        app = create_engine(database_url("fttc_app"))
        self.addCleanup(migrator.dispose)
        self.addCleanup(app.dispose)
        with migrator.connect() as conn:
            database, role, major = conn.execute(text(
                "SELECT current_database(), current_user, "
                "current_setting('server_version_num')::int / 10000"
            )).one()
            self.assertEqual((database, role, major), ("fttc_test", "fttc_migrator", 17))
            self.assertIsNone(conn.scalar(text("SELECT to_regnamespace('hub')")))
            self.assertIsNone(conn.scalar(text("SELECT to_regclass('public.alembic_version')")))

        # A new install reaches head directly. Recreate the predecessor from #27
        # to exercise the upgrade with a pre-existing module table and data.
        alembic("upgrade", "head")
        alembic("current", "--check-heads")
        alembic("downgrade", "0001_hub")
        with migrator.begin() as conn:
            conn.execute(text("CREATE TABLE hub.migration_probe (value text PRIMARY KEY)"))
            conn.execute(text("GRANT INSERT, SELECT ON hub.migration_probe TO fttc_app"))

        with app.begin() as conn:
            identity = conn.execute(text("SELECT current_database(), current_user")).one()
            self.assertEqual(identity, ("fttc_test", "fttc_app"))
            conn.execute(
                text("INSERT INTO hub.migration_probe VALUES (:value)"),
                {"value": "synthetic-check-27"},
            )

        alembic("upgrade", "0002_sessions")
        with migrator.begin() as conn:
            profile = conn.scalar(text("""
                INSERT INTO hub.profiles (provider, subject, display_name, roles)
                VALUES ('local-synthetic', 'migration-probe', 'SYN-31', '{teacher}') RETURNING id
            """))
        with app.begin() as conn:
            conn.execute(text("""
                INSERT INTO hub.sessions VALUES (:digest, :id, now() + interval '1 hour')
            """), {"digest": bytes(32), "id": profile})

        alembic("upgrade", "0003_object_access")
        with migrator.begin() as conn:
            card = conn.scalar(text("""
                INSERT INTO hub.catalog_cards (title) VALUES ('SYN-LEGACY-CARD') RETURNING id
            """))
            conn.execute(text("INSERT INTO hub.catalog_editors VALUES (:profile)"), {"profile": profile})
            old_projects = conn.execute(text("""
                INSERT INTO hub.projects (author_id, title, published)
                VALUES (:id, repeat('Я', 301), true), (:id, 'SYN-DRAFT', false)
                RETURNING id, author_id, title, published
            """), {"id": profile}).all()
            originals = conn.execute(text("""
                INSERT INTO hub.plans (owner_id, goal) VALUES (:id, 'SYN-FIRST'), (:id, 'SYN-SECOND')
                RETURNING id, owner_id, goal
            """), {"id": profile}).all()

        alembic("upgrade", "head")
        alembic("current", "--check-heads")
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT p.id FROM hub.profiles p JOIN hub.sessions s ON s.profile_id = p.id
                WHERE s.token_hash = :digest AND p.subject = 'migration-probe'
            """), {"digest": bytes(32)}), profile)
            self.assertEqual(conn.execute(text("""
                SELECT title, catalog_kind, starts_on, ends_on, source_url, published, version
                FROM hub.catalog_cards WHERE id = :id
            """), {"id": card}).one(), ("SYN-LEGACY-CARD", None, None, None, None, False, 1))
            self.assertEqual(conn.scalar(text("SELECT profile_id FROM hub.catalog_editors")), profile)
            self.assertCountEqual(conn.execute(text("""
                SELECT id, owner_id, goal FROM hub.plans WHERE start_year IS NULL
            """)).all(), originals)
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.tracks")), 4)
            self.assertCountEqual(conn.execute(text("""
                SELECT id, author_id, title, published FROM hub.projects
                WHERE version = 1 AND description IS NULL AND contact_url IS NULL
            """)).all(), old_projects)
            self.assertTrue(conn.scalar(text("""
                SELECT has_column_privilege('hub.projects', 'published', 'UPDATE')
            """)))
            values = conn.scalars(text("SELECT value FROM hub.migration_probe")).all()
            self.assertEqual(values, ["synthetic-check-27"])
            privileges = conn.execute(text("""
                SELECT has_database_privilege(current_database(), 'CREATE'),
                       has_database_privilege(current_database(), 'TEMP'),
                       has_schema_privilege('hub', 'CREATE'),
                       has_schema_privilege('public', 'CREATE')
            """)).one()
            self.assertEqual(tuple(privileges), (False, False, False, False))

        with app.begin() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.catalog_revisions")), 0)
            conn.execute(text("""
                INSERT INTO hub.catalog_revisions
                    (card_id, version, action, actor_id, edited_by, state, title, card_type, tracks)
                VALUES (:card, 1, 'edit', :author, :author, 'unknown', 'SYN-LEGACY-CARD', NULL, '{learning}')
            """), {"card": card, "author": profile})
            conn.execute(text("""
                INSERT INTO hub.catalog_decisions VALUES (:card, 1, '{"rule":"v1"}')
            """), {"card": card})
            conn.execute(text("""
                INSERT INTO hub.registration_deadlines VALUES (:id, 1, '2030-03-05')
            """), {"id": card})
            conn.execute(text("""
                INSERT INTO hub.catalog_logistics VALUES (:card, 1, 'SYN-54', 'Онлайн')
            """), {"card": card})
            conn.execute(text("""
                INSERT INTO hub.reminder_settings VALUES (:profile, false, now())
            """), {"profile": profile})
            event = conn.scalar(text("""
                INSERT INTO hub.notification_events (recipient_id, kind, object_id, version)
                VALUES (:profile, 'catalog_both', :card, 1) RETURNING id
            """), {"profile": profile, "card": card})
            notice = conn.scalar(text("""
                INSERT INTO hub.notifications (recipient_id, kind, event_id, for_owner)
                VALUES (:profile, 'catalog_both', :event, false) RETURNING id
            """), {"profile": profile, "event": event})
            conn.execute(text("UPDATE hub.notifications SET seen = true WHERE id = :id"), {"id": notice})
            run = conn.scalar(text("""
                INSERT INTO hub.recommendation_runs (plan_id, fingerprint, evidence)
                VALUES (:id, 'legacy-test', '{"rule":"v1"}') RETURNING id
            """), {"id": originals[0].id})
        alembic("downgrade", "0012_manual_achievements")
        with app.connect() as conn:
            self.assertFalse(conn.scalar(text("""
                SELECT has_schema_privilege('saved_inbox_0021', 'USAGE')
                    OR has_schema_privilege('saved_reminders_0022', 'USAGE')
                    OR has_table_privilege('hub.catalog_decisions_saved_0019', 'SELECT')
                    OR has_table_privilege('hub.catalog_saved_0013', 'SELECT')
                    OR has_table_privilege('hub.registration_deadlines_saved_0014', 'SELECT')
                    OR has_any_column_privilege('hub.recommendation_runs_saved_0014', 'INSERT')
                    OR has_table_privilege('hub.recommendation_runs_saved_0014', 'SELECT')
                    OR has_any_column_privilege('hub.catalog_saved_0013', 'INSERT')
            """)))
        alembic("upgrade", "head")
        with migrator.begin() as conn:
            self.assertFalse(conn.execute(text(
                "SELECT enabled FROM hub.reminder_settings WHERE owner_id = :id"
            ), {"id": profile}).scalar_one())
            self.assertEqual(conn.execute(text("""
                SELECT card_id, version, edited_by, state, tracks FROM hub.catalog_revisions
            """)).one(), (card, 1, profile, 'unknown', ['learning']))
            self.assertEqual(conn.execute(text("""
                SELECT e.id, n.seen, l.venue, l.event_format FROM hub.notification_events e
                JOIN hub.notifications n ON n.event_id = e.id
                JOIN hub.catalog_logistics l ON (l.card_id, l.version) = (e.object_id, e.version)
                WHERE n.id = :id
            """), {"id": notice}).one(), (event, True, 'SYN-54', 'Онлайн'))
            conn.execute(text("DELETE FROM hub.notifications WHERE id = :id"), {"id": notice})
            conn.execute(text("DELETE FROM hub.notification_events WHERE id = :id"), {"id": event})
            self.assertEqual(conn.scalar(text("SELECT decision FROM hub.catalog_decisions")), {"rule": "v1"})
            self.assertEqual(conn.scalar(text("SELECT registration_until::text FROM hub.registration_deadlines")),
                             "2030-03-05")
            self.assertEqual(conn.scalar(text("SELECT evidence FROM hub.recommendation_runs WHERE id = :id"),
                                         {"id": run}), {"rule": "v1"})
            conn.execute(text("DELETE FROM hub.recommendation_runs WHERE id = :id"), {"id": run})
            conn.execute(text("DELETE FROM hub.catalog_revisions WHERE card_id = :id"), {"id": card})

        for statement in (
            "UPDATE hub.catalog_decisions SET decision = '{}'",
            "DELETE FROM hub.achievement_decisions",
            "DELETE FROM hub.registration_deadlines",
            "UPDATE hub.recommendation_runs SET evidence = '{}'",
            "DELETE FROM hub.recommendation_runs",
            "UPDATE hub.catalog_revisions SET title = title",
            "DELETE FROM hub.catalog_revisions",
            "ALTER TABLE hub.migration_probe ADD COLUMN forbidden integer",
            "DELETE FROM public.alembic_version",
            "UPDATE hub.reminder_gate SET server_start = now()",
            "DELETE FROM hub.reminder_gate",
            "UPDATE hub.profiles SET active = false",
            "DELETE FROM hub.profiles",
            "INSERT INTO hub.profiles DEFAULT VALUES",
            "UPDATE hub.sessions SET expires_at = now()",
            "UPDATE hub.plans SET owner_id = owner_id",
            "UPDATE hub.plans SET start_year = NULL",
            "DELETE FROM hub.tracks",
            "UPDATE hub.plan_activities SET plan_id = plan_id",
            "DELETE FROM hub.plan_activities",
            "UPDATE hub.catalog_participations SET title = title",
            "DELETE FROM hub.catalog_participations",
            "UPDATE hub.participation_marks SET marked = true",
            "DELETE FROM hub.participation_marks",
            "UPDATE hub.planning_changes SET track = track",
            "DELETE FROM hub.planning_changes",
            "INSERT INTO hub.planning_changes (changed_at) VALUES (now())",
            "INSERT INTO hub.participation_marks (changed_at) VALUES (now())",
            "UPDATE hub.manual_achievements SET role = role",
            "DELETE FROM hub.manual_achievements",
            "INSERT INTO hub.manual_achievements (origin) VALUES ('manual')",
            "UPDATE hub.catalog_favorites SET card_id = card_id",
            "UPDATE hub.catalog_cards SET id = id",
            "INSERT INTO hub.catalog_cards (id, title) VALUES (gen_random_uuid(), 'SYN')",
            "INSERT INTO hub.catalog_cards (published, title) VALUES (true, 'SYN')",
            "INSERT INTO hub.catalog_cards (title, version) VALUES ('SYN', 42)",
            "DELETE FROM hub.catalog_cards",
            "DELETE FROM hub.catalog_editors",
            "UPDATE hub.projects SET id = id",
            "UPDATE hub.projects SET author_id = author_id",
            "DELETE FROM hub.projects",
            "INSERT INTO hub.projects (published) VALUES (true)",
            "INSERT INTO hub.projects (version) VALUES (42)",
            "INSERT INTO hub.projects (id) VALUES (gen_random_uuid())",
            "UPDATE hub.supervision SET supervisor_id = employee_id",
            "INSERT INTO hub.meeting_comment_readers DEFAULT VALUES",
            "DELETE FROM hub.meeting_comment_readers",
            "UPDATE hub.meetings SET staff_comment = staff_comment",
            "DELETE FROM hub.meetings",
            "INSERT INTO hub.catalog_editors DEFAULT VALUES",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(ProgrammingError) as denied, app.begin() as conn:
                    conn.execute(text(statement))
                self.assertIsInstance(denied.exception.orig, InsufficientPrivilege)
                self.assertEqual(denied.exception.orig.sqlstate, "42501")

        # A populated #35 draft cannot be downgraded without losing its contact.
        with app.begin() as conn:
            conn.execute(text("""
                UPDATE hub.projects SET contact_url = 'https://example.invalid/contact' WHERE NOT published
            """))
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0005_pilot_catalogs"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard project data", failed.stderr)
        alembic("current", "--check-heads")
        with migrator.begin() as conn:
            conn.execute(text("DELETE FROM hub.projects WHERE author_id = :id"), {"id": profile})
        alembic("downgrade", "0005_pilot_catalogs")
        with app.connect() as conn:
            self.assertFalse(conn.scalar(text("""
                SELECT has_column_privilege('hub.projects', 'published', 'UPDATE')
                    OR has_column_privilege('hub.projects', 'title', 'UPDATE')
                    OR has_column_privilege('hub.projects', 'author_id', 'INSERT')
            """)))

        # The #33 downgrade must restore exactly the #31 permissions. Refuse to
        # discard even unpublished data written after the upgrade.
        alembic("downgrade", "0004_annual_plans")
        with app.connect() as conn:
            self.assertFalse(conn.scalar(text("""
                SELECT has_column_privilege('hub.catalog_cards', 'title', 'INSERT')
            """)))
            self.assertTrue(conn.scalar(text("""
                SELECT has_column_privilege('hub.catalog_cards', 'title', 'UPDATE')
            """)))
        alembic("upgrade", "head")
        self.check_concurrent_downgrade(app, migrator, profile)
        with app.begin() as conn:
            conn.execute(text("""
                UPDATE hub.catalog_cards SET catalog_kind = 'external' WHERE id = :id
            """), {"id": card})
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0004_annual_plans"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard catalog data", failed.stderr)
        alembic("current", "--check-heads")

        self.check_participation_upgrade(migrator, app, profile, card)
        self.check_project_applications(migrator, app, profile)
        self.check_reference_history(migrator, app, profile)

    def check_reference_history(self, migrator, app, profile):
        with migrator.begin() as conn:
            self.assertEqual(dict(conn.execute(text("""
                SELECT code, name FROM taxonomy.versions WHERE category = 'kind' AND version = 1
            """)).all()), KINDS)
            conn.execute(text("""
                INSERT INTO taxonomy.versions(category,code,version,name,author)
                VALUES ('track','learning',2,'SYN Learning',:actor)
            """), {"actor": profile})
            conn.execute(text("""
                INSERT INTO hub.plans (owner_id, start_year, goal) VALUES (:actor, 2097, 'SYN')
            """), {"actor": profile})
        snapshot = text("""
            SELECT p.id, p.start_year, t.version, t.name FROM hub.plans p
            JOIN taxonomy.plan_labels t ON p.id = t.plan_id
            WHERE t.category = 'track' AND t.code = 'learning' ORDER BY p.id
        """)
        with app.connect() as conn:
            rows = conn.execute(snapshot).all()
            self.assertTrue(any(r.start_year is None and r.name == "Learning" for r in rows))
            self.assertTrue(any(r.start_year == 2097 and r.version == 2 and r.name == "SYN Learning" for r in rows))
            self.assertFalse(conn.scalar(text("""
                SELECT has_table_privilege('taxonomy.editors','INSERT')
                    OR has_table_privilege('taxonomy.versions','UPDATE')
                    OR has_table_privilege('taxonomy.versions','DELETE')
            """)))
        alembic("downgrade", "0017_project_applications")
        with app.connect() as conn:
            self.assertFalse(conn.scalar(text("SELECT has_schema_privilege('taxonomy_saved_0018','USAGE')")))
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertEqual(conn.execute(snapshot).all(), rows)

    def check_participation_upgrade(self, migrator, app, profile, card):
        alembic("downgrade", "0006_project_board")
        with app.begin() as conn:
            params = {"owner": profile, "card": card}
            manual = conn.execute(text("""
                SELECT a.id, a.plan_id, a.title, a.due_date, a.result FROM hub.plan_activities a
                JOIN hub.plans plan ON plan.id = a.plan_id WHERE plan.owner_id = :owner
            """), params).one()
            published = conn.execute(text("""
                UPDATE hub.catalog_cards SET source_url = 'https://example.invalid/source',
                    published = true, version = version + 1 WHERE id = :card
                RETURNING id, title, source_url, version, published
            """), params).one()
        alembic("upgrade", "0007_catalog_participation")
        with app.begin() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT id, plan_id, title, due_date, result FROM hub.annual_activities
                WHERE id = :id AND source = 'manual'
            """), {"id": manual.id}).one(), manual)
            self.assertEqual(conn.execute(text("""
                SELECT id, title, source_url, version, published FROM hub.catalog_cards WHERE id = :card
            """), params).one(), published)
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.catalog_participations")), 0)
            record = conn.scalar(text("""
                INSERT INTO hub.catalog_participations (owner_id, plan_id, card_id, track, kind,
                    due_date, title, catalog_kind, card_version, source_url)
                SELECT :owner, :plan, id, 'extra_1', 'event', :due, title, catalog_kind,
                       version, source_url FROM hub.catalog_cards WHERE id = :card RETURNING id
            """), params | {"plan": manual.plan_id, "due": manual.due_date})
            conn.execute(text("""
                INSERT INTO hub.participation_marks (participation_id, version, marked) VALUES (:id, 1, true)
            """), {"id": record})
        with migrator.begin() as conn:
            legacy = conn.scalar(text("""
                INSERT INTO hub.meetings (employee_id, archived, staff_comment)
                VALUES (:id, true, 'SYN-UNDATED') RETURNING id
            """), {"id": profile})
            conn.execute(text("INSERT INTO hub.meeting_comment_readers VALUES (:reader, :meeting)"),
                         {"reader": profile, "meeting": legacy})
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertCountEqual(conn.execute(text("""
                SELECT id, source, result FROM hub.annual_activities WHERE plan_id = :plan
            """), {"plan": manual.plan_id}).all(), [(manual.id, "manual", manual.result),
                                                    (record, "catalog", "отмечено преподавателем")])
            self.assertEqual(conn.execute(text("""
                SELECT m.employee_id, m.staff_comment, m.archived, m.meeting_date, m.author_id,
                       m.plan_id, m.agreements, m.request_id, r.reader_id
                FROM hub.meetings m JOIN hub.meeting_comment_readers r ON r.meeting_id = m.id
                WHERE m.id = :meeting
            """), {"meeting": legacy}).one(), (profile, "SYN-UNDATED", True, None, None, None, None, None, profile))
        with app.begin() as conn:
            self.assertIsNone(conn.scalar(text("SELECT description FROM hub.annual_activities WHERE id = :id"),
                                          {"id": manual.id}))
            conn.execute(text("UPDATE hub.plan_activities SET description = 'SYN-DESC' WHERE id = :id"),
                         {"id": manual.id})
        # Roll back and restore all revisions without exposing the archive to the old app.
        with app.begin() as conn:
            conn.execute(text("""
                INSERT INTO hub.manual_achievements
                    (id, owner_id, request_id, version, title, kind, organization, role, track, starts_on)
                SELECT :card, :owner, gen_random_uuid(), n, 'SYN', 'publication', 'SYN', 'Автор ' || n,
                       'learning', current_date FROM generate_series(1, 2) AS n
            """), params)
            conn.execute(text("""
                INSERT INTO hub.achievement_decisions VALUES (:owner, :card, 2, '{"rule":"v2"}')
            """), params)
            revisions = conn.execute(text("SELECT * FROM hub.manual_achievements ORDER BY version")).all()
        alembic("downgrade", "0011_catalog_favorites")
        with app.connect() as conn:
            self.assertIsNone(conn.scalar(text("SELECT to_regclass('hub.manual_achievements')")))
            self.assertFalse(conn.scalar(text("""
                SELECT has_table_privilege('hub.achievement_decisions_saved_0019', 'SELECT')
                    OR has_table_privilege('hub.achievements_saved_0012', 'SELECT')
                    OR has_any_column_privilege('hub.achievements_saved_0012', 'INSERT')
            """)))
        alembic("upgrade", "head")
        with migrator.begin() as conn:
            self.assertEqual(conn.scalar(text("SELECT decision FROM hub.achievement_decisions")), {"rule": "v2"})
            self.assertEqual(conn.execute(text("SELECT * FROM hub.manual_achievements ORDER BY version")).all(),
                             revisions)
            conn.execute(text("DELETE FROM hub.manual_achievements WHERE owner_id = :owner"), params)
        # Rolling back a populated #45 installation must preserve every bookmark.
        with app.begin() as conn:
            conn.execute(text("INSERT INTO hub.catalog_favorites VALUES (:owner, :card)"), params)
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0010_participation_planning"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard catalog favorites", failed.stderr)
        alembic("current", "--check-heads")
        with app.begin() as conn:
            self.assertEqual(conn.execute(text("""
                DELETE FROM hub.catalog_favorites WHERE owner_id = :owner RETURNING card_id
            """), params).one(), (card,))
        # 0009 data including descriptions, catalog snapshots and marks survives both directions.
        alembic("downgrade", "0009_activity_description")
        alembic("upgrade", "head")
        with app.begin() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT planning_version, active, marked, version FROM hub.participation_state WHERE id = :id
            """), {"id": record}).one(), (0, True, True, 1))
            conn.execute(text("""
                INSERT INTO hub.planning_changes
                    (participation_id, owner_id, version, action, plan_id, track, kind, due_date, card_version)
                SELECT id, owner_id, 1, 'edit', plan_id, track, kind, due_date + 1, card_version
                FROM hub.catalog_participations WHERE id = :id
            """), {"id": record})
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0009_activity_description"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard planning history", failed.stderr)
        alembic("current", "--check-heads")
        with migrator.begin() as conn:
            self.assertEqual(conn.scalar(text("""
                DELETE FROM hub.planning_changes WHERE participation_id = :id RETURNING version
            """), {"id": record}), 1)
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0008_pilot_meetings"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard activity descriptions", failed.stderr)
        alembic("current", "--check-heads")
        with app.begin() as conn:
            self.assertEqual(conn.scalar(text("SELECT description FROM hub.annual_activities WHERE id = :id"),
                                         {"id": manual.id}), "SYN-DESC")
            conn.execute(text("UPDATE hub.plan_activities SET description = NULL WHERE id = :id"), {"id": manual.id})
        with migrator.begin() as conn:
            author = conn.scalar(text("""
                INSERT INTO hub.profiles (provider, subject, display_name, roles)
                VALUES ('local-synthetic', 'meeting-migration', 'SYN-CHAIR', '{supervisor}') RETURNING id
            """))
            meeting = conn.scalar(text("""
                INSERT INTO hub.meetings (employee_id, author_id, plan_id, meeting_date, agreements,
                                          staff_comment, request_id)
                VALUES (:owner, :author, :plan, '2025-06-18', 'SYN-AGREED', 'SYN-PRIVATE', gen_random_uuid())
                RETURNING id
            """), {"owner": profile, "author": author, "plan": manual.plan_id})
        self.check_outcome_downgrade(app, meeting, profile)
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0007_catalog_participation"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard meeting history", failed.stderr)
        alembic("current", "--check-heads")
        with migrator.begin() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT agreements, staff_comment, reader_id FROM hub.meetings m
                JOIN hub.meeting_comment_readers r ON m.id = r.meeting_id WHERE m.id = :id
            """), {"id": meeting}).one(), ("SYN-AGREED", "SYN-PRIVATE", author))
            conn.execute(text("DELETE FROM hub.meetings WHERE id = :id"), {"id": meeting})
        alembic("downgrade", "0014_recommendations")
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT note FROM hub.plan_drafts WHERE owner_id=:id"),
                                         {"id": profile}), "SYN-INDEPENDENT")
        failed = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0006_project_board"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Downgrade would discard participation history", failed.stderr)
        alembic("current", "--check-heads")
        with migrator.begin() as conn:
            conn.execute(text("DELETE FROM hub.participation_marks WHERE participation_id = :id"), {"id": record})
            self.assertEqual(conn.scalar(text("""
                DELETE FROM hub.catalog_participations WHERE id = :id RETURNING id
            """), {"id": record}), record)

    def check_outcome_downgrade(self, app, meeting, employee):
        alembic("downgrade", "0014_recommendations")
        alembic("upgrade", "head")
        with app.begin() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.outcome_sets")), 0)
            conn.execute(text("INSERT INTO hub.outcome_sets VALUES (:id)"), {"id": meeting})
            conn.execute(text("""
                INSERT INTO hub.outcome_drafts (meeting_id, version, lines)
                VALUES (:id, 1, jsonb_build_array(jsonb_build_object('text', 'SYN-OUTCOME')))
            """), {"id": meeting})
            release = conn.scalar(text("""
                INSERT INTO hub.outcome_releases (meeting_id, version, selected, fields, card_versions,
                                                  target_year, employee_id, author_id)
                SELECT id, 1, '{0}', jsonb_build_object('0', jsonb_build_array('reason')), '{}',
                       2026, employee_id, author_id FROM hub.meetings WHERE id = :id RETURNING id
            """), {"id": meeting})
            conn.execute(text("""
                INSERT INTO hub.outcome_replies (release_id, revision, employee_id, action, message)
                VALUES (:id, 0, :employee, 'feedback', 'SYN-REPLY')
            """), {"id": release, "employee": employee})
            conn.execute(text("""
                INSERT INTO hub.outcome_changes (release_id, revision, line, action, field)
                VALUES (:id, 1, 0, 'hide', 'reason')
            """), {"id": release})
            draft = conn.scalar(text("""
                INSERT INTO hub.plan_drafts (owner_id, start_year, note)
                VALUES (:employee, 2026, 'SYN-INDEPENDENT') RETURNING id
            """), {"employee": employee})
            conn.execute(text("""
                INSERT INTO hub.plan_deliveries (release_id, draft_id, status) VALUES (:id, :draft, 'applied')
            """), {"id": release, "draft": draft})
        alembic("downgrade", "0014_recommendations")
        with app.connect() as conn:
            self.assertFalse(conn.scalar(text("SELECT has_schema_privilege('outcomes_saved_0015', 'USAGE')")))
            self.assertIsNone(conn.scalar(text("SELECT to_regclass('hub.outcome_sets')")))
            self.assertFalse(conn.scalar(text("SELECT has_schema_privilege('plans_saved_0016', 'USAGE')")))
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT d.note, x.status, k.position FROM hub.plan_deliveries x
                JOIN hub.plan_drafts d ON d.id = x.draft_id
                JOIN hub.outcome_releases r ON r.id = x.release_id
                JOIN hub.outcome_line_keys k USING (meeting_id, version)
                WHERE x.release_id = :id
            """), {"id": release}).one(), ("SYN-INDEPENDENT", "applied", 0))
            self.assertEqual(conn.execute(text("""
                SELECT d.lines->0->>'text', c.action, c.field, r.fields, f.message
                FROM hub.outcome_releases r JOIN hub.outcome_drafts d USING (meeting_id, version)
                JOIN hub.outcome_changes c ON c.release_id = r.id
                JOIN hub.outcome_replies f ON f.release_id = r.id WHERE r.id = :id
            """), {"id": release}).one(), ("SYN-OUTCOME", "hide", "reason", {"0": ["reason"]}, "SYN-REPLY"))

    def check_concurrent_downgrade(self, app, migrator, profile):
        # Hold the first year's insert open until Alembic is waiting for this writer.
        with app.begin() as writer, migrator.connect() as observer:
            pid = writer.scalar(text("SELECT pg_backend_pid()"))
            plan = writer.scalar(text("""
                INSERT INTO hub.plans (owner_id, start_year, goal)
                VALUES (:owner, 2024, 'SYN-DOWNGRADE') RETURNING id
            """), {"owner": profile})
            writer.execute(text("""
                INSERT INTO hub.plan_tracks VALUES (:id, 'extra_1')
            """), {"id": plan})
            activity = writer.scalar(text("""
                INSERT INTO hub.plan_activities (plan_id, track, kind, title, due_date)
                VALUES (:id, 'extra_1', 'training', 'SYN-TRAINING', '2025-02-01') RETURNING id
            """), {"id": plan})
            writer.execute(text("UPDATE hub.plan_activities SET result = 'SYN-FACT' WHERE id = :id"),
                           {"id": activity})
            process = subprocess.Popen([sys.executable, "-m", "alembic", "downgrade", "0003_object_access"],
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.addCleanup(process.wait, timeout=10)
            self.addCleanup(process.kill)
            deadline = time.monotonic() + 15
            while not observer.scalar(text("""
                SELECT EXISTS (SELECT FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid)))
            """), {"pid": pid}):
                observer.commit()  # Discard the cached pg_stat_activity snapshot before polling again.
                if process.poll() is not None or time.monotonic() >= deadline:
                    self.fail("Downgrade did not wait for the uncommitted annual plan")
                time.sleep(0.05)
        output, _ = process.communicate(timeout=15)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Downgrade would discard annual plan data", output)
        alembic("current", "--check-heads")
        with app.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT p.start_year, a.result FROM hub.plans p
                JOIN hub.plan_activities a ON a.plan_id = p.id WHERE p.id = :plan AND a.id = :activity
            """), {"plan": plan, "activity": activity}).one(), (2024, "SYN-FACT"))

    def check_project_applications(self, migrator, app, author):
        with migrator.begin() as conn:
            project = conn.scalar(text("""
                INSERT INTO hub.projects (author_id, title, description, contact_url, published)
                VALUES (:id, 'SYN-66', 'SYN', 'https://example.invalid/project', true) RETURNING id
            """), {"id": author})
            conn.execute(text("""
                WITH applicants AS (
                    INSERT INTO hub.profiles (provider, subject, display_name, roles)
                    SELECT 'local-synthetic', status, 'SYN-66', '{teacher}'
                    FROM (VALUES ('pending'), ('accepted')) v(status) RETURNING id, subject
                )
                INSERT INTO hub.project_applications (project_id, applicant_id, status, message)
                SELECT :project, id, subject, 'SYN-66' FROM applicants
            """), {"project": project})
            params = dict(author=author, project=project)
            conn.execute(text("INSERT INTO hub.project_specs (project_id, goal) VALUES (:project, 'SYN')"), params)
            conn.execute(text("INSERT INTO hub.colleague_profiles (id, visible) VALUES (:author, true)"), params)
            conn.execute(text("""
                WITH entry AS (
                    INSERT INTO hub.manual_achievements
                        (id, owner_id, request_id, version, title, kind, organization, role, track, starts_on)
                    VALUES (gen_random_uuid(), :author, gen_random_uuid(), 1, 'SYN', 'publication',
                            'SYN', 'SYN', 'learning', current_date) RETURNING id
                )
                INSERT INTO hub.shared_achievements SELECT :author, id, 1, '{writing}' FROM entry
            """), params)
            conn.execute(text("""
                INSERT INTO hub.project_transfers (id, project_id, author_id, membership_id, version)
                SELECT gen_random_uuid(), p.id, p.author_id, a.id, p.version
                FROM hub.project_applications a JOIN hub.projects p ON p.id = a.project_id
                WHERE a.project_id = :project AND a.status = 'accepted'
            """), params)
            conn.execute(text("""
                INSERT INTO hub.notifications (recipient_id, event_id, kind, project_id, for_owner)
                SELECT applicant_id, id, status, project_id, false FROM hub.project_applications
                WHERE project_id = :project AND status = 'accepted'
            """), params)

        def extra(conn):
            return [conn.execute(text(f"SELECT * FROM hub.{table}")).one() for table in (
                "project_specs", "project_transfers", "colleague_profiles", "shared_achievements", "notifications")]

        snapshot = text("SELECT * FROM hub.project_applications ORDER BY position")
        with app.connect() as conn:
            extra_before = extra(conn)
            original = conn.execute(snapshot).all()
            self.assertEqual(len(original), 2)
            self.assertFalse(conn.scalar(text("""
                SELECT has_table_privilege('hub.project_applications', 'DELETE')
                    OR has_column_privilege('hub.project_applications', 'applicant_id', 'UPDATE')
                    OR has_column_privilege('hub.project_applications', 'status', 'INSERT')
                    OR has_table_privilege('hub.project_members', 'INSERT')
            """)))
        alembic("downgrade", "0016_plan_drafts")
        with app.connect() as conn:
            self.assertFalse(conn.scalar(text("SELECT has_schema_privilege('projects_saved_0017', 'USAGE')")))
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertEqual(extra(conn), extra_before)
            self.assertEqual(conn.execute(snapshot).all(), original)
        alembic("downgrade", "0016_plan_drafts")
        with app.begin() as conn:
            for published in (False, True):
                conn.execute(text("UPDATE hub.projects SET published = :value, version = version + 1 WHERE id = :id"),
                             {"id": project, "value": published})
        alembic("upgrade", "head")
        alembic("current", "--check-heads")
        with app.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT status FROM hub.project_transfers")), "closed")
            self.assertCountEqual([r.status for r in conn.execute(snapshot)], ["accepted", "closed"])
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.project_members")), 1)
