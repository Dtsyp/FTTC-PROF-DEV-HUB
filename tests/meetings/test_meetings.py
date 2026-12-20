import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.access_fixtures import ARCHIVE, CURRENT, PLAN
from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:" + os.environ.get("FTTC_MEETINGS_TEST_PORT", "18050")
CONFIG = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
COMMENTS = "/api/meeting-comments"
DATE = "2027-06-18"
AGREED = "Провести открытое занятие по обратной связи."
PRIVATE = "На следующей встрече обсудить наблюдения по занятию."
MANUAL = "Практикум по обратной связи"
RESULT = "Подготовлен комплект упражнений"
EVENT = "Форум преподавателей языков"


def fixture(action):
    subprocess.run([sys.executable, "-m", "app.access_fixtures", CONFIG, action], check=True)


class MeetingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Для приёмки нужна отдельная БД fttc_test")
        cls.enterClassContext(server(CONFIG, BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        fixture("reset")
        with self.db.connect() as conn:
            self.year = conn.scalar(text("SELECT greatest(2026, max(start_year) + 1) FROM hub.plans"))
        self.plans, self.cards = [], []
        self.addCleanup(self.clean)
        self.teacher = self.context("teacher-a")
        self.employee = self.teacher.request.get("/api/me").json()["id"]
        self.base = "/api/employees/" + self.employee
        self.history = self.base + "/meetings"

    def context(self, account=None):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU", viewport={"width": 1360, "height": 960})
        self.addCleanup(ctx.close)
        if account:
            reply = ctx.request.post("/api/auth/local-login", data={"account": account}, headers=SESSION)
            self.assertEqual(reply.status, 204)
        return ctx

    def clean(self):
        with self.db.begin() as conn:
            for plan in self.plans:
                params = {"plan": plan}
                conn.execute(text("DELETE FROM hub.meetings WHERE plan_id = :plan"), params)
                conn.execute(text("""
                    DELETE FROM hub.participation_marks WHERE participation_id IN
                      (SELECT id FROM hub.catalog_participations WHERE plan_id = :plan)
                """), params)
                conn.execute(text("DELETE FROM hub.catalog_participations WHERE plan_id = :plan"), params)
                conn.execute(text("DELETE FROM hub.plans WHERE id = :plan"), params)
            for card in self.cards:
                conn.execute(text("DELETE FROM hub.catalog_cards WHERE id = :card"), {"card": card})
        fixture("reset")

    def plan(self, client, year):
        reply = client.post("/api/plans", headers=EDIT, data={"start_year": year})
        self.assertEqual(reply.status, 201, reply.text())
        plan = reply.json()["id"]
        self.plans.append(plan)
        return plan

    @staticmethod
    def body(plan):
        return {"plan_id": plan, "request_id": str(uuid4()), "meeting_date": DATE,
                "agreements": AGREED, "staff_comment": PRIVATE}

    def create(self, client, body):
        reply = client.post(self.history, headers=EDIT, data=body)
        self.assertEqual(reply.status, 201, reply.text())
        self.assertTrue(reply.json()["created"])
        return reply.json()["id"]

    def stored(self, plan):
        with self.db.connect() as conn:
            return conn.execute(text("""
                SELECT to_jsonb(m), ARRAY(SELECT reader_id::text FROM hub.meeting_comment_readers
                                         WHERE meeting_id = m.id ORDER BY reader_id)
                FROM hub.meetings m WHERE plan_id = :plan ORDER BY id
            """), {"plan": plan}).all()

    def check_list(self, client, path, expected):
        reply = client.get(path)
        self.assertEqual(reply.status, 200, reply.text())
        result = reply.json()
        self.assertEqual(result["total"], len(expected))
        self.assertCountEqual([item["id"] for item in result["items"]], expected)
        return reply

    def closed(self, reply, status=404):
        self.assertEqual(reply.status, status, reply.text())
        self.assertNotIn(AGREED, reply.text())
        self.assertNotIn(PRIVATE, reply.text())

    def test_specific_grants_and_live_sessions(self):
        a, b, admin = [self.context(who).request for who in ("supervisor-a", "supervisor-b", "admin")]
        teacher = self.teacher.request
        plan = self.plan(teacher, self.year)
        own = self.plan(a, self.year)
        body = self.body(plan)
        self.closed(a.post(self.history, headers=EDIT, data=body | {"plan_id": own}))
        self.closed(a.get(self.base + "/annual-plans/" + own))
        self.closed(a.post(self.history, headers=EDIT, data=body | {"plan_id": PLAN}))
        self.closed(a.post(self.history, data=body), 403)
        self.closed(a.post(self.history, data=body, headers=EDIT | {"Origin": "https://example.invalid"}), 403)
        self.assertEqual(self.stored(plan), [])
        first = self.create(a, body)
        second = self.create(a, self.body(plan) | {"staff_comment": "Закрытый текст второй встречи"})
        a_id, b_id = [client.get("/api/me").json()["id"] for client in (a, b)]
        state = self.stored(plan)
        self.assertEqual(len(state), 2)
        self.assertTrue(all(readers == [a_id] for _, readers in state))
        self.assertEqual(next(m for m, _ in state if m["id"] == first)["agreements"], AGREED)
        prior = [ARCHIVE, CURRENT]
        self.check_list(a, self.history, prior + [first, second])
        self.check_list(a, COMMENTS, prior + [first, second])
        self.assertEqual(a.get(COMMENTS + "/" + first).json(),
                         {"id": first, "staff_comment": PRIVATE, "archived": False})
        self.assertEqual(a.get("/api/meetings/" + first).json()["author_id"], a_id)
        legacy = a.get("/api/meetings/" + ARCHIVE).json()
        self.assertEqual(legacy["staff_comment"], "SYN-COMMENT-ARCHIVE")
        for field in ("agreements", "meeting_date", "author_id", "plan_id", "start_year"):
            self.assertIsNone(legacy[field])
        self.closed(a.post(self.history, headers=EDIT, data=body | {"agreements": "Другая запись"}), 409)
        for client in (teacher, b, admin):
            self.closed(client.get(self.history))
            self.check_list(client, COMMENTS, [])
            self.closed(client.get(COMMENTS + "/" + first))
            self.closed(client.get("/api/meetings/" + first))
            self.closed(client.post(self.history, headers=EDIT, data=body))
        self.assertEqual(self.stored(plan), state)

        # The same two cookies remain in use on both sides of the handover.
        fixture("transfer")
        self.closed(a.post(self.history, headers=EDIT, data=body))
        self.closed(a.get(self.base + "/annual-plans/" + plan))
        self.closed(a.get(self.history))
        self.closed(a.get("/api/meetings/" + first))
        self.closed(a.get(COMMENTS + "/" + first))
        self.check_list(a, COMMENTS, [])
        self.assertEqual(b.get(self.base + "/annual-plans/" + plan).json()["id"], plan)
        self.assertEqual(self.stored(plan), state)
        self.check_list(b, self.history, [CURRENT])
        self.check_list(b, COMMENTS, [CURRENT])
        for id_ in (first, second):
            self.closed(b.get("/api/meetings/" + id_))
            self.closed(b.get(COMMENTS + "/" + id_))
        recipient = self.context("supervisor-b").new_page()
        recipient.goto("/meetings")
        recipient.get_by_label("Сотрудник", exact=True).select_option(self.employee)
        recipient.get_by_label("Учебный год", exact=True).select_option(plan)
        expect(recipient.get_by_role("heading", name="План и факт")).to_be_visible()
        recipient.get_by_role("link", name="История встреч", exact=True).click()
        expect(recipient.locator(f'a[href*="{CURRENT}"]')).to_be_visible()
        for hidden in (first, second):
            expect(recipient.locator(f'a[href*="{hidden}"]')).to_have_count(0)
        subprocess.run([sys.executable, "-m", "app.meeting_fixtures", CONFIG, "grant", first], check=True)
        recipient.get_by_role("button", name="Обновить историю").click()
        expect(recipient.locator(f'a[href*="{first}"]')).to_be_visible()
        expect(recipient.locator(f'a[href*="{second}"]')).to_have_count(0)
        recipient.locator(f'a[href*="{first}"]').click()
        expect(recipient.get_by_text(PRIVATE, exact=True)).to_be_visible()
        for path in (self.history, COMMENTS):
            visible = self.check_list(b, path, [CURRENT, first])
            self.assertNotIn("Закрытый текст второй встречи", visible.text())
        self.assertEqual(b.get("/api/meetings/" + first).json()["agreements"], AGREED)
        self.assertEqual(b.get(COMMENTS + "/" + first).json()["staff_comment"], PRIVATE)
        self.closed(b.get("/api/meetings/" + second))
        self.closed(b.get(COMMENTS + "/" + second))
        self.assertEqual({m["id"]: set(readers) for m, readers in self.stored(plan)},
                         {first: {a_id, b_id}, second: {a_id}})
        self.assertEqual(b.post("/api/auth/logout", headers=SESSION).status, 204)
        for path in (self.history, COMMENTS, COMMENTS + "/" + first, "/api/meetings/" + first):
            self.closed(b.get(path), 401)
        self.closed(b.post(self.history, data=self.body(plan), headers=EDIT), 401)
        fixture("reset")
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.meeting_comment_readers WHERE reader_id = :a AND meeting_id = :id"),
                         {"a": a_id, "id": first})
        self.closed(a.post(self.history, headers=EDIT, data=body))
        self.assertEqual({m["id"]: readers for m, readers in self.stored(plan)}, {first: [b_id], second: [a_id]})

    def queued_submissions(self, context, body, *, transfer=False, expire=False):
        cookie = context.cookies()[0]
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def submit():
            request = Request(BASE + self.history, method="POST", data=json.dumps(body).encode(), headers=headers)
            try:
                with urlopen(request, timeout=20) as reply:
                    return reply.status, json.load(reply)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.db.begin() as lock, self.db.connect() as observer:
                lock.execute(text("SELECT 1 FROM hub.supervision WHERE employee_id = :e FOR UPDATE"),
                             {"e": self.employee})
                pid = lock.scalar(text("SELECT pg_backend_pid()"))
                jobs = [pool.submit(submit) for _ in range(2)]
                deadline = time.monotonic() + 10
                while observer.scalar(text("""
                    SELECT count(*) FROM pg_stat_activity
                    WHERE datname = current_database() AND usename = 'fttc_app' AND :pid = ANY(pg_blocking_pids(pid))
                """), {"pid": pid}) < 2:
                    observer.commit()
                    if time.monotonic() > deadline or any(job.done() for job in jobs):
                        self.fail("Два POST не дошли до блокировки назначения")
                    time.sleep(0.03)
                if transfer:
                    lock.execute(text("""
                        UPDATE hub.supervision SET supervisor_id = (SELECT id FROM hub.profiles
                             WHERE subject = 'supervisor-b' AND provider = 'local-synthetic') WHERE employee_id = :e
                    """), {"e": self.employee})
                if expire:
                    lock.execute(text("UPDATE hub.sessions SET expires_at = clock_timestamp() WHERE token_hash = :hash"),
                                 {"hash": hashlib.sha256(cookie["value"].encode("ascii")).digest()})
            return [job.result() for job in jobs]

    def test_replay_and_transfer_while_waiting(self):
        a = self.context("supervisor-a")
        plan = self.plan(self.teacher.request, self.year)
        first = self.body(plan)
        replies = self.queued_submissions(a, first)
        self.assertCountEqual([(code, data["created"]) for code, data in replies], [(201, True), (200, False)])
        self.assertEqual(replies[0][1]["id"], replies[1][1]["id"])
        initial = self.stored(plan)
        self.assertEqual(len(initial), 1)
        denied = self.queued_submissions(a, self.body(plan), transfer=True)
        self.assertEqual([status for status, _ in denied], [404, 404])
        self.assertEqual(self.stored(plan), initial)
        fixture("reset")
        denied = self.queued_submissions(a, self.body(plan), expire=True)
        self.assertEqual([status for status, _ in denied], [401, 401])
        self.assertEqual(self.stored(plan), initial)

    def comparison_fixture(self, track="extra_1"):
        teacher = self.teacher.request
        plan = self.plan(teacher, self.year)
        self.assertEqual(teacher.put(f"/api/plans/{plan}/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_1"]}).status, 204)
        path = f"/api/plans/{plan}/activities"
        manual = teacher.post(path, headers=EDIT, data={"title": MANUAL, "track": "learning",
                                                       "description": "SYN · Первая\nВторая\nТретья",
                              "due_date": "2027-05-10", "kind": "training"}).json()["id"]
        self.assertEqual(teacher.patch(f"{path}/{manual}", headers=EDIT, data={"result": RESULT}).status, 204)
        editor = self.context("editor").request
        card = editor.post("/api/catalog-cards", data={"title": EVENT, "catalog_kind": "external",
                           "source_url": "https://example.invalid/forum", "starts_on": "2027-05-20", "ends_on": None},
                           headers=EDIT).json()
        self.cards.append(card["id"])
        catalog = "/api/catalog-cards/" + card["id"]
        version = editor.put(catalog + "/publication", params={"version": card["version"]},
                                    headers=EDIT, data={"published": True}).json()["version"]
        record = teacher.put(catalog + "/participation", headers=EDIT, data={"plan_id": plan, "card_version": version,
                             "track": track, "kind": "event", "due_date": "2027-05-20"}).json()["id"]
        return plan, catalog, record, editor

    def test_track_summary_archive_retry_and_reassignment(self):
        teacher = self.teacher.request
        plan, _, record, _ = self.comparison_fixture(track="learning")
        path = "/api/plans/" + plan
        comparison = self.base + "/annual-plans/" + plan
        self.assertEqual(teacher.post(path + "/activities", headers=EDIT, data={
            "title": "Открытое занятие", "track": "learning", "kind": "event", "due_date": "2027-05-30",
        }).status, 201)
        mark = f"/api/participations/{record}/mark"
        for _ in range(2):
            reply = teacher.put(mark, headers=EDIT, data={"version": 0, "marked": True})
            self.assertEqual(reply.status, 200)
        newer = self.plan(teacher, self.year + 1)
        boss = self.context("supervisor-a")
        other = self.context("supervisor-b")
        self.closed(other.request.get(comparison))
        rows = teacher.get(path).json()["activities"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(boss.request.get(comparison).json()["activities"], rows)

        personal, page = self.teacher.new_page(), boss.new_page()
        personal.set_viewport_size({"width": 390, "height": 844})
        personal.goto("/plans")
        page.goto(f"/meetings?employee={self.employee}&plan={newer}")
        for view in (personal, page):
            expect(view.get_by_text("Цель пока не указана", exact=False)).to_be_visible()
            block = view.locator(".track-summary")
            expect(block.locator(".track-empty")).to_contain_text("Learning")
            view.get_by_label("Учебный год", exact=True).select_option(plan)
            summary = block.locator("summary")
            expect(summary).to_contain_text("Learning")
            expect(summary).to_contain_text("В плане 3")
            expect(summary).to_contain_text("С результатом 2")
            expect(summary).to_contain_text("Без результата 1")
            expect(summary).to_contain_text("Вручную 1 · Самоотметки 1")
            expect(block.locator(".track-empty")).to_contain_text("Нет активностей")
            expect(block.locator(":scope > *")).to_have_count(2)
            reads = []
            def record_read(req):
                if "/api/" in req.url:
                    reads.append(req.url)

            view.on("request", record_read)
            summary.click()
            expect(block.locator("li")).to_have_count(3)
            expect(block.locator("li").filter(has_text=MANUAL)).to_contain_text(RESULT)
            event = block.locator("li").filter(has_text=EVENT)
            expect(event).to_contain_text("Каталог")
            expect(event).to_contain_text("Отмечено преподавателем")
            expect(event.locator("time")).to_have_attribute("datetime", "2027-05-20")
            self.assertTrue(view.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            view.remove_listener("request", record_read)
            self.assertEqual(reads, [])
        self.assertEqual(personal.locator(".track-summary").inner_text().split(), block.inner_text().split())

        # A slow refresh and a transient failure must preserve the expanded track and the draft.
        node = block.locator("details").element_handle()
        draft = page.get_by_role("textbox", name="Договорённости", exact=True)
        draft.fill(AGREED)
        refresh = page.get_by_role("button", name="Обновить сравнение")
        held = []
        page.route(BASE + comparison, lambda route: held.append(route))
        with page.expect_request(BASE + comparison):
            refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        refresh.click(force=True)
        expect(event).to_be_visible()
        self.assertEqual(len(held), 1)
        held.pop().fulfill(status=503, json={"detail": "Не удалось обновить ИПР"})
        page.unroute(BASE + comparison)
        retry = page.get_by_role("button", name="Повторить запрос")
        expect(retry).to_be_visible()
        expect(draft).to_have_value(AGREED)
        self.assertTrue(node.evaluate("n => n.isConnected && n.open"))

        # The personal tab refreshes via the change signal. The other session retries the comparison.
        edit = self.teacher.new_page()
        edit.goto("/participations/" + record)
        edit.get_by_role("button", name="Снять отметку участия", exact=True).click()
        expect(personal.locator(".track-summary summary")).to_contain_text("Самоотметки 0")
        retry.click()
        expect(summary).to_contain_text("С результатом 1")
        expect(summary).to_contain_text("Без результата 2")
        expect(event).to_contain_text("Без результата")
        self.assertEqual(personal.locator(".track-summary").inner_text().split(), block.inner_text().split())
        self.assertTrue(node.evaluate("n => n.isConnected && n.open"))
        expect(draft).to_have_value(AGREED)

        fixture("transfer")
        refresh.click()
        expect(block).to_have_count(0)
        expect(draft).to_have_count(0)
        self.closed(boss.request.get(comparison))
        self.closed(boss.request.get(path))
        self.assertEqual(other.request.get(comparison).json()["activities"], teacher.get(path).json()["activities"])

    def screenshot(self, page, name):
        if directory := os.environ.get("FTTC_MEETINGS_SCREENSHOTS"):
            page.screenshot(path=Path(directory) / f"50-{name}.png", animations="disabled")

    def test_browser_retries_after_lost_commit_and_failed_background_reads(self):
        plan = self.plan(self.teacher.request, self.year)
        ctx = self.context("supervisor-a")
        page = ctx.new_page()
        page.goto("/meetings")
        page.get_by_label("Сотрудник", exact=True).select_option(self.employee)
        page.get_by_label("Учебный год", exact=True).select_option(plan)
        date = page.get_by_label("Дата встречи", exact=True)
        agreement = page.get_by_role("textbox", name="Договорённости", exact=True)
        comment = page.get_by_role("textbox", name="Служебный комментарий", exact=True)
        date.fill(DATE)
        agreement.fill("   ")
        comment.fill(PRIVATE)
        with page.expect_response(lambda r: r.url == BASE + self.history and r.request.method == "POST") as invalid:
            page.get_by_role("button", name="Сохранить встречу").click()
        self.assertEqual(invalid.value.status, 422)
        expect(comment).to_have_value(PRIVATE)
        expect(agreement).to_be_editable()
        self.assertEqual(self.stored(plan), [])
        agreement.fill(AGREED)
        blocked = []
        offline = False

        def interrupt(route):
            if offline:
                route.abort()
            else:
                blocked.append(route)

        page.route(BASE + "/api/**", interrupt)
        with page.expect_request(lambda r: r.url == BASE + self.history and r.method == "POST"):
            page.get_by_role("button", name="Сохранить встречу").click()
        expect(page.get_by_role("region", name="Новая встреча").get_by_role(
            "button", name="loading Повторить отправку", exact=True)).to_be_visible()
        posting = next(r for r in blocked if r.request.method == "POST")
        committed = posting.fetch()
        self.assertEqual(committed.status, 201)
        meeting = committed.json()["id"]
        initial = self.stored(plan)
        self.assertEqual(len(initial), 1)

        # The server has committed. Lose its reply and also lose each background
        # read used to reconstruct the form when the tab regains focus.
        paths = ["/api/me", "/api/employees", self.base + "/annual-plans", self.base + "/annual-plans/" + plan]
        with ExitStack() as reads:
            for path in paths:
                reads.enter_context(page.expect_request(BASE + path))
            posting.abort()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        offline = True
        for route in blocked:
            if route.request.method == "GET":
                route.abort()
        retry_read = page.get_by_role("button", name="Повторить запрос").first
        expect(retry_read).to_be_visible()
        page.unroute(BASE + "/api/**")
        retry_read.click()
        expect(date).to_have_value(DATE)
        expect(agreement).to_have_value(AGREED)
        expect(comment).to_have_value(PRIVATE)
        with page.expect_response(lambda r: r.url == BASE + self.history and r.request.method == "POST") as replay:
            page.get_by_role("button", name="Повторить отправку", exact=True).click()
        self.assertEqual((replay.value.status, replay.value.json()), (200, {"id": meeting, "created": False}))
        self.assertEqual(replay.value.request.post_data_json, posting.request.post_data_json)
        expect(page.get_by_text("Эта встреча уже сохранена", exact=True)).to_be_visible()
        self.assertEqual(self.stored(plan), initial)

        # An actual assignment denial must remove the confidential fields even
        # when the former supervisor still holds an open form and a live cookie.
        page.get_by_role("button", name="Записать ещё одну встречу").click()
        date.fill(DATE)
        agreement.fill(AGREED)
        comment.fill(PRIVATE)
        fixture("transfer")
        # The denial is final even if the follow-up selector reads stall and the comparison fails.
        delayed = []
        for endpoint in paths[1:3]:
            page.route(BASE + endpoint, lambda route: delayed.append(route))
        page.route(BASE + paths[3], lambda route: route.fulfill(status=503))
        with page.expect_response(lambda r: r.url == BASE + self.history and r.request.method == "POST") as denied:
            page.get_by_role("button", name="Сохранить встречу").click()
        self.closed(denied.value)
        expect(page.locator(".track-summary")).to_have_count(0)
        expect(comment).to_have_count(0)
        expect(agreement).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text(PRIVATE)
        self.assertEqual(self.stored(plan), initial)

    def test_browser_comparison_history_and_revocation(self):
        a = self.context()
        page = a.new_page()
        page.goto("/")
        page.get_by_role("button", name="Войти как руководитель", exact=True).click()
        page.get_by_role("link", name="Встречи 1-на-1", exact=True).click()
        page.get_by_label("Сотрудник", exact=True).select_option(self.employee)
        # Undated #31 meetings are reachable even before the employee creates their first annual plan.
        page.get_by_role("link", name="История встреч", exact=True).click()
        legacy = page.locator(f'a[href*="{ARCHIVE}"]')
        expect(legacy).to_be_visible()
        legacy.click()
        expect(page.get_by_text("SYN-COMMENT-ARCHIVE", exact=True)).to_be_visible()
        plan, catalog, record, editor = self.comparison_fixture()
        page.goto("/meetings")
        page.get_by_label("Сотрудник", exact=True).select_option(self.employee)
        employee_filter = page.get_by_label("Сотрудник", exact=True).element_handle()
        page.get_by_label("Учебный год", exact=True).select_option(plan)
        manual_row = page.get_by_role("row").filter(has_text=MANUAL)
        event_row = page.get_by_role("row").filter(has_text=EVENT)
        expect(manual_row).to_contain_text(RESULT)
        self.assertTrue(employee_filter.evaluate("node => node.isConnected"))
        expect(manual_row).to_contain_text("SYN · Первая")
        manual_row.get_by_role("button", name="Показать полностью").click()
        expect(manual_row.get_by_role("button", name="Свернуть")).to_be_visible()
        expect(manual_row.get_by_role("button", name="Изменить описание")).to_have_count(0)
        expect(event_row).to_have_count(1)
        comparison = self.base + "/annual-plans/" + plan

        def refresh(marked):
            with page.expect_response(BASE + comparison) as response:
                page.get_by_role("button", name="Обновить сравнение").click()
            rows = response.value.json()["activities"]
            self.assertCountEqual([(r["source"], r["title"], r["result"]) for r in rows], [
                ("manual", MANUAL, RESULT), ("catalog", EVENT, "отмечено преподавателем" if marked else None),
            ])
            expect(event_row).to_have_count(1)
            expect(manual_row).to_contain_text(RESULT)

        refresh(False)
        personal = self.teacher.new_page()
        personal.goto("/participations/" + record)
        personal.get_by_role("button", name="Отметить участие", exact=True).click()
        expect(personal.get_by_role("button", name="Снять отметку участия", exact=True)).to_be_visible()
        refresh(True)
        expect(event_row).to_contain_text("отмечено преподавателем", ignore_case=True)
        self.screenshot(page, "comparison")
        version = editor.get(catalog).json()["version"]
        self.assertEqual(editor.patch(catalog, params={"version": version}, headers=EDIT,
                                       data={"title": "Новая программа форума"}).status, 200)
        self.assertEqual(editor.put(catalog + "/publication", params={"version": version + 1},
                                    headers=EDIT, data={"published": False}).status, 200)
        refresh(True)
        personal.get_by_role("button", name="Снять отметку участия", exact=True).click()
        expect(personal.get_by_role("button", name="Отметить участие", exact=True)).to_be_visible()
        refresh(False)
        expect(event_row).not_to_contain_text("отмечено преподавателем", ignore_case=True)

        page.get_by_label("Дата встречи", exact=True).fill(DATE)
        page.get_by_label("Договорённости", exact=True).fill(AGREED)
        page.get_by_label("Служебный комментарий", exact=True).fill(PRIVATE)
        with page.expect_response(lambda r: r.url == BASE + self.history and r.request.method == "POST") as save:
            page.get_by_role("button", name="Сохранить встречу").click()
        self.assertEqual(save.value.status, 201)
        meeting = save.value.json()["id"]
        expect(page.get_by_text("Встреча сохранена", exact=True)).to_be_visible()
        with page.expect_response(lambda r: r.url == BASE + self.history and r.request.method == "POST") as repeat:
            page.get_by_role("button", name="Повторить отправку").click()
        self.assertEqual((repeat.value.status, repeat.value.json()), (200, {"id": meeting, "created": False}))
        expect(page.get_by_text("Эта встреча уже сохранена", exact=False)).to_be_visible()
        state = self.stored(plan)
        self.assertEqual(len(state), 1)
        data, readers = state[0]
        self.assertEqual((data["employee_id"], data["author_id"], data["plan_id"], data["meeting_date"],
                          data["agreements"], data["staff_comment"], readers),
                         (self.employee, a.request.get("/api/me").json()["id"], plan, DATE, AGREED, PRIVATE,
                          [data["author_id"]]))

        new_plan = self.plan(self.teacher.request, self.year + 1)
        page.goto("/")
        page.get_by_role("button", name="Выйти", exact=True).click()
        page.get_by_role("button", name="Войти как руководитель", exact=True).click()
        page.get_by_role("link", name="Встречи 1-на-1", exact=True).click()
        page.get_by_label("Сотрудник", exact=True).select_option(self.employee)
        page.get_by_label("Учебный год", exact=True).select_option(new_plan)
        clean = a.request.get(self.base + "/annual-plans/" + new_plan).json()
        self.assertEqual((clean["activities"], clean["goal"]), ([], ""))
        self.assertEqual([t["code"] for t in clean["tracks"] if t["selected"]], ["learning"])
        expect(manual_row).to_have_count(0)
        page.get_by_role("link", name="История встреч", exact=True).click()
        expect(page.get_by_text(AGREED, exact=True)).to_be_visible()
        self.screenshot(page, "history")
        page.locator(f'a[href*="{meeting}"]').click()
        expect(page.get_by_text(AGREED, exact=True)).to_be_visible()
        expect(page.get_by_text(PRIVATE, exact=True)).to_be_visible()
        self.assertEqual(a.request.get("/api/meetings/" + meeting).json()["start_year"], self.year)

        # Switch account in another tab while the reader remains on the confidential page.
        cabinet = a.new_page()
        cabinet.goto("/")
        cabinet.get_by_role("button", name="Выйти", exact=True).click()
        expect(page.get_by_text(PRIVATE, exact=True)).to_have_count(0)
        # Session changes reload other tabs. Wait for each real view before navigating again.
        expect(page.get_by_role("heading", name="Требуется вход")).to_be_visible()
        cabinet.get_by_role("button", name="Войти как преподаватель", exact=True).click()
        denied = page.get_by_role("heading", name="Раздел недоступен")
        expect(denied).to_be_visible()
        expect(page.get_by_text(PRIVATE, exact=True)).to_have_count(0)
        page.reload()
        expect(denied).to_be_visible()
        expect(page.get_by_text(AGREED, exact=True)).to_have_count(0)
        self.closed(a.request.get("/api/meetings/" + meeting))
        cabinet.get_by_role("button", name="Выйти", exact=True).click()
        expect(page.get_by_role("heading", name="Требуется вход")).to_be_visible()
        cabinet.get_by_role("button", name="Войти как руководитель", exact=True).click()
        expect(page.get_by_text(PRIVATE, exact=True)).to_be_visible()
        page.goto("/meetings/" + meeting)
        expect(page.get_by_text(PRIVATE, exact=True)).to_be_visible()
        cabinet.goto(f"/meetings?employee={self.employee}&plan={plan}")
        expect(cabinet.get_by_role("row").filter(has_text=MANUAL)).to_be_visible()
        fixture("transfer")
        cabinet.get_by_role("button", name="Обновить сравнение").click()
        expect(cabinet.get_by_role("row").filter(has_text=MANUAL)).to_have_count(0)
        expect(cabinet.locator(f'#meeting-employee option[value="{self.employee}"]')).to_have_count(0)
        expect(cabinet.get_by_label("Учебный год", exact=True)).to_have_count(0)
        # An automatic refetch may already have removed the confidential view.
        revoked = page.get_by_role("heading", name="Встреча недоступна")
        if not revoked.is_visible():
            page.get_by_role("button", name="Обновить запись").click()
        expect(revoked).to_be_visible()
        expect(page.get_by_text(PRIVATE, exact=True)).to_have_count(0)
        expect(page.get_by_text(AGREED, exact=True)).to_have_count(0)
        self.closed(a.request.get(comparison))
        self.assertEqual(self.stored(plan), state)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT count(*), count(*) FILTER (WHERE result IS NOT NULL)
                FROM hub.annual_activities WHERE plan_id = :plan
            """), {"plan": plan}).one(), (2, 1))
            self.assertEqual(conn.execute(text("""
                SELECT version, marked FROM hub.participation_marks WHERE participation_id = :id ORDER BY version
            """), {"id": record}).all(), [(1, True), (2, False)])
