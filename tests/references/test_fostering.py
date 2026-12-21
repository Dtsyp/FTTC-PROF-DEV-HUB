"""Real HTTP and PostgreSQL. The two teachers initially have different supervisors."""
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from app.seed import seed_profiles
from tests.http_server import server
from tests.references.test_references import BASE, change, login, request


class AllocationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Use fttc_test only")
            seed_profiles(conn)
        cls.enterClassContext(server("local-login.example.toml", BASE))

    def setUp(self):
        self.admin = login("admin")
        self.teachers = [login("teacher-a"), login("teacher-b")]
        self.leads = [login("supervisor-a"), login("supervisor-b")]
        self.people = [request(t, "/me")[1]["id"] for t in self.teachers]
        self.managers = [request(t, "/me")[1]["id"] for t in self.leads]
        self.code = "ref_" + uuid4().hex
        self.reference = "/references/fostering/" + self.code
        self.plans = []
        with self.db.begin() as conn:
            self.prior = conn.execute(text("""
                SELECT employee_id,supervisor_id FROM hub.supervision WHERE employee_id=ANY(CAST(:ids AS uuid[]))
            """), {"ids": self.people}).all()
            for person, lead in zip(self.people, self.managers):
                conn.execute(text("""
                    INSERT INTO hub.supervision(employee_id,supervisor_id) VALUES (:person,:lead)
                    ON CONFLICT(employee_id) DO UPDATE SET supervisor_id=excluded.supervisor_id
                """), dict(person=person, lead=lead))
        self.addCleanup(self.cleanup)
        self.edit(0, 1)
        for actor in self.teachers:
            status, row = request(actor, "/plans", {"start_year": 2085}, "POST")
            self.assertEqual(status, 201, row)
            self.plans.append("/plans/" + row["id"])
            pick = dict(category="fostering", code=self.code, version=1)
            self.assertEqual(request(actor, self.plans[-1] + "/annual", {
                "expected_version": 0, "data": {"choices": [pick]}}, "PUT")[0], 204)

    def cleanup(self):
        with self.db.begin() as conn:
            for plan in self.plans:
                conn.execute(text("DELETE FROM hub.plans WHERE id=:id"), {"id": plan.split("/")[-1]})
            conn.execute(text("DELETE FROM taxonomy.versions WHERE category='fostering' AND code=:code"),
                         {"code": self.code})
            conn.execute(text("DELETE FROM hub.supervision WHERE employee_id=ANY(CAST(:ids AS uuid[]))"),
                         {"ids": self.people})
            for person, lead in self.prior:
                conn.execute(text("INSERT INTO hub.supervision(employee_id,supervisor_id) VALUES (:person,:lead)"),
                             dict(person=person, lead=lead))

    def edit(self, revision, capacity, active=True, expected=204):
        data = change("SYN Практикум" if not revision else "SYN Мастерская", revision, active,
                      year=2085, capacity=capacity, staffing="3 + редактор")
        status, response = request(self.admin, self.reference, data, "PUT")
        self.assertEqual(status, expected, response)

    def act(self, who, index, action, revision):
        path = self.plans[index] + "/fostering/" + self.code
        return request(who, path, dict(action=action, expected_revision=revision, annual_version=1,
                                       task_version=1), "PUT")[0]

    def test_last_place_across_managers_and_versions(self):
        for i, teacher in enumerate(self.teachers):
            self.assertEqual(self.act(teacher, i, "apply", 0), 204)
            self.assertEqual(self.act(teacher, i, "apply", 0), 204)
        self.edit(1, 1)
        barrier = Barrier(2)

        def accept(i):
            barrier.wait(timeout=10)
            return self.act(self.leads[i], i, "approve", 1)

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(accept, (0, 1)))
        self.assertCountEqual(result, [204, 409])
        winner, other = result.index(204), result.index(409)
        self.assertEqual(self.act(self.leads[winner], winner, "approve", 1), 204)
        for i, teacher in enumerate(self.teachers):
            entry, = request(teacher, self.plans[i] + "/annual")[1]["applications"]
            self.assertEqual(entry["occupied"], 1)
            self.assertEqual(entry["name"], "SYN Практикум")
            team = request(self.leads[i], "/plans/team/annual/2085")[1]
            self.assertNotIn(self.people[1-i], [person["id"] for person in team])
            self.assertEqual(request(teacher, self.plans[i])[1]["activities"], [])
        self.edit(2, 2)
        self.assertEqual(self.act(self.leads[other], other, "approve", 1), 204)
        self.edit(3, 1, expected=409)
        self.assertEqual(self.act(self.leads[winner], winner, "remove", 2), 204)
        self.edit(3, 1)
        self.assertEqual(self.act(self.teachers[other], other, "withdraw", 2), 204)
        self.assertEqual(self.act(self.teachers[winner], winner, "apply", 3), 204)
        self.assertEqual(self.act(self.leads[winner], winner, "approve", 1), 409)
        self.assertEqual(self.act(self.leads[winner], winner, "approve", 4), 204)

    def test_scope_archive_and_choice_guard(self):
        owner, peer = self.teachers
        manager, other = self.leads
        self.assertEqual(self.act(peer, 0, "apply", 0), 404)
        self.assertEqual(self.act(owner, 0, "apply", 0), 204)
        for unauthorized in (self.admin, peer, owner, other):
            self.assertEqual(self.act(unauthorized, 0, "approve", 1), 404)
        self.assertEqual(self.act(manager, 0, "withdraw", 1), 404)
        annual = self.plans[0] + "/annual"
        erase = dict(expected_version=1, data={})
        self.assertEqual(request(owner, annual, erase, "PUT")[0], 409)
        self.assertEqual(self.act(manager, 0, "decline", 1), 204)
        self.assertEqual(self.act(owner, 0, "apply", 2), 204)
        self.edit(1, 1, active=False)
        self.assertEqual(self.act(manager, 0, "approve", 3), 409)
        self.assertEqual(self.act(peer, 1, "apply", 0), 409)
        self.assertEqual(self.act(owner, 0, "withdraw", 3), 204)
        self.assertEqual(request(owner, annual, erase, "PUT")[0], 204)
        self.assertEqual(self.act(owner, 0, "apply", 4), 409)

    def test_transfer_during_wait(self):
        self.assertEqual(self.act(self.teachers[0], 0, "apply", 0), 204)
        with ThreadPoolExecutor(1) as pool:
            with self.db.begin() as lock:
                lock.execute(text("SELECT pg_advisory_xact_lock(126, hashtext(:code))"), {"code": self.code})
                pending = pool.submit(self.act, self.leads[0], 0, "approve", 1)
                deadline = time.monotonic() + 8
                while not lock.scalar(text("""
                    SELECT EXISTS(SELECT FROM pg_stat_activity
                        WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)))
                """)):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.03)
                lock.execute(text("UPDATE hub.supervision SET supervisor_id=:new WHERE employee_id=:id"),
                             {"new": self.managers[1], "id": self.people[0]})
            self.assertEqual(pending.result(), 404)
        self.assertEqual(self.act(self.leads[1], 0, "approve", 1), 204)
        self.assertEqual(self.act(self.leads[0], 0, "remove", 2), 404)

    def test_refresh_after_concurrent_application(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(base_url=BASE)
                result = page.request.post("/api/auth/local-login", data={"account": "teacher-a"},
                                           headers={"X-FTTC-Action": "session"})
                self.assertEqual(result.status, 204)
                page.goto("/plans?plan=" + self.plans[0].split("/")[-1])
                page.get_by_role("button", name="Заполнить или изменить").click()
                box = page.locator(".annual-choice input")
                box.uncheck()
                self.assertEqual(self.act(self.teachers[0], 0, "apply", 0), 204)
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(box).to_be_disabled()
                expect(box).to_be_checked()
                page.get_by_role("button", name="Сохранить задачи").click()
                expect(page.locator(".task-row")).to_contain_text("На рассмотрении")
                self.assertEqual(self.act(self.leads[0], 0, "approve", 1), 204)
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                page.get_by_role("button", name="Выйти из команды").click()
                confirm = page.get_by_role("button", name="Подтвердить", exact=True)
                expect(confirm).to_be_visible()
                self.assertEqual(self.act(self.leads[0], 0, "remove", 2), 204)
                self.assertEqual(self.act(self.teachers[0], 0, "apply", 3), 204)
                self.assertEqual(self.act(self.leads[0], 0, "approve", 4), 204)
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(confirm).to_be_hidden()
                expect(page.locator(".task-row")).to_contain_text("В команде")
            finally:
                browser.close()

    def test_browser_apply_review_and_leave(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                def page_for(account, width):
                    page = browser.new_page(base_url=BASE, viewport={"width": width, "height": 920})
                    page.clock.set_fixed_time("2085-10-12T10:00:00Z")
                    result = page.request.post("/api/auth/local-login", data={"account": account},
                                               headers={"X-FTTC-Action": "session"})
                    self.assertEqual(result.status, 204)
                    return page

                teacher = page_for("teacher-a", 390)
                teacher.goto("/plans?plan=" + self.plans[0].split("/")[-1])
                teacher.get_by_role("button", name="Подать заявку", exact=True).click()
                expect(teacher.locator(".task-row")).to_contain_text("На рассмотрении")
                teacher.get_by_role("button", name="Заполнить или изменить").click()
                expect(teacher.locator(".annual-choice input")).to_be_disabled()
                teacher.get_by_role("textbox", name="Комментарий", exact=True).fill("SYN")
                teacher.get_by_role("button", name="Сохранить задачи").click()
                expect(teacher.locator(".task-row")).to_contain_text("На рассмотрении")

                lead = page_for("supervisor-a", 1440)
                lead.goto("/team")
                lead.get_by_role("button", name="Показать сводку").click()
                group = lead.locator(".task-group")
                expect(group).to_contain_text("SYN Практикум")
                expect(group).not_to_contain_text("SYN-PROFILE-B")
                if root := os.getenv("FTTC_ALLOCATION_SCREENSHOTS"):
                    lead.screenshot(path=f"{root}/126-review.png", animations="disabled")
                group.get_by_role("button", name="Одобрить").click()
                expect(group).to_contain_text("Занято 1 из 1")
                expect(group).to_contain_text("Назначений за год · 1")
                teacher.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(teacher.locator(".task-row")).to_contain_text("В команде")
                self.assertTrue(teacher.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                if root:
                    teacher.screenshot(path=f"{root}/126-teacher.png", animations="disabled", full_page=True)
                    lead.screenshot(path=f"{root}/126-team.png", animations="disabled")
                teacher.get_by_role("button", name="Выйти из команды").click()
                teacher.get_by_role("button", name="Подтвердить", exact=True).click()
                expect(teacher.locator(".task-row")).to_contain_text("Занято 0 из 1")
                expect(teacher.get_by_role("button", name="Подать снова")).to_be_visible()
                lead.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(lead.locator(".task-list")).to_contain_text("Пока нет заявок и назначений")
                lead.locator(".annual-scroll a").first.click()
                view = lead.get_by_role("button", name="Посмотреть задачи")
                view.click()
                note = lead.get_by_text("SYN", exact=True)
                expect(note).to_be_visible()
                lead.keyboard.press("Escape")
                expect(note).to_have_count(0)
                delayed = []
                annual = BASE + "/api" + self.plans[0] + "/annual"
                lead.route(annual, lambda route: delayed.append(route))
                with lead.expect_request(annual):
                    view.click()
                expect(lead.get_by_text("Загружаем задачи…")).to_be_visible()
                expect(note).to_have_count(0)
                delayed[0].fulfill(status=404, json={"detail": "Нет доступа"})
                expect(lead.get_by_text("ИПР недоступен", exact=True)).to_be_visible()
                expect(note).to_have_count(0)
            finally:
                browser.close()
