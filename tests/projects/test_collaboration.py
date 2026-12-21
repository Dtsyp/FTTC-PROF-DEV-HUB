import os
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect
from sqlalchemy import text

from tests.projects.test_project_board import API, EDIT, FIELDS, ProjectFixture

SHARING = "/api/colleagues/sharing"
SEARCH = "/api/colleagues/search"
INBOX = "/api/notifications"


def new_id():
    return str(uuid4())


class CollaborationTest(ProjectFixture):
    def setUp(self):
        self.author, self.peer, self.third = [self.context(user) for user in ("teacher-a", "teacher-b", "editor")]
        self.a, self.b, self.c = [ctx.request for ctx in (self.author, self.peer, self.third)]
        self.uid = self.b.get("/api/me").json()["id"]
        self.path = self.published_project(self.a)
        self.apps = self.path + "/applications"
        self.addCleanup(self.clear_profile)

    def clear_profile(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.shared_achievements WHERE owner_id = :id"), {"id": self.uid})
            conn.execute(text("DELETE FROM hub.colleague_profiles WHERE id = :id"), {"id": self.uid})
            conn.execute(text("DELETE FROM hub.manual_achievements WHERE owner_id = :id AND title LIKE 'SYN-66-%'"),
                         {"id": self.uid})

    def share(self, visible=True, entries=None):
        current = self.b.get(SHARING).json()
        body = dict(profile=self.uid, version=current["version"], visible=visible,
                    skills=["writing"], achievements=entries or [])
        result = self.b.put(SHARING, headers=EDIT, data=body)
        self.assertEqual(result.status, 200, result.text())
        return result.json()["version"]

    def invite(self, version, request=None, status=204, project_version=2):
        body = dict(recipient=self.uid, profile_version=version, project_version=project_version,
                    request_id=request or new_id())
        result = self.a.post(self.path + "/invitations", headers=EDIT, data=body)
        self.assertEqual(result.status, status, result.text())
        if status == 204:
            return self.b.get(self.apps).json()["current"]["id"]

    def decide(self, actor, uid, decision, status=204):
        result = actor.put(f"{self.apps}/{uid}", headers=EDIT, data={"status": decision})
        self.assertEqual(result.status, status, result.text())

    def test_directory_revision_and_visibility(self):
        def matches(**filters):
            result = self.a.post(SEARCH, data=filters)
            self.assertEqual(result.status, 200, result.text())
            return [r for r in result.json() if r["id"] == self.uid]

        self.assertEqual(matches(), [])
        fields = dict(title="SYN-66-Пример", track="learning", kind="publication", organization="SYN-PRIVATE",
                      role="Автор", starts_on="2026-01-10", expected_profile=self.uid, request_id=new_id())
        entry = self.b.post("/api/achievements", headers=EDIT, data=fields).json()
        uid = entry["id"]
        detail = f"/api/colleagues/{self.uid}/achievements/{uid}"
        self.assertEqual(self.a.get(detail).status, 404)
        self.share(entries=[dict(id=uid, version=1, skills=["assessment"])])
        visible = matches(skill="assessment", q="пример", track="learning")
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["achievements"][0]["title"], fields["title"])
        self.assertNotIn("SYN-PRIVATE", self.a.get(detail).text())
        self.assertEqual(self.a.get("/api/achievements/" + uid).status, 404)
        self.assertEqual(matches(track="extra_1"), [])
        self.assertEqual(matches(skill="writing", track="learning"), [])
        self.assertEqual(self.context("admin").request.get(detail).status, 404)
        self.assertEqual(self.c.put(SHARING, headers=EDIT, data=dict(
            profile=self.uid, version=1, visible=False, skills=[], achievements=[])).status, 404)
        changed = self.b.put("/api/achievements/" + uid, headers=EDIT, data=fields | dict(
            version=1, request_id=new_id(), title="SYN-66-Новое"))
        self.assertEqual(changed.status, 200, changed.text())
        self.assertEqual(matches(skill="assessment"), [])
        self.assertEqual(matches(q="Новое"), [])
        self.assertEqual(self.a.get(detail).status, 404)
        self.share(entries=[dict(id=uid, version=2, skills=["assessment"])])
        self.assertEqual(self.a.get(detail).json()["title"], "SYN-66-Новое")
        self.share(False)
        self.assertEqual(matches(), [])
        self.assertEqual(self.a.get(detail).status, 404)

    def test_invitations_privacy_and_lifecycle(self):
        self.invite(1, status=404)
        version = self.share()
        key = new_id()
        first = self.invite(version, key)
        self.assertEqual(self.invite(version, key), first)
        self.invite(version, status=409)
        self.assertEqual(self.b.post(self.apps, headers=EDIT, data=dict(
            project_version=2, previous_id=None)).status, 409)
        self.assertIsNone(self.c.get(self.apps).json()["current"])
        for client in (self.a, self.c):
            self.decide(client, first, "accepted", 404)
        self.decide(self.b, first, "withdrawn", 404)
        self.decide(self.b, first, "rejected")
        self.decide(self.b, first, "rejected")
        self.invite(version, key)
        self.assertEqual(self.a.get(self.apps).json()["pending"], [])
        second = self.invite(version)
        self.share(False)
        self.assertEqual(self.a.get(self.apps).json()["pending"], [])
        self.assertEqual(self.b.get(INBOX).json(), [])
        self.decide(self.b, second, "accepted", 409)
        version = self.share()
        third = self.invite(version)
        self.decide(self.b, third, "accepted")
        self.decide(self.b, third, "accepted")
        self.assertEqual(len(self.a.get(self.apps).json()["members"]), 1)
        self.decide(self.b, third, "removed", 404)
        self.decide(self.b, third, "left")
        fourth = self.invite(version)
        self.decide(self.b, fourth, "accepted")
        self.decide(self.a, third, "removed", 409)
        self.decide(self.a, fourth, "removed")
        self.assertEqual(self.a.get(self.apps).json()["members"], [])

    def test_decision_notice_archive_and_restore(self):
        self.assertEqual(self.b.post(self.apps, headers=EDIT, data=dict(
            project_version=2, previous_id=None)).status, 204)
        uid = self.b.get(self.apps).json()["current"]["id"]
        for _ in range(2):
            self.decide(self.a, uid, "accepted")
        items = self.b.get(INBOX).json()
        self.assertEqual([n["kind"] for n in items], ["accepted"])
        seen = INBOX + "/" + items[0]["id"] + "/seen"
        self.assertEqual(self.c.put(seen, headers=EDIT).status, 404)
        for _ in range(2):
            self.assertEqual(self.b.put(seen, headers=EDIT).status, 204)
        self.assertTrue(self.b.get(INBOX).json()[0]["seen"])
        self.assertEqual(self.c.post(self.apps, headers=EDIT, data=dict(
            project_version=2, previous_id=None)).status, 204)
        endpoint = self.path + "/archive?version=2"
        self.assertEqual(self.c.put(endpoint, headers=EDIT, data={"archived": True}).status, 404)
        archived = self.a.put(endpoint, headers=EDIT, data={"archived": True})
        self.assertEqual(archived.status, 200, archived.text())
        self.assertTrue(archived.json()["archived"])
        self.assertEqual(self.b.get(self.path).status, 404)
        self.assertEqual(self.b.get(INBOX).json(), [])
        self.assertEqual(self.b.put(seen, headers=EDIT).status, 404)
        self.assertEqual(self.a.put(self.path + "/publication?version=3", headers=EDIT,
                                    data={"published": True}).status, 409)
        team = self.a.get(self.apps).json()
        self.assertEqual(len(team["members"]), 1)
        self.assertEqual(team["pending"], [])
        restored = self.a.put(self.path + "/archive?version=3", headers=EDIT, data={"archived": False})
        self.assertFalse(restored.json()["published"])

    def test_transfer_binds_member_and_recipient(self):
        version = self.share()
        uid = self.invite(version)
        self.decide(self.b, uid, "accepted")
        proposal = new_id()
        path = self.path + "/transfers"
        body = dict(membership=uid, request_id=proposal, project_version=2)
        for _ in range(2):
            result = self.a.post(path, headers=EDIT, data=body)
            self.assertEqual(result.status, 204, result.text())
        self.assertEqual(self.b.get(self.apps).json()["current"]["transfer"], proposal)
        endpoint = path + "/" + proposal
        for client in (self.a, self.c):
            self.assertEqual(client.put(endpoint, headers=EDIT, data={"status": "accepted"}).status, 404)
        self.decide(self.b, uid, "left")
        self.assertEqual(self.b.put(endpoint, headers=EDIT, data={"status": "accepted"}).status, 409)
        uid = self.invite(version)
        self.decide(self.b, uid, "accepted")
        body.update(membership=uid, request_id=new_id())
        self.assertEqual(self.a.post(path, headers=EDIT, data=body).status, 204)
        self.assertEqual(self.c.post(self.apps, headers=EDIT, data=dict(
            project_version=2, previous_id=None, message="SYN-SECRET")).status, 204)
        for _ in range(2):
            response = self.b.put(path + "/" + body["request_id"], headers=EDIT, data={"status": "accepted"})
            self.assertEqual(response.status, 204, response.text())
        self.assertEqual(self.a.get(self.path).status, 404)
        self.assertEqual(self.a.get(self.apps).status, 404)
        self.assertEqual(self.c.get(self.path).status, 404)
        self.assertEqual(self.b.get(self.apps).json(), {"pending": [], "members": []})
        card = self.b.get(self.path).json()
        self.assertTrue(card["can_edit"])
        self.assertIsNone(card["contact_url"])
        self.assertFalse(card["published"])
        spec = dict(goal="SYN Goal", roles="SYN Team", deadline="2027-10-01", track="learning")
        edited = self.b.put(self.path + "?version=3", data=FIELDS | dict(spec=spec), headers=EDIT)
        self.assertEqual(edited.json()["spec"], spec)

    def test_collaboration_in_chromium(self):
        a, b = self.author.new_page(), self.peer.new_page()
        b.set_viewport_size({"width": 390, "height": 844})
        card = self.path.removeprefix("/api")

        def click(page, label):
            page.get_by_role("button", name=label, exact=True).click(timeout=8000)

        def capture(page, name):
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if directory := os.getenv("FTTC_PROJECT_SCREENSHOTS"):
                page.screenshot(path=Path(directory) / f"66-{name}.png", full_page=True, animations="disabled")

        b.goto("/colleagues")
        click(b, "Моя видимость")
        b.get_by_text("Показывать меня в поиске коллег").click()
        b.locator(".visibility-form .ant-select").first.click()
        b.get_by_text("Академическое письмо", exact=True).last.click()
        b.keyboard.press("Escape")
        click(b, "Сохранить видимость")
        expect(b.get_by_text("Профиль открыт")).to_be_visible()
        a.goto("/colleagues")
        a.locator(".directory-filters select").first.select_option("writing")
        expect(a.locator(".skill-map meter")).to_have_attribute("value", "1")
        capture(a, "directory")
        a.goto(card)
        click(a, "Пригласить коллегу")
        click(a, "Пригласить")
        expect(a.get_by_text("Отозвать приглашение")).to_be_visible()
        b.goto("/notifications")
        expect(b.get_by_text("Вас пригласили в проект")).to_be_visible()
        capture(b, "inbox")
        click(b, "Отметить прочитанным")
        expect(b.locator(".notice button")).to_have_count(0)
        b.locator(".notice a").click()
        expect(b.get_by_text("Принять приглашение")).to_be_visible()
        capture(b, "invitation")
        click(b, "Принять приглашение")
        expect(b.get_by_text("Вы в команде проекта")).to_be_visible()
        a.goto(card)
        click(a, "Передать проект")
        click(a, "Предложить")
        expect(a.get_by_text("Отменить передачу")).to_be_visible()
        b.goto(card)
        expect(b.get_by_text("Стать владельцем", exact=True)).to_be_visible()
        capture(b, "handover")
        click(a, "Редактировать")
        click(b, "Стать владельцем")
        click(b, "В архив")
        click(a, "Сохранить изменения")
        expect(a.get_by_text("Проект недоступен")).to_be_visible()
        expect(a.locator("input[name=contact_url]")).to_have_count(0)
        click(b, "Подтвердить")
        expect(b.get_by_text("Вернуть из архива")).to_be_visible()
        self.assertEqual(self.a.get(self.path).status, 404)
        click(b, "Вернуть из архива")
        click(b, "Подтвердить")
        expect(b.get_by_text("В архив", exact=True)).to_be_visible()

    def test_equal_names_and_replaced_session(self):
        other = self.c.get("/api/me").json()["id"]
        with self.db.begin() as conn:
            name = conn.scalar(text("SELECT display_name FROM hub.profiles WHERE id = :other"), {"other": other})
            conn.execute(text("""
                UPDATE hub.profiles SET display_name = (SELECT display_name FROM hub.profiles WHERE id = :id)
                WHERE id = :other
            """), dict(id=self.uid, other=other))

        def restore():
            with self.db.begin() as conn:
                conn.execute(text("DELETE FROM hub.colleague_profiles WHERE id = :other"), {"other": other})
                conn.execute(text("UPDATE hub.profiles SET display_name = :name WHERE id = :other"),
                             dict(other=other, name=name))
        self.addCleanup(restore)
        self.share()
        self.assertEqual(self.c.put(SHARING, headers=EDIT, data=dict(
            profile=other, version=0, visible=True, skills=["writing"], achievements=[])).status, 200)
        rows = self.a.post(SEARCH, data=dict(skill="writing")).json()
        self.assertEqual({r["id"] for r in rows}, {self.uid, other})
        self.assertEqual(len({r["name"] for r in rows}), 1)
        self.assertEqual(self.c.post(self.apps, headers=EDIT | {"X-FTTC-Profile": self.uid},
                                     data=dict(previous_id=None, message="SYN-PRIVATE", project_version=2)).status, 401)
        uid = self.invite(1)
        self.assertEqual(self.c.get(INBOX).json(), [])
        self.decide(self.c, uid, "accepted", 404)
        self.assertEqual(len(self.a.get(self.apps).json()["pending"]), 1)

    def test_revoked_search_and_notice_in_chromium(self):
        self.share()
        a = self.author.new_page()
        held = []
        a.route("**" + SEARCH, lambda route: held.append((route, route.fetch())), times=1)
        with a.expect_request("**" + SEARCH):
            a.goto("/colleagues")
        a.wait_for_function("document.querySelector('.directory') !== null")
        self.share(False)
        with a.expect_response("**" + SEARCH):
            a.get_by_role("button", name="Обновить").click()
        expect(a.get_by_text("Открытых профилей по этим условиям нет.")).to_be_visible()
        route, old = held.pop()
        route.fulfill(response=old)
        expect(a.locator(".directory li")).to_have_count(0)
        self.invite(self.share())
        b = self.peer.new_page()
        with b.expect_response("**" + INBOX):
            b.goto(self.path.removeprefix("/api"))
        expect(b.get_by_text("Принять приглашение")).to_be_visible()
        self.assertEqual(self.a.put(self.path + "/publication?version=2", headers=EDIT,
                                    data={"published": False}).status, 200)
        b.route("**" + INBOX, lambda route: held.append(route))
        b.get_by_role("button", name="Обновить").click()
        expect(b.get_by_text("Проект недоступен")).to_be_visible()
        b.get_by_role("link", name="Уведомления").click()
        expect(b.get_by_role("heading", name="Уведомления")).to_be_visible()
        expect(b.locator(".notice a")).to_have_count(0)
        for route in held:
            route.abort()

    def test_invitation_retry_after_lost_response(self):
        self.share()
        page = self.author.new_page()
        page.goto(self.path.removeprefix("/api"))
        page.get_by_role("button", name="Пригласить коллегу").click()
        invite = page.get_by_role("button", name="Пригласить", exact=True)

        def lose_response(route):
            self.assertEqual(route.fetch().status, 204)
            route.fulfill(status=503, json={"detail": "SYN-RETRY"})

        page.route("**" + self.path + "/invitations", lose_response, times=1)
        invite.click()
        expect(page.get_by_text("SYN-RETRY")).to_be_visible()
        self.decide(self.b, self.b.get(self.apps).json()["current"]["id"], "rejected")
        invite.click()
        expect(page.get_by_role("button", name="Пригласить коллегу")).to_be_visible()
        self.assertEqual(self.a.get(self.apps).json()["pending"], [])
        self.assertEqual(self.b.get(INBOX).json(), [])
        page.get_by_role("button", name="Пригласить коллегу").click()
        expect(invite).to_be_visible()
        self.share(False)
        invite.click()
        expect(page.get_by_text("Профиль недоступен или изменился.", exact=False)).to_be_visible()
        expect(invite).to_have_count(0)
