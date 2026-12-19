import subprocess
import sys
import unittest

from playwright.sync_api import sync_playwright
from sqlalchemy import create_engine, text

from app.access_fixtures import ARCHIVE, CARD, CURRENT, PLAN, PROJECT
from app.database import database_url
from tests.http_server import server

LOCAL = "http://127.0.0.1:18031"
PILOT = "http://127.0.0.1:18032"
CONFIG = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}


def fixture(action):
    subprocess.run([sys.executable, "-m", "app.access_fixtures", CONFIG, action], check=True)


class ObjectAccessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная база fttc_test")
        cls.enterClassContext(server(CONFIG, LOCAL))
        cls.enterClassContext(server("local.example.toml", PILOT))
        cls.playwright = cls.enterClassContext(sync_playwright())

    def setUp(self):
        fixture("reset")

    def client(self, account=None):
        client = self.playwright.request.new_context(base_url=LOCAL)
        self.addCleanup(client.dispose)
        if account:
            result = client.post("/api/auth/local-login", headers={"X-FTTC-Action": "session"},
                                 data={"account": account})
            self.assertEqual(result.status, 204)
        return client

    def check_rows(self, client, path, ids):
        result = client.get("/api/" + path)
        self.assertEqual(result.status, 200)
        rows = result.json()
        self.assertEqual(rows["total"], len(ids))
        self.assertCountEqual([row["id"] for row in rows["items"]], ids)
        return result.text()

    def hidden(self, client, path, marker):
        result = client.get("/api/" + path)
        self.assertEqual(result.status, 404)
        self.assertEqual(result.json(), {"detail": "Объект недоступен"})
        self.assertNotIn(marker, result.text())
        self.assertEqual(result.headers["cache-control"], "no-store")

    def test_plan_owner_and_denied_writes(self):
        owner, peer = self.client("teacher-a"), self.client("teacher-b")
        path = "/api/plans/" + PLAN
        self.check_rows(owner, "plans", [PLAN])
        self.assertEqual(owner.get(path).json()["goal"], "SYN-GOAL-A")
        self.assertEqual(owner.patch(path, headers=EDIT, data={"goal": "SYN-EDIT"}).status, 200)
        self.assertEqual(owner.patch(path, headers=EDIT, data={"goal": "SYN\x00"}).status, 422)
        self.assertEqual(owner.get(path).json()["goal"], "SYN-EDIT")
        self.assertNotIn("SYN-EDIT", self.check_rows(peer, "plans", []))
        self.hidden(peer, "plans/" + PLAN, "SYN-EDIT")
        for client, headers, status in [
            (peer, EDIT, 404), (self.client("supervisor-a"), EDIT, 404),
            (owner, {}, 403), (owner, EDIT | {"Origin": "https://example.invalid"}, 403),
        ]:
            denied = client.patch(path, headers=headers, data={"goal": "SYN-DENIED"})
            self.assertEqual(denied.status, status)
            self.assertNotIn("SYN-EDIT", denied.text())
            self.assertEqual(owner.get(path).json()["goal"], "SYN-EDIT")

    def test_transfer_and_meeting_grants_in_open_sessions(self):
        old, new = self.client("supervisor-a"), self.client("supervisor-b")
        teacher, colleague = self.client("teacher-a"), self.client("teacher-b")
        employee = teacher.get("/api/me").json()["id"]
        other = colleague.get("/api/me").json()["id"]
        profile = old.get("/api/me").json()
        directory = "employees/" + employee
        archive = "meeting-comments/" + ARCHIVE
        current = "meeting-comments/" + CURRENT

        self.check_rows(old, "employees", [employee])
        self.check_rows(new, "employees", [other])
        self.assertEqual(old.get("/api/" + directory).json()["id"], employee)
        self.hidden(new, directory, "SYN-PROFILE-A")
        self.check_rows(old, "plans", [PLAN])
        self.check_rows(new, "plans", [])
        self.assertEqual(old.get("/api/plans/" + PLAN).json()["id"], PLAN)
        self.check_rows(old, "meeting-comments", [CURRENT, ARCHIVE])
        self.assertEqual(old.get("/api/" + archive).json(),
                         {"id": ARCHIVE, "archived": True, "staff_comment": "SYN-COMMENT-ARCHIVE"})
        self.assertEqual(old.get("/api/" + current).json()["staff_comment"], "SYN-COMMENT-CURRENT")
        for client in [self.client("admin"), teacher, new]:
            self.assertNotIn("SYN-COMMENT", self.check_rows(client, "meeting-comments", []))
            self.hidden(client, archive, "SYN-COMMENT-ARCHIVE")
            self.hidden(client, current, "SYN-COMMENT-CURRENT")

        fixture("transfer")
        self.hidden(old, directory, "SYN-PROFILE-A")
        self.assertEqual(new.get("/api/" + directory).json()["id"], employee)
        self.check_rows(old, "employees", [])
        self.check_rows(new, "employees", [other, employee])
        self.hidden(old, "plans/" + PLAN, "SYN-GOAL-A")
        self.assertEqual(new.get("/api/plans/" + PLAN).json()["goal"], "SYN-GOAL-A")
        self.assertEqual(old.get("/api/me").json(), profile)
        self.check_rows(old, "meeting-comments", [])
        self.hidden(old, archive, "SYN-COMMENT-ARCHIVE")
        self.assertNotIn("SYN-COMMENT-ARCHIVE", self.check_rows(new, "meeting-comments", [CURRENT]))
        self.hidden(new, archive, "SYN-COMMENT-ARCHIVE")
        self.assertEqual(new.get("/api/" + current).json()["staff_comment"], "SYN-COMMENT-CURRENT")
        fixture("grant-archive")
        self.check_rows(new, "meeting-comments", [CURRENT, ARCHIVE])
        self.assertEqual(new.get("/api/" + archive).json()["staff_comment"], "SYN-COMMENT-ARCHIVE")
        self.hidden(old, archive, "SYN-COMMENT-ARCHIVE")

    def test_publication_and_catalog_editor(self):
        peer, editor = self.client("teacher-b"), self.client("editor")
        self.check_rows(peer, "projects", [PROJECT])
        self.assertEqual(peer.get("/api/projects/" + PROJECT).json()["title"], "SYN-PROJECT-A")
        fixture("unpublish")
        self.assertNotIn("SYN-PROJECT-A", self.check_rows(peer, "projects", []))
        self.hidden(peer, "projects/" + PROJECT, "SYN-PROJECT-A")
        path = "/api/catalog-cards/" + CARD
        version = editor.get(path).json()["version"]
        path += f"?version={version}"
        self.assertEqual(editor.patch(path, headers=EDIT, data={"title": "SYN-EDITED"}).status, 200)
        self.assertEqual(editor.patch(path, headers=EDIT, data={"title": "SYN\x00"}).status, 422)
        with self.db.begin() as conn:
            self.assertEqual(conn.scalar(text("SELECT title FROM hub.catalog_cards WHERE id = :id"),
                                         {"id": CARD}), "SYN-EDITED")
            conn.execute(text("DELETE FROM hub.catalog_editors WHERE profile_id = :id"),
                         {"id": editor.get("/api/me").json()["id"]})
        for client in [peer, editor, self.client("admin")]:
            self.assertEqual(client.patch(path, headers=EDIT, data={"title": "SYN-DENIED"}).status, 404)
            with self.db.connect() as conn:
                self.assertEqual(conn.scalar(text("SELECT title FROM hub.catalog_cards WHERE id = :id"),
                                             {"id": CARD}), "SYN-EDITED")

    def test_protected_requests_need_live_session(self):
        owner = self.client("teacher-a")
        path = "/api/plans/" + PLAN
        profile = owner.get("/api/me").json()
        fixture("reset")
        self.assertEqual(owner.get("/api/me").json(), profile)
        self.assertEqual(owner.get(PILOT + path).status, 401)
        self.assertEqual(self.client().get(path).status, 401)
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.profiles SET active = false WHERE id = :id"), {"id": profile["id"]})
        try:
            self.assertEqual(owner.get(path).status, 401)
            self.assertEqual(owner.patch(path, headers=EDIT, data={"goal": "SYN-DENIED"}).status, 401)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET active = true WHERE id = :id"), {"id": profile["id"]})
        self.assertEqual(owner.get(path).json()["goal"], "SYN-GOAL-A")
