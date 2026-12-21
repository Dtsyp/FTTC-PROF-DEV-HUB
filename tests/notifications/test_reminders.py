"""Control only the isolated database clock. There is no client test-time header."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from playwright.sync_api import expect
from sqlalchemy import text

from app.evidence import lock_owner
from tests.meetings.test_outcomes import BASE, EDIT, pending_route
from tests.notifications.test_inbox import INBOX, InboxCase

SETTING = INBOX + "/reminder"


class ReminderTest(InboxCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.restore)
        self.clock("03-09 08:59")
        self.plan_event()
        self.participation = "/api/participations/" + self.record
        # Keep the historical fixture independent of the real date of the CI run.
        self.execute("UPDATE hub.catalog_participations SET planned_at = hub.reminder_now() WHERE id = :record")

    def execute(self, sql):
        with self.db.begin() as conn:
            conn.execute(text(sql), dict(record=self.record, card=self.card, owner=self.employee))

    def clock(self, value):
        instant = datetime.fromisoformat("2027-" + value + ":00+03:00")
        with self.db.begin() as conn:
            conn.exec_driver_sql(f"""
                CREATE OR REPLACE FUNCTION hub.reminder_now() RETURNS timestamptz LANGUAGE sql STABLE
                AS $$ SELECT '{instant.isoformat()}'::timestamptz $$
            """)

    def restore(self):
        with self.db.begin() as conn:
            conn.execute(text("""
                CREATE OR REPLACE FUNCTION hub.reminder_now() RETURNS timestamptz
                    LANGUAGE sql STABLE AS 'SELECT statement_timestamp()';
                UPDATE hub.reminder_gate SET server_start = pg_postmaster_start_time()
            """))
            conn.execute(text("UPDATE hub.profiles SET roles = '{teacher}' WHERE id=:id"), dict(id=self.employee))
            conn.execute(text("DELETE FROM hub.reminder_settings WHERE owner_id=:id"), dict(id=self.employee))
            if hasattr(self, "record"):
                for table in ("notifications", "notification_events"):
                    column = "event_id" if table == "notifications" else "id"
                    conn.execute(text(f"""DELETE FROM hub.{table} WHERE {column} IN
                        (SELECT id FROM hub.notification_events WHERE object_id=:id)"""), dict(id=self.record))
                conn.execute(text("DELETE FROM hub.participation_marks WHERE participation_id=:id"),
                             dict(id=self.record))

    def job(self):
        with self.db.connect() as conn:
            return conn.scalar(text("""
                SELECT id::text || '/' || deadline_version FROM hub.reminder_jobs WHERE id=:id
            """), dict(id=self.record))

    def read_http(self):
        cookie, = self.teacher.cookies()
        request = Request(BASE + INBOX, headers={"Cookie": cookie["name"] + "=" + cookie["value"]})

        def read():
            with urlopen(request, timeout=15) as response:
                return json.load(response)
        return read

    def test_move_month_and_deliver_once(self):
        old = self.job()
        self.assertEqual(old, self.record + "/20270310")
        self.update(starts_on="2027-04-10", ends_on="2027-04-12")
        self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() WHERE card_id=:card")
        self.assertEqual(self.job(), self.record + "/20270410")
        for instant in ("03-09 09:00", "04-09 08:59"):
            self.clock(instant)
            self.assertEqual(self.notices(), [])
        self.clock("04-09 09:00")
        self.assertEqual(self.notices(self.peer), [])
        read = self.read_http()
        with ThreadPoolExecutor(2) as pool:
            first, second = [job.result() for job in (pool.submit(read), pool.submit(read))]
        self.assertEqual(first, second)
        notice, = [n for n in first if n["kind"] == "event_reminder"]
        self.assertIn("10.04.2027", notice["title"])
        if os.environ.get("FTTC_REMINDER_SCREENSHOTS"):
            print("Задания", old, self.job(), "уведомление", notice["id"])
        self.assertEqual(datetime.fromisoformat(notice["created_at"]), datetime.fromisoformat("2027-04-09T06:00Z"))
        self.clock("04-09 09:01")
        self.assertEqual(self.notices(), [notice])
        path = INBOX + "/" + notice["id"]
        self.assertEqual(self.peer.get(path + "/destination").status, 404)
        self.assertEqual(self.peer.put(path + "/seen", headers=EDIT).status, 404)
        self.assertEqual(self.reader.get(path + "/destination").json()["target_id"], self.card)
        self.execute("UPDATE hub.profiles SET roles = '{supervisor}' WHERE id=:owner")
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.reader.get(SETTING).status, 404)
        self.assertEqual(self.reader.put(SETTING, data={"enabled": False}, headers=EDIT).status, 404)
        self.assertEqual(self.reader.get(path + "/destination").status, 404)
        self.assertEqual(self.reader.put(path + "/seen", headers=EDIT).status, 404)
        self.execute("UPDATE hub.profiles SET roles = '{teacher}' WHERE id=:owner")
        self.update(starts_on="2027-05-10")
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.reader.get(path + "/destination").status, 404)

    @contextmanager
    def delivery_in_progress(self):
        self.clock("03-09 09:00")
        with ThreadPoolExecutor(1) as pool:
            with self.db.begin() as conn:
                lock_owner(conn, self.employee)
                future = pool.submit(self.read_http())
                limit = time.monotonic() + 10
                while not conn.scalar(text("""SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted
                        AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))""")):
                    self.assertLess(time.monotonic(), limit)
                    time.sleep(0.02)
                yield
            self.assertFalse([n for n in future.result() if n["kind"] == "event_reminder"])
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.notification_events WHERE object_id=:id"),
                                         dict(id=self.record)), 0)

    def test_cancel_while_inbox_is_waiting(self):
        with self.delivery_in_progress():
            reply = self.reader.put(self.participation + "/cancel", headers=EDIT, data={"planning_version": 0})
            self.assertEqual(reply.status, 200)
        self.assertIsNone(self.job())

    def test_reschedule_while_inbox_is_waiting(self):
        with self.delivery_in_progress():
            self.update(starts_on="2027-04-10")
            self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() WHERE card_id=:card")
        self.assertEqual(self.job(), self.record + "/20270410")
        self.clock("04-09 09:00")
        item, = self.notices()
        self.assertIn("10.04.2027", item["title"])

    def test_suppression_and_late_changes(self):
        self.clock("03-09 09:01")
        self.execute("UPDATE hub.catalog_participations SET planned_at=hub.reminder_now() WHERE id=:record")
        self.assertEqual(self.notices(), [])
        self.update(starts_on=None)
        self.assertIsNone(self.job())
        self.execute("UPDATE hub.catalog_participations SET planned_at=hub.reminder_now() - interval '1 day' WHERE id=:record")
        self.update(starts_on="2027-04-10")
        self.update(starts_on="2027-03-10")
        self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() WHERE card_id=:card")
        self.assertIsNone(self.job())
        self.update(starts_on="2027-05-10")
        self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() WHERE card_id=:card")
        self.assertIsNotNone(self.job())
        self.update(publish=False)
        self.assertIsNone(self.job())
        self.update(publish=True)
        self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() WHERE card_id=:card")
        self.clock("05-09 09:00")
        self.update(starts_on="2027-05-10", venue="Коворкинг")
        self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() + interval '1 minute' "
                     "WHERE card_id=:card AND version=(SELECT max(version) FROM hub.catalog_revisions WHERE card_id=:card)")
        self.assertIsNotNone(self.job())
        self.assertEqual(self.reader.put(self.participation + "/mark", headers=EDIT,
                                         data={"marked": True, "version": 0}).status, 200)
        self.assertEqual([n["kind"] for n in self.notices()], ["catalog_venue"])
        self.confirm()
        self.assertEqual(self.reader.put(self.participation + "/mark", headers=EDIT,
                                         data={"marked": False, "version": 1}).status, 200)
        self.assertCountEqual([n["kind"] for n in self.notices()], ["participation", "catalog_venue"])

    def test_quarantine_failure_retry_and_expiry(self):
        self.clock("03-09 09:00")
        self.execute("UPDATE hub.profiles SET roles = '{supervisor}' WHERE id=:owner")
        self.assertEqual(self.notices(), [])
        self.execute("UPDATE hub.profiles SET roles = '{teacher}' WHERE id=:owner")
        self.execute("UPDATE hub.reminder_gate SET server_start = '-infinity'")
        self.assertTrue(self.reader.get(SETTING).json()["paused"])
        self.assertEqual(self.notices(), [])
        self.execute("UPDATE hub.reminder_gate SET server_start = pg_postmaster_start_time()")
        self.execute("""
            CREATE FUNCTION hub.fail_reminder() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'synthetic failure'; END $$;
            CREATE TRIGGER fail_reminder AFTER INSERT ON hub.notifications
            FOR EACH ROW WHEN (NEW.kind = 'event_reminder') EXECUTE FUNCTION hub.fail_reminder()
        """)
        try:
            self.assertEqual(self.reader.get(INBOX).status, 503)
        finally:
            self.execute("DROP TRIGGER fail_reminder ON hub.notifications; DROP FUNCTION hub.fail_reminder()")
        notice, = self.notices()
        self.assertEqual(self.notices(), [notice])
        self.execute("UPDATE hub.reminder_gate SET server_start = '-infinity'")
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.reader.get(INBOX + "/" + notice["id"] + "/destination").status, 404)
        self.execute("UPDATE hub.reminder_gate SET server_start = pg_postmaster_start_time()")
        self.clock("03-10 00:00")
        self.assertEqual(self.notices(), [])

    def test_switch_and_real_announcement(self):
        self.assertEqual(self.reader.put(SETTING, data={"enabled": False}).status, 403)
        self.assertEqual(self.reader.put(SETTING, headers=EDIT, data={"enabled": False, "owner_id": self.employee}).status, 422)
        page = self.teacher.new_page()
        page.goto("/notifications")
        page.evaluate("window.sameDocument = true")
        switch = page.get_by_role("switch", name="Напоминания о мероприятиях")
        expect(switch).to_be_checked()
        switch.click()
        expect(switch).not_to_be_checked()
        self.assertTrue(self.peer.get(SETTING).json()["enabled"])
        self.clock("03-09 09:00")
        self.assertEqual(self.notices(), [])
        self.clock("03-09 09:01")
        switch.click()
        expect(switch).to_be_checked()
        self.assertEqual(self.notices(), [])
        self.update(starts_on="2027-04-10", ends_on="2027-04-12")
        self.execute("UPDATE hub.catalog_revisions SET recorded_at=hub.reminder_now() WHERE card_id=:card")
        self.clock("04-09 09:00")
        refresh = page.get_by_role("button", name="Обновить", exact=True)
        refresh.click()
        notice = page.locator(".notice")
        expect(notice).to_have_count(1)
        expect(notice).to_contain_text("10.04.2027")
        for width, name in ((1360, "desktop"), (390, "mobile")):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if directory := os.environ.get("FTTC_REMINDER_SCREENSHOTS"):
                page.screenshot(path=str(Path(directory) / f"55-{name}.png"), full_page=True)
        held = []
        page.route("**" + INBOX, lambda route: held.append(route), times=1)
        refresh.click()
        slow = pending_route(page, held)
        refresh.dispatch_event("click")
        expect(notice).to_have_count(1)
        slow.fulfill(status=503, json={})
        page.get_by_role("button", name="Повторить запрос").click()
        expect(notice).to_have_count(1)
        notice.locator("a").click()
        expect(page).to_have_url(BASE + self.url.replace("/api/catalog-cards", "/catalogs"))
        self.assertTrue(page.evaluate("window.sameDocument"))
        page.locator(".mobile-inbox").click()
        expect(notice).to_have_count(1)
        page.route("**" + INBOX, lambda route: held.append(route), times=1)
        refresh.click()
        late = pending_route(page, held)
        old = late.fetch()
        self.execute("UPDATE hub.profiles SET roles = '{supervisor}' WHERE id=:owner")
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(switch).to_have_count(0)
        late.fulfill(response=old)
        expect(page.get_by_text("Пока нет уведомлений.")).to_be_visible()
        expect(notice).to_have_count(0)
        expect(page.locator(".notice-count")).to_have_count(0)
