import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import Request, urlopen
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


class ProjectFixture(unittest.TestCase):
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
                conn.execute(text("DELETE FROM hub.project_applications WHERE project_id = :id"), {"id": project_id})
                conn.execute(text("DELETE FROM hub.projects WHERE id = :id"), {"id": project_id})
        self.addCleanup(remove)

    def row(self, project_id):
        with self.db.connect() as conn:
            return conn.execute(text("""
                SELECT id, author_id, title, description, contact_url, published, version FROM hub.projects WHERE id = :id
            """), {"id": project_id}).one()

    def published_project(self, owner):
        uid = owner.post(API, headers=EDIT, data=FIELDS).json()["id"]
        self.remove_at_cleanup(uid)
        path = f"{API}/{uid}"
        result = owner.put(path + "/publication?version=1", headers=EDIT, data={"published": True})
        self.assertEqual(result.status, 200, result.text())
        return path


class ProjectBoardTest(ProjectFixture):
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

    def test_application_scope_and_transitions(self):
        owner, peer, third, admin = [self.context(user).request for user in
                                     ("teacher-a", "teacher-b", "editor", "admin")]
        path = self.published_project(owner)
        url = path + "/applications"
        body = {"project_version": 2, "previous_id": None, "message": "  Только автору  "}
        self.assertEqual(self.context().request.get(url).status, 401)
        self.assertEqual(peer.post(url, data=body).status, 403)
        for user in (admin, owner):
            self.assertEqual(user.post(url, headers=EDIT, data=body).status, 404)
        for extra in ({"applicant_id": owner.get("/api/me").json()["id"]}, {"message": "x" * 1001}):
            self.assertEqual(peer.post(url, headers=EDIT, data=body | extra).status, 422)
        response = peer.post(url, headers=EDIT, data=body)
        self.assertEqual(response.status, 204, response.text())
        personal = peer.get(url).json()
        first = personal["current"]["id"]
        self.assertEqual(personal["current"]["message"], "Только автору")
        self.assertEqual(third.get(url).json(), {"can_apply": True, "current": None})
        self.assertEqual(admin.get(url).json(), {"can_apply": False, "current": None})
        self.assertEqual(owner.get(url).json()["members"], [])

        def resolve(user, uid, status, project=path):
            return user.put(f"{project}/applications/{uid}", headers=EDIT, data={"status": status}).status

        for user in (peer, third, admin):
            self.assertEqual(resolve(user, first, "accepted"), 404)
        for user in (owner, third):
            self.assertEqual(resolve(user, first, "withdrawn"), 404)
        self.assertEqual(resolve(owner, first, "accepted", self.published_project(owner)), 404)
        self.assertEqual(resolve(peer, first, "withdrawn"), 204)
        self.assertEqual(resolve(peer, first, "withdrawn"), 204)
        self.assertEqual(resolve(owner, first, "accepted"), 409)
        self.assertEqual(peer.post(url, headers=EDIT, data=body).status, 409)
        body.update(previous_id=first, message=None)
        self.assertEqual(peer.post(url, headers=EDIT, data=body).status, 204)
        second = peer.get(url).json()["current"]["id"]
        self.assertEqual(resolve(owner, second, "rejected"), 204)
        self.assertEqual(resolve(owner, second, "rejected"), 204)
        self.assertEqual(peer.get(url).json()["current"]["status"], "rejected")
        self.assertEqual(owner.get(url).json(), {"members": [], "pending": []})
        body.update(previous_id=second)
        self.assertEqual(peer.post(url, headers=EDIT, data=body).status, 204)
        last = peer.get(url).json()["current"]["id"]
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.profiles SET active = false WHERE subject = 'teacher-b'"))
        try:
            self.assertEqual(peer.get(url).status, 401)
            self.assertEqual(resolve(owner, last, "accepted"), 409)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET active = true WHERE subject = 'teacher-b'"))
        self.assertEqual(owner.put(path + "/publication?version=2", headers=EDIT, data={"published": False}).status, 200)
        self.assertEqual(peer.get(url).status, 404)
        self.assertEqual(resolve(owner, last, "accepted"), 404)
        self.assertEqual(owner.put(path + "/publication?version=3", headers=EDIT, data={"published": True}).status, 200)
        self.assertEqual(peer.get(url).json()["current"]["status"], "closed")
        self.assertEqual(peer.post(url, headers=EDIT, data=body).status, 409)
        self.assertEqual(owner.get(url).json()["pending"], [])

    def test_concurrent_application_and_unpublication(self):
        owner, peer = self.context("teacher-a"), self.context("teacher-b")
        path = self.published_project(owner.request)
        url = path + "/applications"
        body = {"project_version": 2, "previous_id": None}

        def race(*calls):
            gate = Barrier(len(calls))
            requests = []
            for context, method, endpoint, data in calls:
                cookies = "; ".join(c["name"] + "=" + c["value"] for c in context.cookies())
                requests.append(Request(BASE + endpoint, method=method, data=json.dumps(data).encode(),
                                        headers=EDIT | {"Cookie": cookies, "Content-Type": "application/json"}))

            def send(request):
                gate.wait(timeout=5)
                try:
                    with urlopen(request, timeout=10) as response:
                        return response.status
                except HTTPError as error:
                    return error.code

            with ThreadPoolExecutor(len(calls)) as pool:
                return list(pool.map(send, requests))

        post = peer, "POST", url, body
        self.assertEqual(race(post, post), [204, 204])
        uid = peer.request.get(url).json()["current"]["id"]
        accept = owner, "PUT", url + "/" + uid, {"status": "accepted"}
        self.assertEqual(race(accept, accept), [204, 204])
        self.assertEqual(peer.request.post(url, headers=EDIT, data=body).status, 204)
        with self.db.connect() as conn:
            for table in ("project_applications", "project_members"):
                self.assertEqual(conn.scalar(text(f"SELECT count(*) FROM hub.{table} WHERE project_id = :id"),
                                             {"id": path.split("/")[-1]}), 1)
        third = self.context("editor")
        self.assertEqual(third.request.post(url, headers=EDIT, data=body).status, 204)
        other = third.request.get(url).json()["current"]["id"]
        decision, close = race((owner, "PUT", url + "/" + other, {"status": "accepted"}),
                               (owner, "PUT", path + "/publication?version=2", {"published": False}))
        self.assertEqual(close, 200)
        self.assertIn(decision, (204, 404))
        for endpoint in (path, url):
            self.assertEqual(peer.request.get(endpoint).status, 404)
        team = owner.request.get(url).json()
        self.assertEqual(team["pending"], [])
        self.assertEqual(len(team["members"]), 2 if decision == 204 else 1)
        owner.request.put(path + "/publication?version=3", headers=EDIT, data={"published": True})
        self.assertEqual(peer.request.get(url).json()["current"]["status"], "accepted")
        self.assertEqual(third.request.get(url).json()["current"]["status"],
                         "accepted" if decision == 204 else "closed")

    def test_two_tabs_apply_and_refresh_team(self):
        author, peer = self.context("teacher-a"), self.context("teacher-b")
        path = self.published_project(author.request)
        url = path.removeprefix("/api")
        inbox = BASE + path + "/applications"
        owner, first, second = author.new_page(), peer.new_page(), peer.new_page()
        for page in (owner, first, second):
            page.goto(url)
            page.evaluate("window.originalDocument = document")
        first.set_viewport_size({"width": 390, "height": 844})
        submit = first.get_by_role("button", name="Подать заявку")
        expect(second.get_by_role("button", name="Подать заявку")).to_be_visible()
        expect(owner.get_by_role("button", name="Подать заявку")).to_have_count(0)
        note = "Могу подготовить задания и провести апробацию в двух группах."
        field = first.get_by_label("Сообщение автору")
        field.fill(note)
        first.route(inbox, lambda route: route.fulfill(status=503, json={"detail": "Нет ответа"}), times=1)
        first.get_by_role("button", name="Обновить").click()
        expect(first.get_by_role("alert")).to_contain_text("Нет ответа")
        expect(field).to_have_value(note)
        first.get_by_role("button", name="Повторить запрос").click()
        expect(first.get_by_role("alert")).to_have_count(0)
        first.route(inbox, lambda route: route.fulfill(status=503, json={"detail": "Повторите попытку"}), times=1)
        submit.click()
        expect(first.get_by_role("alert")).to_contain_text("Повторите попытку")
        expect(field).to_have_value(note)
        submit.click()
        expect(first.get_by_text("Заявка на рассмотрении")).to_be_visible()
        second.get_by_role("button", name="Подать заявку").click()
        expect(second.get_by_text("Заявка на рассмотрении")).to_be_visible()
        expect(second.get_by_text(note)).to_be_visible()
        refresh = owner.get_by_role("button", name="Обновить")
        refresh.click()
        decision = owner.get_by_role("button", name="Принять", exact=True)
        expect(decision).to_be_visible()
        expect(owner.get_by_text(note)).to_be_visible()
        row = owner.locator(".application-row").element_handle()
        held = []
        owner.route(inbox, lambda route: held.append(route), times=1)
        with owner.expect_request(inbox):
            refresh.click()
        self.assertTrue(row.evaluate("node => node.isConnected"))
        expect(decision).to_be_visible()
        held[0].continue_()
        expect(refresh).to_have_attribute("aria-busy", "false")
        self.assertTrue(row.evaluate("node => node.isConnected"))
        if directory := os.getenv("FTTC_PROJECT_SCREENSHOTS"):
            owner.screenshot(path=Path(directory) / "66-applications.png", full_page=True, animations="disabled")
        decision.click()
        expect(owner.get_by_text("Новых заявок нет.")).to_be_visible()
        expect(owner.locator(".project-team li")).to_have_count(1)
        first.get_by_role("button", name="Обновить").click()
        expect(first.get_by_text("Вы в команде проекта")).to_be_visible()
        expect(first.get_by_role("heading", name="Команда проекта")).to_have_count(0)
        expect(first.get_by_role("link", name="Связаться с автором")).to_have_attribute("href", CONTACT)
        for page in (owner, first, second):
            self.assertTrue(page.evaluate("window.originalDocument === document"))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        if directory := os.getenv("FTTC_PROJECT_SCREENSHOTS"):
            for page, name in ((owner, "team"), (first, "mobile")):
                page.screenshot(path=Path(directory) / f"66-{name}.png", full_page=True, animations="disabled")
        owner.get_by_role("button", name="Снять с публикации").click()
        expect(owner.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        expect(owner.locator(".project-team li")).to_have_count(1)
        # The periodic refresh can already have removed the project and button.
        hidden = second.get_by_text("Проект недоступен")
        if not hidden.is_visible():
            second.get_by_role("button", name="Обновить").click()
        expect(hidden).to_be_visible()
        expect(second.get_by_text(note)).to_have_count(0)
        expect(second.get_by_role("link", name="Связаться с автором")).to_have_count(0)
        first.goto(url)
        expect(first.get_by_text("Проект недоступен")).to_be_visible()

    def test_stale_author_decision_and_delayed_contact(self):
        author, peer = self.context("teacher-a"), self.context("teacher-b")
        path = self.published_project(author.request)
        url = path.removeprefix("/api")
        self.assertEqual(peer.request.post(path + "/applications", headers=EDIT, data={
            "project_version": 2, "previous_id": None, "message": "SYN-PRIVATE-66",
        }).status, 204)
        owner, other, applicant = author.new_page(), author.new_page(), peer.new_page()
        for page in (owner, other, applicant):
            page.goto(url)
        accept = owner.get_by_role("button", name="Принять", exact=True)
        expect(accept).to_be_visible()
        expect(applicant.get_by_text("SYN-PRIVATE-66")).to_be_visible()
        held = []
        owner.route(BASE + path + "/applications/*", lambda route: held.append(route), times=1)
        with owner.expect_request(BASE + path + "/applications/*"):
            accept.click()
        other.get_by_role("button", name="Снять с публикации").click()
        expect(other.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        held.pop().continue_()
        expect(owner.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        expect(owner.get_by_text("SYN-PRIVATE-66")).to_have_count(0)

        # A 404 for applications must erase the contact before the other GET returns.
        applicant.route(BASE + path, lambda route: held.append(route), times=1)
        with applicant.expect_request(BASE + path):
            applicant.get_by_role("button", name="Обновить").click()
        expect(applicant.get_by_text("Проект недоступен")).to_be_visible()
        held.pop().fulfill(status=503, json={"detail": "SYN-SLOW"})
        expect(applicant.get_by_role("link", name="Связаться с автором")).to_have_count(0)
        expect(applicant.get_by_text("SYN-PRIVATE-66")).to_have_count(0)

        new_contact = CONTACT + "/new"
        edited = author.request.put(path + "?version=3", headers=EDIT,
                                    data=FIELDS | {"contact_url": new_contact})
        self.assertEqual(edited.status, 200)
        self.assertEqual(author.request.put(path + "/publication?version=4", headers=EDIT,
                                            data={"published": True}).status, 200)
        applicant.route(BASE + path, lambda route: held.append(route), times=1)
        with applicant.expect_response(BASE + path + "/applications"), applicant.expect_request(BASE + path):
            applicant.evaluate("window.dispatchEvent(new Event('focus'))")
        contact = applicant.get_by_role("link", name="Связаться с автором")
        expect(contact).to_have_count(0)
        held.pop().continue_()
        expect(contact).to_have_attribute("href", new_contact)
        expect(applicant.get_by_text("Заявка закрыта при снятии проекта с публикации")).to_be_visible()

        applicant.get_by_label("Сообщение автору").fill("SYN-UNSENT-66")
        login = peer.new_page()
        login.goto("/")
        login.get_by_role("button", name="Выйти").click()
        expect(applicant.get_by_role("heading", name="Требуется вход")).to_be_visible()
        login.get_by_role("button", name="Войти как редактор").click()
        expect(applicant.get_by_label("Сообщение автору")).to_have_value("")
        expect(applicant.get_by_text("Заявка закрыта при снятии проекта с публикации")).to_have_count(0)
