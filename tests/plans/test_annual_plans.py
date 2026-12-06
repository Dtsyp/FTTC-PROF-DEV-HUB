import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.access_fixtures import PLAN
from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:18033"
LOCAL = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
ACTIVITY = {"kind": "project", "title": "SYN · Учебный проект", "due_date": "2020-10-01",
            "track": "extra_1"}


def fixture(action):
    subprocess.run([sys.executable, "-m", "app.access_fixtures", LOCAL, action], check=True)


class AnnualPlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная БД fttc_test")
        cls.enterClassContext(server(LOCAL, BASE))
        cls.pw = cls.enterClassContext(sync_playwright())
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        fixture("reset")
        self.created_ids = set()
        with self.db.connect() as conn:
            self.year = conn.scalar(text("""
                SELECT greatest(2026, COALESCE(max(start_year), 0) + 1) FROM hub.plans
                WHERE owner_id IN (SELECT id FROM hub.profiles WHERE provider = 'local-synthetic'
                                   AND subject IN ('teacher-a', 'teacher-b'))
            """))
        self.addCleanup(self.clear_demo)

    def clear_demo(self):
        with self.db.begin() as conn:
            for plan_id in self.created_ids:
                conn.execute(text("DELETE FROM hub.plans WHERE id = :id"), {"id": plan_id})
        fixture("reset")

    def client(self, account):
        client = self.pw.request.new_context(base_url=BASE)
        self.addCleanup(client.dispose)
        self.assertEqual(client.post("/api/auth/local-login", headers=SESSION,
                                     data={"account": account}).status, 204)
        return client

    def plan(self, client, year):
        reply = client.post("/api/plans", headers=EDIT, data={"start_year": year})
        if reply.status == 201:
            self.created_ids.add(reply.json()["id"])
        else:
            self.assertEqual(reply.status, 200, reply.text())
            self.assertIn(reply.json()["id"], self.created_ids)
        return "/api/plans/" + reply.json()["id"]

    def test_concurrent_creation_and_retry(self):
        teacher = self.client("teacher-a")
        cookie = teacher.storage_state()["cookies"][0]
        gate = Barrier(4)

        def open_year(_):
            request = Request(BASE + "/api/plans", data=json.dumps({"start_year": self.year}).encode(),
                              headers=EDIT | {"Content-Type": "application/json",
                                              "Cookie": cookie["name"] + "=" + cookie["value"]})
            gate.wait(timeout=10)
            with urlopen(request, timeout=10) as response:
                return response.status, json.load(response)["id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(open_year, range(4)))
        self.created_ids.update(id_ for status, id_ in results if status == 201)
        self.assertCountEqual([status for status, _ in results], [201, 200, 200, 200])
        ids = [id_ for _, id_ in results]
        self.assertEqual(len(set(ids)), 1)
        path = "/api/plans/" + ids[0]
        self.assertEqual(teacher.put(path + "/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_1"]}).status, 204)
        self.assertEqual(teacher.patch(path, headers=EDIT, data={"goal": "SYN-33"}).status, 200)
        self.assertEqual(self.plan(teacher, self.year), path)
        self.assertEqual(teacher.get(path).json()["goal"], "SYN-33")
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT count(*) FROM hub.plans WHERE owner_id = :owner AND start_year = :year
            """), {"owner": teacher.get("/api/me").json()["id"], "year": self.year}), 1)

    def test_live_scope_and_nested_result(self):
        teacher = self.client("teacher-a")
        peer = self.client("teacher-b")
        old = self.client("supervisor-a")
        new = self.client("supervisor-b")
        previous_peer_ids = {p["id"] for p in peer.get("/api/plans").json()["items"]}
        past = self.plan(teacher, self.year)
        current = self.plan(teacher, self.year + 1)
        other = self.plan(peer, self.year)
        path = past + "/activities"
        self.assertEqual(teacher.post(path, headers=EDIT, data=ACTIVITY | {"track": "learning"}).status, 409)
        for codes in ([], ["learning"], ["unknown"], ["extra_2", "extra_2"]):
            self.assertEqual(teacher.put(past + "/tracks", headers=EDIT, data={"extra_tracks": codes}).status, 422)
        self.assertEqual(teacher.put(past + "/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_1", "extra_2"]}).status, 204)
        self.assertEqual(teacher.post(path, headers=EDIT, data=ACTIVITY | {"track": "extra_3"}).status, 409)
        for kind in ("training", "event", "project"):
            response = teacher.post(path, headers=EDIT, data=ACTIVITY | {"kind": kind})
            self.assertEqual(response.status, 201, response.text())
        activity = response.json()["id"]
        child = path + "/" + activity
        self.assertIsNone(teacher.get(child).json()["result"])
        self.assertEqual(teacher.patch(child, headers=EDIT, data={"result": "SYN-FACT"}).status, 204)
        self.assertEqual(teacher.put(past + "/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_2"]}).status, 409)
        self.assertEqual(len(teacher.get(past).json()["activities"]), 3)
        for client, target in ((peer, child), (peer, other + "/activities/" + activity),
                               (old, child), (teacher, current + "/activities/" + activity)):
            self.assertEqual(client.patch(target, headers=EDIT, data={"result": "SYN-DENIED"}).status, 404)
            self.assertEqual(teacher.get(child).json()["result"], "SYN-FACT")
        self.assertEqual(teacher.patch(child, data={"result": "SYN-DENIED"}).status, 403)
        self.assertEqual(teacher.get(child).json()["result"], "SYN-FACT")
        self.assertEqual(peer.get(other + "/activities/" + activity).status, 404)
        peer_list = peer.get("/api/plans").json()
        self.assertEqual(peer_list["total"], len(peer_list["items"]))
        self.assertEqual({p["id"] for p in peer_list["items"]}, previous_peer_ids | {other.split("/")[-1]})
        before = old.get("/api/me").json()
        teacher_id = teacher.get("/api/me").json()["id"]
        remaining = [p for p in old.get("/api/plans").json()["items"] if p["owner_id"] != teacher_id]
        for target in (past, current, child, "/api/plans/" + PLAN):
            self.assertEqual(old.get(target).status, 200)
            self.assertEqual(peer.get(target).status, 404)
            self.assertEqual(new.get(target).status, 404)
        fixture("transfer")
        for target in (past, current, child, "/api/plans/" + PLAN):
            self.assertEqual(old.get(target).status, 404)
            self.assertEqual(new.get(target).status, 200)
        self.assertEqual(old.get("/api/plans").json(), {"items": remaining, "total": len(remaining)})
        self.assertEqual(old.get("/api/me").json(), before)
        self.assertEqual(new.get(child).json()["result"], "SYN-FACT")

    def test_cabinet_years_and_archive(self):
        page = self.browser.new_page(base_url=BASE, viewport={"width": 1100, "height": 1000})
        self.addCleanup(page.close)
        page.goto("/")
        login = page.get_by_role("button", name="Войти как преподаватель")
        login.click()
        year = page.get_by_label("Год начала")
        year.fill(str(self.year))
        open_year = page.get_by_role("button", name="Открыть учебный год")
        def create_from_form():
            with page.expect_response(lambda r: r.url == BASE + "/api/plans" and r.request.method == "POST") as opened:
                open_year.click()
            self.assertEqual(opened.value.status, 201)
            plan_id = opened.value.json()["id"]
            self.created_ids.add(plan_id)
            return plan_id

        plan_id = create_from_form()
        learning = page.get_by_role("checkbox", name="Learning")
        expect(learning).to_be_checked()
        expect(learning).to_be_disabled()
        save = page.get_by_role("button", name="Сохранить треки")
        expect(save).to_be_disabled()
        expect(page.locator("#activity-form")).to_be_hidden()
        extras = page.locator('#track-options input:not([value="learning"])')
        expect(extras).to_have_count(3)
        extras.nth(0).check()
        extras.nth(1).check()
        save.click()
        form = page.locator("#activity-form")
        form.get_by_label("Трек", exact=True).select_option("extra_1")
        form.get_by_label("Вид активности").select_option("project")
        form.get_by_label("Название").fill("SYN · Разработать практикум для преподавателей")
        form.get_by_label("Срок").fill(f"{self.year}-11-15")
        form.get_by_role("button").click()
        row = page.locator(".activity")
        expect(row).to_contain_text("Запланировано")
        row.get_by_label("Результат").fill("SYN · Практикум проведён")
        row.get_by_role("button", name="Отметить результат").click()
        expect(row).to_contain_text("Выполнено · SYN · Практикум проведён")
        extras.nth(0).uncheck()
        save.click()
        expect(page.locator("#plan-message")).to_contain_text("содержит активность")
        expect(extras.nth(0)).to_be_checked()
        page.get_by_role("button", name="Выйти").click()
        expect(page.locator("#plans")).to_be_hidden()
        login.click()
        expect(row).to_contain_text("Практикум проведён")
        expect(extras.nth(0)).to_be_checked()
        expect(extras.nth(1)).to_be_checked()
        if screenshot := os.environ.get("FTTC_PLAN_SCREENSHOT"):
            page.locator("#plans").screenshot(path=screenshot)
        year.fill(str(self.year + 1))
        create_from_form()
        expect(page.locator("#plan-heading")).to_have_text(f"ИПР · {self.year + 1}/{self.year + 2}")
        expect(learning).to_be_checked()
        expect(page.locator("#track-options input:checked")).to_have_count(1)
        expect(row).to_have_count(0)
        expect(page.locator("#activity-list")).to_have_text("Активностей пока нет.")
        archive = page.locator("#plan-library details")
        archive.locator("summary").click()
        archive.get_by_role("link", name=f"{self.year}/{self.year + 1}").click()
        expect(row).to_contain_text("Выполнено · SYN · Практикум проведён")
        self.assertTrue(page.url.endswith("?plan=" + plan_id))
