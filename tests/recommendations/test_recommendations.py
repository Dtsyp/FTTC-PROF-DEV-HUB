import json
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from datetime import timedelta
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from app.recommendations import explanation, ordered
from tests.http_server import server

BASE = "http://127.0.0.1:18049"
CONFIG = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
CARDS = "/api/catalog-cards/"
FIRST = "Клуб дебатов"
SECOND = "Мастерская аргументации"


class RecommendationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная БД fttc_test")
        subprocess.run([sys.executable, "-m", "app.seed", CONFIG, "--grant-catalog-editor"], check=True)
        cls.enterClassContext(server(CONFIG, BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def context(self, account):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU", viewport={"width": 1366, "height": 960})
        self.addCleanup(ctx.close)
        if account:
            response = ctx.request.post("/api/auth/local-login", headers=SESSION, data={"account": account})
            self.assertEqual(response.status, 204)
        return ctx

    def setUp(self):
        self.teacher = self.context("teacher-a")
        self.api = self.teacher.request
        self.editor = self.context("editor").request
        with self.db.connect() as conn:
            self.year, self.today = conn.execute(text("""
                SELECT greatest(2026, max(start_year)+1), (now() AT TIME ZONE 'Europe/Moscow')::date
                FROM hub.plans
            """)).one()
        self.plan = self.api.post("/api/plans", headers=EDIT, data={"start_year": self.year}).json()["id"]
        self.path = "/api/plans/" + self.plan
        self.url = self.path + "/recommendations"
        self.cards = {}
        self.addCleanup(self.clean)

    def clean(self):
        with self.db.begin() as conn:
            for card in self.cards:
                params = {"id": card}
                for table in ("planning_changes", "participation_marks"):
                    conn.execute(text(f"""
                        DELETE FROM hub.{table} WHERE participation_id IN
                            (SELECT id FROM hub.catalog_participations WHERE card_id = :id)
                    """), params)
                conn.execute(text("DELETE FROM hub.catalog_participations WHERE card_id = :id"), params)
                conn.execute(text("DELETE FROM hub.catalog_cards WHERE id = :id"), params)
            conn.execute(text("DELETE FROM hub.plans WHERE id = :id"), {"id": self.plan})

    def day(self, offset):
        return (self.today + timedelta(days=offset)).isoformat()

    def card(self, title, kind="external", tracks=("learning",), deadline=3, start=15):
        fields = dict(title=title, catalog_kind=kind, tracks=list(tracks), ends_on=None,
                      source_url="https://example.invalid/test", starts_on=self.day(start) if start else None,
                      registration_until=self.day(deadline) if deadline is not None else None)
        reply = self.editor.post(CARDS[:-1], headers=EDIT, data=fields)
        self.assertEqual(reply.status, 201, reply.text())
        key = reply.json()["id"]
        self.cards[key] = fields
        self.publication(key, True)
        return key

    def publication(self, key, value):
        version = self.editor.get(CARDS + key).json()["version"]
        reply = self.editor.put(CARDS + key + "/publication", params={"version": version},
                                headers=EDIT, data={"published": value})
        self.assertEqual(reply.status, 200, reply.text())

    def edit(self, key, **changes):
        version = self.editor.get(CARDS + key).json()["version"]
        self.cards[key].update(changes)
        reply = self.editor.put(CARDS + key, params={"version": version}, headers=EDIT, data=self.cards[key])
        self.assertEqual(reply.status, 200, reply.text())

    def selection(self):
        reply = self.api.get(self.url)
        self.assertEqual(reply.status, 200, reply.text())
        self.assertEqual(reply.headers["cache-control"], "no-store")
        return reply.json()

    def ids(self):
        return [item["id"] for item in self.selection()["items"] if item["id"] in self.cards]

    def pair(self):
        self.assertEqual(self.api.put(self.path + "/tracks", data={"extra_tracks": ["extra_1"]},
                                      headers=EDIT).status, 204)
        self.assertEqual(self.api.patch(self.path, data={"goal": "Практика дебатов"}, headers=EDIT).status, 200)
        return self.card(FIRST, "internal", deadline=8), self.card(SECOND)

    def choice(self, run):
        return dict(plan_id=self.plan, track="learning", kind="event", card_version=2,
                    due_date=self.day(15), recommendation_id=run)

    def test_replay_privacy_access_and_superseded_inputs(self):
        self.assertEqual(self.selection()["items"], [])
        first, second = self.pair()
        data = self.selection()
        run = data["run_id"]
        self.assertEqual(self.selection()["run_id"], run)
        self.assertEqual(self.ids(), [first, second])
        items = {row["id"]: row for row in data["items"]}
        self.assertIn("дебатов", items[first]["reason"])
        self.assertEqual(items[second]["reason"], "Трек ИПР «Learning».")
        with self.db.connect() as conn:
            evidence = conn.scalar(text("SELECT evidence FROM hub.recommendation_runs WHERE id=:id"), {"id": run})
        self.assertNotIn("практика", json.dumps(evidence, ensure_ascii=False).lower())
        self.assertEqual(ordered(evidence), list(items))
        for key, item in items.items():
            self.assertEqual(item["rule"], "v1")
            self.assertEqual(explanation(evidence["candidates"][key], evidence["tracks"]), item["reason"])
        detail = f"/api/recommendations/{run}/{first}"
        path = CARDS + first + "/participation"
        for account, status in ((None, 401), ("teacher-b", 404), ("supervisor-a", 404), ("editor", 404)):
            client = self.context(account).request
            self.assertEqual(client.get(self.url).status, status)
            self.assertEqual(client.get(detail).status, status)
            self.assertEqual(client.put(path, headers=EDIT, data=self.choice(run)).status, status)
        self.assertEqual(self.api.put(path, data=self.choice(run)).status, 403)
        self.assertEqual(self.api.put(path, data=self.choice(str(uuid4())), headers=EDIT).status, 404)
        self.api.patch(self.path, headers=EDIT, data={"goal": "Выступления"})
        self.assertEqual(self.ids(), [second, first])
        self.assertEqual(self.api.get(detail).status, 409)
        self.assertEqual(self.api.put(path, data=self.choice(run), headers=EDIT).status, 409)
        self.edit(first, tracks=["extra_1"], registration_until=self.day(1))
        self.assertEqual(self.ids(), [first, second])
        self.api.put(self.path + "/tracks", headers=EDIT, data={"extra_tracks": ["extra_2"]})
        self.assertEqual(self.ids(), [second])
        self.assertFalse(self.api.get("/api/participations", params={"card_id": first}).json())

    def test_deadline_and_version(self):
        first, second = self.pair()
        plain = self.card("Без даты", start=None, deadline=None)
        open_card = self.card("Идёт регистрация", start=None, deadline=0)
        self.card("Нет основания", tracks=())
        self.card("Регистрация закрыта", deadline=-1)
        self.card("Завершено", start=-1)
        self.assertEqual(self.ids(), [first, open_card, second])
        self.assertEqual(self.api.get(CARDS + plain).status, 200)
        run = self.selection()["run_id"]
        self.edit(first, registration_until=self.day(-1))
        self.assertEqual(self.ids(), [open_card, second])
        self.assertEqual(self.api.get(f"/api/recommendations/{run}/{first}").status, 409)
        self.assertEqual(self.api.put(CARDS + first + "/participation", headers=EDIT,
                                      data=self.choice(run) | {"card_version": 3}).status, 409)
        self.edit(first, registration_until=self.day(1))
        self.assertEqual(self.ids(), [first, open_card, second])
        del self.cards[first]["registration_until"]
        self.edit(first, title="Турнир дебатов")
        self.assertEqual(self.api.get(CARDS + first).json()["registration_until"], self.day(1))
        self.edit(first, registration_until=None)
        self.assertIsNone(self.api.get(CARDS + first).json()["registration_until"])

    def test_retry_cancel_replan_and_withdrawal(self):
        first, second = self.pair()
        run = self.selection()["run_id"]
        path = CARDS + first + "/participation"
        planned = self.api.put(path, headers=EDIT, data=self.choice(run))
        self.assertEqual(planned.status, 200, planned.text())
        record = planned.json()["id"]
        self.assertEqual(self.api.put(path, headers=EDIT, data=self.choice(run)).json()["id"], record)
        self.assertEqual(self.api.put(path, headers=EDIT, data=self.choice(str(uuid4()))).status, 404)
        self.assertEqual(self.ids(), [second])
        link = f"/api/recommendations/{run}/{second}"
        self.assertEqual(self.api.get(link).status, 200)
        self.publication(second, False)
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.api.get(link).status, 404)
        self.assertEqual(self.api.put(CARDS + second + "/participation", headers=EDIT,
                                      data=self.choice(run)).status, 404)
        action = "/api/participations/" + record
        self.api.put(action + "/cancel", headers=EDIT, data={"planning_version": 0})
        self.assertEqual(self.ids(), [first])
        choice = self.choice(run) | {"planning_version": 1}
        self.assertEqual(self.api.put(action + "/replan", headers=EDIT, data=choice).status, 409)
        choice["recommendation_id"] = self.selection()["run_id"]
        self.assertEqual(self.api.put(action + "/replan", headers=EDIT, data=choice).status, 200)
        self.assertEqual(self.ids(), [])

    def test_browser_home_full_card_plan_and_withdraw(self):
        first, second = self.pair()
        for i in range(2):
            self.card(f"Форум {i}", tracks=(), deadline=4)  # no basis
            self.card(f"Практика {i}", tracks=(), deadline=4)
        page = self.teacher.new_page()
        documents = []
        page.on("request", lambda req: documents.append(req.url) if req.resource_type == "document" else None)
        page.goto("/")
        expect(page.locator(".suggestion")).to_have_count(3)
        expect(page.locator(".suggestion").first).to_contain_text("«дебатов»")
        page.get_by_role("link", name="Вся подборка").click()
        expect(page.locator(".suggestion")).to_have_count(4)
        expect(page.locator(".suggestion").nth(1)).to_contain_text(SECOND)
        stale = page.locator(".suggestion a").nth(1).get_attribute("href")
        page.locator(".suggestion a").first.click()
        expect(page.get_by_role("heading", name=FIRST)).to_be_visible()
        expect(page.locator("#participation-plan")).to_be_disabled()
        page.locator("#participation-track").select_option("learning")
        page.locator("#participation-kind").select_option("event")
        page.locator('[name="due_date"]').fill(self.day(12))
        page.get_by_role("button", name="Запланировать", exact=True).click()
        expect(page).to_have_url(re.compile(r".*/participations/[a-f0-9-]+$"))
        page.get_by_role("link", name="Главная", exact=True).click()
        expect(page.locator(".suggestion").first).to_contain_text(SECOND)
        self.publication(second, False)
        page.get_by_role("button", name="Обновить подборку").click()
        expect(page.locator(".suggestion")).to_have_count(2)
        expect(page.locator(".suggestions")).not_to_contain_text(FIRST)
        expect(page.locator(".suggestions")).not_to_contain_text(SECOND)
        self.assertEqual(documents, [BASE + "/"])
        page.goto(stale)
        expect(page.get_by_text("Рекомендация устарела или недоступна")).to_be_visible()
        expect(page.locator(".participation-form")).to_have_count(0)

    def test_browser_refresh_retry_and_denial(self):
        self.pair()
        page = self.teacher.new_page()
        page.set_viewport_size({"width": 390, "height": 844})
        endpoint = BASE + self.url
        page.goto("/recommendations/" + self.plan)
        expect(page.locator(".suggestion").first).to_contain_text(FIRST)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        node = page.locator(".suggestion").first.element_handle()
        calls, held = [], []
        page.on("request", lambda req: calls.append(req.url) if req.resource_type in ("document", "xhr") else None)
        page.route(endpoint, lambda route: held.append(route), times=1)
        refresh = page.get_by_role("button", name="Обновить подборку")
        with page.expect_request(endpoint):
            refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        refresh.dispatch_event("click")
        self.assertEqual(calls, [endpoint])
        expect(page.locator(".suggestion").first).to_be_visible()
        held[0].continue_()
        expect(refresh).to_have_attribute("aria-busy", "false")
        self.assertTrue(node.evaluate("node => node.isConnected"))
        page.route(endpoint, lambda route: route.fulfill(status=503, json={"detail": "SYN-503"}), times=1)
        refresh.click()
        expect(page.get_by_role("alert")).to_contain_text("SYN-503")
        page.get_by_role("button", name="Повторить запрос").click()
        expect(page.locator(".suggestion").first).to_contain_text(FIRST)
        self.assertEqual(calls, [endpoint] * 3)
        owner = self.api.get("/api/me").json()["id"]
        with self.db.begin() as conn:
            before = conn.scalar(text("SELECT roles FROM hub.profiles WHERE id=:id"), {"id": owner})
            conn.execute(text("UPDATE hub.profiles SET roles='{supervisor}' WHERE id=:id"), {"id": owner})
        try:
            refresh.click()
            expect(page.get_by_role("alert")).to_contain_text("Подборка недоступна")
            page.route(endpoint, lambda route: route.fulfill(status=503), times=1)
            refresh.click()
            expect(page.get_by_role("alert")).to_contain_text("Сервер не подтвердил")
            expect(page.locator(".suggestion")).to_have_count(0)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles=:roles WHERE id=:id"), {"id": owner, "roles": before})

    def test_delayed_private_response_during_switch(self):
        self.pair()
        cabinet = self.teacher.new_page()
        cabinet.goto("/")
        expect(cabinet.locator(".suggestion").first).to_contain_text(FIRST)
        page = self.teacher.new_page()
        held = []
        page.add_init_script("""
            new MutationObserver(() => {
              if (document.body?.textContent.includes('Клуб дебатов')) sessionStorage.setItem('leak', 'yes');
            }).observe(document, {childList: true, subtree: true, characterData: true});
        """)

        def hold(route):
            held.append((route, route.fetch()))
            page.evaluate("window.readyToSwitch = true")

        page.route(BASE + self.url, hold, times=1)
        page.goto("/recommendations/" + self.plan)
        page.wait_for_function("window.readyToSwitch")
        route, reply = held[0]
        self.assertEqual(reply.status, 200)
        cabinet.get_by_role("button", name="Выйти").click()
        cabinet.get_by_role("button", name="Войти под профилем преподавателя Б").click()
        expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-B")
        route.fulfill(response=reply)
        expect(page.get_by_role("alert")).to_contain_text("Подборка недоступна")
        self.assertIsNone(page.evaluate("sessionStorage.getItem('leak')"))

    def test_publication_changed_while_first_read_waited_for_plan(self):
        first, second = self.pair()
        cookie = self.teacher.cookies()[0]

        def read():
            request = Request(BASE + self.url, headers={"Cookie": f"{cookie['name']}={cookie['value']}"})
            with urlopen(request, timeout=15) as reply:
                return json.load(reply)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.db.begin() as lock, self.db.connect() as observer:
                lock.execute(text("SELECT id FROM hub.plans WHERE id=:id FOR UPDATE"), {"id": self.plan})
                pid = lock.scalar(text("SELECT pg_backend_pid()"))
                readers = [pool.submit(read) for _ in range(2)]
                deadline = time.monotonic() + 8
                while not observer.scalar(text("""
                    SELECT EXISTS (SELECT FROM pg_stat_activity WHERE usename='fttc_app'
                        AND :pid = ANY(pg_blocking_pids(pid)))
                """), {"pid": pid}):
                    observer.commit()
                    if time.monotonic() > deadline:
                        self.fail("Чтение не дождалось блокировки ИПР")
                    time.sleep(0.02)
                self.publication(first, False)
            results = [reader.result() for reader in readers]
        self.assertEqual(results[0], results[1])
        ids = [card["id"] for card in results[0]["items"]]
        self.assertIn(second, ids)
        self.assertNotIn(first, ids)
