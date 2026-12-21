"""Personal inbox through the real producers, PostgreSQL, HTTP and Chromium."""
import os
from pathlib import Path
from uuid import UUID, uuid4

from playwright.sync_api import expect
from sqlalchemy import text

from app.evidence import Decision, apply_decision
from app.notification_events import enqueue
from tests.meetings.test_outcomes import EDIT, LINE, SELECT, OutcomeCase, pending_route

INBOX = "/api/notifications"
CARDS = "/api/catalog-cards"
TITLE = "Мастерская обратной связи"


class InboxCase(OutcomeCase):
    def setUp(self):
        super().setUp()
        self.editor = self.login("editor")
        self.peer = self.login("teacher-b").request
        self.fields = dict(title=TITLE, catalog_kind="external", starts_on="2027-03-10", ends_on=None,
                           source_url="https://example.invalid/workshop", event_format="Очно")
        with self.db.begin() as conn:
            conn.execute(text("""
                INSERT INTO hub.catalog_editors (profile_id)
                SELECT id FROM hub.profiles WHERE provider='local-synthetic' AND subject='editor'
                ON CONFLICT DO NOTHING
            """))
        self.assertEqual(self.reader.put("/api/plans/" + self.plan + "/tracks", headers=EDIT,
                                         data={"extra_tracks": ["extra_1"]}).status, 204)
        self.basis, self.edition = uuid4(), uuid4()
        self.card = None
        self.addCleanup(self.cleanup_inbox)

    def cleanup_inbox(self):
        with self.db.begin() as conn:
            params = dict(meeting=self.meeting, card=self.card, basis=self.basis, edition=self.edition)
            conn.execute(text("""
                DELETE FROM hub.notifications WHERE event_id IN (
                    SELECT id FROM hub.notification_events WHERE object_id IN (:meeting,:card,:basis))
            """), params)
            conn.execute(text("DELETE FROM hub.notification_events WHERE object_id IN (:meeting,:card,:basis)"), params)
            for table in ("outbox", "deliveries", "history"):
                conn.execute(text(f"DELETE FROM evidence.{table} WHERE basis_id=:basis"), params)
            conn.execute(text("DELETE FROM evidence.sources WHERE id=:basis"), params)
            conn.execute(text("DELETE FROM evidence.results WHERE edition_id=:edition"), params)
            conn.execute(text("""
                DELETE FROM hub.planning_changes WHERE participation_id IN
                    (SELECT id FROM hub.catalog_participations WHERE card_id=:card)
            """), params)
            for table in ("catalog_participations", "catalog_favorites"):
                conn.execute(text(f"DELETE FROM hub.{table} WHERE card_id=:card"), params)
            conn.execute(text("DELETE FROM hub.catalog_cards WHERE id=:card"), params)

    def plan_event(self, kind="external"):
        self.fields["catalog_kind"] = kind
        res = self.editor.request.post(CARDS, data=self.fields, headers=EDIT)
        self.assertEqual(res.status, 201, res.text())
        self.card = res.json()["id"]
        self.url = CARDS + "/" + self.card
        self.version = res.json()["version"]
        self.update(publish=True)
        self.choice = dict(plan_id=self.plan, track="learning", kind="event",
                           due_date="2027-03-10", card_version=self.version)
        res = self.reader.put(self.url + "/participation", headers=EDIT, data=self.choice)
        self.assertEqual(res.status, 200, res.text())
        self.record = res.json()["id"]
        self.assertEqual(self.peer.put(self.url + "/favorite", headers=EDIT).status, 204)

    def update(self, publish=None, **changes):
        res = self.editor.request.put(self.url + ("/publication" if publish is not None else ""),
                                      data={"published": publish} if publish is not None else self.fields | changes,
                                      params={"version": self.version}, headers=EDIT)
        self.assertEqual(res.status, 200, res.text())
        self.version = res.json()["version"]
        return res.json()

    def notices(self, client=None):
        res = (client or self.reader).get(INBOX)
        self.assertEqual(res.status, 200, res.text())
        return [item for item in res.json() if item["project_id"] is None]

    def confirm(self):
        event = Decision(owner_id=self.employee, participation_id=self.record, basis_id=self.basis,
                         edition_id=self.edition, delivery_id=uuid4(), action="confirm", version=1,
                         catalog="external", role="Слушатель")
        with self.db.begin() as conn:
            self.assertEqual(apply_decision(conn, event), "confirmed")
            self.assertEqual(apply_decision(conn, event.model_copy(update={"delivery_id": uuid4()})), "confirmed")


class InboxTest(InboxCase):
    def test_planning_publication_replay_and_cancel(self):
        self.plan_event("internal")
        self.update(starts_on="2027-03-11", registration_until="2027-03-09")
        self.update(event_format=" Очно ")
        self.assertEqual(self.notices(), [])
        self.update(publish=False)
        self.update(event_format="Онлайн", venue="Виртуальная аудитория")
        self.assertEqual(self.notices(), [])
        self.update(publish=True)
        with self.db.begin() as conn:
            enqueue(conn, "catalog_both", UUID(self.card), self.version, [UUID(self.employee)])
        self.assertEqual(self.notices(self.peer), [])
        item, = self.notices()
        self.assertEqual(item["kind"], "catalog_both")
        path = INBOX + "/" + item["id"]
        self.assertEqual(self.reader.get(path + "/destination").json()["target_id"], self.card)
        self.assertEqual(self.peer.get(path + "/destination").status, 404)
        self.assertEqual(self.peer.put(path + "/seen", headers=EDIT).status, 404)
        for _ in range(2):
            self.assertEqual(self.reader.put(path + "/seen", headers=EDIT).status, 204)
        self.assertEqual(self.notices(), [item | {"seen": True}])
        self.update(publish=False)
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.reader.get(path + "/destination").status, 404)
        self.update(publish=True)
        self.assertEqual(self.notices(), [item | {"seen": True}])
        participation = "/api/participations/" + self.record
        self.assertEqual(self.reader.put(participation + "/cancel", headers=EDIT,
                                         data={"planning_version": 0}).status, 200)
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.reader.put(path + "/seen", headers=EDIT).status, 404)
        self.assertEqual(self.reader.get(path + "/destination").status, 404)
        self.assertEqual(self.reader.put(participation + "/replan", headers=EDIT, data=self.choice |
                                         dict(planning_version=1, card_version=self.version)).status, 200)
        self.assertEqual(self.notices(), [])

    def test_failed_delivery_retries_without_duplicate(self):
        self.plan_event()
        self.update(venue="Аудитория 215")
        # Inject a transaction failure after the physical insert, only for this event.
        with self.db.begin() as conn:
            event = conn.scalar(text("SELECT id FROM hub.notification_events WHERE object_id=:id"),
                                dict(id=self.card))
            self.assertIsNotNone(event)
            conn.execute(text(f"""
                CREATE FUNCTION hub.fail_notice_54() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'synthetic failure'; END $$;
                CREATE TRIGGER fail_notice_54 AFTER INSERT ON hub.notifications
                FOR EACH ROW WHEN (NEW.event_id = '{event}') EXECUTE FUNCTION hub.fail_notice_54()
            """))
        try:
            self.assertEqual(self.reader.get(INBOX).status, 503)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("DROP TRIGGER fail_notice_54 ON hub.notifications; DROP FUNCTION hub.fail_notice_54()"))
        item, = self.notices()
        self.assertEqual(item["kind"], "catalog_venue")
        self.assertEqual(self.notices(), [item])
        self.fields.pop("event_format")
        legacy = self.update()
        self.assertEqual((legacy["venue"], legacy["event_format"]), ("Аудитория 215", "Очно"))
        self.assertEqual(self.notices(), [item])

    def test_outcome_scope_and_ack_are_independent(self):
        self.save()
        self.assertEqual(self.notices(), [])
        for _ in range(2):
            self.post(self.path + "/publish", SELECT)
        item, = self.notices()
        self.assertEqual(item["kind"], "outcome")
        self.assertNotIn(LINE["text"], str(item))
        self.assertNotIn("SYN-", str(item))
        link = INBOX + "/" + item["id"]
        release = self.read()[0]["id"]
        self.assertEqual(self.reader.get(link + "/destination").json()["target_id"], release)
        self.assertEqual(self.reader.put(link + "/seen", headers=EDIT).status, 204)
        self.assertFalse(self.read()[0]["acknowledged"])
        self.assertEqual(self.notices(self.peer), [])
        self.post(self.path + "/hide", dict(release_id=release, revision=0, line=0))
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.reader.get(link + "/destination").status, 404)
        self.assertEqual(self.reader.put(link + "/seen", headers=EDIT).status, 404)

    def test_cabinet_delivery_refresh_and_revocation(self):
        self.plan_event()
        editor = self.editor.new_page()
        editor.goto("/catalogs/" + self.card)
        editor.get_by_role("button", name="Редактировать").click()
        editor.locator('[name="event_format"]').fill("Онлайн")
        editor.get_by_role("button", name="Сохранить изменения").click()
        expect(editor.get_by_text("Онлайн", exact=True)).to_be_visible()
        self.confirm()
        self.save()
        self.post(self.path + "/publish", SELECT)
        items = self.notices()
        self.assertCountEqual([n["kind"] for n in items], ["outcome", "participation", "catalog_event_format"])
        self.assertEqual(self.notices(self.peer), [])
        page = self.teacher.new_page()
        page.goto("/notifications")
        page.evaluate("window.sameDocument = true")
        notices = page.locator(".notice")
        expect(notices).to_have_count(3)
        expect(page.locator(".desktop .notice-count")).to_have_text("3")

        def capture(name):
            if directory := os.environ.get("FTTC_INBOX_SCREENSHOTS"):
                page.screenshot(path=str(Path(directory) / f"54-{name}.png"), full_page=True)

        capture("desktop")
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator(".mobile-inbox .notice-count")).to_have_text("3")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        capture("mobile")
        held = []
        page.route("**" + INBOX, lambda route: held.append(route))
        refresh = page.get_by_role("button", name="Обновить", exact=True)
        refresh.click()
        delayed = pending_route(page, held)
        refresh.dispatch_event("click")
        expect(notices).to_have_count(3)
        self.assertFalse(held)
        delayed.fulfill(status=503, json={})
        page.get_by_role("button", name="Повторить запрос").click()
        retry = pending_route(page, held)
        retry.continue_()
        page.unroute("**" + INBOX)
        expect(notices).to_have_count(3)
        notices.first.get_by_role("button").click()
        expect(page.locator(".mobile-inbox .notice-count")).to_have_text("2")
        notices.filter(has_text="решение").locator("a").click()
        expect(page.locator('.evidence-source[data-selected="true"]')).to_be_visible()
        page.locator(".mobile-inbox").click()
        notices.filter(has_text="формат").locator("a").click()
        expect(page.get_by_text("Онлайн", exact=True)).to_be_visible()
        page.locator(".mobile-inbox").click()
        notices.filter(has_text="итоги").locator("a").click()
        expect(page.get_by_text(LINE["text"], exact=True)).to_be_visible()
        page.locator(".mobile-inbox").click()
        expect(notices).to_have_count(3)
        # Revoke after the click, before the server resolves its destination.
        page.route("**/notifications/*/destination", lambda route: held.append(route), times=1)
        notices.filter(has_text="итоги").locator("a").click()
        transition = pending_route(page, held)
        self.post(self.path + "/hide", dict(release_id=self.read()[0]["id"], revision=0, line=0))
        transition.continue_()
        expect(page.get_by_text("Уведомление недоступно")).to_be_visible()
        page.get_by_text("К уведомлениям").click()
        expect(notices).to_have_count(2)
        self.assertTrue(page.evaluate("window.sameDocument"))
        # An old response must not restore the former profile in another tab.
        page.set_viewport_size({"width": 1280, "height": 920})
        page.route("**" + INBOX, lambda route: held.append(route), times=1)
        refresh.click()
        delayed = pending_route(page, held)
        old_response = delayed.fetch()
        other = self.teacher.new_page()
        other.goto("/")
        other.get_by_role("button", name="Выйти").click()
        expect(page.get_by_text("Требуется вход")).to_be_visible()
        other.get_by_text("Войти под профилем преподавателя Б").click()
        expect(page.get_by_text("Пока нет уведомлений.")).to_be_visible()
        delayed.fulfill(response=old_response)
        expect(notices).to_have_count(0)
        expect(page.locator(".notice-count")).to_have_count(0)
