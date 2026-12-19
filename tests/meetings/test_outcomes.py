"""The release boundary is exercised over real HTTP and PostgreSQL."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import unittest
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from sqlalchemy import create_engine, text

from app.database import database_url
from tests.http_server import server
from tests.meetings.test_meetings import EDIT, SESSION, CONFIG, CURRENT, fixture

BASE = "http://127.0.0.1:" + os.environ.get("FTTC_OUTCOMES_TEST_PORT", "18052")
LINE = dict(kind="recommendation", text="Провести открытое занятие", responsible="employee",
            reason="Практика формирующего оценивания", due_date="2027-07-01", status="active", track="learning")
PRIVATE = "SYN-HIDDEN-LINE"
BODY = {"version": 0, "lines": [LINE, dict(LINE, text=PRIVATE)]}
SHARED = ["responsible", "due_date", "status", "track", "reason"]
SELECT = {"version": 1, "target_year": 2027, "selected": [0], "fields": {"0": SHARED}}


def pending_route(page, held):
    # Playwright can dispatch request before the interception callback.
    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    if not held:
        raise AssertionError("Запрос итогов не дошёл до обработчика")
    return held.pop()


class OutcomeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется fttc_test")
        cls.enterClassContext(server(CONFIG, BASE))
        cls.browser = cls.enterClassContext(sync_playwright()).chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def login(self, account, url=BASE):
        ctx = self.browser.new_context(base_url=url, locale="ru-RU", viewport={"width": 1360, "height": 960})
        self.addCleanup(ctx.close)
        self.assertEqual(ctx.request.post("/api/auth/local-login", headers=SESSION, data={"account": account}).status, 204)
        return ctx

    def setUp(self):
        fixture("reset")
        self.teacher = self.login("teacher-a")
        self.author = self.login("supervisor-a")
        self.api = self.author.request
        self.reader = self.teacher.request
        self.employee = self.reader.get("/api/me").json()["id"]
        with self.db.connect() as conn:
            year = conn.scalar(text("SELECT greatest(2026, max(start_year) + 1) FROM hub.plans"))
        self.year = year
        self.plan = self.reader.post("/api/plans", headers=EDIT, data={"start_year": year}).json()["id"]
        self.addCleanup(self.cleanup_data)
        self.history = f"/api/employees/{self.employee}/meetings"
        self.body = dict(plan_id=self.plan, request_id=str(uuid4()), meeting_date="2027-06-18",
                         agreements="SYN-OLD", staff_comment="SYN-STAFF")
        self.meeting = self.api.post(self.history, headers=EDIT, data=self.body).json()["id"]
        self.path = "/api/meetings/" + self.meeting + "/outcomes"

    def cleanup_data(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.meetings WHERE plan_id = :id"), {"id": self.plan})
            conn.execute(text("DELETE FROM hub.plans WHERE id = :id"), {"id": self.plan})
        fixture("reset")

    def save(self, body=BODY, status=204):
        response = self.api.put(self.path + "/draft", data=body, headers=EDIT)
        self.assertEqual(response.status, status, response.text())

    def post(self, path, body, status=204, client=None):
        response = (client or self.api).post(path, data=body, headers=EDIT)
        self.assertEqual(response.status, status, response.text())

    def read(self, path="/api/outcomes"):
        reply = self.reader.get(path)
        self.assertEqual(reply.status, 200, reply.text())
        self.assertEqual(reply.headers["cache-control"], "no-store")
        for marker in [PRIVATE, "SYN-STAFF", "SYN-OLD", "selected", "author_id", "hidden", "version"]:
            self.assertNotIn(marker, reply.text())
        return reply.json()


class OutcomeTest(OutcomeCase):
    def test_release_and_reply(self):
        for bad in ({"due_date": None}, {"responsible": "admin"}, {"reason": " "}, {"status": "bad"},
                    {"text": ""}, {"track": "other"}, {"card_id": str(uuid4())}, {"staff_comment": "no"}):
            self.save({"version": 0, "lines": [LINE | bad]}, 422)
        self.save()
        self.save(status=409)
        self.assertEqual(self.read(), [])
        self.post(self.path + "/publish", SELECT)
        item, = self.read()
        self.assertEqual(len(item["lines"]), 1)
        self.assertEqual(item["lines"][0]["text"], LINE["text"])
        link = "/api/outcomes/" + item["id"]
        self.post(link + "/feedback", {"revision": 0, "message": "Согласен"}, client=self.reader)
        self.assertFalse(self.read(link)["acknowledged"])
        self.post(link + "/ack", {"revision": 0}, client=self.reader)
        self.post(self.path + "/publish", SELECT)
        self.post(self.path + "/publish", dict(SELECT, selected=[1], fields={"1": []}), 409)
        item, = self.read()
        self.assertTrue(item["acknowledged"])
        self.assertEqual(item["feedback"], "Согласен")
        self.assertEqual(self.api.get(self.path).json()["release"]["feedback"], "Согласен")
        self.save({"version": 1, "lines": [dict(LINE, text="Новая версия")]})
        self.assertEqual(self.read(link), item)
        approval = dict(SELECT, version=2, previous_release=item["id"], previous_revision=0)
        self.post(self.path + "/hide", dict(release_id=item["id"], revision=0, line=0))
        self.post(self.path + "/publish", approval, 409)
        self.assertEqual(self.read(), [])
        approval["previous_revision"] = 1
        self.post(self.path + "/publish", approval)
        self.assertEqual(self.reader.get(link).status, 404)
        current, = self.read()
        self.assertIsNone(current["feedback"])
        change = dict(release_id=current["id"], revision=0, line=0)
        self.post(self.path + "/withdraw", change)
        self.assertTrue(self.read()[0]["lines"][0]["withdrawn"])
        self.post(self.path + "/hide", change, 409)
        self.post(self.path + "/hide", dict(change, revision=1))
        self.post(self.path + "/publish", approval)
        self.assertEqual(self.read(), [])
        self.assertEqual(self.reader.get("/api/outcomes/" + current["id"]).status, 404)

    def test_live_rights(self):
        self.save()
        self.post(self.path + "/publish", SELECT)
        link = "/api/outcomes/" + self.read()[0]["id"]
        for account in ("teacher-b", "admin", "supervisor-b"):
            other = self.login(account).request
            for path in (link, link + "/print", self.path, self.path + "/history"):
                self.assertEqual(other.get(path).status, 404)
            self.post(self.path + "/publish", SELECT, 404, other)
            self.post(link + "/ack", {"revision": 0}, 404, other)
        self.assertEqual(self.reader.get(self.path).status, 404)
        self.assertEqual(self.reader.get("/api/meetings/" + self.meeting).status, 404)
        self.assertEqual(self.api.get("/api/meetings/" + CURRENT + "/outcomes").status, 404)
        fixture("transfer")
        with self.db.begin() as conn:
            conn.execute(text("""
                INSERT INTO hub.meeting_comment_readers (reader_id, meeting_id)
                SELECT supervisor_id, :meeting FROM hub.supervision WHERE employee_id = :employee
            """), {"meeting": self.meeting, "employee": self.employee})
        for client in (self.api, self.login("supervisor-b").request):
            self.assertEqual(client.get(self.path).status, 404)
            self.post(self.path + "/publish", SELECT, 404, client)
        self.assertEqual(self.reader.get(link).status, 404)
        self.assertEqual(self.read(), [])

    def test_legacy_replay(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.outcome_sets WHERE meeting_id = :id"), {"id": self.meeting})
        self.assertFalse(self.api.post(self.history, headers=EDIT, data=self.body).json()["created"])
        self.assertEqual(self.api.get(self.path).status, 404)
        self.save(status=404)

    def test_fields_print_history_and_inbox(self):
        self.save()
        grant = dict(SELECT, fields={"0": ["due_date", "reason"]})
        for invalid in ({"0": ["staff_comment"]}, {"0": ["text"]}, {"1": []}, {"0": ["status", "status"]},
                        {"0": ["card_id"]}, {}):
            self.post(self.path + "/publish", dict(SELECT, fields=invalid), 422)
        self.post(self.path + "/publish", grant)
        self.post(self.path + "/publish", SELECT, 409)
        self.post(self.path + "/publish", dict(grant, target_year=2028), 409)
        item, = self.read()
        link = "/api/outcomes/" + item["id"]
        inbox = "/api/outcomes/inbox"
        self.assertEqual(self.read(inbox), {"unread": 1, "items": [
            {"id": item["id"], "revision": 0, "acknowledged": False}]})
        self.post(link + "/ack", {"revision": 0}, client=self.reader)
        self.post(link + "/feedback", {"revision": 0, "message": "Ответ"}, client=self.reader)
        self.assertEqual(self.read(inbox)["unread"], 0)
        self.assertNotIn("feedback", self.read(link + "/print"))
        visible = {"kind", "text", "withdrawn", "reason", "due_date"}
        self.assertEqual(set(item["lines"][0]), visible)
        change = dict(release_id=item["id"], line=0)
        for rev, field in enumerate(["reason", "due_date"]):
            self.post(self.path + "/hide", dict(change, revision=rev, field=field))
            self.post(self.path + "/publish", grant)
            visible.remove(field)
            for data in (self.read()[0], self.read(link), self.read(link + "/print")):
                self.assertEqual(set(data["lines"][0]), visible)
                self.assertNotIn(LINE[field], str(data))
            self.assertEqual(self.read(inbox)["unread"], 1)
        self.post(self.path + "/hide", dict(change, revision=2, field="reason"), 404)
        self.post(self.path + "/hide", dict(change, revision=2))
        self.assertEqual(self.read(inbox), {"unread": 0, "items": []})
        self.assertEqual(self.reader.get(link + "/print").status, 404)
        self.assertEqual(self.reader.get(self.path + "/history").status, 404)
        record, = self.api.get(self.path + "/history").json()
        self.assertEqual([c["field"] for c in record["changes"]], ["reason", "due_date", None])
        self.assertEqual(record["replies"][-1]["message"], "Ответ")
        self.assertEqual(record["target_year"], 2027)
        self.assertIn(record["transfer_status"], ("applied", "conflict"))
        fixture("transfer")
        self.assertEqual(self.api.get(self.path + "/history").status, 404)

    def test_provider_separation(self):
        self.save()
        self.post(self.path + "/publish", SELECT)
        link = "/api/outcomes/" + self.read()[0]["id"]
        author = self.api.get("/api/me").json()["id"]
        def set_provider(provider):
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET provider=:p WHERE id=:id"), {"p": provider, "id": author})
        self.addCleanup(set_provider, "local-synthetic")
        set_provider("test-other-provider")
        self.assertEqual(self.reader.get(link).status, 404)
        self.assertEqual(self.reader.get(link + "/print").status, 404)
        self.post(link + "/ack", {"revision": 0}, 404, self.reader)

    def test_browser_selected_only_retry_and_revocation(self):
        def shot(page, name):
            if root := os.environ.get("FTTC_OUTCOME_SCREENSHOTS"):
                page.screenshot(path=f"{root}/52-{name}.png", full_page=True, animations="disabled")

        author = self.author.new_page()
        author.set_default_timeout(6000)
        author.goto("/meetings/" + self.meeting)
        author.get_by_text("Подготовить итоги").click()
        author.get_by_role("combobox", name="Вид", exact=True).select_option("recommendation")
        author.get_by_label("Текст", exact=True).fill(LINE["text"])
        author.get_by_label("Основание", exact=True).fill(LINE["reason"])
        author.get_by_role("combobox", name="Статус", exact=True).select_option("active")
        author.get_by_label("Срок", exact=True).fill(LINE["due_date"])
        author.get_by_role("combobox", name="Трек", exact=True).select_option("learning")
        author.get_by_text("Добавить строку").click()
        author.get_by_label("Текст", exact=True).last.fill(PRIVATE)
        author.get_by_label("Срок", exact=True).last.fill("2027-06-01")
        author.get_by_text("Сохранить черновик").click()
        author.get_by_text("Включить строку 1").click()
        author.get_by_role("button", name="Открыть все поля").click()
        author.get_by_label("Начало целевого учебного года").fill("2027")
        author.get_by_text("Предпросмотр").click()
        for marker in (PRIVATE, "SYN-STAFF", "SYN-OLD"):
            expect(author.locator("body")).not_to_contain_text(marker)
        shot(author, "preview")
        author.get_by_text("Опубликовать выбранное").click()
        expect(author.get_by_text("Доступно сотруднику")).to_be_visible()
        item, = self.read()
        link = "/outcomes/" + item["id"]
        teacher = self.teacher.new_page()
        documents = []
        teacher.on("request", lambda r: documents.append(r.url) if r.resource_type == "document" else None)
        teacher.goto("/")
        teacher.get_by_role("link", name="Итоги встреч", exact=True).click()
        title = teacher.get_by_text(LINE["text"], exact=True)
        expect(title).to_be_visible()
        for marker in (PRIVATE, "SYN-STAFF", "SYN-OLD"):
            expect(teacher.locator("body")).not_to_contain_text(marker)
        held = []
        teacher.route(BASE + "/api/outcomes", lambda route: held.append(route))
        refresh = teacher.get_by_text("Обновить итоги")
        original = title.element_handle()
        with teacher.expect_request(BASE + "/api/outcomes"):
            refresh.click()
        expect(title).to_be_visible()
        pending_route(teacher, held).continue_()
        expect(teacher.locator(".refresh")).to_have_attribute("aria-busy", "false")
        self.assertTrue(original.evaluate("node => node.isConnected"))
        with teacher.expect_request(BASE + "/api/outcomes"):
            refresh.click()
        pending_route(teacher, held).fulfill(status=503, json={"detail": "Временная ошибка"})
        expect(title).to_have_count(0)
        teacher.unroute(BASE + "/api/outcomes")
        teacher.get_by_text("Повторить запрос").click()
        expect(title).to_be_visible()
        self.assertEqual(len(documents), 1)
        shot(teacher, "teacher")
        teacher.get_by_text("Подтвердить ознакомление").click()
        expect(teacher.get_by_text("Ознакомление подтверждено")).to_be_visible()
        teacher.get_by_label("Отклик руководителю").fill("Предлагаю обсудить формат занятия на следующей неделе.")
        teacher.route(BASE + "/api/outcomes", lambda route: route.fulfill(status=503, json={"detail": "Ошибка"}), times=1)
        refresh.click()
        teacher.get_by_text("Повторить запрос").click()
        expect(teacher.get_by_label("Отклик руководителю")).to_have_value("Предлагаю обсудить формат занятия на следующей неделе.")
        teacher.get_by_text("Отправить отклик").click()
        expect(teacher.get_by_text("Ваш отклик")).to_be_visible()
        self.post(self.path + "/publish", SELECT)
        self.assertEqual(self.read()[0]["id"], item["id"])
        author.get_by_text("Обновить итоги").click()
        expect(author.get_by_text("Отклик сотрудника")).to_be_visible()
        shot(author, "author")
        mobile = self.teacher.new_page()
        mobile.set_viewport_size({"width": 390, "height": 844})
        mobile.goto(link)
        expect(mobile.get_by_text("Ваш отклик")).to_be_visible()
        self.assertTrue(mobile.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        shot(mobile, "mobile")
        author.get_by_text("Отозвать рекомендацию").click()
        expect(author.get_by_text("Рекомендация отозвана")).to_be_visible()
        mobile.get_by_text("Обновить итоги").click()
        expect(mobile.get_by_text("Рекомендация отозвана")).to_be_visible()
        author.get_by_text("Скрыть от сотрудника").click()
        expect(author.get_by_text("Доступ снят")).to_be_visible()
        self.assertEqual(self.reader.get("/api" + link).status, 404)
        expect(mobile.get_by_text("Эти итоги недоступны.")).to_be_visible(timeout=12000)
        expect(title).to_have_count(0, timeout=12000)
        shot(mobile, "revoked")

    def test_partial_hide_and_live_card(self):
        editor = self.login("editor").request
        cards = "/api/catalog-cards"
        card = editor.post(cards, headers=EDIT, data={
            "title": "Методический семинар", "catalog_kind": "internal", "source_url": "https://example.invalid/course",
            "starts_on": None, "ends_on": None,
        }).json()
        card_id = card["id"]

        def remove():
            with self.db.begin() as conn:
                conn.execute(text("DELETE FROM hub.catalog_cards WHERE id = :id"), {"id": card_id})

        self.addCleanup(remove)

        def publish_card(published):
            path = cards + "/" + card_id
            result = editor.put(path + "/publication", headers=EDIT, data={"published": published},
                                params={"version": editor.get(path).json()["version"]})
            self.assertEqual(result.status, 200, result.text())

        publish_card(True)
        self.save({"version": 0, "lines": [dict(LINE, card_id=card_id), dict(LINE, text="Вторая строка")]})
        publish_card(False)
        approval = dict(SELECT, selected=[0, 1], fields={"0": ["card_id"], "1": []})
        self.post(self.path + "/publish", approval, 422)
        publish_card(True)
        self.post(self.path + "/publish", approval, 409)
        approval["card_versions"] = {"0": self.api.get(self.path).json()["card_versions"][card_id]}
        self.post(self.path + "/publish", approval)
        item, = self.read()
        self.assertEqual(item["lines"][0]["card_id"], card_id)
        publish_card(False)
        link = "/api/outcomes/" + item["id"]
        self.assertNotIn("card_id", self.read(link)["lines"][0])
        publish_card(True)
        self.assertNotIn("card_id", self.read(link)["lines"][0])
        self.post(self.path + "/hide", dict(release_id=item["id"], revision=0, line=0))
        self.post(link + "/ack", {"revision": 0}, 409, self.reader)
        self.assertEqual([line["text"] for line in self.read(link)["lines"]], ["Вторая строка"])
        self.post(link + "/ack", {"revision": 1}, client=self.reader)

    def test_browser_draft_retry_and_rights(self):
        page = self.author.new_page()
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto("/meetings/" + self.meeting)
        page.get_by_text("Подготовить итоги").click()
        field = page.get_by_role("textbox", name="Текст", exact=True)
        field.fill("Несохранённый ввод")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.route(BASE + self.path, lambda route: route.fulfill(status=503, json={"detail": "Нет связи"}), times=1)
        page.get_by_text("Обновить итоги").click()
        page.get_by_text("Повторить запрос").click()
        expect(field).to_have_value("Несохранённый ввод")
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.meeting_comment_readers WHERE meeting_id = :id"), {"id": self.meeting})
        page.get_by_text("Обновить итоги").click()
        expect(page.get_by_text("Встреча недоступна")).to_be_visible()
        expect(page.locator("body")).not_to_contain_text("SYN-STAFF")
        self.save(status=404)
        self.assertEqual(self.api.get(self.path).status, 404)

    def test_concurrent_drafts_and_publications(self):
        cookie, = self.author.cookies()
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def submit(method, action, data):
            request = Request(BASE + self.path + action, method=method, data=json.dumps(data).encode(), headers=headers)
            try:
                with urlopen(request, timeout=10) as result:
                    return result.status
            except HTTPError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(submit, "PUT", "/draft", BODY) for _ in range(2)]
            self.assertEqual(sorted(job.result() for job in jobs), [204, 409])
            jobs = [pool.submit(submit, "POST", "/publish", SELECT) for _ in range(2)]
            self.assertEqual([job.result() for job in jobs], [204, 204])
        self.assertEqual(len(self.read()), 1)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.outcome_releases WHERE meeting_id = :id"),
                                         {"id": self.meeting}), 1)

    def test_browser_delayed_response_and_profile_switch(self):
        self.save()
        self.post(self.path + "/publish", SELECT)
        item, = self.read()
        page = self.teacher.new_page()
        page.set_default_timeout(7000)
        held = []
        page.route(BASE + "/api/outcomes", lambda route: held.append(route), times=1)
        with page.expect_request(BASE + "/api/outcomes"):
            page.goto("/outcomes")
        delayed = pending_route(page, held)
        stale = delayed.fetch()
        self.assertEqual(stale.status, 200)
        self.post(self.path + "/hide", dict(release_id=item["id"], revision=0, line=0))
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.get_by_text("Опубликованных итогов пока нет.")).to_be_visible()
        delayed.fulfill(response=stale)
        expect(page.get_by_text(LINE["text"])).to_have_count(0)
        self.save(dict(BODY, version=1))
        self.post(self.path + "/publish", dict(SELECT, version=2, previous_release=item["id"], previous_revision=1))
        page.get_by_text("Обновить итоги").click()
        expect(page.get_by_text(LINE["text"])).to_be_visible()
        other = self.teacher.new_page()
        other.goto("/")
        other.get_by_role("button", name="Выйти").click()
        expect(page.get_by_text("Требуется вход")).to_be_visible()
        other.get_by_text("Войти под профилем преподавателя Б").click()
        expect(page.get_by_text("Опубликованных итогов пока нет.")).to_be_visible()
        expect(page.get_by_text(LINE["text"])).to_have_count(0)

    def test_return_offline_after_revocation(self):
        self.save()
        self.post(self.path + "/publish", SELECT)
        item, = self.read()
        page = self.teacher.new_page()
        page.goto("/outcomes")
        line = page.get_by_text(LINE["text"], exact=True)
        expect(line).to_be_visible()

        def set_hidden(value):
            page.evaluate("""hidden => {
                Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                document.dispatchEvent(new Event('visibilitychange'));
            }""", value)

        set_hidden(True)
        expect(line).to_have_count(0)
        self.teacher.set_offline(True)
        self.post(self.path + "/hide", dict(release_id=item["id"], revision=0, line=0))
        set_hidden(False)
        expect(page.get_by_text("Повторить запрос")).to_be_visible()
        expect(line).to_have_count(0)
        self.teacher.set_offline(False)
        expect(page.get_by_text("Опубликованных итогов пока нет.")).to_be_visible()

    def test_browser_field_choice_print_and_history(self):
        self.save()
        author = self.author.new_page()
        author.set_default_timeout(7000)
        author.goto("/meetings/" + self.meeting)
        author.get_by_text("Включить строку 1").click()
        author.get_by_role("checkbox", name="Основание", exact=True).check()
        author.get_by_role("checkbox", name="Срок", exact=True).check()
        author.get_by_label("Начало целевого учебного года").fill("2029")
        if root := os.environ.get("FTTC_OUTCOME_SCREENSHOTS"):
            author.screenshot(path=f"{root}/52-prod-fields.png", full_page=True, animations="disabled")
        author.get_by_text("Предпросмотр").click()
        for hidden in [True, False]:
            author.evaluate("""hidden => {
                Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
                document.dispatchEvent(new Event('visibilitychange'));
            }""", hidden)
            expect(author.get_by_text("Как увидит сотрудник")).to_have_count(0 if hidden else 1)
        expect(author.locator(".outcome-list")).to_contain_text("2029/2030")
        expect(author.locator(".outcome-list")).to_contain_text(LINE["reason"])
        expect(author.locator(".outcome-list")).not_to_contain_text("Learning")
        author.get_by_text("Опубликовать выбранное").click()
        expect(author.get_by_text("Доступно сотруднику")).to_be_visible()
        reader = self.teacher.new_page()
        reader.set_default_timeout(7000)
        reader.goto("/")
        reader.get_by_role("link", name="Новые итоги встреч · 1").click()
        expect(reader.get_by_text(LINE["text"], exact=True)).to_be_visible()
        expect(reader.locator("main")).not_to_contain_text("Learning")
        author.get_by_text("Управлять доступом к полям").click()
        author.get_by_text("Скрыть · Основание").click()
        expect(author.locator(".outcome-list")).not_to_contain_text(LINE["reason"])
        reader.evaluate("() => { window.print = () => { window.snapshot = document.body.innerText } }")
        self.assertIsNone(reader.evaluate("window.snapshot ?? null"))
        reader.emulate_media(media="print")
        self.assertNotIn(LINE["text"], reader.locator("body").inner_text())
        reader.get_by_text("Распечатать итоги").evaluate("button => button.click()")
        reader.wait_for_function("window.snapshot !== undefined")
        printed = reader.evaluate("window.snapshot")
        self.assertIn(LINE["text"], printed)
        for private in (LINE["reason"], "SYN-STAFF", PRIVATE, "Отклик руководителю", "Learning"):
            self.assertNotIn(private, printed)
        reader.emulate_media(media="screen")
        expect(reader.locator("main")).not_to_contain_text(LINE["reason"])
        expect(reader.get_by_text(LINE["text"], exact=True)).to_be_visible()
        author.get_by_text("История публикаций").click()
        expect(author.locator(".outcome-log")).to_contain_text("Скрыто поле «Основание»")
        if root := os.environ.get("FTTC_OUTCOME_SCREENSHOTS"):
            author.screenshot(path=f"{root}/52-prod-history.png", full_page=True, animations="disabled")
