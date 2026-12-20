"""Real sessions and DB. Only the second ruleset is synthetic."""
from contextlib import contextmanager
import socket
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import uvicorn
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app import track_suggestions
from app.database import database_url
from app.main import create_app
from app.seed import seed_profiles
from app.track_suggestions import Rules

ENTRY = "/api/achievements"
CARD = "/api/catalog-cards"
SUGGEST = "/track-suggestions"
EDIT = {"X-FTTC-Action": "edit"}
V2 = Rules(2, (("achievement", "training", "extra_1"), ("catalog", "Курс", "extra_1"),
               ("topic", "пример", "extra_2"), ("topic", "пример", "unknown")))


class TrackSuggestionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"))
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется изолированная БД fttc_test")
            seed_profiles(conn)
            cls.granted = conn.scalar(text("""
                INSERT INTO hub.catalog_editors SELECT id FROM hub.profiles
                WHERE provider = 'local-synthetic' AND subject = 'editor'
                ON CONFLICT DO NOTHING RETURNING profile_id
            """))
        if cls.granted:
            cls.addClassCleanup(cls.revoke)
        # In-process HTTP server so a test can swap rules without a production override.
        sock = cls.enterClassContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        cls.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(local_login=True), log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 10)
        cls.addClassCleanup(setattr, server, "should_exit", True)
        for _ in range(150):
            if server.started:
                break
            time.sleep(.1)
        else:
            raise RuntimeError("FastAPI не запустился")
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    @classmethod
    def revoke(cls):
        with cls.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.catalog_editors WHERE profile_id = :id"), {"id": cls.granted})

    def login(self, account):
        ctx = self.browser.new_context(base_url=self.url, locale="ru-RU")
        self.addCleanup(ctx.close)
        self.assertEqual(ctx.request.post("/api/auth/local-login", headers={"X-FTTC-Action": "session"},
                                          data={"account": account}).status, 204)
        return ctx

    def setUp(self):
        self.title = "Пример: " + str(uuid4())
        self.addCleanup(self.cleanup)

    def cleanup(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.manual_achievements WHERE title = :title"), dict(title=self.title))
            conn.execute(text("DELETE FROM hub.catalog_cards WHERE title = :title"), dict(title=self.title))

    def test_rules_and_archive(self):
        client = self.login("editor").request
        self.assertEqual(client.post(ENTRY + SUGGEST, data={"kind": "a\x00b"}).status, 422)
        for api, kind, title, count in (
            (ENTRY, "publication", "Не обучение", 0), (CARD, "Семинар", "Иная тема", 0),
            (CARD, "Семинар", " Повышение  квалификации: язык", 1),
            (ENTRY, "training", "Обучение", 2), (CARD, "Курс", "", 1),
        ):
            with self.subTest(title=title):
                result = client.post(api + SUGGEST, data=dict(title=title, kind=kind)).json()
                self.assertEqual(result["version"], 1)
                self.assertEqual([o["code"] for o in result["options"]], ["learning"] if count else [])
                if count:
                    self.assertEqual(len(result["options"][0]["reasons"]), count)
        with patch.object(track_suggestions, "RULES", V2):
            with self.archived_track():
                for api, kind in ((ENTRY, "training"), (CARD, "Курс")):
                    view = client.post(api + SUGGEST, data=dict(kind=kind, title=self.title)).json()
                    self.assertEqual([o["code"] for o in view["options"]], ["extra_2"])

    @contextmanager
    def archived_track(self):
        with self.db.begin() as conn:
            revision = conn.scalar(text("""
                INSERT INTO taxonomy.versions (category, code, name, active, version)
                SELECT category, code, name, false, version + 1 FROM taxonomy.latest
                WHERE category = 'track' AND code = 'extra_1' RETURNING version
            """))
        try:
            yield
        finally:
            with self.db.begin() as conn:
                conn.execute(text("""
                    DELETE FROM taxonomy.versions WHERE category='track' AND code='extra_1'
                    AND version=:revision
                """), dict(revision=revision))

    def test_achievement_and_card_decisions(self):
        outsider = self.login("teacher-b").request
        for api, kind in ((ENTRY, "training"), (CARD, "Курс")):
            entry = api == ENTRY
            client = self.login("teacher-a" if entry else "editor").request
            actor = client.get("/api/me").json()["id"]
            topic = dict(kind=kind, title=self.title)
            view = client.post(api + SUGGEST, data=topic).json()
            accepted = dict(codes=["learning"], fingerprint=view["key"])
            fields = (dict(kind=kind, track="learning", request_id=str(uuid4()), expected_profile=actor,
                           organization="SYN", role="Автор", starts_on="2026-12-01") if entry else
                      dict(card_type=kind, tracks=["extra_3", "learning"], catalog_kind="internal",
                           starts_on=None, ends_on=None, source_url="https://example.invalid/course"))
            body = dict(fields, title=self.title, accepted=accepted)
            created = client.post(api, data=body, headers=EDIT)
            self.assertEqual(created.status, 201, created.text())
            oid = created.json()["id"]
            path = api + "/" + oid
            topic["object_id"] = oid
            self.assertEqual(outsider.post(api + SUGGEST, data=topic).status, 404)
            self.assertEqual(client.post(api + SUGGEST, data=topic | dict(object_id=str(uuid4()))).status, 404)
            if entry:
                edit = body | dict(version=1, request_id=str(uuid4()), accepted=None, track="extra_3")
                self.assertEqual(client.post(api, data=body | dict(accepted=None), headers=EDIT).status, 409)
            else:
                edit = body | dict(accepted=None, tracks=["extra_3"])
                self.assertEqual(client.put(path + "?version=1", data=body | dict(tracks=["learning"]),
                                            headers=EDIT).status, 422)
            target = path if entry else path + "?version=1"
            attack = edit | dict(expected_profile=outsider.get("/api/me").json()["id"]) if entry else edit
            self.assertEqual(outsider.put(target, data=attack, headers=EDIT).status, 404)
            self.assertEqual(client.put(target, data=edit, headers=EDIT).status, 200)
            with patch.object(track_suggestions, "RULES", V2):
                result = client.post(api + SUGGEST, data=topic).json()
                self.assertEqual(result["version"], 2)
                self.assertEqual([o["code"] for o in result["options"]], ["extra_1", "extra_2"])
                self.assertTrue(all(o["reasons"] for o in result["options"]))
                if entry:
                    self.assertEqual(client.post(api, data=body, headers=EDIT).json()["version"], 2)
                    stale = body | dict(version=2, request_id=str(uuid4()))
                else:
                    stale = body
                self.assertEqual(client.put(path if entry else path + "?version=2",
                                            data=stale, headers=EDIT).status, 409)
                saved = client.get(path).json()
                self.assertEqual(saved["version"], 2)
                self.assertEqual([saved["track"]] if entry else saved["tracks"], ["extra_3"])
            with self.db.connect() as conn:
                sql = ("SELECT owner_id, decision FROM hub.achievement_decisions WHERE id=:id ORDER BY version"
                       if entry else """SELECT actor_id, decision FROM hub.catalog_decisions
                           JOIN hub.catalog_revisions USING (card_id, version) WHERE card_id=:id ORDER BY version""")
                first, second = conn.execute(text(sql), dict(id=oid)).all()
                self.assertEqual((str(first[0]), str(second[0])), (actor, actor))
                self.assertEqual(first.decision["accepted"], accepted)
                self.assertEqual(first.decision["suggestion"], view)
                self.assertIsNone(second.decision["accepted"])
                self.assertEqual(second.decision["selected"], ["extra_3"])

    def test_browser_accept_override_recalculate(self):
        for entry in (True, False):
            ctx = self.login("teacher-a" if entry else "editor")
            page = ctx.new_page()
            page.set_viewport_size(dict(width=1280 if entry else 390, height=900))
            page.goto("/portfolio/new" if entry else "/catalogs/new")
            page.evaluate("window.sameDocument = true")
            panel = page.locator(".track-suggestions")
            page.locator('[name="title"]').fill(self.title)
            if entry:
                page.locator('[name="kind"]').select_option("training")
                page.locator('[name="starts_on"]').fill("2026-06-12")
                page.locator('[name="role"]').fill("Слушатель")
                page.locator('[name="organization"]').fill("Учебный центр")
                track = page.locator('[name="track"]')
                expect(track).to_have_value("")
            else:
                page.locator('[name="catalog_kind"]').select_option("internal")
                page.locator('[name="card_type"]').select_option("Курс")
                page.locator('[value="extra_3"]').check()
                track = page.locator('[value="learning"]')
                expect(track).not_to_be_checked()
            expect(panel).to_contain_text("Правило v1")
            expect(panel).to_contain_text("Выбран тип")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            panel.get_by_text("Принять" if entry else "Добавить трек", exact=True).click()
            expect(panel).to_contain_text("Принято")
            if entry:
                expect(track).to_have_value("learning")
            else:
                expect(track).to_be_checked()
                page.locator('[value="extra_2"]').check()
                expect(panel).to_contain_text("Принято")
                expect(page.locator('[value="extra_3"]')).to_be_checked()
            page.locator('button[type="submit"]').click()
            page.get_by_role("button", name="Редактировать", exact=True).click()
            if entry:
                track.select_option("extra_3")
            else:
                track.uncheck()
                page.locator('[value="extra_2"]').uncheck()
            page.get_by_role("button", name="Сохранить изменения").click()
            page.get_by_role("button", name="Редактировать", exact=True).click()
            expect(panel).to_contain_text("Правило v1")
            with patch.object(track_suggestions, "RULES", V2):
                panel.get_by_label("Пересчитать подсказку").click()
                expect(panel).to_contain_text("Правило v2")
                expect(panel.locator(".suggestion-option")).to_have_count(2)
                if entry:
                    expect(track).to_have_value("extra_3")
                else:
                    expect(page.locator('[value="extra_3"]')).to_be_checked()
                    expect(track).not_to_be_checked()
                    for option in panel.locator(".suggestion-option").all():
                        option.get_by_text("Добавить трек").click()
                    expect(panel.get_by_text("Принято", exact=True)).to_have_count(2)
                    with self.archived_track():
                        page.evaluate("window.dispatchEvent(new Event('focus'))")
                        page.get_by_text("больше недоступен", exact=False).click()
                        expect(page.locator('[value="extra_1"]')).to_have_count(0)
                        expect(page.locator('[value="extra_3"]')).to_be_checked()
                        panel.get_by_text("Оставить мой выбор").click()
                        page.get_by_role("button", name="Сохранить изменения").click()
                        page.get_by_role("button", name="Редактировать", exact=True).click()
                        expect(page.locator('[value="extra_3"]')).to_be_checked()
                        expect(page.locator('[value="extra_2"]')).to_be_checked()
                self.assertTrue(page.evaluate("window.sameDocument"))
            page.close()
