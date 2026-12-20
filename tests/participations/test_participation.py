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
SEARCH = CATALOG + "/search"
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
                conn.execute(text("""
                    DELETE FROM hub.planning_changes WHERE participation_id IN
                        (SELECT id FROM hub.catalog_participations WHERE card_id = :card)
                """), {"card": card})
                conn.execute(text("DELETE FROM hub.catalog_participations WHERE card_id = :card"), {"card": card})
                conn.execute(text("DELETE FROM hub.catalog_favorites WHERE card_id = :card"), {"card": card})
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

    def publication(self, path, published):
        version = self.editor.get(path).json()["version"]
        return self.editor.put(path + "/publication", headers=EDIT, params={"version": version},
                               data={"published": published})

    def card(self, kind, published=True):
        fields = {"title": TITLES[kind], "catalog_kind": kind, "source_url": f"https://example.invalid/{kind}",
                  "starts_on": DATE if kind == "external" else None, "ends_on": None}
        reply = self.editor.post(CATALOG, headers=EDIT, data=fields)
        self.assertEqual(reply.status, 201, reply.text())
        card = reply.json()
        self.cards.append(card["id"])
        if published:
            reply = self.publication(f"{CATALOG}/{card['id']}", True)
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

    def concurrent_puts(self, context, path, bodies, *, expire_while_waiting=False, favorites=False):
        cookie = context.cookies()[0]
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def put(endpoint, body):
            request = Request(BASE + endpoint, method="PUT", headers=headers, data=json.dumps(body).encode())
            try:
                with urlopen(request, timeout=20) as reply:
                    return reply.status, None if reply.status == 204 else json.load(reply)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.db.begin() as lock, self.db.connect() as observer:
                lock.execute(text("LOCK TABLE hub.catalog_cards IN EXCLUSIVE MODE" if favorites else
                                  "LOCK TABLE hub.plans IN EXCLUSIVE MODE"))
                pid = lock.scalar(text("SELECT pg_backend_pid()"))
                paths = [path] * len(bodies) if isinstance(path, str) else path
                futures = [pool.submit(put, url, body) for url, body in zip(paths, bodies, strict=True)]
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
        card = self.publication(f"{CATALOG}/{card['id']}", True).json()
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

    def plan_from_card(self, page, card, plan, screenshot=False, due_date=DATE):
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
        due.fill(due_date)
        if screenshot:
            self.screenshot(page, "catalog")
        page.get_by_role("button", name="Запланировать", exact=True).click()
        expect(page.get_by_text("Запланировано", exact=True)).to_be_visible()
        return page.get_by_role("link", name="Открыть личную запись").get_attribute("href").split("/")[-1]

    def screenshot(self, target, name):
        if directory := os.getenv("FTTC_PARTICIPATION_SCREENSHOTS"):
            target.screenshot(path=Path(directory) / f"46-{name}.png", animations="disabled")

    def test_personal_comparison_recounts_catalog_mark_in_another_tab(self):
        ctx = self.context("teacher-a")
        previous = self.plan(ctx.request)
        current = self.plan(ctx.request, self.year + 1)
        card = self.card("external")
        path = f"{CATALOG}/{card['id']}/participation"
        record = ctx.request.put(path, headers=EDIT, data=self.fields(current, card)).json()["id"]
        reader, writer = ctx.new_page(), ctx.new_page()
        reader.goto("/plans?plan=" + previous)
        reader.get_by_role("link", name="Сравнить годы").click()
        expect(reader.get_by_label("Второй год")).to_have_value(current)
        track = reader.locator(".year-track").last
        delta = track.locator(".year-delta")
        expect(delta).to_have_text(["+1", "0", "+1"])
        writer.goto("/participations/" + record)
        writer.get_by_role("button", name="Отметить участие", exact=True).click()
        expect(delta).to_have_text(["+1", "+1", "0"])
        track.get_by_role("button", name="Дополнительный трек 1, С результатом").click()
        expect(track.locator("li")).to_contain_text("Отмечено преподавателем")
        writer.get_by_role("button", name="Снять отметку участия").click()
        expect(delta).to_have_text(["+1", "0", "+1"])
        expect(track.locator("li")).to_have_count(0)
        track.get_by_role("button", name="Дополнительный трек 1, Без результата").click()
        expect(track.locator("li")).to_contain_text(card["title"])
        reader.get_by_role("link", name="Вернуться в ИПР").click()
        expect(reader.get_by_label("Учебный год")).to_have_value(previous)
        self.assertEqual(ctx.request.get("/api/plans/" + previous).json()["activities"], [])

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
        self.assertEqual(held[0].request.post_data_json, {"version": 0, "marked": True, "planning_version": 0})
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
        expect(page.get_by_role("listitem").filter(has=portfolio_title)
               .get_by_text(re.compile(BASIS, re.I), exact=True)).to_be_visible()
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

    def move_card(self, card, date):
        fields = {key: card[key] for key in ("title", "catalog_kind", "source_url", "ends_on")}
        reply = self.editor.put(f"{CATALOG}/{card['id']}?version={card['version']}", headers=EDIT,
                                data=fields | {"starts_on": date})
        self.assertEqual(reply.status, 200, reply.text())
        return reply.json()

    def test_favorite_scope_replay_and_history(self):
        ctx = self.context("teacher-a")
        owner, peer = ctx.request, self.context("teacher-b").request
        guest = self.context().request
        card = self.card("external")
        path = f"{CATALOG}/{card['id']}"
        favorite = path + "/favorite"
        self.assertEqual(guest.get("/api/calendar").status, 401)
        self.assertEqual(guest.put(favorite, headers=EDIT).status, 401)
        self.assertEqual(owner.put(favorite).status, 403)
        self.assertEqual(self.context("admin").request.put(favorite, headers=EDIT).status, 404)
        responses = self.concurrent_puts(ctx, favorite, [None, None], favorites=True)
        self.assertEqual(responses, [(204, None), (204, None)])
        self.assertTrue(owner.get(path).json()["favorite"])
        self.assertFalse(peer.get(path).json()["favorite"])
        actor = owner.get("/api/me").json()["id"]
        self.assertEqual(peer.delete(favorite + "?owner_id=" + actor, headers=EDIT).status, 204)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT owner_id::text FROM hub.catalog_favorites WHERE card_id = :id
            """), {"id": card["id"]}).scalars().all(), [actor])
        self.assertFalse(self.db_state(card["id"]))
        plan = self.plan(owner)
        record = owner.put(path + "/participation", data=self.fields(plan, card), headers=EDIT).json()["id"]
        for _ in range(2):
            self.assertEqual(owner.delete(favorite, headers=EDIT).status, 204)
        self.assertFalse(owner.get(path).json()["favorite"])
        self.assert_projections(owner, plan, record, False)
        self.assertEqual(owner.put(favorite, headers=EDIT).status, 204)
        self.assertNotIn(record, peer.get("/api/calendar?owner_id=" + actor).text())
        self.assertEqual(peer.get(PERSONAL + "/" + record).status, 404)
        self.assertEqual(self.publication(path, False).status, 200)
        self.assertEqual(self.editor.patch(path, params={"version": self.editor.get(path).json()["version"]},
                                           headers=EDIT, data={"title": "SYN-HIDDEN"}).status, 200)
        self.assertEqual(owner.get(path).status, 404)
        self.assertEqual(owner.put(favorite, headers=EDIT).status, 404)
        self.assertEqual(owner.delete(favorite, headers=EDIT).status, 404)
        self.assertNotIn(card["id"], owner.get(CATALOG).text())
        history = owner.get("/api/calendar")
        self.assertEqual(history.headers["cache-control"], "no-store")
        entry = next(e for e in history.json() if e["id"] == record)
        self.assertEqual((entry["title"], entry["available"]), (card["title"], False))
        for value in (card["id"], card["source_url"], "SYN-HIDDEN"):
            self.assertNotIn(value, history.text())
        page = ctx.new_page()
        page.goto("/calendar")
        expect(page.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        expect(page.locator('a[href^="/catalogs/"]')).to_have_count(0)
        self.assertEqual(owner.put(PERSONAL + "/" + record + "/cancel", headers=EDIT,
                                   data={"planning_version": 0}).status, 200)
        self.assertNotIn(record, owner.get("/api/calendar").text())

    def pending_route(self, page, held):
        # Playwright emits the request event before dispatching the route callback.
        deadline = time.monotonic() + 5
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        self.assertTrue(held)
        return held[0]

    def test_favorite_slow_retry_and_withdrawal(self):
        ctx = self.context("teacher-a")
        card = self.card("internal")
        path = CATALOG + "/" + card["id"]
        endpoint = BASE + path + "/favorite"
        page = ctx.new_page()
        page.goto("/catalogs")
        row = page.locator(".catalog-result").filter(has_text=card["title"])
        button = row.get_by_role("button")
        node = row.element_handle()
        requests, held = [], []
        page.on("request", lambda r: requests.append(r.url) if r.resource_type in ("document", "xhr") else None)
        page.route(endpoint, lambda route: held.append(route), times=1)
        with page.expect_request(endpoint):
            button.click()
        expect(button).to_be_disabled()
        button.evaluate("b => b.click()")
        self.assertEqual(requests, [endpoint])
        self.pending_route(page, held).fulfill(status=503, json={"detail": "SYN-503"})
        held.clear()
        expect(row.get_by_role("alert")).to_contain_text("SYN-503")
        expect(button).to_have_attribute("aria-pressed", "false")
        page.route(BASE + CATALOG, lambda route: held.append(route), times=1)
        with page.expect_request(BASE + CATALOG):
            button.click()
        expect(button).to_be_disabled()
        self.assertTrue(node.evaluate("n => n.isConnected"))
        self.pending_route(page, held).continue_()
        expect(button).to_have_attribute("aria-pressed", "true")
        self.assertTrue(node.evaluate("n => n.isConnected"))
        self.assertEqual(requests, [endpoint, BASE + CATALOG] * 2)
        # The original row is already marked. Wait for the filtered read before withdrawing the card.
        with page.expect_response(BASE + SEARCH) as favorites:
            page.get_by_role("button", name="Избранное", exact=True).click()
        self.assertEqual(favorites.value.status, 200)
        expect(button).to_have_attribute("aria-pressed", "true")
        # A denied write must clear the old list and its count even if the next read fails.
        self.assertEqual(self.publication(path, False).status, 200)
        page.route(BASE + SEARCH, lambda r: r.fulfill(status=503, json={"detail": "SYN-RETRY"}), times=1)
        button.click()
        expect(page.get_by_role("alert")).to_contain_text("SYN-RETRY")
        expect(row).to_have_count(0)
        expect(page.locator(".count")).to_have_count(0)
        page.get_by_role("button", name="Повторить запрос").click()
        expect(page.locator(".count")).to_contain_text("· 0")
        expect(page.locator("main")).not_to_contain_text(card["title"])

    def test_calendar_stale_response_after_cancel_and_switch(self):
        ctx = self.context("teacher-a")
        plan = self.plan(ctx.request)
        card = self.card("internal")
        path = CATALOG + "/" + card["id"]
        self.assertEqual(ctx.request.put(path + "/favorite", headers=EDIT).status, 204)
        record = ctx.request.put(path + "/participation", headers=EDIT, data=self.fields(plan, card)).json()["id"]
        a, b = ctx.new_page(), ctx.new_page()
        a.goto("/participations/" + record)
        held = []
        b.route(BASE + "/api/calendar", lambda r: held.append(r), times=1)
        with b.expect_request(BASE + "/api/calendar"):
            b.goto("/calendar")
        expect(b.get_by_role("status")).to_be_visible()
        route = self.pending_route(b, held)
        held.clear()
        old = route.fetch()
        self.assertIn(record, old.text())
        a.get_by_role("button", name="Отменить план").click()
        expect(b.locator(".calendar-lists")).to_be_visible()
        route.fulfill(response=old)
        expect(b.locator(".agenda li")).to_have_count(0)
        b.route(BASE + SEARCH, lambda r: held.append(r), times=1)
        with b.expect_request(BASE + SEARCH):
            b.goto("/catalogs?favorites=true")
        expect(b.get_by_role("status")).to_be_visible()
        route = self.pending_route(b, held)
        held.clear()
        old = route.fetch()
        self.assertTrue(next(c for c in old.json()["items"] if c["id"] == card["id"])["favorite"])
        a.get_by_role("button", name="Выйти").click()
        a.get_by_role("button", name="Войти под профилем преподавателя Б").click()
        expect(b.locator("#profile-name")).to_contain_text("SYN-PROFILE-B")
        route.fulfill(response=old)
        expect(b.locator(".count")).to_contain_text("· 0")
        expect(b.locator(".catalog-result")).to_have_count(0)

    def test_calendar_revocation_during_read(self):
        ctx = self.context("teacher-a")
        actor = ctx.request.get("/api/me").json()["id"]
        plan = self.plan(ctx.request)
        card = self.card("internal")
        path = CATALOG + "/" + card["id"]
        self.assertEqual(ctx.request.put(path + "/favorite", headers=EDIT).status, 204)
        record = ctx.request.put(path + "/participation", headers=EDIT, data=self.fields(plan, card)).json()["id"]
        page = ctx.new_page()
        page.goto("/calendar")
        expect(page.locator(".agenda")).to_contain_text(card["title"])
        held = []
        page.route(BASE + "/api/calendar", lambda r: held.append(r), times=1)
        page.get_by_role("button", name="Обновить").click()
        route = self.pending_route(page, held)
        previous = route.fetch()
        self.assertIn(record, previous.text())
        try:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{supervisor}' WHERE id = :id"), {"id": actor})
            self.assertFalse(ctx.request.get(path).json()["favorite"])
            self.assertEqual(ctx.request.put(path + "/favorite", headers=EDIT).status, 404)
            self.assertEqual(ctx.request.get("/api/calendar").json(), [])
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.get_by_role("heading", name="Раздел недоступен")).to_be_visible()
            route.fulfill(response=previous)
            expect(page.locator("main")).not_to_contain_text(card["title"])
            expect(page.get_by_role("link", name="Календарь")).to_have_count(0)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{teacher}' WHERE id = :id"), {"id": actor})

    def test_calendar_and_favorites_replace_initial_read(self):
        ctx = self.context("teacher-a")
        plan = self.plan(ctx.request)
        card = self.card("internal")
        path = CATALOG + "/" + card["id"]
        self.assertEqual(ctx.request.put(path + "/favorite", headers=EDIT).status, 204)
        self.assertEqual(ctx.request.put(path + "/participation", headers=EDIT,
                                         data=self.fields(plan, card)).status, 200)
        calendar, favorites = ctx.new_page(), ctx.new_page()
        pending, saved = [], []
        calendar.route(BASE + "/api/calendar", lambda r: pending.append(r), times=1)
        favorites.route(BASE + SEARCH, lambda r: saved.append(r), times=1)
        calendar.goto("/calendar")
        favorites.goto("/catalogs?favorites=true")
        old_calendar = self.pending_route(calendar, pending)
        old_list = self.pending_route(favorites, saved)
        active, listed = old_calendar.fetch(), old_list.fetch()
        self.assertIn(card["id"], listed.text())
        self.assertIn(card["title"], active.text())
        self.assertEqual(self.publication(path, False).status, 200)
        calendar.get_by_role("button", name="Обновить").click()
        favorites.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(calendar.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        expect(favorites.locator(".count")).to_contain_text("· 0")
        old_calendar.fulfill(response=active)
        old_list.fulfill(response=listed)
        expect(calendar.get_by_role("heading", name="Без даты")).to_have_count(0)
        expect(favorites.locator("main")).not_to_contain_text(card["title"])

    def test_favorite_withdrawal_preserves_other_editor_forms(self):
        ctx = self.context("editor")
        first, second = self.card("internal"), self.card("external")
        edit, create, publish, listing, same = [ctx.new_page() for _ in range(5)]
        edit.goto("/catalogs/" + first["id"])
        edit.get_by_role("button", name="Редактировать").click()
        create.goto("/catalogs/new")
        same.goto("/catalogs/" + second["id"])
        same.get_by_role("button", name="Редактировать").click()
        for form in (edit, create, same):
            form.get_by_label("Название", exact=True).fill("SYN-UNSAVED")
        publish.goto("/catalogs/" + second["id"])
        publish.get_by_role("button", name="Добавить в избранное", exact=True).click()
        expect(publish.get_by_role("button", name="Убрать из избранного", exact=True)).to_be_visible()
        listing.goto("/catalogs?favorites=true")
        expect(listing.locator(".catalog-result")).to_have_count(1)
        publish.get_by_role("button", name="Снять с публикации").click()
        expect(listing.locator(".count")).to_contain_text("· 0")
        for form in (edit, create, same):
            expect(form.get_by_label("Название", exact=True)).to_have_value("SYN-UNSAVED")
        same.get_by_role("button", name="Сохранить изменения").click()
        expect(same.get_by_role("alert")).to_contain_text("Карточка изменилась")
        expect(same.get_by_label("Название", exact=True)).to_have_value("SYN-UNSAVED")

    def test_calendar_moscow_reschedule_and_cancel(self):
        ctx = self.context("teacher-a")
        plan = self.plan(ctx.request)
        school = self.move_card(self.card("internal"), "2026-12-19")
        forum = self.move_card(self.card("external"), "2026-12-28")
        idea = self.card("internal")
        self.editor.patch(f"{CATALOG}/{idea['id']}", params={"version": idea["version"]},
                          headers=EDIT, data={"title": "Школа устного перевода"})
        page = ctx.new_page()
        page.clock.set_fixed_time("2026-12-18T21:00:00Z")
        page.goto("/catalogs")
        page.get_by_role("button", name="Добавить в избранное · " + school["title"]).click()
        expect(page.get_by_role("button", name="Убрать из избранного · " + school["title"])).to_be_visible()
        page.get_by_role("button", name="Добавить в избранное · Школа устного перевода").click()
        expect(page.get_by_role("button", name="Убрать из избранного · Школа устного перевода")).to_be_visible()
        page.get_by_role("button", name="Избранное", exact=True).click()
        expect(page.locator(".catalog-result")).to_have_count(2)
        self.capture_calendar(page, "favorites")
        self.plan_from_card(page, school, plan, due_date="2026-12-22")
        page.get_by_role("button", name="Убрать из избранного", exact=True).click()
        expect(page.get_by_role("button", name="Добавить в избранное", exact=True)).to_be_visible()
        self.plan_from_card(page, forum, plan, due_date="2026-12-29")
        page.get_by_role("button", name="Выйти").click()
        page.get_by_role("button", name="Войти как преподаватель", exact=True).click()
        page.get_by_role("link", name="Возможности", exact=True).click()
        page.get_by_role("button", name="Избранное", exact=True).click()
        expect(page.locator(".catalog-result")).to_have_count(1)
        expect(page.locator(".catalog-result")).to_contain_text("Школа устного перевода")
        page.get_by_role("link", name="Календарь", exact=True).click()
        agenda = page.locator(".agenda li")
        expect(agenda).to_have_count(2)
        expect(agenda.first).to_contain_text(school["title"])
        expect(page.locator('[aria-current="date"] b')).to_have_text("19")
        page.get_by_role("button", name="19 декабря, мероприятий 1").click()
        expect(agenda).to_have_count(1)
        page.get_by_role("button", name="Весь месяц").click()
        self.move_card(school | {"ends_on": school["starts_on"]}, school["starts_on"])
        moved = self.move_card(forum | {"ends_on": "2027-01-02"}, "2026-12-31")
        page.get_by_role("button", name="Обновить").click()
        expect(agenda.last).to_contain_text("Перенос")
        expect(agenda.first.locator(".moved")).to_have_count(0)
        expect(agenda.last.locator(".moved time")).to_have_attribute("datetime", "2026-12-28")
        expect(agenda.last.locator("small time")).to_have_attribute("datetime", "2026-12-29")
        self.capture_calendar(page, "calendar")
        page.get_by_role("button", name="Следующий месяц").click()
        expect(agenda).to_have_count(1)
        expect(page.get_by_role("button", name="2 января, мероприятий 1")).to_be_visible()
        expect(page.get_by_role("button", name="3 января, мероприятий 0", exact=True)).to_be_visible()
        page.get_by_role("button", name="Сегодня").click()
        expect(agenda.first).to_contain_text(school["title"])
        page.get_by_role("button", name="Весь месяц").click()
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator(".month-grid")).to_be_hidden()
        expect(agenda).to_have_count(2)
        self.capture_calendar(page, "agenda")
        page.get_by_label("Каталог", exact=True).select_option("external")
        expect(agenda).to_have_count(1)
        moved = self.move_card(moved, "2027-01-01")
        page.get_by_role("button", name="Обновить").click()
        expect(agenda).to_have_count(0)
        page.get_by_role("button", name="Следующий месяц").click()
        expect(agenda).to_have_count(1)
        self.move_card(moved | {"catalog_kind": "internal", "ends_on": None}, None)
        page.get_by_role("button", name="Обновить").click()
        expect(agenda).to_have_count(0)
        page.get_by_label("Каталог", exact=True).select_option("internal")
        expect(page.get_by_role("heading", name="Без даты")).to_be_visible()
        expect(agenda).to_have_count(1)
        agenda.get_by_role("link").click()
        page.get_by_role("button", name="Отменить план").click()
        expect(page.get_by_text("План отменён", exact=True)).to_be_visible()
        page.go_back()
        expect(page.locator(".calendar-lists")).to_be_visible()
        expect(agenda).to_have_count(0)

    def capture_calendar(self, page, name):
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        if directory := os.getenv("FTTC_CALENDAR_SCREENSHOTS"):
            page.screenshot(path=Path(directory) / f"45-{name}.png", animations="disabled", full_page=True)

    def test_planning_history_scope_and_year_boundary(self):
        owner, peer, boss = [self.context(name).request for name in ("teacher-a", "teacher-b", "supervisor-a")]
        self.setup_supervision(owner.get("/api/me").json()["id"], boss.get("/api/me").json()["id"])
        old, new = self.plan(owner), self.plan(owner, self.year + 1)
        foreign = self.plan(peer)
        august, september = f"{self.year + 1}-08-31", f"{self.year + 1}-09-01"
        for kind in TITLES:
            with self.subTest(kind=kind):
                card = self.move_card(self.card(kind), august)
                url = f"{CATALOG}/{card['id']}"
                initial = self.fields(old, card) | {"due_date": august}
                first = owner.put(url + "/participation", headers=EDIT, data=initial).json()
                record = first["id"]
                path = f"{PERSONAL}/{record}"
                child = f"/api/plans/{old}/activities/{record}"
                moved = self.move_card(card, september)
                saved = owner.get(path).json()
                self.assertEqual((saved["plan_id"], saved["due_date"], saved["starts_on"],
                                  saved["current_card"]["starts_on"]), (old, august, august, september))
                cancel = {"planning_version": 0}
                edit = cancel | {"track": "learning", "due_date": september}
                replan = self.fields(new, moved) | {"planning_version": 2, "due_date": september}
                for command, body in (("/cancel", cancel), ("/edit", edit), ("/replan", replan)):
                    for outsider in (peer, boss, self.editor):
                        self.assertEqual(outsider.put(path + command, headers=EDIT, data=body).status, 404)
                    self.assertEqual(owner.put(path + command, data=body).status, 403)
                self.assertEqual(owner.put(path + "/edit", headers=EDIT, data=edit | {"track": "extra_2"}).status, 409)
                changed = owner.put(path + "/edit", headers=EDIT, data=edit).json()
                self.assertEqual((changed["plan_id"], changed["track"], changed["due_date"], changed["version"]),
                                 (old, "learning", september, 0))
                self.assertEqual(owner.put(path + "/cancel", headers=EDIT, data=cancel).status, 409)
                self.publication(url, False)
                saved = owner.get(path).json()
                self.assertIsNone(saved["current_card"])
                self.assertTrue(saved["active"])
                self.assertEqual(boss.get(child).json()["due_date"], september)
                cancel = {"planning_version": 1}
                self.assertFalse(owner.put(path + "/cancel", headers=EDIT, data=cancel).json()["active"])
                self.assertEqual(owner.put(url + "/participation", headers=EDIT, data=initial).status, 409)
                self.assertEqual(owner.put(path + "/replan", headers=EDIT, data=replan).status, 404)
                self.assertEqual(owner.put(path + "/mark", headers=EDIT,
                                           data={"marked": True, "version": 0, "planning_version": 2}).status, 409)
                for reader in (owner, boss):
                    self.assertEqual(reader.get(child).status, 404)
                    self.assertEqual(reader.get("/api/plans/" + old).json()["activities"], [])
                published = self.publication(url, True).json()
                self.assertEqual(owner.put(path + "/replan", headers=EDIT, data=replan).status, 409)
                replan["card_version"] = published["version"]
                for override, status in (({"plan_id": foreign}, 404), ({"track": "extra_2"}, 409),
                                         ({"owner_id": first["id"]}, 422)):
                    self.assertEqual(owner.put(path + "/replan", headers=EDIT, data=replan | override).status, status)
                again = owner.put(path + "/replan", headers=EDIT, data=replan).json()
                self.assertEqual((again["id"], again["plan_id"], again["starts_on"], again["card_version"]),
                                 (record, new, august, card["version"]))
                self.assertEqual([h["action"] for h in again["planning_history"]], ["plan", "edit", "cancel", "replan"])
                self.assertEqual(again["planning_history"][0]["due_date"], august)
                self.assertEqual(owner.put(path + "/mark", headers=EDIT, data={"version": 0, "marked": True}).status, 409)
                self.assertEqual(owner.put(path + "/cancel", headers=EDIT, data=cancel).status, 409)
                self.assertEqual(owner.put(path + "/replan", headers=EDIT, data=replan).status, 409)
                self.assertEqual(owner.get(child).status, 404)
                self.assertEqual(sum(a["id"] == record for a in boss.get("/api/plans/" + new).json()["activities"]), 1)
                self.assertNotIn(record, [r["id"] for r in owner.get(PERSONAL + "?marked_only=true").json()])

    def test_cancel_vs_mark_after_move(self):
        context = self.context("teacher-a")
        owner = context.request
        old, new = self.plan(owner), self.plan(owner, self.year + 1)
        card = self.card("external")
        first = owner.put(f"{CATALOG}/{card['id']}/participation", headers=EDIT, data=self.fields(old, card)).json()
        path = PERSONAL + "/" + first["id"]
        self.assertEqual(owner.put(path + "/cancel", headers=EDIT, data={"planning_version": 0}).status, 200)
        self.assertEqual(owner.put(f"/api/plans/{old}/tracks", headers=EDIT, data={"extra_tracks": ["extra_2"]}).status, 204)
        replan = self.fields(new, card) | {"planning_version": 1}
        self.assertEqual(owner.put(path + "/replan", headers=EDIT, data=replan).status, 200)
        cancel = {"planning_version": 2}
        mark = cancel | {"marked": True, "version": 0}
        replies = self.concurrent_puts(context, [path + "/cancel", path + "/mark"], [cancel, mark])
        self.assertCountEqual([status for status, _ in replies], [200, 409])
        saved = owner.get(path).json()
        self.assertEqual(saved["active"], saved["marked"])
        self.assertEqual(len(saved["history"]), int(saved["marked"]))
        self.assertEqual(len(owner.get("/api/plans/" + new).json()["activities"]), int(saved["marked"]))
        if not saved["active"]:
            owner.put(path + "/replan", headers=EDIT, data=replan | {"planning_version": 3})
            cancel = {"planning_version": 4}
            owner.put(path + "/mark", headers=EDIT, data=mark | cancel)
        self.assertEqual(owner.put(path + "/cancel", headers=EDIT, data=cancel).status, 409)
        self.assertEqual(owner.put(path + "/edit", headers=EDIT,
                                   data=cancel | {"track": "learning", "due_date": DATE}).status, 409)
        self.assert_projections(owner, new, first["id"], True)
        owner.put(path + "/mark", headers=EDIT, data=cancel | {"version": 1, "marked": False})
        result = owner.put(path + "/cancel", headers=EDIT, data=cancel).json()
        self.assertEqual([item["marked"] for item in result["history"]], [True, False])
        self.assertFalse(result["active"])

    def capture_planning(self, page, name):
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        if directory := os.getenv("FTTC_PARTICIPATION_SCREENSHOTS"):
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=Path(directory) / f"44-{name}.png", full_page=True, animations="disabled")

    def test_browser_two_tabs_cancel_retry_and_replan(self):
        ctx = self.context("teacher-a")
        plan = self.plan(ctx.request)
        for kind in TITLES:
            with self.subTest(kind=kind):
                card = self.move_card(self.card(kind), f"{self.year + 1}-08-31")
                card_url = "/catalogs/" + card["id"]
                put = BASE + CATALOG + "/" + card["id"] + "/participation"
                a, b = ctx.new_page(), ctx.new_page()
                for page in (a, b):
                    page.goto(card_url)
                    page.get_by_label("Годовой ИПР", exact=True).select_option(plan)
                    page.get_by_label("Трек", exact=True).select_option("extra_1")
                    page.get_by_label("Вид активности", exact=True).select_option("event")
                    page.get_by_label("Срок в ИПР", exact=True).fill(card["starts_on"])
                # Hold only this request beyond the time spent exercising the other
                # three tabs. The normal XHR timeout would cancel our simulated race.
                b.evaluate("""url => {
                    const open = XMLHttpRequest.prototype.open;
                    XMLHttpRequest.prototype.open = function(method, path, ...args) {
                        open.call(this, method, path, ...args);
                        if (new URL(path, location.href).href === url && method === 'PUT') {
                            XMLHttpRequest.prototype.open = open;
                            // Axios also reads this property for its pre-send deadline.
                            const timeout = Object.getOwnPropertyDescriptor(XMLHttpRequest.prototype, 'timeout');
                            Object.defineProperty(this, 'timeout', {
                                get: timeout.get, set: () => timeout.set.call(this, 180000)
                            });
                        }
                    };
                }""", put)
                delayed = []
                b.route(put, lambda route: delayed.append(route))
                with b.expect_request(put):
                    b.get_by_role("button", name="Запланировать", exact=True).click()
                with a.expect_response(put) as response:
                    a.get_by_role("button", name="Запланировать", exact=True).click()
                record = response.value.json()["id"]
                path = "/participations/" + record
                expect(a.get_by_text("Запланировано", exact=True)).to_be_visible()
                overview = ctx.new_page()
                overview.goto("/")
                expect(overview.locator(".progress")).to_contain_text("0 из 1")
                cabinet = ctx.new_page()
                cabinet.goto("/participations")
                entry = cabinet.get_by_role("link", name=card["title"], exact=True).element_handle()
                link = a.get_by_role("link", name="Открыть личную запись")
                self.assertEqual(link.get_attribute("href"), path)
                if kind == "external":
                    link.click()
                cancel = a.get_by_role("button", name="Отменить план", exact=True)
                cancel_url = BASE + "/api" + path + "/cancel"
                # An HTTP error must leave a retryable action and the same document.
                a.evaluate("window.sameDocument = true")
                a.route(cancel_url, lambda route: route.fulfill(status=503, body="{}"), times=1)
                cancel.click()
                expect(a.get_by_role("alert")).to_contain_text("Сервер не подтвердил")
                slow = []
                a.route(cancel_url, lambda route: slow.append(route))
                with a.expect_request(cancel_url):
                    cancel.click()
                expect(cancel).to_be_disabled()
                expect(a.get_by_text("Запланировано", exact=True)).to_be_visible()
                slow[0].continue_()
                expect(a.get_by_text("План отменён", exact=True)).to_be_visible()
                self.assertTrue(a.evaluate("window.sameDocument"))
                expect(cabinet.get_by_role("listitem").filter(has_text=card["title"]).get_by_text("План отменён", exact=True)).to_be_visible()
                self.assertTrue(entry.evaluate("node => node.isConnected"))
                expect(overview.locator(".progress")).to_contain_text("0 из 0")
                with b.expect_response(put) as stale:
                    delayed[0].continue_()
                self.assertEqual(stale.value.status, 409)
                expect(b.get_by_text("План отменён", exact=True)).to_be_visible()
                self.assertEqual(ctx.request.get("/api/plans/" + plan).json()["activities"], [])
                self.assertEqual(len(ctx.request.get("/api" + path).json()["planning_history"]), 2)
                for tab in (b, overview, cabinet):
                    tab.close()
                a.get_by_role("button", name="Выйти", exact=True).click()
                a.get_by_role("button", name="Войти как преподаватель", exact=True).click()
                expect(a.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
                a.goto(path if kind == "internal" else card_url)
                a.get_by_role("button", name="Запланировать снова").click()
                year = a.get_by_label("Годовой ИПР", exact=True)
                expect(year).to_have_value("")
                year.select_option(plan)
                track = a.get_by_label("Трек", exact=True)
                expect(track).to_have_value("")
                track.select_option("learning")
                due = a.get_by_label("Срок в ИПР", exact=True)
                expect(due).to_have_value("")
                due.fill(card["starts_on"])
                a.get_by_role("button", name="Запланировать", exact=True).click()
                expect(a.get_by_text("Запланировано", exact=True)).to_be_visible()
                rows = ctx.request.get("/api/plans/" + plan).json()["activities"]
                self.assertEqual([r["id"] for r in rows], [record])
                moved = self.move_card(card, f"{self.year + 1}-09-01")
                a.goto(path)
                expect(a.locator(".date-change")).to_contain_text(card["starts_on"])
                expect(a.locator(".date-change time").last).to_have_attribute("datetime", moved["starts_on"])
                self.capture_planning(a, kind + "-desktop")
                a.set_viewport_size({"width": 390, "height": 844})
                a.get_by_role("button", name="Изменить срок в ИПР").click()
                expect(due).to_have_value(card["starts_on"])
                due.fill(moved["starts_on"])
                track.select_option("extra_1")
                self.capture_planning(a, kind + "-mobile")
                a.get_by_role("button", name="Сохранить изменения").click()
                expect(a.locator(".participation-history")).to_contain_text("План изменён")
                updated = ctx.request.get("/api" + path).json()
                self.assertEqual((updated["plan_id"], updated["track"], updated["due_date"]),
                                 (plan, "extra_1", moved["starts_on"]))
                a.unroute(cancel_url)
                a.get_by_role("button", name="Отменить план").click()
                expect(a.get_by_text("План отменён", exact=True)).to_be_visible()
                a.close()

    def test_browser_revoked_while_response_in_flight(self):
        ctx = self.context("teacher-a")
        owner = ctx.request
        plan = self.plan(owner)
        card = self.card("internal")
        record = owner.put(f"{CATALOG}/{card['id']}/participation", headers=EDIT,
                           data=self.fields(plan, card)).json()["id"]
        page = ctx.new_page()
        page.goto("/participations/" + record)
        held = []
        endpoint = BASE + PERSONAL + "/" + record + "/cancel"
        page.route(endpoint, lambda route: held.append(route))
        with page.expect_request(endpoint):
            page.get_by_role("button", name="Отменить план").click()
        expect(page.get_by_role("button", name="Отменить план")).to_be_disabled()
        route = held[0]
        response = route.fetch()
        user = owner.get("/api/me").json()["id"]
        try:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{supervisor}' WHERE id = :id"), {"id": user})
            self.assertEqual(owner.get(PERSONAL + "/" + record).status, 404)
            self.assertEqual(response.status, 200)
            with page.expect_response(BASE + PERSONAL + "/" + record) as denied:
                route.fulfill(response=response)
            self.assertEqual(denied.value.status, 404)
            expect(page.get_by_role("heading", name="Личная запись недоступна")).to_be_visible()
            expect(page.locator("main")).not_to_contain_text(card["title"])
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{teacher}' WHERE id = :id"), {"id": user})
        page.reload()
        expect(page.get_by_role("heading", name=card["title"])).to_be_visible()
        page.get_by_role("link", name="Моё участие", exact=True).click()
        expect(page.get_by_role("heading", name="Моё участие")).to_be_visible()
        page.get_by_role("button", name="Выйти", exact=True).click()
        page.get_by_role("button", name="Войти под профилем преподавателя Б").click()
        expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-B")
        page.go_back()
        expect(page.get_by_role("heading", name="Личная запись недоступна")).to_be_visible()
        expect(page.locator("main")).not_to_contain_text(card["title"])
        page.goto("/participations/" + record)
        expect(page.get_by_role("heading", name="Личная запись недоступна")).to_be_visible()

    def test_storage_signal_supersedes_initial_read(self):
        ctx = self.context("teacher-a")
        plan = self.plan(ctx.request)
        card = self.card("internal")
        record = ctx.request.put(f"{CATALOG}/{card['id']}/participation", headers=EDIT,
                                 data=self.fields(plan, card)).json()["id"]
        a, b = ctx.new_page(), ctx.new_page()
        path = "/participations/" + record
        a.goto(path)
        held = []
        b.route(BASE + "/api" + path, lambda route: held.append(route), times=1)
        with b.expect_request(BASE + "/api" + path):
            b.goto(path)
        deadline = time.monotonic() + 5
        while not held and time.monotonic() < deadline:
            b.wait_for_timeout(20)
        self.assertTrue(held)
        cached = held[0].fetch()
        self.assertTrue(cached.json()["active"])
        a.get_by_role("button", name="Отменить план").click()
        expect(a.get_by_text("План отменён", exact=True)).to_be_visible()
        expect(b.get_by_text("План отменён", exact=True)).to_be_visible()
        held[0].fulfill(response=cached)
        expect(b.get_by_role("button", name="Запланировать снова")).to_be_visible()
        expect(b.get_by_role("button", name="Отметить участие")).to_have_count(0)

    def test_denied_write_then_failed_read_drops_private_data(self):
        ctx = self.context("teacher-a")
        plan = self.plan(ctx.request)
        card = self.card("external")
        record = ctx.request.put(f"{CATALOG}/{card['id']}/participation", headers=EDIT,
                                 data=self.fields(plan, card)).json()["id"]
        page = ctx.new_page()
        path = "/participations/" + record
        page.goto(path)
        expect(page.get_by_role("heading", name=card["title"])).to_be_visible()
        page.route(BASE + "/api" + path, lambda r: r.fulfill(status=503, body="{}"))
        page.route(BASE + "/api" + path + "/cancel", lambda r: r.fulfill(status=404, body="{}"))
        page.get_by_role("button", name="Отменить план").click()
        expect(page.get_by_role("alert")).to_be_visible()
        expect(page.locator("main")).not_to_contain_text(card["title"])
        expect(page.get_by_role("button", name="Отменить план")).to_have_count(0)

    def test_create_plan_link_and_unpublished_card(self):
        ctx = self.context("teacher-b")
        card = self.card("internal")
        page = ctx.new_page()
        page.goto("/catalogs/" + card["id"])
        page.get_by_role("link", name="создайте годовой ИПР").click()
        expect(page.get_by_label("Год начала")).to_be_visible()
        plan = self.plan(ctx.request)
        record = self.plan_from_card(page, card, plan)
        self.publication(f"{CATALOG}/{card['id']}", False)
        page.goto("/participations/" + record)
        expect(page.get_by_text("Карточка снята с публикации", exact=False)).to_be_visible()
        expect(page.get_by_text("Запланировано", exact=True)).to_be_visible()
        page.get_by_role("button", name="Отменить план").click()
        expect(page.get_by_text("План отменён", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Запланировать снова")).to_have_count(0)

    def test_supervisor_comparison_after_cancel_and_replan(self):
        ctx = self.context("teacher-a")
        boss = self.context("supervisor-a")
        employee = ctx.request.get("/api/me").json()["id"]
        self.setup_supervision(employee, boss.request.get("/api/me").json()["id"])
        plan = self.plan(ctx.request)
        card = self.card("internal")
        body = self.fields(plan, card)
        record = ctx.request.put(f"{CATALOG}/{card['id']}/participation", headers=EDIT, data=body).json()["id"]
        page = boss.new_page()
        page.goto(f"/meetings?employee={employee}&plan={plan}")
        row = page.get_by_role("row").filter(has_text=card["title"])
        expect(row).to_contain_text("Без результата")
        refresh = page.get_by_role("button", name="Обновить сравнение")
        path = PERSONAL + "/" + record
        self.assertEqual(ctx.request.put(path + "/cancel", headers=EDIT, data={"planning_version": 0}).status, 200)
        refresh.click()
        expect(page.get_by_text("В этом ИПР пока нет запланированных активностей.")).to_be_visible()
        expect(row).to_have_count(0)
        expect(page.locator(".track-summary summary")).to_have_count(0)
        expect(page.locator(".track-empty")).to_have_count(2)
        choice = body | {"planning_version": 1, "due_date": f"{self.year}-11-01"}
        self.assertEqual(ctx.request.put(path + "/replan", headers=EDIT, data=choice).status, 200)
        refresh.click()
        expect(row).to_have_count(1)
        expect(row.locator("time")).to_have_attribute("datetime", choice["due_date"])
        expect(row).to_contain_text("Без результата")
        expect(page.locator(".track-summary summary")).to_contain_text("В плане 1")
        expect(page.locator(".track-summary time")).to_have_attribute("datetime", choice["due_date"])
        self.capture_planning(page, "comparison")
