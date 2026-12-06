import subprocess
import sys
import unittest

from psycopg.errors import InsufficientPrivilege
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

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

        alembic("upgrade", "head")
        alembic("current", "--check-heads")
        alembic("upgrade", "head")
        with app.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT p.id FROM hub.profiles p JOIN hub.sessions s ON s.profile_id = p.id
                WHERE s.token_hash = :digest AND p.subject = 'migration-probe'
            """), {"digest": bytes(32)}), profile)
            values = conn.scalars(text("SELECT value FROM hub.migration_probe")).all()
            self.assertEqual(values, ["synthetic-check-27"])
            privileges = conn.execute(text("""
                SELECT has_database_privilege(current_database(), 'CREATE'),
                       has_database_privilege(current_database(), 'TEMP'),
                       has_schema_privilege('hub', 'CREATE'),
                       has_schema_privilege('public', 'CREATE')
            """)).one()
            self.assertEqual(tuple(privileges), (False, False, False, False))

        for statement in (
            "ALTER TABLE hub.migration_probe ADD COLUMN forbidden integer",
            "DELETE FROM public.alembic_version",
            "UPDATE hub.profiles SET active = false",
            "DELETE FROM hub.profiles",
            "INSERT INTO hub.profiles DEFAULT VALUES",
            "UPDATE hub.sessions SET expires_at = now()",
            "UPDATE hub.plans SET owner_id = owner_id",
            "UPDATE hub.catalog_cards SET id = id",
            "UPDATE hub.projects SET published = true",
            "UPDATE hub.supervision SET supervisor_id = employee_id",
            "INSERT INTO hub.meeting_comment_readers DEFAULT VALUES",
            "INSERT INTO hub.catalog_editors DEFAULT VALUES",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(ProgrammingError) as denied, app.begin() as conn:
                    conn.execute(text(statement))
                self.assertIsInstance(denied.exception.orig, InsufficientPrivilege)
                self.assertEqual(denied.exception.orig.sqlstate, "42501")
