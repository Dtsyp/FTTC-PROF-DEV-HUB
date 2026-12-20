import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from app.evidence import apply_decision
from app.evidence_fixtures import EDITION, INTERNAL, MANUAL, examples
from tests.http_server import server

BASE = "http://127.0.0.1:18447"
EVIDENCE = "/api/portfolio/evidence"
REVIEWS = "/api/portfolio/reviews"
EDIT = {"X-FTTC-Action": "edit"}
LOGIN = {"X-FTTC-Action": "session"}


def revised(event, version, action="confirm", **fields):
    return event.model_copy(update=dict(delivery_id=uuid4(), version=version, action=action, **fields))


class EvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Нужна отдельная БД fttc_test")
            if conn.scalar(text("SELECT 1 FROM hub.catalog_cards WHERE id=:id"), dict(id=INTERNAL)):
                raise RuntimeError("Используйте БД без демонстрационного набора #47")
            events, cls.editor = examples(conn)
            cls.external, cls.internal, cls.incomplete = events
        cls.addClassCleanup(cls.remove_examples)
        cls.enterClassContext(server("local-login.example.toml", BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    @classmethod
    def remove_examples(cls):
        with cls.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.manual_achievements WHERE id=:id"), dict(id=MANUAL))
            conn.execute(text("DELETE FROM hub.catalog_participations WHERE card_id=:id"), dict(id=INTERNAL))
            conn.execute(text("DELETE FROM hub.catalog_cards WHERE id=:id"), dict(id=INTERNAL))

    def setUp(self):
        self.addCleanup(self.clear_evidence)

    def clear_evidence(self):
        with self.db.begin() as conn:
            params = dict(ids=[e.basis_id for e in (self.external, self.internal, self.incomplete)],
                          edition=EDITION)
            for table in ("reviews", "grants", "outbox", "history", "deliveries"):
                conn.execute(text(f"DELETE FROM evidence.{table} WHERE basis_id=ANY(:ids)"), params)
            conn.execute(text("DELETE FROM evidence.sources WHERE id=ANY(:ids)"), params)
            conn.execute(text("DELETE FROM evidence.links WHERE manual_id=:id"), dict(id=MANUAL))
            conn.execute(text("DELETE FROM evidence.results WHERE edition_id=:edition"), params)
            conn.execute(text("DELETE FROM hub.manual_achievements WHERE id=:id AND version>1"), dict(id=MANUAL))

    def login(self, account):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU", viewport={"width": 1360, "height": 900})
        self.addCleanup(ctx.close)
        if account:
            self.assertEqual(ctx.request.post("/api/auth/local-login", headers=LOGIN,
                                              data={"account": account}).status, 204)
        return ctx

    def send(self, event):
        with self.db.begin() as conn:
            return apply_decision(conn, event)

    def allow(self, event, reviewer):
        with self.db.begin() as conn:
            conn.execute(text("INSERT INTO evidence.grants VALUES (:id,:v,:who)"),
                         dict(id=event.basis_id, v=event.version, who=reviewer))

    def test_delivery_race_recovery_and_independent_withdrawal(self):
        a = self.login("teacher-a").request
        b = self.login("teacher-b").request
        barrier = Barrier(2)

        def concurrent(event):
            with self.db.begin() as conn:
                barrier.wait(timeout=10)
                return apply_decision(conn, event)

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(concurrent, [self.internal, revised(self.internal, 1)])),
                             ["confirmed", "confirmed"])
        self.assertEqual(self.send(self.internal), "confirmed")
        with self.assertRaises(ValueError):
            self.send(revised(self.internal, 1, "revoke"))
        with self.assertRaises(ValueError):
            self.send(revised(self.internal, 2, owner_id=self.incomplete.owner_id))
        self.assertEqual(self.send(self.incomplete), "missing")
        self.assertEqual(b.get(EVIDENCE).json()[0]["bases"][0]["field"], "роль")
        self.assertEqual(self.send(revised(self.incomplete, 4, "revoke")), "revoked")
        self.assertEqual(self.send(revised(self.incomplete, 2, role="speaker")), "stale")
        self.assertEqual(self.send(revised(self.incomplete, 5, "supplement", role="speaker")), "ignored")
        self.assertFalse(b.get(EVIDENCE).json()[0]["confirmed"])
        self.assertTrue(a.get(EVIDENCE).json()[0]["confirmed"])
        self.assertEqual(self.send(revised(self.incomplete, 6, role="speaker")), "confirmed")
        self.assertEqual(self.send(revised(self.incomplete, 7, "refuse")), "refused")
        supplement = revised(self.incomplete, 9, "supplement", role="speaker")
        with self.assertRaisesRegex(ValueError, "предыдущей версии"):
            self.send(supplement)
        self.assertEqual(self.send(revised(self.incomplete, 8)), "missing")
        self.assertEqual(self.send(supplement), "confirmed")
        self.assertEqual(self.send(revised(self.external, 1, manual_id=None, role="слушатель")), "review")
        self.assertEqual(sum(i["confirmed"] for i in a.get(EVIDENCE).json()), 1)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM evidence.outbox WHERE basis_id=:id"),
                                         dict(id=self.internal.basis_id)), 1)
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM evidence.results WHERE edition_id=:id"),
                                         dict(id=EDITION)), 2)

    def test_dispute_gap_and_revoked_grant(self):
        supplement = revised(self.incomplete, 2, "supplement", role="слушатель")
        with self.assertRaisesRegex(ValueError, "предыдущей версии"):
            self.send(supplement)
        self.send(revised(self.incomplete, 1, disputed=True))
        self.assertEqual(self.send(supplement), "review")
        self.allow(supplement, self.editor)
        client = self.login("editor").request
        self.assertEqual(len(client.get(REVIEWS).json()), 1)
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM evidence.grants WHERE basis_id=:id"), dict(id=supplement.basis_id))
        self.assertEqual(client.get(REVIEWS).json(), [])
        self.assertEqual(client.put(REVIEWS + "/" + str(supplement.basis_id), headers=EDIT,
                                    data=dict(version=2, result_id=None, accepted=True)).status, 404)

    def test_same_delivery_for_different_owners(self):
        other = self.incomplete.model_copy(update={"delivery_id": self.internal.delivery_id})
        barrier = Barrier(2)

        def attempt(event):
            try:
                with self.db.begin() as conn:
                    barrier.wait(timeout=10)
                    apply_decision(conn, event)
                    return "applied"
            except ValueError:
                return "conflict"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(attempt, [other, self.internal]), ["applied", "conflict"])
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM evidence.outbox WHERE correlation_id=:id"),
                                         dict(id=other.delivery_id)), 1)

    def test_revision_and_delegation(self):
        request = self.login("editor").request
        self.assertEqual(self.send(self.external), "review")
        self.allow(self.external, self.editor)
        self.assertEqual(len(request.get(REVIEWS).json()), 1)
        path = REVIEWS + "/" + str(self.external.basis_id)
        body = {"version": 1, "result_id": None, "accepted": True}
        self.assertEqual(request.put(path, data=body).status, 403)
        self.send(revised(self.external, 3, "revoke", role=None, edition_id=None))
        self.assertEqual(request.put(path, headers=EDIT, data=body).status, 404)
        self.assertEqual(request.get(REVIEWS).json(), [])
        self.assertEqual(self.send(self.incomplete), "missing")
        self.assertEqual(self.send(revised(self.incomplete, 2, "supplement", role="участник")), "confirmed")

    def test_review_is_bound_to_manual_revision(self):
        self.send(self.external)
        self.allow(self.external, self.editor)
        editor = self.login("editor").request
        path = REVIEWS + "/" + str(self.external.basis_id)
        body = dict(version=1, result_id=None, accepted=True)
        self.assertEqual(editor.put(path, headers=EDIT, data=body).status, 204)
        owner = self.login("teacher-a").request
        portfolio = owner.get(EVIDENCE).json()[0]
        manual = "/api/achievements/" + str(MANUAL)
        original = owner.get(manual).json()
        changes = {k: original[k] for k in ("kind","title","starts_on","organization","track","version")}
        changes.update(request_id=str(uuid4()), expected_profile=str(self.external.owner_id), role="Соавтор")
        self.assertEqual(owner.put(manual, headers=EDIT, data=changes).status, 200)
        self.assertEqual(owner.get(EVIDENCE).json()[0]["manual_version"], original["version"])
        next_event = revised(self.external, 2)
        self.assertEqual(self.send(next_event), "review")
        self.allow(next_event, self.editor)
        body.update(version=2, result_id=portfolio["result_id"])
        self.assertEqual(editor.put(path, headers=EDIT, data=body).status, 204)
        self.assertEqual(owner.get(EVIDENCE).json()[0]["manual_version"], original["version"] + 1)

    def test_portfolio_and_review_in_chromium(self):
        self.send(self.external)
        self.send(self.internal)
        self.send(self.incomplete)
        a, b, editor = (self.login(user) for user in ("teacher-a", "teacher-b", "editor"))
        self.assertEqual(self.login(None).request.get(EVIDENCE).status, 401)
        self.assertEqual(a.request.post(EVIDENCE, headers=EDIT, data={}).status, 405)
        self.assertEqual(b.request.get(EVIDENCE, headers={"X-FTTC-Profile": str(self.external.owner_id)}).status, 401)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT id FROM hub.annual_activities WHERE id=ANY(:ids) AND marked
            """), dict(ids=[self.external.participation_id, self.internal.participation_id])),
                             self.internal.participation_id)
        self.assertEqual(editor.request.get(REVIEWS).json(), [])
        self.allow(self.external, self.external.owner_id)
        self.allow(self.external, self.editor)
        path = REVIEWS + "/" + str(self.external.basis_id)
        body = dict(version=1, result_id=next(i["result_id"] for i in a.request.get(EVIDENCE).json() if i["confirmed"]), accepted=True)
        for ctx in (a, b, self.login("supervisor-a"), self.login("admin")):
            self.assertEqual(ctx.request.get(REVIEWS).json(), [])
            self.assertEqual(ctx.request.put(path, headers=EDIT, data=body).status, 404)
        reviewer = editor.new_page()
        reviewer.goto("/portfolio")
        approve = reviewer.get_by_role("button", name="Подтвердить связь")
        expect(approve).to_be_visible()
        self.capture(reviewer, "review")
        with reviewer.expect_response(BASE + path) as reply:
            approve.click()
        self.assertEqual(reply.value.status, 204)
        expect(approve).to_have_count(0)
        self.assertEqual(editor.request.put(path, headers=EDIT, data=body).status, 404)
        items = a.request.get(EVIDENCE).json()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["manual_id"], str(MANUAL))
        self.assertEqual(len(items[0]["bases"]), 2)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT count(*) FROM hub.annual_activities WHERE id=ANY(:ids) AND marked
            """), dict(ids=[self.external.participation_id, self.internal.participation_id])), 1)
        page = a.new_page()
        page.goto("/portfolio")
        visible = page.get_by_text("Действующих оснований — 2")
        expect(visible).to_be_visible()
        expect(page.locator(".evidence-source")).to_have_count(2)
        expect(page.get_by_text("Семинар по формирующему оцениванию")).to_have_count(0)
        self.capture(page, "confirmed")
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.capture(page, "mobile")
        other = b.new_page()
        other.set_viewport_size({"width": 390, "height": 844})
        other.goto("/portfolio")
        expect(other.get_by_text("Нужны сведения — роль")).to_be_visible()
        self.capture(other, "missing")
        original = visible.element_handle()
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.url == BASE + EVIDENCE
                or r.resource_type == "document" else None)
        held = []
        page.route(BASE + EVIDENCE, lambda route: held.append(route))
        button = page.get_by_role("button", name="Обновить подтверждения")
        with page.expect_request(BASE + EVIDENCE):
            button.click()
        button.dispatch_event("click")
        expect(visible).to_be_visible()
        deadline = time.monotonic() + 5
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        self.assertEqual(len(held), 1)
        held.pop().fulfill(status=503, json={"detail": "Нет связи"})
        expect(page.get_by_role("alert")).to_contain_text("Нет связи")
        self.assertTrue(original.evaluate("el => el.isConnected"))
        page.unroute(BASE + EVIDENCE)
        page.get_by_text("Повторить запрос").click()
        expect(page.get_by_role("alert")).to_have_count(0)
        self.assertTrue(original.evaluate("el => el.isConnected"))
        self.assertEqual(requests, [BASE + EVIDENCE] * 2)
        self.send(revised(self.external, 2, "revoke", role=None, manual_id=None))
        button.click()
        expect(page.get_by_text("Действующих оснований — 1")).to_be_visible()
        self.send(revised(self.internal, 2, "revoke", role=None))
        self.send(revised(self.external, 1))
        button.click()
        expect(page.get_by_text("Подтверждено независимо", exact=False)).to_have_count(0)
        expect(page.get_by_text("Отмечено преподавателем")).to_be_visible()
        expect(page.get_by_text("Докладчик · ИТМО")).to_be_visible()
        expect(other.get_by_text("Нужны сведения — роль")).to_be_visible()
        page.locator(".evidence summary").click()
        self.capture(page, "withdrawn")
        page.route(BASE + EVIDENCE, lambda route: route.fulfill(status=403, json={}))
        button.click()
        expect(page.locator(".evidence")).to_have_count(0)
        page.unroute(BASE + EVIDENCE)
        self.assertEqual(a.request.post("/api/auth/local-login", headers=LOGIN,
                                        data={"account": "teacher-b"}).status, 204)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.get_by_text("Нужны сведения — роль")).to_be_visible()
        expect(page.get_by_text("Докладчик · ИТМО")).to_have_count(0)

    def capture(self, page, label):
        if directory := os.getenv("FTTC_EVIDENCE_SCREENSHOTS"):
            page.evaluate("document.fonts.ready")
            page.screenshot(path=Path(directory) / f"47-{label}.png", full_page=True)
