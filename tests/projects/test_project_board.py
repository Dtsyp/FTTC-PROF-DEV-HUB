import os
import subprocess
import sys
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:18035"
API = "/api/projects"
CONFIG = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
TITLE = "Лаборатория обратной связи на занятиях"
DESCRIPTION = "Собираем примеры обратной связи для преподавателей иностранных языков. Ищем коллег для апробации заданий."
CONTACT = "https://example.invalid/projects/feedback/contact"
FIELDS = {"title": TITLE, "description": DESCRIPTION, "contact_url": CONTACT}


class ProjectBoardTest(unittest.TestCase):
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

    def context(self, account=None):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU", viewport={"width": 1280, "height": 800})
        self.addCleanup(ctx.close)
        if account:
            self.assertEqual(ctx.request.post("/api/auth/local-login", headers=SESSION, data={"account": account}).status, 204)
        return ctx

    def remove_at_cleanup(self, project_id):
        def remove():
            with self.db.begin() as conn:
                conn.execute(text("DELETE FROM hub.projects WHERE id = :id"), {"id": project_id})
        self.addCleanup(remove)

    def row(self, project_id):
        with self.db.connect() as conn:
            return conn.execute(text("""
                SELECT id, author_id, title, description, contact_url, published, version FROM hub.projects WHERE id = :id
            """), {"id": project_id}).one()

    def test_publication_contract_and_denied_writes(self):
        owner = self.context("teacher-a").request
        peer = self.context("teacher-b").request
        editor = self.context("editor").request
        guest = self.context().request
        self.assertEqual(guest.get(API).status, 401)
        self.assertEqual(guest.post(API, headers=EDIT, data=FIELDS).status, 401)
        self.assertEqual(owner.post(API, headers={}, data=FIELDS).status, 403)
        self.assertEqual(owner.post(API, headers=EDIT | {"Origin": "https://example.invalid"}, data=FIELDS).status, 403)
        self.assertEqual(owner.post(API, headers=EDIT, data=FIELDS | {"author_id": owner.get("/api/me").json()["id"]}).status, 422)
        for bad_url in ("https:example.invalid", "http://example.invalid", "javascript:void(0)", "https://user:password@example.invalid"):
            self.assertEqual(owner.post(API, headers=EDIT, data=FIELDS | {"contact_url": bad_url}).status, 422)
        draft = owner.post(API, headers=EDIT, data={"title": TITLE})
        self.assertEqual(draft.status, 201, draft.text())
        card = draft.json()
        uid = card["id"]
        self.remove_at_cleanup(uid)
        path = API + "/" + uid
        self.assertEqual(str(self.row(uid).author_id), owner.get("/api/me").json()["id"])

        def visibility(published):
            for client in (owner, peer):
                for mine in (True, False):
                    response = client.get(API, params={"mine": str(mine).lower()})
                    self.assertEqual(response.status, 200)
                    rows = response.json()
                    self.assertEqual(rows["total"], len(rows["items"]))
                    self.assertEqual(uid in {row["id"] for row in rows["items"]}, client is owner if mine else published)
                    for row in rows["items"]:
                        self.assertEqual(set(row), {"id", "title", "published"})
                detail = client.get(path)
                self.assertEqual(detail.status, 200 if client is owner or published else 404)
                if detail.ok:
                    self.assertEqual(detail.json()["can_edit"], client is owner)
                    self.assertEqual(detail.json()["id"], uid)
                    self.assertEqual(set(detail.json()), {"id", "title", "published", "can_edit", "description", "contact_url", "version"})
                else:
                    self.assertEqual(detail.json(), {"detail": "Объект недоступен"})

        def publish(value, version):
            return owner.put(path + "/publication", headers=EDIT, params={"version": version}, data={"published": value})

        visibility(False)
        self.assertEqual(publish(True, card["version"]).status, 409)
        updated = owner.put(path, headers=EDIT, params={"version": card["version"]}, data=FIELDS)
        self.assertEqual(updated.status, 200, updated.text())
        version = updated.json()["version"]
        for published in (True, False, True):
            result = publish(published, version)
            self.assertEqual(result.status, 200, result.text())
            version = result.json()["version"]
            visibility(published)
            before = self.row(uid)
            for foreign in (peer, editor):
                for target, payload in ((path, FIELDS | {"title": "SYN-DENIED"}), (path + "/publication", {"published": False})):
                    denied = foreign.put(target, headers=EDIT, params={"version": version}, data=payload)
                    self.assertEqual(denied.status, 404)
                    self.assertEqual(self.row(uid), before)
            self.assertEqual(publish(not published, version - 1).status, 409)
            if published:
                incomplete = owner.put(path, headers=EDIT, params={"version": version}, data={"title": TITLE})
                self.assertEqual(incomplete.status, 409)
                self.assertEqual(self.row(uid), before)
        self.assertEqual(owner.post("/api/auth/logout", headers=SESSION).status, 204)
        self.assertEqual(owner.put(path, headers=EDIT, params={"version": version}, data=FIELDS).status, 401)

    def screenshot(self, page, name):
        if directory := os.getenv("FTTC_PROJECT_SCREENSHOTS"):
            page.screenshot(path=Path(directory) / f"35-{name}.png", full_page=True, animations="disabled")

    def test_switch_list_keeps_navigation_and_hides_private_rows(self):
        ctx = self.context("teacher-a")
        draft = ctx.request.post(API, headers=EDIT, data=FIELDS).json()
        self.remove_at_cleanup(draft["id"])
        page = ctx.new_page()
        page.goto("/projects?mine=true")
        item = page.get_by_role("link", name=TITLE, exact=True)
        expect(item).to_be_visible()
        tabs = page.locator(".subnav").element_handle()
        held = []
        page.route(BASE + API, lambda route: held.append(route))
        with page.expect_request(BASE + API):
            page.get_by_role("link", name="Все проекты").click()
        expect(page.get_by_text("Загружаем проекты…")).to_be_visible()
        expect(item).to_have_count(0)
        expect(page.get_by_role("heading", name="Доска проектов")).to_be_visible()
        self.assertTrue(tabs.evaluate("node => node.isConnected"))
        held[0].continue_()
        expect(page.get_by_text("Загружаем проекты…")).to_have_count(0)
        expect(item).to_have_count(0)

    def test_two_browser_profiles_one_project(self):
        author_ctx, peer_ctx = self.context(), self.context()
        author, colleague = author_ctx.new_page(), peer_ctx.new_page()
        for page, button in [(author, "Войти как преподаватель"), (colleague, "Войти под профилем преподавателя Б")]:
            page.goto("/")
            page.get_by_role("button", name=button, exact=True).click()
            page.get_by_role("link", name="Доска проектов").click()
        author.get_by_role("link", name="Создать проект").click()
        author.get_by_label("Название", exact=True).fill(TITLE + " · черновик")
        author.get_by_label("Описание").fill(DESCRIPTION)
        author.get_by_label("Ссылка для связи").fill(CONTACT.replace("https:", "HTTPS:"))
        author.get_by_role("button", name="Сохранить черновик").click()
        expect(author.get_by_role("heading", name=TITLE + " · черновик")).to_be_visible()
        url = author.url
        self.remove_at_cleanup(url.rsplit("/", 1)[1])
        author.reload()
        author.get_by_role("link", name="Мои проекты").click()
        author.get_by_role("link", name=TITLE + " · черновик").click()
        self.assertEqual(author.url, url)
        colleague.reload()
        expect(colleague.get_by_role("heading", name="Доска проектов")).to_be_visible()
        expect(colleague.get_by_role("link", name=TITLE + " · черновик")).to_have_count(0)
        colleague.goto(url)
        expect(colleague.get_by_role("heading", name="Проект недоступен")).to_be_visible()

        author.get_by_role("button", name="Редактировать").click()
        second = author_ctx.new_page()
        second.goto(url)
        second.get_by_role("button", name="Редактировать").click()
        author.get_by_label("Название", exact=True).fill(TITLE)
        self.screenshot(author, "author")
        author.get_by_role("button", name="Сохранить изменения").click()
        expect(author.get_by_role("heading", name=TITLE, exact=True)).to_be_visible()
        second.get_by_label("Название", exact=True).fill("Моя параллельная правка")
        second.get_by_role("button", name="Сохранить изменения").click()
        expect(second.get_by_role("alert")).to_contain_text("Проект изменился")
        expect(second.get_by_label("Название", exact=True)).to_have_value("Моя параллельная правка")
        second.get_by_role("button", name="Загрузить актуальную версию").click()
        expect(second.get_by_label("Название", exact=True)).to_have_value(TITLE)

        author.get_by_role("button", name="Опубликовать", exact=True).click()
        expect(author.get_by_role("button", name="Снять с публикации")).to_be_visible()
        colleague.goto("/projects")
        link = colleague.get_by_role("link", name=TITLE, exact=True)
        expect(link).to_be_visible()
        self.screenshot(colleague, "board")
        link.click()
        self.assertEqual(colleague.url, url)
        colleague.reload()
        expect(colleague.get_by_text(DESCRIPTION)).to_be_visible()
        expect(colleague.get_by_role("button", name="Редактировать")).to_have_count(0)
        contact = colleague.get_by_role("link", name="Связаться с автором")
        expect(contact).to_have_attribute("href", CONTACT)
        self.screenshot(colleague, "published")
        # Resolve the synthetic external destination only in the browser test.
        peer_ctx.route(CONTACT, lambda route: route.fulfill(content_type="text/plain", body="SYN-CONTACT"))
        with colleague.expect_popup() as opened:
            contact.click()
        expect(opened.value).to_have_url(CONTACT)
        opened.value.close()

        author.get_by_role("button", name="Снять с публикации").click()
        expect(author.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        colleague.get_by_role("button", name="Обновить").click()
        expect(colleague.get_by_role("heading", name="Проект недоступен")).to_be_visible()
        expect(colleague.get_by_text(DESCRIPTION)).to_have_count(0)
        expect(contact).to_have_count(0)
        colleague.get_by_role("link", name="На доску проектов").click()
        expect(colleague.get_by_role("heading", name="Доска проектов")).to_be_visible()
        expect(link).to_have_count(0)

        author.get_by_role("button", name="Редактировать").click()
        author.get_by_label("Описание").fill(DESCRIPTION + " Второй этап.")
        author.get_by_role("button", name="Сохранить изменения").click()
        author.get_by_role("button", name="Опубликовать", exact=True).click()
        expect(author.get_by_role("button", name="Снять с публикации")).to_be_visible()
        colleague.reload()
        link.click()
        self.assertEqual(colleague.url, url)
        expect(colleague.get_by_text(DESCRIPTION + " Второй этап.")).to_be_visible()

        author.get_by_role("button", name="Снять с публикации").click()
        expect(author.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        second.get_by_label("Название", exact=True).fill("Приватный текст формы")
        author.get_by_role("link", name="В кабинет").click()
        expect(author.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        author.get_by_role("button", name="Выйти").click()
        expect(second.get_by_role("heading", name="Требуется вход")).to_be_visible()
        author.get_by_role("button", name="Войти под профилем преподавателя Б").click()
        expect(second.get_by_role("heading", name="Проект недоступен")).to_be_visible()
        expect(second.get_by_label("Название", exact=True)).to_have_count(0)
        expect(second.get_by_text(DESCRIPTION, exact=False)).to_have_count(0)
