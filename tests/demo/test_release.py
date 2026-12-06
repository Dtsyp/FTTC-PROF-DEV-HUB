import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import call, patch

from scripts import release_demo as release

SHA = "a" * 40
OTHER = "b" * 40
ORIGIN = "https://fixture.onrender.com"
SERVICE = "https://api.render.com/v1/services/srv-test"
DEPLOYS = SERVICE + "/deploys"
EXPECTED_SERVICE = {"autoDeploy": "no", "branch": "main", "serviceDetails": {"url": ORIGIN}}


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA,
            "DEMO_ORIGIN": ORIGIN, "RENDER_SERVICE_ID": "srv-test", "RENDER_API_KEY": "synthetic",
            "FTTC_DEMO_PASSWORD": "synthetic", "FTTC_MIGRATOR_DEMO_URL": "unused-in-test",
        }))
        self.checkout = self.enterContext(patch.object(release.subprocess, "check_output", return_value=SHA))
        self.head = self.enterContext(patch.object(release, "current_main", return_value=SHA))
        self.request = self.enterContext(patch.object(release, "request_json", return_value=EXPECTED_SERVICE))
        self.sleep = self.enterContext(patch.object(release.time, "sleep"))

    def test_pr_wrong_checkout_and_superseded_main_make_no_requests(self):
        with patch.object(release, "migrate") as migrate:
            with patch.dict(os.environ, GITHUB_EVENT_NAME="pull_request"), self.assertRaises(RuntimeError):
                release.release()
            with patch.dict(os.environ, GITHUB_REF="refs/heads/feature"), self.assertRaises(RuntimeError):
                release.release()
            self.checkout.return_value = OTHER
            with self.assertRaises(RuntimeError):
                release.release()
            self.checkout.return_value = SHA
            self.head.return_value = OTHER
            release.release()
            migrate.assert_not_called()
        self.request.assert_not_called()

    def test_incorrect_service_settings_block_migration(self):
        with patch.object(release, "migrate") as migrate:
            for mismatch in ({"autoDeploy": "yes"}, {"branch": "feature"}, {"serviceDetails": {"url": "elsewhere"}}):
                with self.subTest(mismatch=mismatch), self.assertRaises(RuntimeError):
                    self.request.return_value = EXPECTED_SERVICE | mismatch
                    release.release()
            migrate.assert_not_called()

    def test_alembic_sql_error_blocks_render_post(self):
        # Use an isolated DB and a real Alembic upgrade with a deliberately failing revision.
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            Path("alembic.ini").write_text("[alembic]\nscript_location=migrations\n")
            Path("migrations/versions").mkdir(parents=True)
            Path("migrations/env.py").write_text(
                "from alembic import context\nfrom sqlalchemy import create_engine\n"
                "with create_engine('sqlite:///isolated.db').begin() as conn:\n"
                "    context.configure(connection=conn)\n    context.run_migrations()\n"
            )
            Path("migrations/versions/failing.py").write_text(
                "from pathlib import Path\nfrom alembic import op\nrevision='fail'\ndown_revision=None\n"
                "def upgrade():\n    Path('revision-started').touch()\n"
                "    op.execute('INSERT INTO missing_table VALUES (1)')\n"
            )
            with self.assertRaisesRegex(RuntimeError, "Alembic failed"):
                release.release()
            self.assertTrue(Path("revision-started").exists())
        self.request.assert_called_once_with(SERVICE, "Bearer synthetic")

    def test_superseded_during_migration_blocks_render_post(self):
        self.head.side_effect = [SHA, OTHER]
        with patch.object(release, "migrate") as migrate:
            release.release()
            migrate.assert_called_once_with()
        self.request.assert_called_once_with(SERVICE, "Bearer synthetic")

    def test_pins_and_polls_exact_deploy_and_checks_application_sha(self):
        created = {"id": "dep-123"}
        live = created | {"status": "live", "commit": {"id": SHA}}
        self.request.side_effect = [
            EXPECTED_SERVICE, created, created | {"status": "build_in_progress"}, live, {"sha": SHA},
        ]
        with patch.object(release, "migrate") as migrate:
            release.release()
            migrate.assert_called_once_with()
        bearer = "Bearer synthetic"
        self.assertEqual(self.request.call_args_list[:4], [
            call(SERVICE, bearer), call(DEPLOYS, bearer, payload={"commitId": SHA}),
            call(DEPLOYS + "/dep-123", bearer), call(DEPLOYS + "/dep-123", bearer),
        ])
        url, auth = self.request.call_args_list[-1].args
        self.assertEqual(url, ORIGIN + "/api/demo/version")
        self.assertTrue(auth.startswith("Basic "))

    def test_failed_render_deploy_or_mismatched_evidence_fails_the_job(self):
        created = {"id": "dep-123"}
        live = created | {"status": "live", "commit": {"id": SHA}}
        for trace in (
            [created | {"status": "update_failed"}],
            [live | {"id": "dep-other"}],
            [live | {"commit": {"id": OTHER}}],
            [live, {"sha": OTHER}],
        ):
            self.request.side_effect = [EXPECTED_SERVICE, created, *trace]
            with self.subTest(trace=trace), patch.object(release, "migrate"), self.assertRaises(RuntimeError):
                release.release()
