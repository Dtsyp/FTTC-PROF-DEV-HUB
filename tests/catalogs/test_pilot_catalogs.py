import os
import subprocess
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.access_fixtures import CARD, PLAN
from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:18036"
API = "/api/catalog-cards"
CONFIG = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
INTERNAL = {
    "title": "Мастерская преподавателя · Весенняя школа",
    "catalog_kind": "internal",
    "source_url": "https://itmo.example.invalid/school",
    "starts_on": None,
    "ends_on": None,
}
EXTERNAL = {
    "title": "Международный форум языкового образования",
    "catalog_kind": "external",
    "source_url": "https://events.example.invalid/forum",
    "starts_on": None,
    "ends_on": None,
}


class PilotCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная БД fttc_test")
        # The old plan link is part of the cross-module navigation test.
        subprocess.run([sys.executable, "-m", "app.access_fixtures", CONFIG, "reset"], check=True)
        cls.enterClassContext(server(CONFIG, BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        subprocess.run([sys.executable, "-m", "app.seed", CONFIG, "--grant-catalog-editor"], check=True)
        self.created = set()
        self.addCleanup(self.clear_created)
        with self.db.connect() as conn:
            self.today = conn.scalar(text("SELECT (now() AT TIME ZONE 'Europe/Moscow')::date"))

    def clear_created(self):
        with self.db.begin() as conn:
            for card_id in self.created:
                conn.execute(text("DELETE FROM hub.catalog_cards WHERE id = :id"), {"id": card_id})

    def context(self, account=None):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU",
                                       viewport={"width": 1280, "height": 900})
        self.addCleanup(ctx.close)
        if account:
            reply = ctx.request.post("/api/auth/local-login", headers={"X-FTTC-Action": "session"},
                                     data={"account": account})
            self.assertEqual(reply.status, 204)
        return ctx

    def create(self, client, fields):
        reply = client.post(API, headers=EDIT, data=fields)
        self.assertEqual(reply.status, 201, reply.text())
        card = reply.json()
        self.created.add(card["id"])
        return card["id"]

    def replace(self, client, path, fields, headers=EDIT, version=None):
        if version is None:
            version = client.get(path).json()["version"]
        return client.put(path, headers=headers, params={"version": version}, data=fields)

    def publish(self, client, card_id, published=True):
        reply = client.put(f"{API}/{card_id}/publication", headers=EDIT, data={"published": published})
        self.assertEqual(reply.status, 200, reply.text())
        self.assertEqual(reply.json()["published"], published)

    def ids(self, client):
        reply = client.get(API)
        self.assertEqual(reply.status, 200, reply.text())
        return [card["id"] for card in reply.json()["items"]]

    def test_refresh_keeps_filters_and_current_list_until_response(self):
        editor = self.context("editor").request
        card = self.create(editor, INTERNAL)
        self.publish(editor, card)
        page = self.context("teacher-a").new_page()
        page.goto("/catalogs")
        item = page.get_by_role("link", name=INTERNAL["title"], exact=True)
        expect(item).to_be_visible()
        search = page.get_by_label("Поиск по названию")
        search.fill("Весенняя")
        field = search.element_handle()
        dates = page.get_by_role("combobox", name="Даты", exact=True)
        dates.select_option("unknown")
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.resource_type in ("document", "xhr") else None)
        page.get_by_role("link", name="Возможности ИТМО", exact=True).click()
        expect(page.get_by_role("heading", name="Возможности ИТМО", exact=True)).to_be_visible()
        expect(dates).to_have_value("unknown")
        dates.select_option("past")
        expect(item).to_have_count(0)
        page.go_back()
        expect(dates).to_have_value("unknown")
        expect(item).to_be_visible()
        expect(search).to_have_value("Весенняя")
        self.assertTrue(field.evaluate("node => node.isConnected"))
        self.assertEqual(requests, [])

        # Hold one real response so we can inspect the intermediate frame without a timer.
        self.publish(editor, card, False)
        held = []
        page.route(BASE + API, lambda route: held.append(route))
        refresh = page.get_by_role("button", name="Обновить", exact=True)
        with page.expect_request(BASE + API):
            refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        expect(item).to_be_visible()
        expect(search).to_have_value("Весенняя")
        self.assertEqual(len(held), 1)
        held[0].continue_()
        expect(refresh).to_have_attribute("aria-busy", "false")
        expect(item).to_have_count(0)
        self.assertEqual(requests, [BASE + API])
        self.assertTrue(field.evaluate("node => node.isConnected"))

    def test_existing_id_lifecycle_and_denied_writes(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request
        path = f"{API}/{CARD}"
        # Exercise the same existing #31 record throughout all three states.
        self.assertFalse(editor.get(path).json()["published"])
        self.assertEqual(editor.put(path, headers=EDIT, data=INTERNAL).status, 422)
        self.assertIn(CARD, self.ids(editor))
        self.assertNotIn(CARD, self.ids(reader))
        self.assertEqual(reader.get(path).status, 404)
        self.assertEqual(self.context().request.get(API).status, 401)
        self.assertFalse(reader.get(API).json()["can_edit"])
        self.assertTrue(editor.get(API).json()["can_edit"])

        with self.db.connect() as conn:
            previous = dict(conn.execute(text("""
                SELECT title, catalog_kind, starts_on, ends_on, source_url, published, version
                FROM hub.catalog_cards WHERE id = :id
            """), {"id": CARD}).mappings().one())

        def restore():
            with self.db.begin() as conn:
                conn.execute(text("""
                    UPDATE hub.catalog_cards SET title = :title, catalog_kind = :catalog_kind,
                        starts_on = :starts_on, ends_on = :ends_on, source_url = :source_url,
                        published = :published, version = :version WHERE id = :id
                """), previous | {"id": CARD})
        self.addCleanup(restore)
        incomplete = editor.put(path + "/publication", headers=EDIT, data={"published": True})
        self.assertEqual(incomplete.status, 409, incomplete.text())
        self.assertEqual(reader.get(path).status, 404)
        reply = self.replace(editor, path, INTERNAL)
        self.assertEqual(reply.status, 200, reply.text())
        self.publish(editor, CARD)
        self.assertIn(CARD, self.ids(reader))
        card = reader.get(path).json()
        self.assertEqual((card["id"], card["source_url"], card["time_group"], card["can_edit"]),
                         (CARD, INTERNAL["source_url"], "unknown", False))

        incomplete = self.replace(editor, path, INTERNAL | {"source_url": None})
        self.assertEqual(incomplete.status, 409)
        self.assertEqual(reader.get(path).json()["source_url"], INTERNAL["source_url"])
        for client, headers, expected in [(reader, EDIT, 404), (editor, {}, 403)]:
            denied = self.replace(client, path, EXTERNAL, headers=headers, version=card["version"])
            self.assertEqual(denied.status, expected, denied.text())
            with self.db.connect() as conn:
                saved = conn.execute(text("""
                    SELECT title, catalog_kind, source_url, published FROM hub.catalog_cards WHERE id = :id
                """), {"id": CARD}).one()
                self.assertEqual(saved, (INTERNAL["title"], "internal", INTERNAL["source_url"], True))
        denied = reader.put(path + "/publication", headers=EDIT, data={"published": False})
        self.assertEqual(denied.status, 404)
        self.assertEqual(reader.post(API, headers=EDIT, data=EXTERNAL).status, 404)
        with self.db.connect() as conn:
            self.assertTrue(conn.scalar(text("SELECT published FROM hub.catalog_cards WHERE id = :id"),
                                        {"id": CARD}))
        self.publish(editor, CARD, False)
        self.assertNotIn(CARD, self.ids(reader))
        self.assertEqual(reader.get(path).status, 404)
        self.assertIn(CARD, self.ids(editor))
        self.assertEqual(editor.get(path).json()["id"], CARD)
        self.assertEqual(self.replace(editor, path, EXTERNAL).status, 200)

    def test_period_boundaries_and_order_after_reschedule(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request

        def day(offset):
            return (self.today + timedelta(days=offset)).isoformat()

        moving = self.create(editor, EXTERNAL | {"starts_on": day(2)})
        other = self.create(editor, INTERNAL | {"starts_on": day(4)})
        for card_id in (moving, other):
            self.publish(editor, card_id)
        before = self.ids(reader)
        self.assertLess(before.index(moving), before.index(other))
        path = f"{API}/{moving}"
        for start, end, group in [(5, None, "current"), (-2, 0, "current"), (-2, -1, "past")]:
            fields = EXTERNAL | {"starts_on": day(start), "ends_on": day(end) if end is not None else None}
            saved = self.replace(editor, path, fields)
            self.assertEqual(saved.status, 200, saved.text())
            after = reader.get(path).json()
            self.assertEqual((after["id"], after["time_group"]), (moving, group))
            if start == 5:
                ids = self.ids(reader)
                self.assertGreater(ids.index(moving), ids.index(other))
        for invalid in [{"starts_on": day(1), "ends_on": day(0)}, {"ends_on": day(1)},
                        {"source_url": "relative/path"}]:
            reply = self.replace(editor, path, EXTERNAL | invalid)
            self.assertEqual(reply.status, 422, reply.text())
        self.assertEqual(reader.get(path).json()["starts_on"], day(-2))

    def login_from_cabinet(self, page, role, marker):
        page.goto("/")
        page.get_by_role("button", name=role).click()
        expect(page.locator("#profile-name")).to_contain_text(marker)

    def screenshot(self, page, name):
        if directory := os.getenv("FTTC_CATALOG_SCREENSHOTS"):
            page.screenshot(path=Path(directory) / f"36-{name}.png", full_page=True, animations="disabled")

    def create_from_form(self, page, fields, capture=False):
        page.get_by_role("link", name="Создать карточку").click()
        page.get_by_label("Название", exact=True).fill(fields["title"])
        page.get_by_role("combobox", name="Каталог", exact=True).select_option(fields["catalog_kind"])
        page.get_by_label("Ссылка на источник", exact=True).fill(fields["source_url"])
        if fields["starts_on"]:
            page.get_by_label("Начало", exact=True).fill(fields["starts_on"])
        if fields["ends_on"]:
            page.get_by_label("Окончание", exact=True).fill(fields["ends_on"])
        if capture:
            self.screenshot(page, "editor")
        with page.expect_response(lambda r: r.url == BASE + API and r.request.method == "POST") as response:
            page.get_by_role("button", name="Сохранить черновик").click()
        self.assertEqual(response.value.status, 201)
        # Navigation can release the POST response body in Chromium. Read the
        # resulting card's permalink after its heading is visible.
        expect(page.get_by_role("heading", name=fields["title"], exact=True)).to_be_visible()
        card_id = str(UUID(page.url.rsplit("/", 1)[1]))
        self.created.add(card_id)
        self.assertEqual(page.url, f"{BASE}/catalogs/{card_id}")
        page.get_by_role("button", name="Опубликовать", exact=True).click()
        expect(page.get_by_role("button", name="Снять с публикации")).to_be_visible()
        return card_id

    def test_cabinet_publish_open_reschedule_and_withdraw(self):
        editor = self.context().new_page()
        teacher = self.context().new_page()
        self.login_from_cabinet(editor, "Войти как редактор", "SYN-EDITOR")
        self.login_from_cabinet(teacher, "Войти как преподаватель", "SYN-PROFILE-A")
        editor.locator('a[href="/catalogs"]').click()
        start = self.today + timedelta(days=14)
        internal = INTERNAL | {"starts_on": start.isoformat(), "ends_on": (start + timedelta(days=3)).isoformat()}
        external = EXTERNAL | {"starts_on": (start + timedelta(days=7)).isoformat()}
        first = self.create_from_form(editor, internal, capture=True)
        editor.get_by_role("link", name="К каталогу").click()
        second = self.create_from_form(editor, external)
        teacher.locator('a[href="/catalogs"]').click()

        def link_order():
            return [link for link in teacher.locator("a").all_text_contents()
                    if link in (internal["title"], external["title"])]

        expect(teacher.get_by_role("link", name=external["title"], exact=True)).to_be_visible()
        self.assertEqual(link_order(), [internal["title"], external["title"]])
        self.screenshot(teacher, "list")
        for card_id, fields in [(first, internal), (second, external)]:
            link = teacher.get_by_role("link", name=fields["title"], exact=True)
            self.assertEqual(link.get_attribute("href"), f"/catalogs/{card_id}")
            link.click()
            teacher.reload()
            expect(teacher.get_by_role("heading", name=fields["title"], exact=True)).to_be_visible()
            for date in (fields["starts_on"], fields["ends_on"]):
                if date:
                    expect(teacher.locator(f'time[datetime="{date}"]')).to_be_visible()
            expect(teacher.locator(f'a[href="{fields["source_url"]}"]')).to_be_visible()
            expect(teacher.get_by_role("button", name="Редактировать")).to_have_count(0)
            self.screenshot(teacher, fields["catalog_kind"])
            teacher.get_by_role("link", name="К каталогу").click()

        editor.get_by_role("button", name="Редактировать").click()
        editor.get_by_label("Начало", exact=True).fill((start - timedelta(days=1)).isoformat())
        editor.get_by_role("button", name="Сохранить изменения").click()
        expect(editor.get_by_role("heading", name=external["title"], exact=True)).to_be_visible()
        teacher.reload()
        expect(teacher.get_by_role("link", name=external["title"], exact=True)).to_be_visible()
        self.assertEqual(link_order(), [external["title"], internal["title"]])
        teacher.get_by_role("link", name=external["title"], exact=True).click()
        expect(teacher.get_by_role("heading", name=external["title"], exact=True)).to_be_visible()
        editor.get_by_role("button", name="Снять с публикации").click()
        expect(editor.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        teacher.get_by_role("button", name="Обновить", exact=True).click()
        expect(teacher.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        expect(teacher.get_by_text(external["title"], exact=True)).to_have_count(0)
        teacher.reload()
        expect(teacher.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        teacher.goto("/catalogs")
        expect(teacher.get_by_role("link", name=internal["title"], exact=True)).to_be_visible()
        expect(teacher.get_by_text(external["title"], exact=True)).to_have_count(0)
        editor.reload()
        editor.get_by_role("button", name="Редактировать").click()
        expect(editor.get_by_label("Название", exact=True)).to_have_value(external["title"])
        teacher.get_by_role("link", name="В кабинет").click()
        expect(teacher.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        teacher.goto(f"/?plan={PLAN}")
        expect(teacher.locator("#plan-goal")).to_contain_text("SYN-GOAL-A")

    def test_stale_form_survives_read_failure_until_access_is_revoked(self):
        first = self.context("editor")
        second = self.context("editor")
        card_id = self.create(first.request, EXTERNAL)
        path = f"{API}/{card_id}"
        first_form, second_form = first.new_page(), second.new_page()
        for page in (first_form, second_form):
            page.goto(f"/catalogs/{card_id}")
            page.get_by_role("button", name="Редактировать").click()
        edited_title = "Черновик второй формы"
        title = second_form.get_by_label("Название", exact=True)
        title.fill(edited_title)

        new_date = self.today + timedelta(days=3)
        first_form.get_by_label("Начало", exact=True).fill(new_date.isoformat())
        first_form.get_by_role("button", name="Сохранить изменения").click()
        expect(first_form.locator(f'time[datetime="{new_date}"]')).to_be_visible()

        def refetch(expected_status):
            with second_form.expect_response(lambda res: res.url == BASE + path
                                             and res.request.method == "GET") as response:
                second_form.evaluate("window.dispatchEvent(new Event('focus'))")
            self.assertEqual(response.value.status, expected_status, response.value.text())
            return response.value

        # Inject only the transient read failure. Subsequent reads, both writes
        # and the access change run through FastAPI and PostgreSQL.
        second_form.route(BASE + path, lambda route: route.fulfill(status=503, json={"detail": "SYN-503"}),
                          times=1)
        refetch(503)
        expect(second_form.get_by_role("alert")).to_contain_text("SYN-503")
        expect(title).to_have_value(edited_title)
        with second_form.expect_response(BASE + path) as recovered:
            second_form.get_by_role("button", name="Повторить запрос").click()
        self.assertEqual(recovered.value.status, 200)
        fresh = recovered.value.json()
        self.assertEqual(fresh["starts_on"], new_date.isoformat())
        expect(title).to_have_value(edited_title)
        with second_form.expect_response(lambda res: res.request.method == "PUT"
                                         and res.url.startswith(BASE + path + "?")) as conflict:
            second_form.get_by_role("button", name="Сохранить изменения").click()
        self.assertEqual(conflict.value.status, 409, conflict.value.text())
        expect(second_form.get_by_role("alert")).to_contain_text("Карточка изменилась")
        expect(title).to_have_value(edited_title)
        with self.db.begin() as conn:
            saved = conn.execute(text("""
                SELECT id, title, starts_on, version FROM hub.catalog_cards WHERE id = :id
            """), {"id": card_id}).one()
            self.assertEqual((str(saved.id), saved.title, saved.starts_on, saved.version),
                             (card_id, EXTERNAL["title"], new_date, fresh["version"]))
            editor_id = second.request.get("/api/me").json()["id"]
            conn.execute(text("DELETE FROM hub.catalog_editors WHERE profile_id = :id"), {"id": editor_id})
        def restore_editor():
            with self.db.begin() as conn:
                conn.execute(text("INSERT INTO hub.catalog_editors VALUES (:id) ON CONFLICT DO NOTHING"),
                             {"id": editor_id})
        self.addCleanup(restore_editor)
        refetch(404)
        expect(second_form.get_by_role("heading", name="Карточка недоступна")).to_be_visible()
        expect(title).to_have_count(0)

    def test_expired_session_removes_rendered_draft(self):
        editor = self.context("editor")
        page = editor.new_page()
        card_id = self.create(editor.request, INTERNAL)
        page.goto(f"/catalogs/{card_id}")
        expect(page.get_by_role("heading", name=INTERNAL["title"], exact=True)).to_be_visible()
        profile = editor.request.get("/api/me").json()["id"]
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.sessions SET expires_at = now() WHERE profile_id = :id"),
                         {"id": profile})
        page.get_by_role("button", name="Обновить", exact=True).click()
        expect(page.get_by_text("Требуется вход", exact=True)).to_be_visible()
        expect(page.get_by_text(INTERNAL["title"], exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Редактировать")).to_have_count(0)

    def test_delayed_draft_response_during_profile_switch(self):
        shared = self.context()
        cabinet = shared.new_page()
        self.login_from_cabinet(cabinet, "Войти как редактор", "SYN-EDITOR")
        secret = "SYN-PRIVATE-DRAFT-36"
        card_id = self.create(shared.request, INTERNAL | {"title": secret})
        path = f"{API}/{card_id}"
        tab = shared.new_page()
        held = []

        def hold_first(route):
            if not held:
                held.append((route, route.fetch()))
                tab.evaluate("window.realDraftResponseReady = true")
            else:
                route.continue_()

        tab.route(BASE + path, hold_first)
        tab.add_init_script("""
            const observer = new MutationObserver(() => {
                if (document.body?.textContent.includes('SYN-PRIVATE-DRAFT-36'))
                    sessionStorage.setItem('test-draft-was-shown', 'yes');
            });
            observer.observe(document, {subtree: true, childList: true, characterData: true});
        """)
        with tab.expect_request(BASE + path):
            tab.goto(f"/catalogs/{card_id}")
        # Read the body from FastAPI under the editor's real cookie; retain the
        # original HTTP 200 until another tab has switched the shared session.
        tab.wait_for_function("window.realDraftResponseReady === true")
        self.assertEqual(len(held), 1)
        route, reply = held[0]
        self.assertEqual((reply.status, reply.json()["title"]), (200, secret))
        cabinet.get_by_role("button", name="Выйти").click()
        cabinet.get_by_role("button", name="Войти как преподаватель").click()
        expect(cabinet.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        self.assertEqual(shared.request.get(path).status, 404)
        route.fulfill(response=reply)
        expect(tab.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        # Wait through a render after the held response, including DOM mutations
        # that were already replaced before this assertion.
        tab.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        self.assertIsNone(tab.evaluate("sessionStorage.getItem('test-draft-was-shown')"))
        expect(tab.get_by_text(secret, exact=True)).to_have_count(0)
