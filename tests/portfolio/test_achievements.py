import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from tests.http_server import server


BASE = "http://127.0.0.1:18034"
API = "/api/achievements"
LOCAL = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
CATALOG = "Семинар по формирующему оцениванию"


class PortfolioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Нужна изолированная БД fttc_test")
        subprocess.run([sys.executable, "-m", "app.meeting_fixtures", LOCAL, "prepare"], check=True)
        cls.enterClassContext(server(LOCAL, BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def context(self, account):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU")
        self.addCleanup(ctx.close)
        if account:
            response = ctx.request.post("/api/auth/local-login", headers=SESSION, data={"account": account})
            self.assertEqual(response.status, 204)
        return ctx

    def setUp(self):
        self.ctx = self.context("teacher-a")
        self.client = self.ctx.request
        self.owner = self.client.get("/api/me").json()["id"]
        self.title = "SYN-34-" + str(uuid4())
        self.fields = dict(kind="publication", title=self.title, starts_on="2026-05-01",
                           role="Автор", organization="Кафедра", track="learning")
        self.body = dict(self.fields, request_id=str(uuid4()), expected_profile=self.owner)
        self.addCleanup(self.clean)

    def clean(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.manual_achievements WHERE title = :title"), {"title": self.title})

    def create(self, **fields):
        response = self.client.post(API, headers=EDIT, data=self.body | fields)
        self.assertEqual(response.status, 201, response.text())
        return response.json()

    def test_types_tracks_and_coexistence(self):
        options = self.client.get(API + "/options").json()
        self.assertEqual(set(options["kinds"]), {"publication", "mentoring", "methodology", "training",
                                                "event", "project", "grant", "award"})
        tracks = list(options["tracks"])
        self.assertEqual(len(tracks), 4)
        before = self.client.get("/api/participations?marked_only=true").json()
        plan = next(item["plan_id"] for item in before if item["title"] == CATALOG)
        activities = self.client.get("/api/plans/" + plan).json()["activities"]
        for i, kind in enumerate(options["kinds"]):
            with self.subTest(kind=kind):
                item = self.create(kind=kind, request_id=str(uuid4()), track=tracks[i % 4])
                self.assertEqual((item["kind"], item["version"], item["origin"], item["link"]),
                                 (kind, 1, "manual", None))
                self.assertEqual(item["track_name"], options["tracks"][tracks[i % 4]])
                self.assertEqual(self.client.get(API + "/" + item["id"]).json(), item)
        self.create(request_id=str(uuid4()), link="https://example.org/paper", ends_on="2026-07-01")
        items = [row for row in self.client.get(API).json() if row["title"] == self.title]
        self.assertEqual(len({item["id"] for item in items}), 9)
        self.assertEqual(self.client.get("/api/participations?marked_only=true").json(), before)
        self.assertEqual(self.client.get("/api/plans/" + plan).json()["activities"], activities)

    def test_validation(self):
        for key in self.body:
            with self.subTest(missing=key):
                data = self.body.copy()
                del data[key]
                reply = self.client.post(API, headers=EDIT, data=data)
                self.assertEqual(reply.status, 422)
                self.assertEqual(reply.json()["detail"][0]["loc"][-1], key)
        for changes in ({"title": "   "}, {"role": " "}, {"role": "A" * 201}, {"organization": "\t"},
                        {"kind": "phantom"}, {"track": "deleted"}, {"starts_on": 0}, {"starts_on": "2026-02-29"},
                        {"ends_on": "2026-04-30"}, {"link": "javascript:alert(1)"}, {"link": "https:foo"},
                        {"link": "https://example.org/" + "я" * 344},
                        {"link": "https://u:p@example.org"}, {"link": "https://a b"}, {"owner_id": self.owner},
                        {"confirmed": True}, {"origin": "catalog"}, {"published": True}):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.post(API, headers=EDIT, data=self.body | changes).status, 422)
        self.assertEqual(self.client.post(API, data=self.body).status, 403)
        self.assertEqual(self.client.post(API, data=self.body, headers=EDIT | {"Origin": "https://example.org"}).status, 403)
        self.assertFalse(any(i["title"] == self.title for i in self.client.get(API).json()))

    def test_private_even_from_assigned_supervisor(self):
        record = self.create()
        path = API + "/" + record["id"]
        for account in (None, "teacher-b", "supervisor-a", "supervisor-b", "admin"):
            with self.subTest(account=account):
                client = self.context(account).request
                status = 404 if account else 401
                self.assertNotIn(self.title, client.get(API).text())
                self.assertEqual(client.get(path).status, status)
                self.assertEqual(client.post(API, headers=EDIT, data=self.body).status, status)
                actor = client.get("/api/me").json()["id"] if account else self.owner
                body = self.body | dict(expected_profile=actor, role="Чужая правка", version=1)
                self.assertEqual(client.put(path, headers=EDIT, data=body).status, status)
        self.assertEqual(self.client.get(path).json(), record)

    def race(self, path, method, *bodies):
        cookie = self.ctx.cookies()[0]
        headers = EDIT | {"Cookie": f"{cookie['name']}={cookie['value']}", "Content-Type": "application/json"}

        def send(body):
            req = Request(BASE + path, method=method, headers=headers, data=json.dumps(body).encode())
            try:
                with urlopen(req, timeout=10) as res:
                    return res.status, json.load(res)
            except HTTPError as err:
                return err.code, json.load(err)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(send, bodies))

    def test_retries_and_competing_edits(self):
        first, repeated = self.race(API, "POST", self.body, self.body)
        self.assertEqual(first[0], 201)
        self.assertEqual(first, repeated)
        path = API + "/" + first[1]["id"]
        edits = [self.body | dict(request_id=str(uuid4()), version=1, role=role) for role in ("А", "Б")]
        replies = self.race(path, "PUT", *edits)
        self.assertCountEqual([status for status, _ in replies], [200, 409])
        winner = next(i for i, (code, _) in enumerate(replies) if code == 200)
        self.assertEqual(self.client.put(path, headers=EDIT, data=edits[winner]).json(), replies[winner][1])
        self.assertEqual(self.create(), replies[winner][1])
        self.assertEqual(self.client.post(API, headers=EDIT, data=self.body | {"role": "В"}).status, 409)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT version, role FROM hub.manual_achievements WHERE id = :id ORDER BY version
            """), {"id": first[1]["id"]}).all(), [(1, "Автор"), (2, edits[winner]["role"])])

    def test_browser_retry_edit_conflict_and_relogin(self):
        page = self.ctx.new_page()
        page.goto("/portfolio")
        expect(page.get_by_text(CATALOG)).to_be_visible()
        page.evaluate("window.sameDocument = true")
        page.get_by_text("Добавить достижение").click()
        form = page.locator("form")
        expect(form).to_be_visible()
        self.assertCountEqual(form.locator("input:invalid, select:invalid").evaluate_all("nodes => nodes.map(n => n.name)"),
                              list(self.fields))
        for name, value in self.fields.items():
            field = form.locator(f'[name="{name}"]')
            if name in ("kind", "track"):
                field.select_option(value)
            else:
                field.fill(value)
        button = page.get_by_role("button", name="Сохранить достижение")
        form.locator('[name="link"]').fill("javascript:alert(1)")
        button.click()
        expect(page.get_by_role("alert")).to_contain_text("ссылку")
        form.locator('[name="link"]').fill("https://example.org/" + "я" * 344)
        button.click()
        expect(page.get_by_role("alert")).to_contain_text("длинная ссылка")
        form.locator('[name="link"]').fill("")
        form.locator('[name="ends_on"]').fill("2026-04-01")
        button.click()
        expect(page.get_by_role("alert")).to_contain_text("раньше")
        form.locator('[name="ends_on"]').fill("")

        # Lose the response after PostgreSQL commits, then repeat the command.
        attempts = []

        def lose_response(route):
            attempts.append(route.request.post_data_json)
            response = route.fetch()
            self.assertEqual(response.status, 201)
            if len(attempts) == 1:
                route.abort()
            else:
                route.fulfill(response=response)

        page.route("**/api/achievements", lose_response)
        button.click()
        expect(page.get_by_role("alert")).to_contain_text("повторите")
        expect(form.locator('[name="role"]')).to_have_value("Автор")
        button.click()
        expect(page.get_by_role("heading", name=self.title)).to_be_visible()
        page.unroute("**/api/achievements")
        self.assertEqual(attempts, [attempts[0]] * 2)
        detail = page.url
        second = self.ctx.new_page()
        second.goto(detail)
        for tab, role in ((second, "Вторая вкладка"), (page, "Соавтор")):
            tab.get_by_text("Редактировать", exact=True).click()
            tab.locator('[name="role"]').fill(role)
        page.get_by_text("Сохранить изменения").click()
        expect(page.get_by_text("Соавтор", exact=True)).to_be_visible()
        expect(second.get_by_role("alert")).to_contain_text("уже изменилась")
        expect(second.locator('[name="role"]')).to_have_value("Вторая вкладка")
        expect(second.get_by_text("Сохранить изменения")).to_be_disabled()
        page.get_by_text("К портфолио").click()
        expect(page.get_by_text(self.title)).to_have_count(1)
        expect(page.get_by_text(CATALOG)).to_be_visible()
        self.assertTrue(page.evaluate("window.sameDocument"))
        page.get_by_role("button", name="Выйти").click()
        expect(second.get_by_text("Требуется вход")).to_be_visible()
        page.get_by_text("Войти под профилем преподавателя Б").click()
        expect(second.get_by_text("Достижение недоступно")).to_be_visible()
        expect(second.locator("body")).not_to_contain_text(self.title)
        page.get_by_role("button", name="Выйти").click()
        page.get_by_role("button", name="Войти как преподаватель", exact=True).click()
        page.get_by_role("link", name="Портфолио", exact=True).click()
        page.get_by_text(self.title).click()
        expect(page).to_have_url(detail)
        expect(page.get_by_text("Соавтор", exact=True)).to_be_visible()
        expect(page.get_by_text("Внесено вручную")).to_be_visible()

    def test_slow_list_refresh_error_and_revocation(self):
        item = self.create(kind="mentoring", ends_on="2026-12-31")
        page = self.ctx.new_page()
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto("/portfolio")
        link = page.get_by_text(self.title)
        expect(link).to_be_visible()
        expect(page.get_by_text(CATALOG)).to_be_visible()
        node = link.element_handle()
        catalog = page.get_by_text(CATALOG).element_handle()
        calls = []
        page.on("request", lambda req: calls.append(req.url))
        pending = []
        page.route("**/api/achievements", lambda route: pending.append(route))
        refresh = page.get_by_role("button", name="Обновить", exact=True)
        with page.expect_request(BASE + API):
            refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        refresh.dispatch_event("click")
        expect(link).to_be_visible()
        self.assertTrue(node.evaluate("el => el.isConnected"))
        self.assertEqual(len(pending), 1)
        pending.pop().fulfill(status=503, json={"detail": "Нет связи"})
        expect(page.get_by_role("alert")).to_contain_text("Нет связи")
        expect(link).to_be_visible()
        page.unroute("**/api/achievements")
        page.get_by_text("Повторить запрос").click()
        expect(page.get_by_role("alert")).to_have_count(0)
        self.assertTrue(node.evaluate("el => el.isConnected"))
        self.assertTrue(catalog.evaluate("el => el.isConnected"))
        self.assertEqual(calls, [BASE + API, BASE + API])
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        link.click()
        page.get_by_text("Редактировать", exact=True).click()
        expect(page.locator("form")).to_be_visible()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.profiles SET roles = '{}' WHERE id = :id"), {"id": self.owner})
        try:
            page.get_by_text("Сохранить изменения").click()
            expect(page.get_by_text("Достижение недоступно")).to_be_visible()
            expect(page.locator("form")).to_have_count(0)
            self.assertEqual(self.client.get(API + "/" + item["id"]).status, 404)
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.get_by_text("Раздел недоступен")).to_be_visible()
            expect(page.locator("body")).not_to_contain_text(self.title)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{teacher}' WHERE id = :id"), {"id": self.owner})

    def test_delayed_save_then_failed_refresh(self):
        item = self.create()
        page = self.ctx.new_page()
        page.goto("/portfolio/" + item["id"])
        page.get_by_text("Редактировать", exact=True).click()
        page.locator('[name="role"]').fill("Редактор")
        path = BASE + API + "/" + item["id"]
        held = []
        page.route(path, lambda route: held.append(route), times=1)
        with page.expect_request(path):
            page.get_by_text("Сохранить изменения").click()
        expect(page.locator('[name="role"]')).to_be_disabled()
        expect(page.locator('[name="kind"]')).to_be_disabled()
        expect(page.locator("form input:enabled, form select:enabled, form button:enabled")).to_have_count(0)
        page.route(path, lambda route: route.fulfill(status=503, json={"detail": "Нет связи"}), times=1)
        held[0].continue_()
        expect(page.get_by_text("Изменения сохранены.", exact=False)).to_be_visible()
        expect(page.get_by_text("Автор", exact=True)).to_have_count(0)
        expect(page.get_by_text("Редактировать", exact=True)).to_have_count(0)
        page.get_by_text("Повторить запрос").click()
        expect(page.get_by_text("Редактор", exact=True)).to_be_visible()
        expect(page.get_by_text("Версия 2")).to_be_visible()

    def test_late_success_cannot_restore_revoked_data(self):
        item = self.create()
        page = self.ctx.new_page()
        page.goto("/portfolio/" + item["id"])
        page.get_by_text("Редактировать", exact=True).click()
        page.locator('[name="role"]').fill("Запоздалая правка")
        path = BASE + API + "/" + item["id"]
        held = []
        page.route(path, lambda route: held.append(route), times=1)
        with page.expect_request(path):
            page.get_by_text("Сохранить изменения").click()
        expect(page.locator('[name="role"]')).to_be_disabled()
        reply = held[0].fetch()
        self.assertEqual(reply.status, 200)
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.profiles SET roles = '{}' WHERE id = :id"), {"id": self.owner})
        try:
            with page.expect_response(lambda r: r.url == path and r.request.method == "GET") as reread:
                held[0].fulfill(response=reply)
            self.assertEqual(reread.value.status, 404)
            expect(page.get_by_text("Достижение недоступно")).to_be_visible()
            expect(page.locator("body")).not_to_contain_text(self.title)
            expect(page.locator("body")).not_to_contain_text("Запоздалая правка")
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{teacher}' WHERE id = :id"), {"id": self.owner})
