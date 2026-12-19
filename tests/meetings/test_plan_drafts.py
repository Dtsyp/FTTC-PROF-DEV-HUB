"""Meetings → Portfolio over HTTP, including retries, competing sessions and live revocation."""
import json
import os
import time
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from uuid import uuid4

from playwright.sync_api import expect
from sqlalchemy import text

from tests.meetings.test_outcomes import BASE, EDIT, LINE, SELECT, OutcomeCase, fixture, pending_route

DRAFTS = "/api/plan-drafts"
ACTIVITY = dict(title="Мой семинар", kind="training", track="learning", due_date="2027-10-01")
TITLES = ["Провести открытое занятие", "Подготовить статью", "Организовать языковой клуб"]


class PlanDraftTest(OutcomeCase):
    def setUp(self):
        super().setUp()
        self.target = self.year + 1
        self.lines = [dict(LINE, text=t) for t in TITLES] + [dict(LINE, text="SYN-SECRET")]
        self.grant = dict(SELECT, target_year=self.target, selected=[0, 1, 2],
                          fields={"0": ["reason", "due_date"], "1": [], "2": []})
        self.addCleanup(self.remove_target)

    def remove_target(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.plans WHERE owner_id=:e AND start_year=:y"),
                         dict(e=self.employee, y=self.target))
            conn.execute(text("DELETE FROM hub.plan_deliveries WHERE draft_id IN (SELECT id FROM hub.plan_drafts "
                              "WHERE owner_id=:e AND start_year=:y)"), dict(e=self.employee, y=self.target))
            conn.execute(text("DELETE FROM hub.plan_drafts WHERE owner_id=:e AND start_year=:y"),
                         dict(e=self.employee, y=self.target))

    def publish(self):
        self.save(dict(version=0, lines=self.lines))
        self.post(self.path + "/publish", self.grant)
        return self.read()[0]

    def drafts(self):
        response = self.reader.get(DRAFTS)
        self.assertEqual(response.status, 200, response.text())
        self.assertEqual(response.headers["cache-control"], "no-store")
        for marker in ("SYN-SECRET", "SYN-STAFF", "SYN-OLD", "employee_id", "meeting_id"):
            self.assertNotIn(marker, response.text())
        summaries = response.json()
        for item in summaries:
            self.assertEqual(set(item), {"id", "start_year", "plan_id", "available"})
        details = []
        for item in summaries:
            detail = self.reader.get(DRAFTS + "/" + item["id"])
            self.assertEqual(detail.status, 200, detail.text())
            for marker in ("SYN-SECRET", "SYN-STAFF", "SYN-OLD", "employee_id", "meeting_id"):
                self.assertNotIn(marker, detail.text())
            details.append(detail.json())
        return details

    def draft(self):
        draft, = self.drafts()
        self.url = DRAFTS + "/" + draft["id"]
        return draft

    def open_plan(self):
        plan = self.reader.post("/api/plans", headers=EDIT, data={"start_year": self.target}).json()
        self.annual = "/api/plans/" + plan["id"]
        fresh = self.reader.get(self.annual).json()
        self.assertEqual(fresh["activities"], [])
        self.assertEqual([t["code"] for t in fresh["tracks"] if t["selected"]], ["learning"])
        self.assertEqual(self.reader.put(self.annual + "/tracks", headers=EDIT,
                                         data={"extra_tracks": ["extra_1"]}).status, 204)

    def adoption(self, index=0):
        draft = self.draft()
        line = draft["lines"][index]
        choice = {key: line[key] for key in ("line_id", "release_id", "revision")}
        if not line["activity_id"]:
            choice["activity"] = ACTIVITY
        return {k: draft[k] for k in ("plan_id", "start_year", "plan_version", "revision")} | {"choices": [choice]}

    def test_auto_draft_and_concurrent_adoption(self):
        source = self.reader.get("/api/plans/" + self.plan).json()
        item = self.publish()
        self.assertEqual(item["transfer_status"], "applied")
        draft = self.draft()
        self.assertEqual(draft["id"], item["draft_id"])
        self.assertIsNone(draft["plan_id"])
        self.assertEqual([r["text"] for r in draft["lines"]], TITLES)
        self.assertNotIn("reason", draft["lines"][1])
        self.post(self.path + "/publish", self.grant)
        self.assertEqual(self.draft(), draft)
        self.open_plan()
        body = self.adoption(1)
        cookie, = self.teacher.cookies()
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def submit():
            req = Request(BASE + self.url + "/apply", data=json.dumps(body).encode(), headers=headers)
            with urlopen(req, timeout=10) as result:
                return result.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(submit) for _ in range(2)]
            self.assertEqual([job.result() for job in jobs], [204, 204])
        activity, = self.reader.get(self.annual).json()["activities"]
        self.assertEqual(activity["title"], ACTIVITY["title"])
        self.assertEqual(self.draft()["lines"][1]["activity_id"], activity["id"])
        self.assertEqual(self.reader.get("/api/plans/" + self.plan).json(), source)
        self.assertNotIn(TITLES[1], self.api.get(self.annual).text())

    def test_rights_and_recheck_after_plan_change(self):
        self.open_plan()
        self.assertEqual(self.publish()["transfer_status"], "offered")
        body = self.adoption()
        for role in ["admin", "teacher-b", "supervisor-b", "supervisor-a"]:
            other = self.login(role).request
            self.assertEqual(other.get(DRAFTS).json(), [])
            self.assertEqual(other.get(self.url).status, 404)
            self.post(self.url + "/apply", body, 404, other)
        self.post(self.url + "/apply", dict(body, start_year=self.year), 409, self.reader)
        self.post(self.url + "/apply", dict(body, plan_id=self.plan), 409, self.reader)
        self.assertEqual(self.reader.patch(self.annual, headers=EDIT, data={"goal": "Моя цель"}).status, 200)
        self.post(self.url + "/apply", body, 409, self.reader)
        body = self.adoption()
        fixture("transfer")
        self.assertEqual(self.drafts(), [])
        self.post(self.url + "/apply", body, 404, self.reader)
        self.assertEqual(self.reader.get(self.annual).json()["activities"], [])
        self.assertEqual(self.reader.get(self.annual).json()["goal"], "Моя цель")

    def test_hide_before_and_after_adoption(self):
        item = self.publish()
        self.open_plan()
        body = self.adoption()
        change = dict(release_id=item["id"], revision=0, line=0)
        self.post(self.path + "/hide", dict(change, field="reason"))
        self.assertNotIn(LINE["reason"], str(self.draft()))
        self.post(self.url + "/apply", body, 409, self.reader)
        self.assertEqual(self.reader.get(self.annual).json()["activities"], [])
        body = self.adoption()
        self.post(self.url + "/apply", body, client=self.reader)
        self.post(self.path + "/withdraw", dict(change, revision=1))
        self.assertTrue(self.draft()["lines"][0]["withdrawn"])
        self.post(self.path + "/hide", dict(change, revision=2))
        self.assertNotIn(TITLES[0], str(self.draft()))
        self.post(self.url + "/apply", body, 409, self.reader)
        self.assertIn(ACTIVITY["title"], self.reader.get(self.annual).text())
        self.assertNotIn(TITLES[0], self.reader.get(self.annual).text())

    def test_reorder_republication_keeps_manual_work(self):
        item = self.publish()
        self.open_plan()
        body = self.adoption()
        self.post(self.url + "/apply", body, client=self.reader)
        note = dict(note="Моя личная цель", revision=0)
        self.assertEqual(self.reader.put(self.url + "/note", headers=EDIT, data=note).status, 204)
        self.assertEqual(self.reader.put(self.url + "/note", headers=EDIT,
                                         data=dict(note, note="Другая цель")).status, 409)
        rows = self.api.get(self.path).json()["lines"]
        rows[0]["text"] = "Обновлённая рекомендация"
        self.save(dict(version=1, lines=[rows[2], rows[1], rows[0]]))
        self.post(self.path + "/publish", dict(self.grant, version=2, previous_release=item["id"], previous_revision=0))
        draft = self.draft()
        self.assertEqual(draft["note"], note["note"])
        self.assertNotIn(TITLES[0], str(draft))
        self.assertTrue(draft["lines"][2]["activity_id"])
        self.assertFalse(draft["lines"][2]["confirmed"])
        self.post(self.url + "/apply", body, 409, self.reader)
        self.post(self.url + "/apply", self.adoption(2), client=self.reader)
        self.assertTrue(self.draft()["lines"][2]["confirmed"])
        self.assertEqual(len(self.reader.get(self.annual).json()["activities"]), 1)

    def test_wrong_year_and_retry_after_failure(self):
        self.save(dict(version=0, lines=self.lines))
        self.post(self.path + "/publish", dict(self.grant, target_year=self.year))
        first, = self.read()
        self.assertEqual(first["transfer_status"], "conflict")
        self.assertEqual(self.drafts(), [])
        self.save(dict(version=1, lines=self.lines))
        grant = dict(self.grant, version=2, previous_release=first["id"], previous_revision=0)
        with self.db.begin() as conn:
            conn.execute(text("REVOKE INSERT ON hub.plan_drafts FROM fttc_app"))
        try:
            self.post(self.path + "/publish", grant)
            failed, = self.read()
            self.assertEqual(failed["transfer_status"], "error")
            self.assertEqual(self.drafts(), [])
        finally:
            with self.db.begin() as conn:
                conn.execute(text("GRANT INSERT ON hub.plan_drafts TO fttc_app"))
        self.post(self.path + "/hide", dict(release_id=failed["id"], revision=0, line=0))
        self.post(self.path + "/retry", dict(release_id=failed["id"], revision=0), 409)
        self.post(self.path + "/retry", dict(release_id=failed["id"], revision=1))
        self.assertEqual(self.read()[0]["transfer_status"], "applied")
        original = self.draft()
        self.assertNotIn(TITLES[0], str(original))
        self.body["request_id"] = str(uuid4())
        second = self.api.post(self.history, headers=EDIT, data=self.body).json()["id"]
        self.path = f"/api/meetings/{second}/outcomes"
        self.publish()
        both = self.draft()
        self.assertEqual(original["id"], both["id"])
        self.assertEqual(len(both["lines"]), 5)
        self.assertEqual(len({r["line_id"] for r in both["lines"]}), 5)

    def test_manual_edit_while_waiting_rolls_back_batch(self):
        self.publish()
        self.open_plan()
        body = self.adoption()
        body["choices"].extend(self.adoption(1)["choices"])
        cookie, = self.teacher.cookies()
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def submit():
            req = Request(BASE + self.url + "/apply", data=json.dumps(body).encode(), headers=headers)
            try:
                with urlopen(req, timeout=20) as response:
                    return response.status
            except HTTPError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.db.begin() as writer, self.db.connect() as observer:
                writer.execute(text("UPDATE hub.plans SET goal = 'Ручная цель' WHERE id = :id"),
                               {"id": body["plan_id"]})
                pid = writer.scalar(text("SELECT pg_backend_pid()"))
                job = pool.submit(submit)
                deadline = time.monotonic() + 10
                while not observer.scalar(text("""
                    SELECT EXISTS (SELECT FROM pg_stat_activity WHERE datname = current_database()
                        AND usename = 'fttc_app' AND :pid = ANY(pg_blocking_pids(pid)))
                """), {"pid": pid}):
                    observer.commit()
                    if job.done() or time.monotonic() >= deadline:
                        self.fail("Запрос не дошёл до блокировки плана")
                    time.sleep(0.03)
            self.assertEqual(job.result(), 409)
        plan = self.reader.get(self.annual).json()
        self.assertEqual(plan["activities"], [])
        self.assertEqual(plan["goal"], "Ручная цель")
        body["plan_version"] = self.draft()["plan_version"]
        self.post(self.url + "/apply", body, client=self.reader)
        self.assertEqual(len(self.reader.get(self.annual).json()["activities"]), 2)

    def test_browser_choose_and_revoke(self):
        def capture(page, name):
            if root := os.getenv("FTTC_DRAFT_SCREENSHOTS"):
                page.screenshot(path=f"{root}/53-{name}.png", full_page=True, animations="disabled")

        item = self.publish()
        page = self.teacher.new_page()
        page.set_default_timeout(7500)
        docs = []
        page.on("request", lambda r: docs.append(r.url) if r.resource_type == "document" else None)
        page.goto("/outcomes")
        page.get_by_text("Открыть черновик ИПР", exact=False).click()
        expect(page.locator(".draft-line")).to_have_count(3)
        capture(page, "draft")
        page.get_by_text("Создать ИПР на", exact=False).click()
        page.get_by_text("Открыть ИПР ·", exact=False).click()
        expect(page.get_by_text("Активностей пока нет.")).to_be_visible()
        page.get_by_text("Выбрать треки", exact=True).click()
        page.locator('#track-options input[value="extra_1"]').check()
        page.get_by_text("Сохранить треки").click()
        expect(page.get_by_text("Изменить треки")).to_be_visible()
        page.get_by_text("Из рекомендаций", exact=True).click()
        page.get_by_text("Взять в план · 2").click()
        page.get_by_label("Моё название").fill("Мой план публикации")
        page.get_by_role("combobox", name="Трек", exact=True).select_option("learning")
        page.get_by_label("Мой срок").fill("2027-10-20")
        page.get_by_role("combobox", name="Целевой год").select_option(index=1)
        capture(page, "choice")
        body = self.adoption(1)
        body["choices"][0]["activity"].update(title="Мой план публикации", due_date="2027-10-20")
        second = self.teacher.new_page()
        second.goto(page.url)
        expect(second.get_by_text(TITLES[1], exact=True)).to_be_visible()
        page.get_by_text("Сохранить выбор · 1").click()
        expect(page.get_by_text("Выбор сохранён в ИПР")).to_be_visible()
        expect(second.get_by_text("В плане", exact=True)).to_be_visible()
        self.post(self.url + "/apply", body, client=second.request)
        second.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(second.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        capture(second, "mobile")
        self.post(self.path + "/hide", dict(release_id=item["id"], revision=0, line=1))
        second.get_by_text("Обновить черновик").click()
        expect(second.get_by_text(TITLES[1], exact=True)).to_have_count(0)
        expect(second.get_by_text("Черновик обновлён")).to_be_visible()
        second.emulate_media(media="print")
        self.assertNotIn(TITLES[0], second.locator("body").inner_text())
        second.emulate_media(media="screen")
        page.get_by_text("Открыть ИПР ·", exact=False).click()
        expect(page.locator("tr.activity")).to_have_count(1)
        expect(page.locator("tr.activity")).to_contain_text("Мой план публикации")
        expect(page.locator("main")).not_to_contain_text(TITLES[1])
        capture(page, "plan")
        self.assertEqual(len(docs), 1)

    def test_browser_refresh_failure_and_identity(self):
        self.publish()
        url = "/plans?draft=" + self.draft()["id"]
        page = self.teacher.new_page()
        page.set_default_timeout(8000)
        page.goto(url + "&draft=" + self.draft()["id"])
        expect(page.get_by_text("Укажите один ИПР или черновик")).to_be_visible()
        page.goto(url)
        title = page.get_by_text(TITLES[0], exact=True)
        expect(title).to_be_visible()
        original = title.element_handle()
        held = []
        page.route(BASE + self.url, lambda route: held.append(route), times=1)
        refresh = page.get_by_role("button", name="Обновить черновик")
        refresh.click()
        delayed = pending_route(page, held)
        expect(title).to_be_visible()
        delayed.continue_()
        expect(refresh).to_have_attribute("aria-busy", "false")
        self.assertTrue(original.evaluate("node => node.isConnected"))
        page.route(BASE + self.url, lambda route: route.fulfill(status=503, json={}), times=1)
        refresh.click()
        expect(title).to_have_count(0)
        page.get_by_text("Повторить запрос").click()
        expect(title).to_be_visible()
        page.route(BASE + self.url, lambda route: held.append(route), times=1)
        refresh.click()
        delayed = pending_route(page, held)
        stale = delayed.fetch()
        fixture("transfer")
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.get_by_text("Черновик недоступен")).to_be_visible()
        delayed.fulfill(response=stale)
        expect(title).to_have_count(0)
        fixture("reset")
        page.reload()
        expect(title).to_be_visible()
        other = self.teacher.new_page()
        other.goto("/")
        other.get_by_role("button", name="Выйти").click()
        expect(page.get_by_text("Требуется вход")).to_be_visible()
        other.get_by_text("Войти под профилем преподавателя Б").click()
        expect(page.get_by_text("Черновик недоступен")).to_be_visible()
        expect(title).to_have_count(0)

    def test_hidden_recommendation_has_no_transfer_metadata(self):
        self.lines[1]["kind"] = "agreement"
        self.grant.update(selected=[0, 1], fields={"0": ["reason"], "1": []})
        item = self.publish()
        draft = self.draft()
        self.post(self.path + "/hide", dict(release_id=item["id"], revision=0, line=0))
        for result in [self.read()[0], self.read("/api/outcomes/" + item["id"])]:
            self.assertIsNone(result["draft_id"])
            self.assertEqual(result["transfer_status"], "not_requested")
            self.assertNotIn(TITLES[0], str(result))
        self.assertEqual(self.reader.get(self.url).status, 404)
        self.assertNotIn(draft["id"], self.reader.get(DRAFTS).text())
        self.post(self.path + "/retry", dict(release_id=item["id"], revision=1), 409)

    def test_browser_conflict_preserves_independent_input(self):
        item = self.publish()
        self.open_plan()
        page = self.teacher.new_page()
        page.set_default_timeout(7000)
        page.goto("/plans?draft=" + item["draft_id"])
        page.get_by_text("Взять в план · 1").click()
        page.get_by_label("Моё название").fill("Мой самостоятельный текст")
        page.get_by_label("Личная заметка к черновику").fill("Проверить доступность курса")
        page.get_by_text("Сохранить заметку").click()
        expect(page.get_by_text("Заметка сохранена")).to_be_visible()
        expect(page.get_by_label("Моё название")).to_have_value("Мой самостоятельный текст")
        page.get_by_role("combobox", name="Трек", exact=True).select_option("learning")
        page.get_by_label("Мой срок").fill("2027-11-20")
        page.get_by_role("combobox", name="Целевой год").select_option(index=1)
        rows = self.api.get(self.path).json()["lines"]
        rows[0]["text"] = "Обновлённая рекомендация"
        self.save(dict(version=1, lines=rows))
        self.post(self.path + "/publish", dict(self.grant, version=2, previous_release=item["id"], previous_revision=0))
        page.get_by_text("Сохранить выбор · 1").click()
        expect(page.get_by_text("Проверьте изменения и повторите выбор")).to_be_visible()
        expect(page.locator("main")).to_contain_text("редакция, текст")
        expect(page.locator("main")).not_to_contain_text(TITLES[0])
        expect(page.get_by_text("Обновлённая рекомендация", exact=True)).to_be_visible()
        self.assertEqual(self.reader.get(self.annual).json()["activities"], [])
        page.get_by_text("Взять в план · 1").click()
        expect(page.get_by_label("Моё название")).to_have_value("Мой самостоятельный текст")
        if root := os.getenv("FTTC_DRAFT_SCREENSHOTS"):
            page.screenshot(path=f"{root}/53-changes.png", full_page=True, animations="disabled")

    def test_browser_republish_during_note_save_requires_new_choice(self):
        item = self.publish()
        self.open_plan()
        page = self.teacher.new_page()
        page.set_default_timeout(7000)
        page.goto("/plans?draft=" + item["draft_id"])
        page.get_by_text("Взять в план · 1").click()
        page.get_by_label("Моё название").fill("Моя цель")
        page.get_by_label("Личная заметка к черновику").fill("Отдельная цель")
        held = []
        page.route(BASE + DRAFTS + "/" + item["draft_id"] + "/note", lambda r: held.append(r), times=1)
        page.get_by_text("Сохранить заметку").click()
        pending = pending_route(page, held)
        result = pending.fetch()
        self.assertEqual(result.status, 204)
        rows = self.api.get(self.path).json()["lines"]
        rows[0]["text"] = "Изменившаяся рекомендация"
        self.save(dict(version=1, lines=rows))
        self.post(self.path + "/publish", dict(self.grant, version=2, previous_release=item["id"], previous_revision=0))
        pending.fulfill(response=result)
        expect(page.get_by_text("Проверьте изменения и повторите выбор")).to_be_visible()
        expect(page.get_by_text("Изменившаяся рекомендация", exact=True)).to_be_visible()
        expect(page.get_by_label("Моё название")).to_have_count(0)
        expect(page.get_by_label("Личная заметка к черновику")).to_have_value("Отдельная цель")
        page.get_by_text("Взять в план · 1").click()
        expect(page.get_by_label("Моё название")).to_have_value("Моя цель")
