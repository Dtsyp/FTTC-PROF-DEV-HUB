import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.access_fixtures import PLAN
from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:18033"
LOCAL = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
SESSION = {"X-FTTC-Action": "session"}
ACTIVITY = {"kind": "project", "title": "SYN · Учебный проект", "due_date": "2020-10-01",
            "track": "extra_1"}


def fixture(action):
    subprocess.run([sys.executable, "-m", "app.access_fixtures", LOCAL, action], check=True)


class AnnualPlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная БД fttc_test")
        cls.enterClassContext(server(LOCAL, BASE))
        cls.pw = cls.enterClassContext(sync_playwright())
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        fixture("reset")
        self.created_ids = set()
        with self.db.connect() as conn:
            self.year = conn.scalar(text("""
                SELECT greatest(2026, COALESCE(max(start_year), 0) + 1) FROM hub.plans
                WHERE owner_id IN (SELECT id FROM hub.profiles WHERE provider = 'local-synthetic'
                                   AND subject IN ('teacher-a', 'teacher-b'))
            """))
        self.addCleanup(self.clear_demo)

    def clear_demo(self):
        with self.db.begin() as conn:
            for plan_id in self.created_ids:
                conn.execute(text("DELETE FROM hub.plans WHERE id = :id"), {"id": plan_id})
        fixture("reset")

    def client(self, account):
        client = self.pw.request.new_context(base_url=BASE)
        self.addCleanup(client.dispose)
        self.assertEqual(client.post("/api/auth/local-login", headers=SESSION,
                                     data={"account": account}).status, 204)
        return client

    def plan(self, client, year):
        reply = client.post("/api/plans", headers=EDIT, data={"start_year": year})
        if reply.status == 201:
            self.created_ids.add(reply.json()["id"])
        else:
            self.assertEqual(reply.status, 200, reply.text())
            self.assertIn(reply.json()["id"], self.created_ids)
        return "/api/plans/" + reply.json()["id"]

    def test_concurrent_creation_and_retry(self):
        teacher = self.client("teacher-a")
        cookie = teacher.storage_state()["cookies"][0]
        gate = Barrier(4)

        def open_year(_):
            request = Request(BASE + "/api/plans", data=json.dumps({"start_year": self.year}).encode(),
                              headers=EDIT | {"Content-Type": "application/json",
                                              "Cookie": cookie["name"] + "=" + cookie["value"]})
            gate.wait(timeout=10)
            with urlopen(request, timeout=10) as response:
                return response.status, json.load(response)["id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(open_year, range(4)))
        self.created_ids.update(id_ for status, id_ in results if status == 201)
        self.assertCountEqual([status for status, _ in results], [201, 200, 200, 200])
        ids = [id_ for _, id_ in results]
        self.assertEqual(len(set(ids)), 1)
        path = "/api/plans/" + ids[0]
        self.assertEqual(teacher.put(path + "/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_1"]}).status, 204)
        self.assertEqual(teacher.patch(path, headers=EDIT, data={"goal": "SYN-33"}).status, 200)
        self.assertEqual(self.plan(teacher, self.year), path)
        self.assertEqual(teacher.get(path).json()["goal"], "SYN-33")
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT count(*) FROM hub.plans WHERE owner_id = :owner AND start_year = :year
            """), {"owner": teacher.get("/api/me").json()["id"], "year": self.year}), 1)

    def test_live_scope_and_nested_result(self):
        teacher = self.client("teacher-a")
        peer = self.client("teacher-b")
        old = self.client("supervisor-a")
        new = self.client("supervisor-b")
        previous_peer_ids = {p["id"] for p in peer.get("/api/plans").json()["items"]}
        past = self.plan(teacher, self.year)
        current = self.plan(teacher, self.year + 1)
        other = self.plan(peer, self.year)
        path = past + "/activities"
        self.assertEqual(teacher.post(path, headers=EDIT, data=ACTIVITY | {"track": "learning"}).status, 409)
        for codes in ([], ["learning"], ["unknown"], ["extra_2", "extra_2"]):
            self.assertEqual(teacher.put(past + "/tracks", headers=EDIT, data={"extra_tracks": codes}).status, 422)
        self.assertEqual(teacher.put(past + "/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_1", "extra_2"]}).status, 204)
        self.assertEqual(teacher.post(path, headers=EDIT, data=ACTIVITY | {"track": "extra_3"}).status, 409)
        for kind in ("training", "event", "project"):
            response = teacher.post(path, headers=EDIT, data=ACTIVITY | {"kind": kind})
            self.assertEqual(response.status, 201, response.text())
        activity = response.json()["id"]
        child = path + "/" + activity
        self.assertIsNone(teacher.get(child).json()["result"])
        self.assertEqual(teacher.patch(child, headers=EDIT, data={"result": "SYN-FACT"}).status, 204)
        self.assertEqual(teacher.put(past + "/tracks", headers=EDIT,
                                     data={"extra_tracks": ["extra_2"]}).status, 409)
        self.assertEqual(len(teacher.get(past).json()["activities"]), 3)
        for client, target in ((peer, child), (peer, other + "/activities/" + activity),
                               (old, child), (teacher, current + "/activities/" + activity)):
            self.assertEqual(client.patch(target, headers=EDIT, data={"result": "SYN-DENIED"}).status, 404)
            self.assertEqual(teacher.get(child).json()["result"], "SYN-FACT")
        self.assertEqual(teacher.patch(child, data={"result": "SYN-DENIED"}).status, 403)
        self.assertEqual(teacher.get(child).json()["result"], "SYN-FACT")
        self.assertEqual(peer.get(other + "/activities/" + activity).status, 404)
        peer_list = peer.get("/api/plans").json()
        self.assertEqual(peer_list["total"], len(peer_list["items"]))
        self.assertEqual({p["id"] for p in peer_list["items"]}, previous_peer_ids | {other.split("/")[-1]})
        before = old.get("/api/me").json()
        teacher_id = teacher.get("/api/me").json()["id"]
        remaining = [p for p in old.get("/api/plans").json()["items"] if p["owner_id"] != teacher_id]
        for target in (past, current, child, "/api/plans/" + PLAN):
            self.assertEqual(old.get(target).status, 200)
            self.assertEqual(peer.get(target).status, 404)
            self.assertEqual(new.get(target).status, 404)
        fixture("transfer")
        for target in (past, current, child, "/api/plans/" + PLAN):
            self.assertEqual(old.get(target).status, 404)
            self.assertEqual(new.get(target).status, 200)
        self.assertEqual(old.get("/api/plans").json(), {"items": remaining, "total": len(remaining)})
        self.assertEqual(old.get("/api/me").json(), before)
        self.assertEqual(new.get(child).json()["result"], "SYN-FACT")

    def test_description_scope_conflict_and_clear(self):
        teacher = self.client("teacher-a")
        peer = self.client("teacher-b")
        supervisor = self.client("supervisor-a")
        plan = self.plan(teacher, self.year)
        self.assertEqual(teacher.put(plan + "/tracks", headers=EDIT, data={"extra_tracks": ["extra_1"]}).status, 204)
        path = plan + "/activities"
        for invalid in ("я" * 2001, "bad\x00value", 5):
            self.assertEqual(teacher.post(path, headers=EDIT, data=ACTIVITY | {"description": invalid}).status, 422)
        body = ACTIVITY | {"description": "  Первая строка\nВторая  "}
        child = path + "/" + teacher.post(path, headers=EDIT, data=body).json()["id"]
        url = child + "/description"
        original = "Первая строка\nВторая"
        self.assertEqual(supervisor.get(child).json()["description"], original)
        self.assertIsNone(teacher.get(child).json()["result"])
        self.assertEqual(peer.get(child).status, 404)
        update = {"description": "я" * 2000, "expected_description": original}
        for client in (peer, supervisor):
            self.assertEqual(client.put(url, headers=EDIT, data=update).status, 404)
        other = self.plan(teacher, self.year + 1)
        self.assertEqual(teacher.put(url.replace(plan, other), headers=EDIT, data=update).status, 404)
        self.assertEqual(teacher.put(url, data=update).status, 403)
        for invalid in ({"description": None}, {"expected_description": original}, update | {"result": "SYN"},
                        update | {"description": "я" * 2001}):
            self.assertEqual(teacher.put(url, headers=EDIT, data=invalid).status, 422)
        for _ in range(2):
            self.assertEqual(teacher.put(url, headers=EDIT, data=update).status, 204)
        self.assertEqual(teacher.patch(child, headers=EDIT, data={"result": "SYN-FACT"}).status, 204)
        self.assertEqual(teacher.get(child).json()["description"], update["description"])
        self.assertEqual(teacher.put(url, headers=EDIT, data=update | {"description": None}).status, 409)
        clear = {"description": " \n ", "expected_description": update["description"]}
        self.assertEqual(teacher.put(url, headers=EDIT, data=clear).status, 204)
        self.assertIsNone(teacher.get(child).json()["description"])

        cookie = teacher.storage_state()["cookies"][0]
        gate = Barrier(2)

        def edit(value):
            payload = json.dumps({"description": value, "expected_description": None}).encode()
            request = Request(BASE + url, method="PUT", data=payload, headers=EDIT | {
                "Content-Type": "application/json", "Cookie": cookie["name"] + "=" + cookie["value"]})
            gate.wait(timeout=10)
            try:
                with urlopen(request, timeout=10) as response:
                    return response.status
            except HTTPError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(edit, ["SYN-A", "SYN-B"]))
        self.assertCountEqual(statuses, [204, 409])
        fixture("transfer")
        self.assertEqual(supervisor.get(child).status, 404)
        current = self.client("supervisor-b").get(child).json()
        self.assertEqual(current["description"], ["SYN-A", "SYN-B"][statuses.index(204)])
        self.assertEqual(current["result"], "SYN-FACT")

    def test_compare_personal_years_and_reject_invalid_links(self):
        teacher = self.client("teacher-a")
        peer = self.client("teacher-b")
        old, current, latest = [self.plan(teacher, self.year + offset) for offset in (0, 2, 3)]
        other = self.plan(peer, self.year)
        for client, path, track, goal in (
            (teacher, old, "extra_1", "SYN-OLD"), (teacher, current, "extra_2", "SYN-NOW"),
            (teacher, latest, "extra_2", "SYN-NEXT"), (peer, other, "extra_1", "SYN-PEER"),
        ):
            self.assertEqual(client.put(path + "/tracks", headers=EDIT, data={"extra_tracks": [track]}).status, 204)
            self.assertEqual(client.patch(path, headers=EDIT, data={"goal": goal}).status, 200)
        self.assertEqual(peer.post(other + "/activities", headers=EDIT,
                                   data=ACTIVITY | {"title": "SYN-FOREIGN-ROW"}).status, 201)
        self.assertEqual(teacher.get(other).status, 404)
        self.assertEqual(peer.get(old).status, 404)
        single = self.browser.new_page(base_url=BASE, storage_state=peer.storage_state())
        self.addCleanup(single.close)
        single.goto("/plans")
        expect(single.locator("#plan-library")).to_contain_text("второй годовой ИПР")
        self.assertEqual(teacher.post(old + "/activities", headers=EDIT, data=ACTIVITY).status, 201)
        self.assertEqual(teacher.get(current).json()["activities"], [])
        page = self.browser.new_page(base_url=BASE, storage_state=teacher.storage_state())
        self.addCleanup(page.close)
        a, b, c, foreign = [path.split("/")[-1] for path in (old, current, latest, other)]
        with page.expect_response(BASE + current + "/annual") as annual:
            page.goto("/plans?plan=" + b)
        self.assertEqual(annual.value.status, 200)
        link = page.get_by_role("link", name="Сравнить годы")
        expect(link).to_be_visible()
        requests = []
        page.on("request", lambda req: requests.append(req.url) if req.resource_type in ("document", "xhr") else None)
        link.click()
        goals = page.locator(".year-goals p")
        expect(goals).to_have_text(["SYN-OLD", "SYN-NOW"])
        self.assertCountEqual(requests, [BASE + old, BASE + current])
        expect(page.locator(".year-track").first.locator(".year-delta")).to_have_text(["0", "0", "0"])
        for group in page.locator(".year-track").all()[1:]:
            expect(group).to_contain_text("Трек не выбран")
            expect(group.locator(".year-delta")).to_have_text(["—", "—", "—"])
        expect(page.locator(".year-track").last).to_contain_text("Нет записей")
        page.get_by_label("Второй год").select_option(c)
        expect(goals).to_have_text(["SYN-OLD", "SYN-NEXT"])
        direct = page.url
        page.get_by_role("link", name="Вернуться в ИПР").click()
        expect(page.get_by_label("Учебный год")).to_have_value(b)
        self.assertNotIn(BASE + "/api/plans", requests)
        page.goto(direct)
        expect(goals).to_have_text(["SYN-OLD", "SYN-NEXT"])
        page.get_by_role("button", name="Дополнительный трек 1, В плане").click()
        # Finish the valid plan's separate task request before tracking invalid URLs.
        with page.expect_response(BASE + old + "/annual") as annual:
            page.get_by_role("link", name=ACTIVITY["title"]).click()
        self.assertEqual(annual.value.status, 200)
        expect(page.locator("tr[data-current]")).to_contain_text(ACTIVITY["title"])
        for origin, left, right in ((b, b, b), (b, foreign, c), (foreign, a, b), (b, PLAN, c),
                                    (b, a, ""), (b, a, "00000000-0000-4000-8000-000000000071"),
                                    (b, a, c + "&to=" + foreign)):
            requests.clear()
            page.goto(f"/plans?plan={origin}&from={left}&to={right}")
            expect(page.locator("main")).to_contain_text("два разных" if left == right else "Нет доступа")
            expect(page.locator(".year-goals, .year-track")).to_have_count(0)
            expect(page.locator("body")).not_to_contain_text("SYN-FOREIGN-ROW")
            self.assertFalse(any("/api/plans/" in req for req in requests))
        page.goto(f"/plans?plan={b}&from={b}&to={b}")
        page.get_by_label("Первый год").select_option(a)
        expect(goals).to_have_text(["SYN-OLD", "SYN-NOW"])
        supervisor = self.browser.new_page(storage_state=self.client("supervisor-a").storage_state())
        self.addCleanup(supervisor.close)
        supervisor.goto(direct)
        expect(supervisor.locator("main")).to_contain_text("Нет доступа")
        expect(supervisor.locator(".year-goals")).to_have_count(0)

    def test_comparison_slow_read_retry_and_revocation(self):
        teacher = self.client("teacher-a")
        old, new, latest = [self.plan(teacher, self.year + i) for i in range(3)]
        for path, goal in ((old, "SYN-FIRST"), (new, "SYN-PRIVATE"), (latest, "SYN-LAST")):
            self.assertEqual(teacher.put(path + "/tracks", headers=EDIT, data={"extra_tracks": ["extra_1"]}).status, 204)
            self.assertEqual(teacher.patch(path, headers=EDIT, data={"goal": goal}).status, 200)
        ctx = self.browser.new_context(base_url=BASE, storage_state=teacher.storage_state())
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto("/plans")
        page.get_by_role("link", name="Сравнить годы").click()
        goals = page.locator(".year-goals p")
        expect(goals).to_have_text(["SYN-PRIVATE", "SYN-LAST"])
        node = page.locator(".year-track").first.element_handle()
        refresh = page.get_by_role("button", name="Обновить")
        held = []

        def pending():
            deadline = time.monotonic() + 5
            while not held and time.monotonic() < deadline:
                page.wait_for_timeout(20)
            self.assertTrue(held)
            return held.pop()

        # Keep interception enabled while two one-shot handlers are active.
        page.route(BASE + "/api/plans/*", lambda route: route.continue_())
        page.route(BASE + new, lambda route: held.append(route), times=1)
        refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        self.assertTrue(node.evaluate("n => n.isConnected"))
        pending().continue_()
        expect(refresh).to_have_attribute("aria-busy", "false")
        self.assertTrue(node.evaluate("n => n.isConnected"))
        page.route(BASE + new, lambda route: route.fulfill(status=503), times=1)
        refresh.click()
        retry = page.get_by_role("button", name="Повторить запрос")
        expect(retry).to_be_visible()
        expect(goals).to_have_count(0)
        retry.click()
        expect(goals).to_have_text(["SYN-PRIVATE", "SYN-LAST"])
        for endpoint in ("/api/plans", "/api/me"):
            page.route(BASE + endpoint, lambda route: route.fulfill(status=503), times=1)
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(retry).to_be_visible()
            expect(goals).to_have_count(0)
            retry.click()
            expect(goals).to_have_text(["SYN-PRIVATE", "SYN-LAST"])
        for path in (latest, new):
            page.route(BASE + path, lambda route: held.append(route), times=1)
        refresh.click()
        reads = {route.request.url: route for route in (pending(), pending())}
        stale = reads[BASE + latest].fetch()
        reads[BASE + new].fulfill(status=404)
        expect(page.locator("main")).to_contain_text("Нет доступа")
        expect(goals).to_have_count(0)
        reads[BASE + latest].fulfill(response=stale)
        expect(goals).to_have_count(0)
        refresh.click()
        expect(goals).to_have_count(2)
        page.route(BASE + old, lambda route: held.append(route), times=1)
        page.get_by_label("Первый год").select_option(old.split("/")[-1])
        expect(page.get_by_role("status")).to_contain_text("Загружаем оба плана")
        expect(goals).to_have_count(0)
        delayed = pending()
        snapshot = delayed.fetch()
        page.get_by_label("Первый год").select_option(new.split("/")[-1])
        expect(goals).to_have_text(["SYN-PRIVATE", "SYN-LAST"])
        delayed.fulfill(response=snapshot)
        expect(goals).to_have_text(["SYN-PRIVATE", "SYN-LAST"])
        actor = teacher.get("/api/me").json()
        try:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = '{supervisor}' WHERE id = :id"), {"id": actor["id"]})
            self.assertEqual(teacher.get(new).status, 404)
            refresh.click()
            expect(page.locator("main")).to_contain_text("Нет доступа")
            expect(goals).to_have_count(0)
            page.route(BASE + new, lambda route: route.fulfill(status=503))
            with page.expect_response(BASE + new):
                refresh.click()
            expect(page.locator("main")).not_to_contain_text("SYN-PRIVATE")
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET roles = :roles WHERE id = :id"), actor)
        page.unroute(BASE + new)
        page.reload()
        expect(goals).to_have_count(2)
        writer = ctx.new_page()
        writer.goto("/")
        writer.get_by_role("button", name="Выйти").click()
        writer.get_by_role("button", name="Войти под профилем преподавателя Б").click()
        expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-B")
        expect(page.locator("main")).to_contain_text("Нет доступа")
        expect(goals).to_have_count(0)

    def test_cabinet_years_and_archive(self):
        page = self.browser.new_page(base_url=BASE, viewport={"width": 1100, "height": 1000})
        self.addCleanup(page.close)
        page.goto("/")
        login = page.get_by_role("button", name="Войти как преподаватель")
        login.click()
        expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        page.goto("/plans?create=1")
        year = page.get_by_label("Год начала")

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        def create_from_form(start):
            year.fill(str(start))
            with page.expect_response(lambda r: r.url == BASE + "/api/plans" and r.request.method == "POST") as opened:
                click("Создать план")
            self.assertEqual(opened.value.status, 201)
            plan_id = opened.value.json()["id"]
            self.created_ids.add(plan_id)
            expect(page.locator("#plan-heading")).to_have_text(f"ИПР · {start}/{start + 1}")
            return plan_id

        plan_id = create_from_form(self.year)
        click("Выбрать треки")
        learning = page.get_by_role("checkbox", name="Learning")
        expect(learning).to_be_checked()
        expect(learning).to_be_disabled()
        save = page.get_by_role("button", name="Сохранить треки")
        expect(save).to_be_disabled()
        expect(page.locator("#activity-form")).to_be_hidden()
        extras = page.locator('#track-options input:not([value="learning"])')
        expect(extras).to_have_count(3)
        extras.nth(0).check()
        extras.nth(1).check()
        save.click()
        click("Указать цель")
        page.get_by_role("textbox", name="Цель плана", exact=True).fill("SYN · Освоить проектное обучение")
        click("Сохранить цель")
        expect(page.locator("#plan-goal")).to_have_text("SYN · Освоить проектное обучение")

        page.goto("/plans?add=1")
        form = page.locator("#activity-form")
        form.get_by_role("combobox", name="Трек", exact=True).select_option("extra_1")
        form.get_by_role("combobox", name="Вид активности").select_option("project")
        form.get_by_label("Название").fill("SYN · Разработать практикум для преподавателей")
        description = page.get_by_role("textbox", name="Описание", exact=True)
        description.fill("д" * 2001)
        expect(form.get_by_role("button", name="Добавить в план")).to_be_disabled()
        description.fill("SYN · Первая строка\nВторая строка\nТретья строка")
        form.get_by_label("Срок").fill(f"{self.year}-11-15")
        click("Добавить в план")
        row = page.locator(".activity")
        expect(row).to_contain_text("Запланировано")
        expect(row.locator(".activity-description p")).to_have_text("SYN · Первая строка Вторая строка Третья строка")
        click("Показать полностью")
        expect(row.locator(".activity-description p")).not_to_have_class("collapsed")
        click("Свернуть")
        expect(row.locator(".activity-description p")).to_have_class("collapsed")
        row.get_by_role("button", name="Отметить результат").click()
        page.get_by_label("Результат", exact=True).fill("SYN · Практикум проведён")
        click("Сохранить результат")
        expect(row).to_contain_text("Выполнено")
        click("Показать полностью")
        click("Изменить описание")
        expect(description).to_have_value("SYN · Первая строка\nВторая строка\nТретья строка")
        description.fill("SYN · Обновлённое описание")
        click("Сохранить описание")
        expect(row).to_contain_text("SYN · Обновлённое описание")
        expect(row.get_by_role("button", name="Свернуть")).to_have_count(0)
        expect(row.get_by_role("button", name="Показать полностью")).to_have_count(0)
        page.reload()
        expect(row).to_contain_text("SYN · Обновлённое описание")
        expect(row).to_contain_text("SYN · Практикум проведён")
        click("Изменить треки")
        extras.nth(0).uncheck()
        save.click()
        expect(page.locator("#plan-message")).to_contain_text("содержит активность")
        expect(extras.nth(0)).to_be_checked()
        click("Отмена")
        click("Выйти")
        expect(page.locator("#plans")).to_be_hidden()
        login.click()
        expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        page.goto("/plans")
        expect(row).to_contain_text("Практикум проведён")
        click("Изменить треки")
        expect(extras.nth(0)).to_be_checked()
        expect(extras.nth(1)).to_be_checked()
        click("Отмена")
        if screenshot := os.environ.get("FTTC_PLAN_SCREENSHOT"):
            page.locator("#plans").screenshot(path=screenshot)
        click("Новый ИПР")
        year.fill(str(self.year))
        expect(page.get_by_role("button", name="Открыть план")).to_be_visible()
        expect(page.get_by_role("button", name="Создать план")).to_have_count(0)
        create_from_form(self.year + 1)
        click("Выбрать треки")
        expect(learning).to_be_checked()
        expect(page.locator("#track-options input:checked")).to_have_count(1)
        click("Отмена")
        expect(row).to_have_count(0)
        expect(page.locator("#activity-list")).to_have_text("Активностей пока нет.")
        archive = page.locator('#plan-library optgroup[label="Архив"]')
        expect(archive.locator(f'option[value="{plan_id}"]')).to_have_text(f"{self.year}/{self.year + 1}")
        selector = page.get_by_label("Учебный год", exact=True).element_handle()
        selector.select_option(plan_id)
        expect(row).to_contain_text("Выполнено")
        self.assertTrue(selector.evaluate("node => node.isConnected"))
        expect(row).to_contain_text("SYN · Практикум проведён")
        self.assertTrue(page.url.endswith("?plan=" + plan_id))
        page.reload()
        expect(row).to_contain_text("Практикум проведён")
        anchor = row.get_attribute("id")
        self.assertTrue(anchor.startswith("activity-"))
        page.goto(f"/plans?plan={plan_id}#{anchor}")
        expect(row).to_have_attribute("data-current", "true")
        expect(row).to_be_in_viewport()

    def test_supervisor_read_only_deep_link_and_transfer(self):
        path = self.plan(self.client("teacher-a"), self.year)
        supervisor = self.client("supervisor-a")
        page = self.browser.new_page(base_url=BASE, storage_state=supervisor.storage_state(),
                                     viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        page.goto("/?plan=" + path.split("/")[-1])
        expect(page.locator("#plan-heading")).to_have_text(f"ИПР · {self.year}/{self.year + 1}")
        expect(page.locator("#plans button")).to_have_text(["Посмотреть задачи"])
        page.get_by_role("button", name="Посмотреть задачи").click()
        expect(page.locator(".annual-form")).to_be_visible()
        expect(page.locator(".annual-form select")).to_be_disabled()
        expect(page.locator(".annual-form input, .annual-form textarea, .annual-form button")).to_have_count(0)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        fixture("transfer")
        page.reload()
        expect(page.get_by_text("ИПР недоступен", exact=True)).to_be_visible()
        expect(page.locator("#plan-detail")).to_have_count(0)

    def test_track_summary_replaces_stale_initial_read(self):
        teacher = self.client("teacher-a")
        path = self.plan(teacher, self.year)
        self.assertEqual(teacher.put(path + "/tracks", headers=EDIT, data={"extra_tracks": ["extra_1"]}).status, 204)
        self.assertEqual(teacher.post(path + "/activities", headers=EDIT, data=ACTIVITY).status, 201)
        ctx = self.browser.new_context(base_url=BASE, storage_state=teacher.storage_state())
        self.addCleanup(ctx.close)
        reader, writer = ctx.new_page(), ctx.new_page()
        writer.goto("/plans")
        writer.get_by_role("button", name="Отметить результат").click()
        writer.get_by_label("Результат", exact=True).fill("SYN-TRACK-RESULT")
        held = []
        reader.route(BASE + path, lambda route: held.append(route), times=1)
        with reader.expect_request(BASE + path):
            reader.goto("/plans")
        expect(reader.get_by_text("Загружаем ИПР…", exact=True)).to_be_visible()
        stale = held[0].fetch()
        self.assertIsNone(stale.json()["activities"][0]["result"])
        writer.get_by_role("button", name="Сохранить результат").click()
        track = reader.locator(".track-summary summary")
        expect(track).to_contain_text("Вручную 1 · Самоотметки 0")
        held[0].fulfill(response=stale)
        track.click()
        expect(reader.locator(".track-summary li")).to_contain_text("SYN-TRACK-RESULT")

        writer.get_by_role("button", name="Выйти").click()
        expect(reader.get_by_role("heading", name="Требуется вход")).to_be_visible()
        writer.get_by_role("button", name="Войти под профилем преподавателя Б").click()
        expect(reader.locator("#profile-name")).to_contain_text("SYN-PROFILE-B")
        expect(reader.locator("body")).not_to_contain_text("SYN-TRACK-RESULT")
        expect(reader.locator(".track-summary")).to_have_count(0)

    def test_denied_result_drops_summary_even_if_next_read_fails(self):
        teacher = self.client("teacher-a")
        path = self.plan(teacher, self.year)
        self.assertEqual(teacher.put(path + "/tracks", headers=EDIT, data={"extra_tracks": ["extra_1"]}).status, 204)
        self.assertEqual(teacher.post(path + "/activities", headers=EDIT, data=ACTIVITY).status, 201)
        page = self.browser.new_page(base_url=BASE, storage_state=teacher.storage_state())
        self.addCleanup(page.close)
        page.goto("/plans")
        page.locator(".track-summary summary").click()
        page.get_by_role("button", name="Отметить результат").click()
        page.get_by_label("Результат", exact=True).fill("SYN-PRIVATE")
        page.route(BASE + path + "/activities/*", lambda route: route.fulfill(status=404))
        page.route(BASE + "/api/plans", lambda route: route.fulfill(status=503))
        page.route(BASE + path, lambda route: route.fulfill(status=503))
        page.get_by_role("button", name="Сохранить результат").click()
        expect(page.get_by_role("button", name="Повторить запрос")).to_be_visible()
        expect(page.locator(".track-summary")).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text(ACTIVITY["title"])
        expect(page.locator("textarea")).to_have_count(0)

    def test_dashboard_roles_cross_tab_result_and_session_change(self):
        teacher = self.client("teacher-a")
        path = self.plan(teacher, self.year)
        self.assertEqual(teacher.put(path + "/tracks", headers=EDIT, data={"extra_tracks": ["extra_1"]}).status, 204)
        self.assertEqual(teacher.patch(path, headers=EDIT, data={"goal": "SYN-PRIVATE-GOAL"}).status, 200)
        self.assertEqual(teacher.post(path + "/activities", headers=EDIT, data=ACTIVITY).status, 201)
        ctx = self.browser.new_context(base_url=BASE, storage_state=teacher.storage_state())
        self.addCleanup(ctx.close)
        first, second = ctx.new_page(), ctx.new_page()
        first.goto("/")
        expect(first.locator(".hero")).to_contain_text("SYN-PRIVATE-GOAL")
        expect(first.locator(".progress")).to_contain_text("0%")
        expect(first.get_by_role("link", name="Мои сотрудники")).to_have_count(0)
        expect(first.get_by_role("button", name="Руководитель", exact=True)).to_have_count(0)
        first.get_by_role("link", name="Открыть ИПР").click()
        second.goto("/#plans")
        for page, draft in ((first, "SYN-NEW"), (second, "SYN-DRAFT")):
            page.get_by_role("button", name="Добавить описание").click()
            page.get_by_role("textbox", name="Описание", exact=True).fill(draft)
        first.get_by_role("button", name="Сохранить описание").click()
        expect(second.get_by_role("button", name="Сохранить описание")).to_be_disabled()
        expect(second.get_by_role("textbox", name="Описание", exact=True)).to_have_value("SYN-DRAFT")
        second.get_by_role("button", name="Отмена").click()
        for page in (first, second):
            expect(page.locator(".activity-description")).to_have_text("SYN-NEW")
            page.get_by_role("button", name="Отметить результат").click()
            page.get_by_label("Результат", exact=True).fill("SYN-FACT")
        second.route("**/api/me", lambda route: route.fulfill(status=503, json={"detail": "SYN-OFFLINE"}))
        with second.expect_response(BASE + "/api/me"):
            second.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(second.get_by_text("SYN-OFFLINE")).to_have_count(1)
        expect(second.get_by_role("textbox", name="Результат", exact=True)).to_have_value("SYN-FACT")
        second.unroute("**/api/me")
        first.get_by_role("button", name="Сохранить результат").click()
        expect(second.get_by_role("button", name="Сохранить результат")).to_be_disabled()
        first.get_by_role("link", name="Главная").click()
        expect(first.locator(".progress")).to_contain_text("100%")
        first.get_by_role("button", name="Выйти").click()
        expect(second.get_by_role("heading", name="Требуется вход")).to_be_visible()
        expect(second.locator("textarea")).to_have_count(0)
        first.get_by_role("button", name="Войти как руководитель").click()
        expect(first.locator(".hero")).not_to_contain_text("SYN-PRIVATE-GOAL")
        first.get_by_role("link", name="Мои сотрудники").click()
        expect(first.locator(".team-stats")).to_be_visible()
        row = first.locator(".staff-row").filter(has_text="SYN-PRIVATE-GOAL")
        row.get_by_role("link", name="План и факт").click()
        expect(first.get_by_label("Учебный год", exact=True)).to_have_value(path.split("/")[-1])
        expect(first.locator(".meeting-table")).to_contain_text("SYN-FACT")
