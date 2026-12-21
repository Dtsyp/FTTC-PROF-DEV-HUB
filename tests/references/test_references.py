import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from app.seed import seed_profiles
from tests.http_server import server

BASE = "http://127.0.0.1:18332"
TRACK = "/references/track/"
KIND = "/references/kind/"
YEAR = "/references/year/"


def request(cookie, path, body=None, method="GET", **headers):
    req = Request(BASE + "/api" + path, method=method,
                  headers={"Cookie": cookie, "X-FTTC-Action": "edit", "Content-Type": "application/json", **headers},
                  data=json.dumps(body).encode() if body else None)
    try:
        with urlopen(req, timeout=15) as response:
            return response.status, json.loads(response.read() or b"null")
    except HTTPError as error:
        return error.code, json.loads(error.read())


def login(account):
    req = Request(BASE + "/api/auth/local-login", data=json.dumps({"account": account}).encode(),
                  headers={"X-FTTC-Action": "session", "Content-Type": "application/json"})
    with urlopen(req, timeout=10) as response:
        return response.headers["Set-Cookie"].split(";")[0]


def change(name, version=1, active=True, **fields):
    return dict(name=name, expected_version=version, active=active, **fields)


class ReferenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"))
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная база fttc_test")
            seed_profiles(conn)
        cls.enterClassContext(server("local-login.example.toml", BASE))
        cls.admin = login("admin")
        cls.teacher = login("teacher-a")
        cls.owner = request(cls.teacher, "/me")[1]["id"]

    def setUp(self):
        self.plans = []
        self.entries = []
        with self.db.connect() as conn:
            self.since = conn.scalar(text("SELECT clock_timestamp()"))
        self.addCleanup(self.cleanup)

    def cleanup(self):
        with self.db.begin() as conn:
            for entry in self.entries:
                conn.execute(text("DELETE FROM hub.manual_achievements WHERE id = :id"), dict(id=entry))
            for plan in self.plans:
                conn.execute(text("DELETE FROM hub.plans WHERE id = :id"), dict(id=plan))
            conn.execute(text("""
                DELETE FROM taxonomy.versions WHERE changed_at >= :since AND (
                    (category = 'year' AND code IN ('2081','2082','2083','2084','2085'))
                    OR (category IN ('track','kind') AND (name LIKE 'SYN%' OR code = 'learning')
                        AND author = (SELECT id FROM hub.profiles WHERE subject = 'admin'
                                      AND provider = 'local-synthetic')))
            """), dict(since=self.since))
            conn.execute(text("""
                DELETE FROM hub.tracks t WHERE t.name='SYN Workshop' AND t.code LIKE 'ref_%'
                AND NOT EXISTS(SELECT FROM taxonomy.versions v WHERE v.category='track' AND v.code=t.code)
            """))
            seed_profiles(conn)

    def put(self, path, data, status=204):
        code, result = request(self.admin, path, data, "PUT")
        self.assertEqual(code, status, result)

    def plan(self, year):
        status, row = request(self.teacher, "/plans", {"start_year": year}, "POST")
        self.assertEqual(status, 201, row)
        self.plans.append(row["id"])
        return "/plans/" + row["id"]

    def test_access_and_revocation(self):
        path = TRACK + "extra_1"
        data = change("SYN")
        for actor in (self.teacher, login("editor")):
            self.assertEqual(request(actor, TRACK[:-1])[0], 404)
            self.assertEqual(request(actor, path, data, "PUT", **{"X-Role": "admin"})[0], 404)
            self.assertEqual(request(actor, path, data | {"author": self.owner}, "PUT")[0], 422)
        self.assertEqual(request("", path, data, "PUT")[0], 401)
        self.assertEqual(request(self.admin, path, data, "PUT", Origin="https://example.org")[0], 403)
        self.assertEqual(request(self.admin, path, data, "PUT", **{"X-FTTC-Profile": self.owner})[0], 401)
        self.assertTrue(request(self.admin, "/me")[1]["manages_references"])
        with self.db.begin() as conn:
            conn.execute(text("""DELETE FROM taxonomy.editors WHERE profile_id IN
                (SELECT id FROM hub.profiles WHERE provider='local-synthetic' AND subject='admin')"""))
        self.assertFalse(request(self.admin, "/me")[1]["manages_references"])
        self.put(path, data, 404)
        self.assertEqual(request(self.admin, TRACK[:-1])[0], 404)

    def test_competing_edits_and_last_extra(self):
        def compete(commands):
            barrier = Barrier(2)

            def run(command):
                barrier.wait(timeout=5)
                return request(self.admin, *command, method="PUT")[0]

            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(list(pool.map(run, commands)), [204, 409])

        compete([(TRACK + "extra_1", change(name)) for name in ("SYN A", "SYN B")])
        history = [r for r in request(self.admin, TRACK[:-1])[1] if r["code"] == "extra_1"]
        self.assertEqual([r["version"] for r in history], [2, 1])
        self.assertTrue(history[0]["author"])
        self.put(TRACK + "learning", change("Learning", active=False), 409)
        self.put(TRACK + "extra_1", change("SYN", 2, False))
        compete([(TRACK + key, change("SYN", active=False)) for key in ("extra_2", "extra_3")])

    def test_years_are_explicit_and_inclusive(self):
        body = change("SYN A", 0, starts_on="2081-09-01", ends_on="2082-09-01")
        self.put(YEAR + "2081", body | {"ends_on": "2081-08-31"}, 422)
        self.put(YEAR + "2081", body | {"ends_on": None}, 422)
        self.put(YEAR + "2081", body)
        self.put(YEAR + "2082", change("SYN B", 0, starts_on="2082-09-01", ends_on="2083-08-31"))
        old = self.plan(2081)
        new = self.plan(2082)
        self.put(YEAR + "2081", body | {"name": "SYN C", "expected_version": 1, "active": False})
        self.assertEqual(request(self.teacher, old)[1]["period_name"], "SYN A")
        self.assertEqual(request(self.teacher, old)[1]["period_end"], request(self.teacher, new)[1]["period_start"])
        self.assertEqual(request(self.teacher, "/plans", {"start_year": 2081}, "POST")[0], 200)
        self.assertEqual(request(login("teacher-b"), "/plans", {"start_year": 2081}, "POST")[0], 409)
        self.assertNotIn("2081", [p["code"] for p in request(self.teacher, "/references/years")[1]])

    def test_archive_keeps_plan_and_portfolio_history(self):
        old = self.plan(2083)
        self.assertNotIn("2083", [p["code"] for p in request(login("teacher-b"), "/references/years")[1]])
        selection = {"extra_tracks": ["extra_1"]}
        self.assertEqual(request(self.teacher, old + "/tracks", selection, "PUT")[0], 204)
        body = dict(kind="award", track="extra_1", title="SYN", organization="SYN", role="SYN",
                    expected_profile=self.owner, request_id=str(uuid4()), starts_on="2083-10-01")
        status, entry = request(self.teacher, "/achievements", body, "POST")
        self.assertEqual(status, 201, entry)
        self.entries.append(entry["id"])
        self.put(TRACK + "extra_1", change("SYN A"))
        self.put(TRACK + "learning", change("SYN L"))
        self.put(KIND + "award", change("SYN B"))
        current = self.plan(2084)
        self.assertEqual([t["name"] for t in request(self.teacher, current)[1]["tracks"]][:2], ["SYN L", "SYN A"])
        self.put(TRACK + "extra_1", change("SYN A", 2, False))
        self.put(KIND + "award", change("SYN B", 2, False))
        self.assertEqual([t["name"] for t in request(self.teacher, old)[1]["tracks"] if t["selected"]],
                         ["Learning", "Дополнительный трек 1"])
        self.assertEqual(request(self.teacher, current + "/tracks", selection, "PUT")[0], 422)
        self.assertNotIn("extra_1", [t["code"] for t in request(self.teacher, self.plan(2085))[1]["tracks"]])
        activity = dict(kind="event", track="extra_1", title="SYN", due_date="2083-11-01")
        self.assertEqual(request(self.teacher, old + "/activities", activity, "POST")[0], 409)
        options = request(self.teacher, "/achievements/options")[1]
        self.assertNotIn("award", options["kinds"])
        self.assertNotIn("extra_1", options["tracks"])
        self.assertEqual(request(self.teacher, "/achievements", body, "POST")[1], entry)
        fresh = body | {"request_id": str(uuid4()), "title": "SYN edit"}
        self.assertEqual(request(self.teacher, "/achievements", fresh, "POST")[0], 422)
        status, edited = request(self.teacher, "/achievements/" + entry["id"], fresh | {"version": 1}, "PUT")
        self.assertEqual(status, 200, edited)
        self.assertEqual((edited["kind_name"], edited["track_name"]), ("Награда", "Дополнительный трек 1"))

    def test_open_activity_form_cannot_fall_back_to_learning(self):
        plan = self.plan(2085)
        status, _ = request(self.teacher, plan + "/tracks", {"extra_tracks": ["extra_1"]}, "PUT")
        self.assertEqual(status, 204)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(base_url=BASE)
                login_response = page.request.post("/api/auth/local-login", data={"account": "teacher-a"},
                                                   headers={"X-FTTC-Action": "session"})
                self.assertEqual(login_response.status, 204)
                page.goto("/plans?plan=" + plan.split("/")[-1])
                page.get_by_role("button", name="Добавить активность").click()
                page.locator("#activity-form select[name=track]").select_option("extra_1")
                self.put(TRACK + "extra_1", change("SYN", active=False))
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(page.locator("#activity-form")).to_contain_text("План уже изменён")
                expect(page.locator("#activity-form button[type=submit]")).to_be_disabled()
            finally:
                browser.close()

    def test_year_lists_pins_permissions_and_import(self):
        old = self.plan(2083)
        supervisor = login("supervisor-a")
        manager = request(supervisor, "/me")[1]["id"]
        self.assertEqual(request(supervisor, TRACK[:-1])[0], 404)
        track = "fltc_" + uuid4().hex
        task = "fltc_" + uuid4().hex
        with self.db.begin() as conn:
            previous = conn.scalar(text("SELECT supervisor_id FROM hub.supervision WHERE employee_id=:id"),
                                   {"id": self.owner})
            conn.execute(text("INSERT INTO taxonomy.editors VALUES (:actor)"), {"actor": manager})
            conn.execute(text("""
                INSERT INTO hub.supervision(employee_id,supervisor_id) VALUES (:id,:actor)
                ON CONFLICT(employee_id) DO UPDATE SET supervisor_id=excluded.supervisor_id
            """), {"id": self.owner, "actor": manager})

        def restore():
            with self.db.begin() as conn:
                conn.execute(text("DELETE FROM hub.plans WHERE id=ANY(CAST(:ids AS uuid[]))"), {"ids": self.plans})
                conn.execute(text("DELETE FROM taxonomy.versions WHERE code IN (:track,:task)"),
                             {"track": track, "task": task})
                conn.execute(text("DELETE FROM hub.tracks WHERE code=:track"), {"track": track})
                conn.execute(text("DELETE FROM taxonomy.editors WHERE profile_id=:actor"), {"actor": manager})
                conn.execute(text("DELETE FROM hub.supervision WHERE employee_id=:id"), {"id": self.owner})
                if previous:
                    conn.execute(text("INSERT INTO hub.supervision(employee_id,supervisor_id) VALUES (:id,:actor)"),
                                 {"id": self.owner, "actor": previous})

        self.addCleanup(restore)
        batch = [dict(category="track", code=track, name="SYN Coaching"),
                 dict(category="fostering", code=task, name="SYN Course", year=2083, staffing="1–2")]
        upload = "/references/import"
        self.assertEqual(request(self.teacher, upload, batch, "POST")[0], 404)
        conflict = [*batch, dict(batch[1], code="fltc_duplicate")]
        self.assertEqual(request(supervisor, upload, conflict, "POST")[0], 409)
        self.assertEqual(request(supervisor, upload, batch, "POST")[1]["created"], 2)
        self.assertEqual(request(supervisor, upload, batch, "POST")[1]["skipped"], 2)
        self.assertEqual(request(self.teacher, old + "/tracks", {"extra_tracks": [track]}, "PUT")[0], 204)
        self.put(TRACK + track, change("SYN New"))
        self.put(TRACK + "ref_duplicate", change("SYN Coaching", 0), 409)
        self.assertIn("SYN Coaching", [t["name"] for t in request(self.teacher, old)[1]["tracks"] if t["selected"]])
        new = self.plan(2084)
        self.assertIn("SYN New", [t["name"] for t in request(self.teacher, new)[1]["tracks"]])
        route = old + "/annual"
        choice = dict(code=task, category="fostering", version=1)
        fields = dict(expected_version=0, data=dict(comment="SYN", signed=True, choices=[choice]))
        for actor in (self.admin, login("teacher-b")):
            self.assertEqual(request(actor, route)[0], 404)
            self.assertEqual(request(actor, route, fields, "PUT")[0], 404)
        self.assertEqual(request(supervisor, route, fields, "PUT")[0], 404)
        self.assertEqual(request(self.teacher, new + "/annual", fields, "PUT")[0], 409)
        invalid = dict(expected_version=0, data=dict(choices=[choice, choice]))
        self.assertEqual(request(self.teacher, route, invalid, "PUT")[0], 422)
        for _ in range(2):
            self.assertEqual(request(self.teacher, route, fields, "PUT")[0], 204)
        self.assertEqual(request(supervisor, route)[1]["version"], 1)
        self.assertEqual(request(self.teacher, route, dict(expected_version=0, data={}), "PUT")[0], 409)
        self.put("/references/fostering/" + task, change("SYN Archived", 1, False, year=2083))
        self.assertEqual(request(supervisor, upload, batch, "POST")[1]["created"], 0)
        roster = "/plans/team/annual/2083"
        self.assertEqual(request(self.admin, roster)[0], 404)
        rows = request(supervisor, roster)[1]
        employee = next(row for row in rows if row["id"] == self.owner)
        self.assertEqual(employee["choices"][0]["name"], "SYN Course")
        self.assertTrue(employee["signed"])
        self.assertNotIn("comment", employee)
        saved = request(supervisor, route)[1]
        self.assertEqual(saved["data"]["comment"], "SYN")
        self.assertEqual(saved["options"][0]["name"], "SYN Course")
        self.assertFalse(saved["options"][0]["active"])
        self.assertEqual(request(self.teacher, route, dict(expected_version=1, data={}), "PUT")[0], 204)
        self.assertEqual(request(self.teacher, route, fields | {"expected_version": 2}, "PUT")[0], 409)
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.supervision WHERE employee_id=:id"), {"id": self.owner})
        self.assertEqual(request(supervisor, route)[0], 404)
        self.assertNotIn(self.owner, [r["id"] for r in request(supervisor, roster)[1]])

    def test_browser_annual_fields_and_new_track(self):
        plan = self.plan(2085)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                def logged_in(account):
                    user = browser.new_page(base_url=BASE, viewport={"width": 390, "height": 844})
                    self.assertEqual(user.request.post("/api/auth/local-login", data={"account": account},
                                     headers={"X-FTTC-Action": "session"}).status, 204)
                    return user

                admin = logged_in("admin")
                admin.goto("/references")
                admin.get_by_role("button", name="Добавить трек").click()
                admin.get_by_label("Название", exact=True).fill("SYN Workshop")
                admin.get_by_role("button", name="Сохранить", exact=True).click()
                expect(admin.get_by_role("heading", name="SYN Workshop")).to_be_visible()
                teacher = logged_in("teacher-a")
                teacher.goto("/plans?plan=" + plan.split("/")[-1])
                teacher.get_by_role("button", name="Выбрать треки").click()
                teacher.get_by_label("SYN Workshop").check()
                teacher.get_by_role("button", name="Сохранить треки").click()
                expect(teacher.get_by_role("button", name="Изменить треки")).to_be_visible()
                show = teacher.get_by_role("button", name="Заполнить или изменить")
                show.click()
                teacher.get_by_role("textbox", name="Комментарий", exact=True).fill("SYN annual")
                teacher.get_by_role("button", name="Сохранить задачи").click()
                expect(teacher.locator(".annual-form")).to_have_count(0)
                show.click()
                expect(teacher.get_by_role("textbox", name="Комментарий", exact=True)).to_have_value("SYN annual")
                self.assertTrue(teacher.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            finally:
                browser.close()
