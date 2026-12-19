import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:18046"
LOCAL = "local-login.example.toml"
CATALOG = "/api/catalog-cards"
PERSONAL = "/api/participations"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
DATE = "2020-10-15"
TITLES = {"internal": "Мастерская формирующего оценивания", "external": "Форум языкового образования"}
BASIS = "отмечено преподавателем"


class ParticipationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Для приёмки нужна отдельная БД fttc_test")
        subprocess.run([sys.executable, "-m", "app.seed", LOCAL, "--grant-catalog-editor"], check=True)
        cls.enterClassContext(server(LOCAL, BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        with self.db.connect() as conn:
            self.year = conn.scalar(text("SELECT greatest(2020, max(start_year) + 1) FROM hub.plans"))
        self.editor = self.context("editor").request
        self.cards, self.plans = [], []
        self.addCleanup(self.remove_created)

    def context(self, account=None):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU", viewport={"width": 1280, "height": 950})
        self.addCleanup(ctx.close)
        if account:
            reply = ctx.request.post("/api/auth/local-login", headers=SESSION, data={"account": account})
            self.assertEqual(reply.status, 204, reply.text())
        return ctx

    def remove_created(self):
        with self.db.begin() as conn:
            for card in self.cards:
                conn.execute(text("""
                    DELETE FROM hub.participation_marks WHERE participation_id IN
                        (SELECT id FROM hub.catalog_participations WHERE card_id = :card)
                """), {"card": card})
                conn.execute(text("DELETE FROM hub.catalog_participations WHERE card_id = :card"), {"card": card})
                conn.execute(text("DELETE FROM hub.catalog_cards WHERE id = :card"), {"card": card})
            for plan in self.plans:
                conn.execute(text("DELETE FROM hub.plans WHERE id = :plan"), {"plan": plan})

    def plan(self, client, year=None, ready=True):
        reply = client.post("/api/plans", headers=EDIT, data={"start_year": year or self.year})
        self.assertEqual(reply.status, 201, reply.text())
        plan = reply.json()["id"]
        self.plans.append(plan)
        if ready:
            self.assertEqual(client.put(f"/api/plans/{plan}/tracks", headers=EDIT,
                                        data={"extra_tracks": ["extra_1"]}).status, 204)
        return plan

    def card(self, kind, published=True):
        fields = {"title": TITLES[kind], "catalog_kind": kind, "source_url": f"https://example.invalid/{kind}",
                  "starts_on": DATE if kind == "external" else None, "ends_on": None}
        reply = self.editor.post(CATALOG, headers=EDIT, data=fields)
        self.assertEqual(reply.status, 201, reply.text())
        card = reply.json()
        self.cards.append(card["id"])
        if published:
            reply = self.editor.put(f"{CATALOG}/{card['id']}/publication", headers=EDIT, data={"published": True})
            self.assertEqual(reply.status, 200, reply.text())
            card = reply.json()
        return card

    def setup_supervision(self, teacher_id, supervisor_id):
        params = {"teacher": teacher_id, "supervisor": supervisor_id}
        with self.db.begin() as conn:
            before = conn.scalar(text("SELECT supervisor_id FROM hub.supervision WHERE employee_id = :teacher"), params)
            conn.execute(text("""
                INSERT INTO hub.supervision (employee_id, supervisor_id) VALUES (:teacher, :supervisor)
                ON CONFLICT (employee_id) DO UPDATE SET supervisor_id = excluded.supervisor_id
            """), params)

        def restore():
            with self.db.begin() as conn:
                if before:
                    conn.execute(text("UPDATE hub.supervision SET supervisor_id = :old WHERE employee_id = :teacher"),
                                 params | {"old": before})
                else:
                    conn.execute(text("DELETE FROM hub.supervision WHERE employee_id = :teacher"), params)
        self.addCleanup(restore)

    @staticmethod
    def fields(plan, card):
        return {"plan_id": plan, "track": "extra_1", "kind": "event", "due_date": DATE,
                "card_version": card["version"]}

    def db_state(self, card_id):
        # Include every persisted mark and original snapshot to detect changes after a denied request.
        with self.db.connect() as conn:
            return conn.execute(text("""
                SELECT to_jsonb(p), coalesce((SELECT jsonb_agg(to_jsonb(m) ORDER BY m.version)
                    FROM hub.participation_marks m WHERE m.participation_id = p.id), '[]')
                FROM hub.catalog_participations p WHERE card_id = :card ORDER BY p.id
            """), {"card": card_id}).all()

    def assert_projections(self, client, plan, record, marked):
        plan_data = client.get("/api/plans/" + plan).json()
        rows = [row for row in plan_data["activities"] if row["id"] == record]
        self.assertEqual(len(rows), 1)
        activity = rows[0]
        self.assertEqual((activity["source"], activity["marked"], activity["due_date"]),
                         ("catalog", marked, DATE))
        self.assertEqual(activity["result"].lower() if activity["result"] else None, BASIS if marked else None)
        child = client.get(f"/api/plans/{plan}/activities/{record}").json()
        self.assertEqual((child["marked"], child["version"]), (marked, activity["version"]))
        portfolio = client.get(PERSONAL, params={"marked_only": True}).json()
        self.assertEqual(sum(row["id"] == record for row in portfolio), int(marked))

    def concurrent_puts(self, context, path, bodies, *, expire_while_waiting=False):
        cookie = context.cookies()[0]
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def put(body):
            request = Request(BASE + path, method="PUT", headers=headers, data=json.dumps(body).encode())
            try:
                with urlopen(request, timeout=20) as reply:
                    return reply.status, json.load(reply)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.db.begin() as lock, self.db.connect() as observer:
                lock.execute(text("LOCK TABLE hub.plans IN EXCLUSIVE MODE"))
                pid = lock.scalar(text("SELECT pg_backend_pid()"))
                futures = [pool.submit(put, body) for body in bodies]
                # Count actual application backends queued behind this transaction before releasing it.
                deadline = time.monotonic() + 10
                while observer.scalar(text("""
                    SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()
                        AND usename = 'fttc_app' AND :pid = ANY(pg_blocking_pids(pid))
                """), {"pid": pid}) < 2:
                    observer.commit()
                    if time.monotonic() >= deadline or any(f.done() for f in futures):
                        self.fail("Два HTTP-запроса не дошли одновременно до блокировки PostgreSQL")
                    time.sleep(0.03)
                if expire_while_waiting:
                    # This instant is after both requests started but before either may write.
                    lock.execute(text("UPDATE hub.sessions SET expires_at = clock_timestamp() WHERE token_hash = :digest"),
                                 {"digest": hashlib.sha256(cookie["value"].encode("ascii")).digest()})
            return [f.result() for f in futures]

    def test_simultaneous_plans_and_marks(self):
        a = self.context("teacher-a")
        plan = self.plan(a.request)
        card = self.card("internal")
        path = f"{CATALOG}/{card['id']}/participation"
        body = self.fields(plan, card)
        replies = self.concurrent_puts(a, path, [body, body])
        self.assertTrue(all(status in (200, 201) for status, _ in replies), replies)
        ids = {data["id"] for _, data in replies}
        self.assertEqual(len(ids), 1)
        record = ids.pop()
        self.assertEqual(len(self.db_state(card["id"])), 1)
        self.assert_projections(a.request, plan, record, False)
        activity_path = f"/api/plans/{plan}/activities/{record}"
        self.assertIsNone(a.request.get(activity_path).json()["description"])
        self.assertEqual(a.request.put(activity_path + "/description", headers=EDIT,
                                       data={"description": "SYN", "expected_description": None}).status, 404)

        mark = {"marked": True, "version": 0}
        personal = f"{PERSONAL}/{record}"
        replies = self.concurrent_puts(a, personal + "/mark", [mark, mark])
        self.assertEqual([(status, row["version"]) for status, row in replies], [(200, 1), (200, 1)])
        state = self.db_state(card["id"])
        self.assertEqual(len(state), 1)
        self.assertEqual([m["marked"] for m in state[0][1]], [True])
        self.assert_projections(a.request, plan, record, True)
        cleared = a.request.put(personal + "/mark", headers=EDIT, data={"marked": False, "version": 1})
        self.assertEqual(cleared.status, 200, cleared.text())
        self.assertEqual(a.request.put(personal + "/mark", headers=EDIT, data=mark).status, 409)
        self.assertEqual([(m["version"], m["marked"]) for m in self.db_state(card["id"])[0][1]],
                         [(1, True), (2, False)])
        self.assert_projections(a.request, plan, record, False)

        another = self.plan(a.request, self.year + 1)
        card = self.card("external")
        replies = self.concurrent_puts(a, f"{CATALOG}/{card['id']}/participation",
                                       [self.fields(p, card) for p in (plan, another)])
        self.assertEqual(sum(status in (200, 201) for status, _ in replies), 1, replies)
        self.assertIn(409, [status for status, _ in replies])
        self.assertEqual(len(self.db_state(card["id"])), 1)

    def test_session_expires_while_mark_waits_for_plan(self):
        owner = self.context("teacher-a")
        plan = self.plan(owner.request)
        card = self.card("internal")
        planned = owner.request.put(f"{CATALOG}/{card['id']}/participation", headers=EDIT,
                                    data=self.fields(plan, card))
        self.assertEqual(planned.status, 200, planned.text())
        path = f"{PERSONAL}/{planned.json()['id']}/mark"
        before = self.db_state(card["id"])
        body = {"marked": True, "version": 0}
        replies = self.concurrent_puts(owner, path, [body, body], expire_while_waiting=True)
        self.assertEqual([status for status, _ in replies], [401, 401])
        self.assertEqual(self.db_state(card["id"]), before)

    def test_visibility_and_manual_route(self):
        owner, peer, supervisor = [self.context(account).request for account in
                                   ("teacher-a", "teacher-b", "supervisor-a")]
        self.setup_supervision(owner.get("/api/me").json()["id"], supervisor.get("/api/me").json()["id"])
        plan = self.plan(owner)
        peer_plan = self.plan(peer)
        unprepared = self.plan(owner, self.year + 1, ready=False)
        eligible = {p["id"] for p in owner.get("/api/participation-plans").json()}
        self.assertIn(plan, eligible)
        self.assertNotIn(peer_plan, eligible)
        self.assertNotIn(unprepared, eligible)
        self.assertNotIn(plan, {p["id"] for p in supervisor.get("/api/participation-plans").json()})
        card = self.card("internal", published=False)
        plan_path = f"{CATALOG}/{card['id']}/participation"
        body = self.fields(plan, card)
        self.assertEqual(owner.put(plan_path, headers=EDIT, data=body).status, 404)
        self.assertEqual(self.db_state(card["id"]), [])
        card = self.editor.put(f"{CATALOG}/{card['id']}/publication", headers=EDIT, data={"published": True}).json()
        self.assertEqual(owner.put(plan_path, headers=EDIT, data=body).status, 409)
        body = self.fields(plan, card)
        for change, status in (({"plan_id": peer_plan}, 404), ({"plan_id": unprepared}, 409),
                               ({"track": "extra_2"}, 409), ({"due_date": None}, 422)):
            self.assertEqual(owner.put(plan_path, headers=EDIT, data=body | change).status, status)
        self.assertEqual(self.db_state(card["id"]), [])
        created = owner.put(plan_path, headers=EDIT, data=body)
        self.assertIn(created.status, (200, 201), created.text())
        record = created.json()["id"]
        path = f"{PERSONAL}/{record}"
        child = f"/api/plans/{plan}/activities/{record}"
        mark = {"version": 0, "marked": True}
        self.assertEqual(owner.put(path + "/mark", data=mark).status, 403)
        self.assertEqual(owner.put(path + "/mark", headers=EDIT | {"Origin": "https://example.invalid"},
                                   data=mark).status, 403)
        mark_reply = owner.put(path + "/mark", headers=EDIT, data=mark)
        self.assertEqual(mark_reply.status, 200, mark_reply.text())
        previous = self.db_state(card["id"])
        for foreign in (peer, self.editor, supervisor):
            self.assertEqual(foreign.get(path).status, 404)
            self.assertEqual(foreign.get(PERSONAL, params={"card_id": card["id"]}).json(), [])
            self.assertEqual(foreign.put(path + "/mark", headers=EDIT, data={"version": 1, "marked": False}).status, 404)
            self.assertEqual(self.db_state(card["id"]), previous)
        self.assertEqual(owner.patch(child, headers=EDIT, data={"result": "Ошибочная замена"}).status, 404)
        self.assertEqual(owner.put(f"/api/plans/{plan}/tracks", headers=EDIT, data={"extra_tracks": ["extra_2"]}).status, 409)
        self.assertEqual(self.db_state(card["id"]), previous)
        self.assertTrue(supervisor.get(child).json()["marked"])
        self.assertEqual(peer.get(child).status, 404)
        # #50 consumes the existing scoped annual-plan read, including manual #33 rows.
        manual = owner.post(f"/api/plans/{plan}/activities", headers=EDIT, data={
            "kind": "training", "track": "learning", "due_date": DATE, "title": "Практикум преподавателя",
        })
        self.assertEqual(manual.status, 201, manual.text())
        manual_id = manual.json()["id"]
        manual_path = f"/api/plans/{plan}/activities/{manual_id}"
        self.assertEqual(owner.patch(manual_path, headers=EDIT, data={"result": "Провёл практикум"}).status, 204)
        self.assertEqual(owner.put(path + "/mark", headers=EDIT, data={"marked": False, "version": 1}).status, 200)
        rows = supervisor.get("/api/plans/" + plan).json()["activities"]
        self.assertCountEqual([(a["id"], a["source"], a["result"]) for a in rows],
                              [(record, "catalog", None), (manual_id, "manual", "Провёл практикум")])
        previous = self.db_state(card["id"])
        self.assertEqual(owner.post("/api/auth/logout", headers=SESSION).status, 204)
        for reply in (owner.get(path), owner.get(PERSONAL), owner.put(plan_path, headers=EDIT, data=body),
                      owner.put(path + "/mark", headers=EDIT, data={"version": 1, "marked": False})):
            self.assertEqual(reply.status, 401)
        self.assertEqual(self.db_state(card["id"]), previous)

    def plan_from_card(self, page, card, plan, screenshot=False):
        page.goto("/catalogs/" + card["id"])
        expect(page.get_by_role("heading", name=card["title"], exact=True)).to_be_visible()
        selector = page.get_by_role("combobox", name="Годовой ИПР", exact=True)
        expect(selector).to_have_value("")
        selector.select_option(plan)
        page.get_by_role("combobox", name="Трек", exact=True).select_option("extra_1")
        page.get_by_role("combobox", name="Вид активности", exact=True).select_option("event")
        due = page.get_by_label("Срок в ИПР")
        if card["starts_on"] is None:
            expect(due).to_have_value("")
        due.fill(DATE)
        if screenshot:
            self.screenshot(page, "catalog")
        page.get_by_role("button", name="Запланировать", exact=True).click()
        expect(page.get_by_text("Запланировано", exact=True)).to_be_visible()
        return page.get_by_role("link", name="Открыть личную запись").get_attribute("href").split("/")[-1]

    def screenshot(self, target, name):
        if directory := os.getenv("FTTC_PARTICIPATION_SCREENSHOTS"):
            target.screenshot(path=Path(directory) / f"46-{name}.png", animations="disabled")

    def test_browser_catalog_plan_portfolio_and_correction(self):
        ctx = self.context()
        page = ctx.new_page()
        page.goto("/")
        page.get_by_role("button", name="Войти как преподаватель", exact=True).click()
        expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        plan = self.plan(ctx.request)
        external, internal = self.card("external"), self.card("internal")
        record = self.plan_from_card(page, external, plan, screenshot=True)
        self.assert_projections(ctx.request, plan, record, False)
        personal_url = "/participations/" + record
        live_plan = ctx.new_page()
        live_plan.goto("/?plan=" + plan)
        live_activity = live_plan.locator(".activity").filter(has_text=external["title"])
        expect(live_activity).to_contain_text("Запланировано")
        second = ctx.new_page()
        second.goto(personal_url)
        mark_button = "Отметить участие"
        expect(second.get_by_role("button", name=mark_button, exact=True)).to_be_visible()
        # Delay the second tab's write until the first received its HTTP 200.
        # Both clicks carry the original visible version and reach the real server.
        held = []
        mark_api = BASE + PERSONAL + "/" + record + "/mark"
        second.route(mark_api, lambda route: held.append(route))
        with second.expect_request(mark_api):
            second.get_by_role("button", name=mark_button, exact=True).click()
        with page.expect_response(mark_api) as first_mark:
            page.get_by_role("button", name=mark_button, exact=True).click()
        self.assertEqual(first_mark.value.status, 200)
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0].request.post_data_json, {"version": 0, "marked": True})
        with second.expect_response(mark_api) as repeat:
            held[0].continue_()
        self.assertEqual(repeat.value.status, 200)
        second.unroute(mark_api)
        expect(live_activity).to_contain_text("Участие отмечено")
        self.assert_projections(ctx.request, plan, record, True)
        saved = self.db_state(external["id"])
        self.assertEqual((len(saved), len(saved[0][1]), saved[0][1][0]["marked"]), (1, 1, True))

        page.goto("/?plan=" + plan)
        activity = page.locator(".activity").filter(has_text=external["title"])
        expect(activity).to_contain_text("Участие отмечено")
        expect(activity.get_by_role("button", name="Отметить результат")).to_have_count(0)
        self.screenshot(page.locator("#plan-detail"), "plan")
        page.get_by_role("link", name="Портфолио", exact=True).click()
        portfolio_title = page.get_by_role("link", name=external["title"], exact=True)
        expect(portfolio_title).to_be_visible()
        expect(page.get_by_text(re.compile(BASIS, re.I), exact=True)).to_be_visible()
        self.screenshot(page, "portfolio")

        internal_id = self.plan_from_card(page, internal, plan)
        page.get_by_role("button", name=mark_button, exact=True).click()
        expect(page.get_by_text("Участие отмечено", exact=True)).to_be_visible()
        self.assert_projections(ctx.request, plan, internal_id, True)

        peer_ctx = self.context("teacher-b")
        peer = peer_ctx.new_page()
        peer_plan = self.plan(peer_ctx.request)
        peer_record = self.plan_from_card(peer, external, peer_plan)
        peer.get_by_role("button", name=mark_button, exact=True).click()
        expect(peer.get_by_text("Участие отмечено", exact=True)).to_be_visible()
        self.assertNotEqual(record, peer_record)
        before_denial = self.db_state(external["id"])
        self.assertEqual(len(before_denial), 2)
        peer.goto(personal_url)
        expect(peer.get_by_role("heading", name="Личная запись недоступна")).to_be_visible()
        self.assertEqual(peer_ctx.request.put(mark_api, headers=EDIT, data={"marked": False, "version": 1}).status, 404)
        self.assertEqual(self.db_state(external["id"]), before_denial)

        editor = self.context("editor").new_page()
        editor.goto("/catalogs/" + external["id"])
        editor.get_by_role("button", name="Редактировать").click()
        editor.get_by_label("Название", exact=True).fill("Обновлённая программа форума")
        editor.get_by_label("Начало", exact=True).fill("2021-05-01")
        editor.get_by_role("button", name="Сохранить изменения").click()
        editor.get_by_role("button", name="Снять с публикации").click()
        expect(editor.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        page.goto("/catalogs/" + external["id"])
        expect(page.get_by_role("heading", name="Карточка недоступна")).to_be_visible()
        self.assertEqual(self.db_state(external["id"]), before_denial)
        repeated = ctx.request.put(f"{CATALOG}/{external['id']}/participation", headers=EDIT,
                                   data=self.fields(plan, external))
        self.assertEqual(repeated.status, 200, repeated.text())
        self.assertEqual(repeated.json()["card_version"], external["version"])
        page.goto("/")
        page.get_by_role("link", name="Моё участие", exact=True).click()
        page.get_by_role("link", name=external["title"], exact=True).click()
        expect(page).to_have_url(BASE + personal_url)
        expect(page.get_by_role("heading", name=external["title"])).to_be_visible()
        expect(page.get_by_role("link", name=external["source_url"])).to_be_visible()
        expect(page.locator(f'time[datetime="{DATE}"]')).to_be_visible()
        live_portfolio = ctx.new_page()
        live_portfolio.goto("/portfolio")
        shown = live_portfolio.get_by_role("link", name=external["title"], exact=True)
        expect(shown).to_be_visible()
        page.get_by_role("button", name="Снять отметку участия", exact=True).click()
        expect(shown).to_have_count(0)
        expect(page.get_by_text("Отметка снята преподавателем", exact=False)).to_be_visible()
        expect(live_activity).to_contain_text("Запланировано")
        self.assert_projections(ctx.request, plan, record, False)
        self.assert_projections(ctx.request, plan, internal_id, True)
        self.assert_projections(peer_ctx.request, peer_plan, peer_record, True)
        page.get_by_role("link", name="Портфолио", exact=True).click()
        expect(page.get_by_role("link", name=internal["title"], exact=True)).to_be_visible()
        expect(portfolio_title).to_have_count(0)
        page.goto("/?plan=" + plan)
        expect(activity).to_contain_text("Запланировано")
        expect(activity.get_by_role("button", name="Отметить результат")).to_have_count(0)
