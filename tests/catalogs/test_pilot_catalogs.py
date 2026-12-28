import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.access_fixtures import CARD, PLAN
from app.database import database_url
from tests.http_server import server

BASE = "http://127.0.0.1:18036"
API = "/api/catalog-cards"
SEARCH = API + "/search"
CONFIG = "local-login.example.toml"
EDIT = {"X-FTTC-Action": "edit"}
INTERNAL = {
    "title": "Мастерская преподавателя · Весенняя школа",
    "catalog_kind": "internal",
    "source_url": "https://itmo.example.invalid/school",
    "starts_on": None,
    "ends_on": None,
}
EXTERNAL = {
    "title": "Международный форум языкового образования",
    "catalog_kind": "external",
    "source_url": "https://events.example.invalid/forum",
    "starts_on": None,
    "ends_on": None,
}


class PilotCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Требуется отдельная БД fttc_test")
        # The old plan link is part of the cross-module navigation test.
        subprocess.run([sys.executable, "-m", "app.access_fixtures", CONFIG, "reset"], check=True)
        cls.enterClassContext(server(CONFIG, BASE))
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        subprocess.run([sys.executable, "-m", "app.seed", CONFIG, "--grant-catalog-editor"], check=True)
        self.created = set()
        self.addCleanup(self.clear_created)
        with self.db.connect() as conn:
            self.today = conn.scalar(text("SELECT (now() AT TIME ZONE 'Europe/Moscow')::date"))

    def clear_created(self):
        with self.db.begin() as conn:
            for card_id in self.created:
                conn.execute(text("DELETE FROM hub.catalog_favorites WHERE card_id = :id"), {"id": card_id})
                conn.execute(text("DELETE FROM hub.catalog_cards WHERE id = :id"), {"id": card_id})

    def context(self, account=None):
        ctx = self.browser.new_context(base_url=BASE, locale="ru-RU",
                                       viewport={"width": 1280, "height": 900})
        self.addCleanup(ctx.close)
        if account:
            reply = ctx.request.post("/api/auth/local-login", headers={"X-FTTC-Action": "session"},
                                     data={"account": account})
            self.assertEqual(reply.status, 204)
        return ctx

    def create(self, client, fields):
        reply = client.post(API, headers=EDIT, data=fields)
        self.assertEqual(reply.status, 201, reply.text())
        card = reply.json()
        self.created.add(card["id"])
        return card["id"]

    def replace(self, client, path, fields, headers=EDIT, version=None):
        if version is None:
            version = client.get(path).json()["version"]
        return client.put(path, headers=headers, params={"version": version}, data=fields)

    def publish(self, client, card_id, published=True):
        version = client.get(f"{API}/{card_id}").json()["version"]
        reply = client.put(f"{API}/{card_id}/publication", headers=EDIT, params={"version": version},
                           data={"published": published})
        self.assertEqual(reply.status, 200, reply.text())
        self.assertEqual(reply.json()["published"], published)

    def ids(self, client):
        reply = client.get(API)
        self.assertEqual(reply.status, 200, reply.text())
        return [card["id"] for card in reply.json()["items"]]

    def test_server_search_filters_visible_revisions_and_counts(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request
        other = self.context("teacher-b").request
        start, edge_day, after = [(self.today + timedelta(days=i)).isoformat() for i in (1, 3, 4)]
        first = self.create(editor, INTERNAL | {
            "title": "SYN-43 Языковой курс 100%_\\", "starts_on": start, "ends_on": edge_day,
            "card_type": "Курс", "tracks": ["learning", "extra_1"]})
        second = self.create(editor, EXTERNAL | {
            "title": "SYN-43 Языковой курс 10001", "starts_on": edge_day,
            "card_type": "Вебинар", "tracks": ["extra_2"]})
        unknown = self.create(editor, EXTERNAL | {"title": "SYN-43 Без даты"})
        draft = self.create(editor, INTERNAL | {"title": "SYN-43 Языковой курс 100%_"})
        for key in (first, second, unknown):
            self.publish(editor, key)

        def matches(client=reader, **filters):
            reply = client.post(SEARCH, data={"q": "SYN-43"} | filters)
            self.assertEqual(reply.status, 200, reply.text())
            self.assertEqual(reply.headers["cache-control"], "no-store")
            result = reply.json()
            self.assertEqual(result["total"], len(result["items"]))
            self.assertEqual(result["track_names"]["learning"], "Learning")
            for item in result["items"]:
                self.assertFalse({"review", "edited_by", "actor_id", "blockers"} & item.keys())
            return [item["id"] for item in result["items"]]

        self.assertEqual(self.context().request.post(SEARCH, data={}).status, 401)
        self.assertEqual(matches(), [first, second, unknown])
        self.assertEqual(matches(dates="current"), [first, second])
        self.assertEqual(matches(dates="past"), [])
        self.assertIn(draft, matches(editor))
        self.assertEqual(matches(q="КУРС  языковой SYN-43"), [first, second])
        for symbol in ("%", "_", "\\"):
            self.assertEqual(matches(q="SYN-43 " + symbol), [first])
        self.assertEqual(matches(kind="external"), [second, unknown])
        self.assertEqual(matches(dates="unknown", types=["none"], tracks=["none"]), [unknown])
        self.assertEqual(matches(ends_on=start), [first])
        self.assertEqual(matches(starts_on=after), [])
        edge = dict(starts_on=edge_day, ends_on=edge_day, types=["Курс", "Вебинар"])
        self.assertEqual(matches(**edge, tracks=["extra_1", "extra_2"]), [first, second])
        self.assertEqual(matches(**edge, tracks=["extra_1"]), [first])
        self.assertEqual(matches(**edge, tracks=["extra_3"]), [])
        self.assertEqual(matches(types=["unknown"]), [])
        self.assertEqual(reader.put(f"{API}/{first}/favorite", headers=EDIT).status, 204)
        self.assertEqual(matches(favorites=True, **edge), [first])
        self.assertEqual(matches(other, favorites=True, **edge), [])
        self.publish(editor, first, False)
        self.assertEqual(matches(favorites=True), [])
        self.assertEqual(matches(**edge), [second])
        self.assertEqual(reader.get(f"{API}/{first}").status, 404)
        for invalid in ({"kind": "other"}, {"q": "a" * 301}, {"q": "\x00"}, {"tracks": ["\x00"]},
                        {"dates": "unknown", "starts_on": "2027-02-01"}, {"ends_on": "2027-02-29"},
                        {"starts_on": "1672531200"},
                        {"starts_on": "2027-02-12", "ends_on": "2027-02-11"}, {"can_edit": True}):
            self.assertEqual(reader.post(SEARCH, data=invalid).status, 422)

    def test_full_text_public_fields_morphology_sorting_and_current_version(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request
        first_fields = INTERNAL | {"title":"Педагогические мастерские", "venue":"Writing workshops",
            "event_format":"Дистанционные занятия", "card_type":"Курс", "tracks":["learning"]}
        second_fields = EXTERNAL | {"title":"Академическая практика", "venue":"Педагогические дискуссии",
            "event_format":"Очно", "card_type":"Семинар", "tracks":["extra_1"]}
        first = self.create(editor, first_fields)
        second = self.create(editor, second_fields)
        draft = self.create(editor, INTERNAL | {"venue":"Скрытыйнеопубликованныйтекст"})
        for key in (first,second):
            self.publish(editor,key)
        def find(**filters):
            reply = reader.post(SEARCH,data=filters)
            self.assertEqual(reply.status,200,reply.text())
            data = reply.json()
            self.assertEqual(data['total'],len(data['items']))
            self.assertTrue(all('document' not in row and 'review' not in row for row in data['items']))
            return [row['id'] for row in data['items']]
        self.assertEqual(find(q="дистанционный"),[first])
        self.assertEqual(find(q="workshop"),[first])
        self.assertEqual(find(q="курс learning"),[first])
        self.assertEqual(find(q="педагогический",sort="relevance"),[first,second])
        self.assertEqual(find(q="педагогический",sort="title"),[second,first])
        self.assertEqual(find(q="педагогический",kind="external",types=["Курс","Семинар"],tracks=["extra_1"]),[second])
        self.assertEqual(find(q="Скрытыйнеопубликованныйтекст"),[])
        self.assertEqual(find(q="SYN-EDITOR"),[])
        self.assertEqual(reader.get(API+'/'+draft).status,404)
        response = self.replace(editor,API+'/'+first,first_fields | {"venue":"Новая аудитория"})
        self.assertEqual(response.status,200,response.text())
        self.assertEqual(find(q="workshop"),[])
        self.assertEqual(find(q="новой аудитории"),[first])
        self.publish(editor,first,False)
        self.assertEqual(find(q="новой аудитории"),[])
        self.assertEqual(reader.get(API+'/'+first).status,404)
        self.assertEqual(reader.post(SEARCH,data={"sort":"unsafe"}).status,422)

    def test_full_text_ui_sort_and_back_restores_search(self):
        editor = self.context("editor").request
        for title in ("Языковая мастерская", "Академическая мастерская"):
            key = self.create(editor,INTERNAL | {"title":title,"venue":"Поисковыйпрактикум"})
            self.publish(editor,key)
        context = self.context("teacher-a")
        page = context.new_page()
        page.goto(BASE+'/catalogs')
        search = page.get_by_label('Поиск по карточкам')
        search.fill('Поисковыйпрактикум')
        rows = page.locator('.catalog-result h2 a')
        expect(rows).to_have_count(2)
        page.get_by_label('Сортировка',exact=True).select_option('title')
        expect(rows).to_have_text(['Академическая мастерская','Языковая мастерская'])
        self.assertIn('sort=title',page.url)
        self.assertNotIn('Поисковыйпрактикум',page.url)
        rows.first.click()
        page.get_by_role('link',name='К каталогу',exact=True).click()
        expect(search).to_have_value('Поисковыйпрактикум')
        expect(page.get_by_label('Сортировка',exact=True)).to_have_value('title')
        expect(rows).to_have_text(['Академическая мастерская','Языковая мастерская'])

    def test_bilingual_synonyms_keep_word_forms_ranking_filters_and_visibility(self):
        editor = self.context('editor').request
        reader = self.context('teacher-a').request
        originals = INTERNAL | {'title':'Workshop для преподавателей','card_type':'Курс',
            'tracks':['learning'],'event_format':'Online'}
        english = self.create(editor,originals)
        russian = self.create(editor,EXTERNAL | {'title':'Методические воркшопы','card_type':'Семинар',
            'tracks':['extra_1'],'event_format':'Офлайн'})
        venue = self.create(editor,INTERNAL | {'title':'Курс оценивания','venue':'Writing workshops','card_type':'Курс'})
        unrelated = self.create(editor,EXTERNAL | {'title':'Встреча лингвистов','card_type':'Конференция'})
        webinar = self.create(editor,EXTERNAL | {'title':'Вебинар по оцениванию','card_type':'Вебинар'})
        grant = self.create(editor,INTERNAL | {'title':'Гранты и стажировки','card_type':'Грант'})
        hidden = self.create(editor,INTERNAL | {'title':'Воркшоп в черновике'})
        for key in (english,russian,venue,unrelated,webinar,grant):
            self.publish(editor,key)
        def find(q,**filters):
            response = reader.post(SEARCH,data={'q':q,'sort':'relevance'} | filters)
            self.assertEqual(response.status,200,response.text())
            data = response.json()
            self.assertEqual(data['total'],len(data['items']))
            return [row['id'] for row in data['items']]
        for word in ('воркшоп','ВОРКШОП','воркшопы','воркшопов','workshop','workshops'):
            with self.subTest(word=word):
                result = find(word)
                self.assertEqual(set(result),{english,russian,venue})
                self.assertLess(result.index(english),result.index(venue))
                self.assertLess(result.index(russian),result.index(venue))
        self.assertEqual(find('воркшоп online'),[english])
        self.assertEqual(find('workshops офлайн'),[russian])
        self.assertEqual(find('воркшоп несуществующийтермин'),[])
        self.assertEqual(find('ворк'),[russian])
        self.assertEqual(find('workshop',kind='external',types=['Семинар'],tracks=['extra_1']),[russian])
        self.assertEqual(set(find('course воркшоп')),{english,venue})
        self.assertEqual(find('seminar'),[russian])
        self.assertEqual(find('conference'),[unrelated])
        self.assertEqual(find('webinars'),[webinar])
        self.assertEqual(find('grant internships'),[grant])
        self.assertEqual(reader.get(API+'/'+hidden).status,404)
        response = self.replace(editor,API+'/'+english,originals | {'event_format':'Очно'})
        self.assertEqual(response.status,200,response.text())
        self.assertEqual(find('воркшоп online'),[])
        self.publish(editor,russian,False)
        self.assertEqual(set(find('workshops')),{english,venue})

    def test_full_text_equal_titles_keep_editions_and_stable_order_with_missing_dates(self):
        editor = self.context('editor').request
        reader = self.context('teacher-a').request
        title = 'Практики преподавания с одинаковым названием'
        ids = []
        sources = {}
        for offset in (3,1,1,-1,None,None):
            fields = INTERNAL if len(ids) % 2 == 0 else EXTERNAL
            source = f'https://example.invalid/editions/{len(ids)}'
            key = self.create(editor,fields | {'title':title,'source_url':source,
                'venue':'Workshop','starts_on':(self.today+timedelta(days=offset)).isoformat() if offset is not None else None})
            ids.append(key)
            sources[key] = source
            self.publish(editor,key)
        expected = sorted(ids[1:3]) + [ids[0],ids[3]] + sorted(ids[4:])
        for order in ('date','title','relevance'):
            for _ in range(3):
                with self.subTest(order=order):
                    reply = reader.post(SEARCH,data={'q':'воркшоп','sort':order})
                    self.assertEqual(reply.status,200,reply.text())
                    data = reply.json()
                    self.assertEqual(data['total'],6)
                    self.assertEqual([row['id'] for row in data['items']],expected)
                    self.assertEqual({row['id']:row['source_url'] for row in data['items']},sources)
        for key in ids:
            detail = reader.get(API+'/'+key)
            self.assertEqual(detail.status,200)
            self.assertEqual(detail.json()['source_url'],sources[key])

    def test_full_text_cached_filter_and_late_reply_do_not_restore_obsolete_result(self):
        editor = self.context('editor').request
        for action in ('edit','withdraw'):
            with self.subTest(action=action):
                fields = INTERNAL | {'title':'Проверка актуальности карточки','venue':'Writing workshops'}
                key = self.create(editor,fields)
                self.publish(editor,key)
                page = self.context('teacher-a').new_page()
                page.goto(BASE+'/catalogs')
                page.get_by_label('Поиск по карточкам').fill('воркшоп')
                rows = page.locator('.catalog-result')
                expect(rows).to_have_count(1)
                held = []
                def hold_old(route):
                    held.append((route,route.fetch()))
                    page.evaluate('window.oldSearchCaptured = true')
                page.route(BASE+SEARCH,hold_old,times=1)
                page.get_by_role('button',name='Обновить',exact=True).click()
                page.wait_for_function('window.oldSearchCaptured === true')
                old_route, old_reply = held[0]
                self.assertEqual([row['id'] for row in old_reply.json()['items']],[key])
                if action == 'edit':
                    reply = self.replace(editor,API+'/'+key,fields | {'venue':'Другая площадка'})
                    self.assertEqual(reply.status,200,reply.text())
                    self.assertGreater(reply.json()['version'],old_reply.json()['items'][0]['version'])
                else:
                    self.publish(editor,key,False)
                order = page.get_by_label('Сортировка',exact=True)
                with page.expect_event('requestfailed',predicate=lambda request:
                        request.url == BASE+SEARCH and request.post_data_json.get('sort') == 'date') as cancelled:
                    with page.expect_response(lambda response: response.url == BASE+SEARCH
                            and response.request.post_data_json.get('sort') == 'title'):
                        order.select_option('title')
                self.assertIn('ERR_ABORTED',cancelled.value.failure or '')
                expect(rows).to_have_count(0)
                expect(page.locator('.count')).to_contain_text('· 0')
                # Release the stale response after a newer search has finished.
                # Its cancelled request must not restore the old row or count.
                old_route.fulfill(response=old_reply)
                page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
                expect(rows).to_have_count(0)
                expect(page.locator('.count')).to_contain_text('· 0')
                fresh = []
                page.route(BASE+SEARCH,lambda route:fresh.append(route),times=1)
                with page.expect_request(BASE+SEARCH):
                    order.select_option('date')
                # Return to the exact previously displayed query; gcTime=0 must
                # discard it and require a new response before showing rows/counts.
                expect(rows).to_have_count(0)
                expect(page.locator('.count')).to_have_count(0)
                fresh[0].continue_()
                expect(page.locator('.count')).to_contain_text('· 0')
                page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
                expect(rows).to_have_count(0)
                expect(page.locator('.count')).to_contain_text('· 0')
                if action == 'withdraw':
                    self.assertEqual(page.request.get(API+'/'+key).status,404)
                page.unroute_all(behavior='ignoreErrors')
                page.close()

    def test_server_search_late_response_and_retry(self):
        editor = self.context("editor").request
        first = self.create(editor, INTERNAL | {"title": "SYN-43 Первый"})
        second = self.create(editor, INTERNAL | {"title": "SYN-43 Второй"})
        for key in (first, second):
            self.publish(editor, key)
        page = self.context("teacher-a").new_page()
        requests = []
        page.on("request", lambda r: requests.append(r) if r.url.startswith(BASE + API) else None)
        page.goto("/catalogs?kind=internal")
        rows = page.locator(".catalog-result")
        expect(rows.filter(has_text="SYN-43 Второй")).to_be_visible()
        self.assertEqual([r.url for r in requests], [BASE + SEARCH])
        search = page.get_by_label("Поиск по карточкам")
        field = search.element_handle()
        held = []

        def hold_first(route):
            held.append((route, route.fetch()))
            page.evaluate("window.searchResponseReady = true")

        page.route(BASE + SEARCH, hold_first, times=1)
        search.fill("Первый")
        page.wait_for_function("window.searchResponseReady === true")
        pending, old = held[0]
        self.assertEqual([r["id"] for r in old.json()["items"]], [first])
        expect(page.locator(".count")).to_have_count(0)
        expect(rows).to_have_count(0)
        self.publish(editor, first, False)
        search.fill("Второй")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("SYN-43 Второй")
        pending.fulfill(response=old)
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        expect(rows.first).to_contain_text("SYN-43 Второй")
        page.route(BASE + SEARCH, lambda route: route.fulfill(status=503), times=1)
        search.fill("Первый")
        retry = page.get_by_role("button", name="Повторить запрос")
        expect(retry).to_be_visible()
        expect(rows).to_have_count(0)
        retry.click()
        expect(page.locator(".count")).to_contain_text("· 0")
        self.assertTrue(field.evaluate("node => node.isConnected"))

    def test_discovery_intersection_history_and_visibility(self):
        editor = self.context("editor").request
        teacher = self.context("teacher-a")
        reader = teacher.request
        title = "Цифровые методы обучения языкам"
        start, edge, after = [(self.today + timedelta(days=i)).isoformat() for i in (1, 3, 4)]
        course = INTERNAL | {"title": title, "card_type": "Курс", "tracks": ["learning", "extra_1"],
                             "starts_on": start, "ends_on": edge}
        webinar = EXTERNAL | {"title": title, "card_type": "Вебинар", "tracks": ["extra_2"], "starts_on": edge}
        first = self.create(editor, course)
        second = self.create(editor, webinar)
        undated = self.create(editor, INTERNAL | {"title": title})
        later = self.create(editor, webinar | {"starts_on": after})
        draft = self.create(editor, course)
        for key in (first, second, undated, later):
            self.publish(editor, key)
        result = reader.get(API).json()
        public = {c["id"]: c for c in result["items"]}
        self.assertNotIn(draft, public)
        self.assertEqual(reader.get(f"{API}/{draft}").status, 404)
        self.assertEqual(public[first]["tracks"], ["learning", "extra_1"])
        self.assertEqual(public[second]["card_type"], "Вебинар")
        self.assertEqual(public[undated]["tracks"], [])
        self.assertIsNone(public[undated]["card_type"])
        detail = reader.get(f"{API}/{first}").json()
        self.assertEqual(detail["track_names"]["learning"], "Learning")
        self.assertEqual(detail["tracks"], public[first]["tracks"])
        self.assertNotIn("review", detail)

        page = teacher.new_page()
        page.set_viewport_size({"width": 390, "height": 740})
        page.clock.install()
        page.goto("/catalogs")
        search = page.get_by_label("Поиск по карточкам")
        expect(page.locator(".count")).to_be_visible()
        rows = page.locator(".catalog-result")
        traffic = []
        page.on("request", lambda r: traffic.append(r) if r.resource_type in ("document", "xhr") else None)
        # Slow runners can pause longer than the debounce between keystrokes.
        # Control browser time so this represents a single burst of typing.
        page.clock.pause_at(datetime.now(timezone.utc) + timedelta(seconds=2))
        search.press_sequentially("ЯЗЫКАМ   методы")
        page.clock.run_for(249)
        self.assertEqual(traffic, [])
        page.clock.resume()
        expect(search).to_have_value("ЯЗЫКАМ   методы")
        expect(rows).to_have_count(4)
        self.assertEqual([(r.method, r.url) for r in traffic], [("POST", BASE + SEARCH)])
        self.assertEqual(traffic[0].post_data_json["q"], "ЯЗЫКАМ   методы")
        begin = page.get_by_label("С даты", exact=True)
        end = page.get_by_label("По дату включительно")
        begin.fill(edge)
        expect(rows).to_have_count(3)
        end.fill(edge)
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text("itmo.example.invalid")
        expect(rows.last).to_contain_text("events.example.invalid")

        def choose(name, value):
            field = page.get_by_role("combobox", name=name, exact=True)
            field.click()
            field.fill(value)
            page.get_by_role("option", name=value, exact=True).click()
            page.keyboard.press("Escape")

        choose("Тип возможности", "Курс")
        expect(rows).to_have_count(1)
        choose("Тип возможности", "Вебинар")
        expect(rows).to_have_count(2)
        choose("Треки", "Дополнительный трек 2")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("Вебинар")
        choose("Треки", "Дополнительный трек 1")
        expect(rows).to_have_count(2)
        self.assertTrue(all(r.url == BASE + SEARCH and r.resource_type == "xhr" for r in traffic))
        self.assertEqual(traffic[-1].post_data_json["tracks"], ["extra_2", "extra_1"])
        self.assertEqual(traffic[-1].post_data_json["types"], ["Курс", "Вебинар"])
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        saved = page.url
        page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
        position = page.evaluate("scrollY")
        self.assertGreater(position, 50)
        rows.last.get_by_role("link").click()
        expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
        expect(page.get_by_role("link", name=EXTERNAL["source_url"])).to_be_visible()
        page.get_by_role("link", name="К каталогу").click()
        expect(page).to_have_url(saved)
        expect(search).to_have_value("ЯЗЫКАМ   методы")
        expect(rows).to_have_count(2)
        self.assertAlmostEqual(page.evaluate("scrollY"), position, delta=2)
        page.go_forward()
        expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
        self.publish(editor, second, False)
        page.go_back()
        expect(page).to_have_url(saved)
        expect(search).to_have_value("ЯЗЫКАМ   методы")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("Курс")
        self.assertNotIn(second, self.ids(reader))
        self.assertEqual(reader.get(f"{API}/{second}").status, 404)
        page.goto(f"/catalogs/{second}")
        expect(page.get_by_role("heading", name="Карточка недоступна")).to_be_visible()
        page.goto(saved)
        expect(rows).to_have_count(1)
        end.fill(start)
        expect(page.get_by_role("alert")).to_contain_text("раньше")
        expect(rows).to_have_count(0)
        begin.fill((self.today + timedelta(days=5)).isoformat())
        end.fill((self.today + timedelta(days=5)).isoformat())
        expect(page.locator(".count")).to_contain_text("· 0")
        expect(page.get_by_text("Карточек по выбранным условиям пока нет.")).to_be_visible()
        page.get_by_role("button", name="Сбросить всё").click()
        expect(page).to_have_url(BASE + "/catalogs")
        expect(search).to_have_value("")
        expect(begin).to_have_value("")
        expect(end).to_have_value("")
        search.fill(title)
        begin.fill(edge)
        page.get_by_role("combobox", name="Даты", exact=True).select_option("unknown")
        expect(begin).to_have_value("")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("Не указано")
        page.goto("/catalogs?from=2026-02-30")
        expect(page.get_by_role("alert")).to_contain_text("Проверьте даты")

    def test_list_retry_and_editor_revocation(self):
        ctx = self.context("editor")
        profile = ctx.request.get("/api/me").json()["id"]
        draft = self.create(ctx.request, INTERNAL)
        page = ctx.new_page()
        page.goto("/catalogs")
        search = page.get_by_label("Поиск по карточкам")
        with page.expect_response(BASE + SEARCH):
            search.press_sequentially("мастерская")
        item = page.locator(f'a[href="/catalogs/{draft}"]')
        expect(item).to_be_visible()
        page.route(BASE + SEARCH, lambda route: route.fulfill(status=503), times=1)
        page.get_by_role("button", name="Обновить", exact=True).click()
        retry = page.get_by_role("button", name="Повторить запрос")
        expect(retry).to_be_visible()
        expect(item).to_be_visible()
        expect(search).to_have_value("мастерская")
        try:
            with self.db.begin() as conn:
                conn.execute(text("DELETE FROM hub.catalog_editors WHERE profile_id = :id"), {"id": profile})
            retry.click()
            expect(retry).to_have_count(0)
            expect(item).to_have_count(0)
            expect(search).to_have_value("мастерская")
            expect(page.get_by_role("link", name="Создать карточку")).to_have_count(0)
            self.assertEqual(ctx.request.get(f"{API}/{draft}").status, 404)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("INSERT INTO hub.catalog_editors VALUES (:id) ON CONFLICT DO NOTHING"),
                             {"id": profile})

    def test_refresh_keeps_filters_and_current_list_until_response(self):
        editor = self.context("editor").request
        card = self.create(editor, INTERNAL)
        self.publish(editor, card)
        page = self.context("teacher-a").new_page()
        page.goto("/catalogs")
        item = page.get_by_role("link", name=INTERNAL["title"], exact=True)
        expect(item).to_be_visible()
        search = page.get_by_label("Поиск по карточкам")
        search.fill("Весенняя")
        field = search.element_handle()
        dates = page.get_by_role("combobox", name="Даты", exact=True)
        dates.select_option("unknown")
        expect(item).to_be_visible()
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.resource_type in ("document", "xhr") else None)
        page.get_by_role("link", name="Возможности ИТМО", exact=True).click()
        expect(page.get_by_role("heading", name="Возможности ИТМО", exact=True)).to_be_visible()
        expect(dates).to_have_value("unknown")
        dates.select_option("past")
        expect(page.locator(".count")).to_contain_text("· 0")
        expect(item).to_have_count(0)
        page.go_back()
        expect(dates).to_have_value("unknown")
        expect(item).to_be_visible()
        expect(search).to_have_value("Весенняя")
        self.assertTrue(field.evaluate("node => node.isConnected"))
        self.assertTrue(requests and all(url == BASE + SEARCH for url in requests))
        requests.clear()

        # Hold one real response so we can inspect the intermediate frame without a timer.
        self.publish(editor, card, False)
        held = []
        page.route(BASE + SEARCH, lambda route: held.append(route))
        refresh = page.get_by_role("button", name="Обновить", exact=True)
        with page.expect_request(BASE + SEARCH):
            refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        expect(item).to_be_visible()
        expect(search).to_have_value("Весенняя")
        self.assertEqual(len(held), 1)
        held[0].continue_()
        expect(refresh).to_have_attribute("aria-busy", "false")
        expect(item).to_have_count(0)
        self.assertEqual(requests, [BASE + SEARCH])
        self.assertTrue(field.evaluate("node => node.isConnected"))

    def test_existing_id_lifecycle_and_denied_writes(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request
        path = f"{API}/{CARD}"
        # Exercise the same existing #31 record throughout all three states.
        self.assertFalse(editor.get(path).json()["published"])
        self.assertEqual(editor.put(path, headers=EDIT, data=INTERNAL).status, 422)
        self.assertIn(CARD, self.ids(editor))
        self.assertNotIn(CARD, self.ids(reader))
        self.assertEqual(reader.get(path).status, 404)
        self.assertEqual(self.context().request.get(API).status, 401)
        self.assertFalse(reader.get(API).json()["can_edit"])
        self.assertTrue(editor.get(API).json()["can_edit"])

        with self.db.connect() as conn:
            previous = dict(conn.execute(text("""
                SELECT title, catalog_kind, starts_on, ends_on, source_url, published, version
                FROM hub.catalog_cards WHERE id = :id
            """), {"id": CARD}).mappings().one())

        def restore():
            with self.db.begin() as conn:
                conn.execute(text("""
                    DELETE FROM hub.catalog_revisions WHERE card_id = :id AND version > :version
                """), previous | {"id": CARD})
                conn.execute(text("""
                    UPDATE hub.catalog_cards SET title = :title, catalog_kind = :catalog_kind,
                        starts_on = :starts_on, ends_on = :ends_on, source_url = :source_url,
                        published = :published, version = :version WHERE id = :id
                """), previous | {"id": CARD})
        self.addCleanup(restore)
        incomplete = editor.put(path + "/publication", params={"version": previous["version"]},
                                headers=EDIT, data={"published": True})
        self.assertEqual(incomplete.status, 409, incomplete.text())
        self.assertEqual(reader.get(path).status, 404)
        reply = self.replace(editor, path, INTERNAL)
        self.assertEqual(reply.status, 200, reply.text())
        self.publish(editor, CARD)
        self.assertIn(CARD, self.ids(reader))
        card = reader.get(path).json()
        self.assertEqual((card["id"], card["source_url"], card["time_group"], card["can_edit"]),
                         (CARD, INTERNAL["source_url"], "unknown", False))

        incomplete = self.replace(editor, path, INTERNAL | {"source_url": None})
        self.assertEqual(incomplete.status, 409)
        self.assertEqual(reader.get(path).json()["source_url"], INTERNAL["source_url"])
        for client, headers, expected in [(reader, EDIT, 404), (editor, {}, 403)]:
            denied = self.replace(client, path, EXTERNAL, headers=headers, version=card["version"])
            self.assertEqual(denied.status, expected, denied.text())
            with self.db.connect() as conn:
                saved = conn.execute(text("""
                    SELECT title, catalog_kind, source_url, published FROM hub.catalog_cards WHERE id = :id
                """), {"id": CARD}).one()
                self.assertEqual(saved, (INTERNAL["title"], "internal", INTERNAL["source_url"], True))
        denied = reader.put(path + "/publication", params={"version": card["version"]},
                            headers=EDIT, data={"published": False})
        self.assertEqual(denied.status, 404)
        self.assertEqual(reader.post(API, headers=EDIT, data=EXTERNAL).status, 404)
        with self.db.connect() as conn:
            self.assertTrue(conn.scalar(text("SELECT published FROM hub.catalog_cards WHERE id = :id"),
                                        {"id": CARD}))
        self.publish(editor, CARD, False)
        self.assertNotIn(CARD, self.ids(reader))
        self.assertEqual(reader.get(path).status, 404)
        self.assertIn(CARD, self.ids(editor))
        self.assertEqual(editor.get(path).json()["id"], CARD)
        self.assertEqual(self.replace(editor, path, EXTERNAL).status, 200)

    def test_period_boundaries_and_order_after_reschedule(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request

        def day(offset):
            return (self.today + timedelta(days=offset)).isoformat()

        moving = self.create(editor, EXTERNAL | {"starts_on": day(2)})
        other = self.create(editor, INTERNAL | {"starts_on": day(4)})
        for card_id in (moving, other):
            self.publish(editor, card_id)
        before = self.ids(reader)
        self.assertLess(before.index(moving), before.index(other))
        path = f"{API}/{moving}"
        for start, end, group in [(5, None, "current"), (-2, 0, "current"), (-2, -1, "past")]:
            fields = EXTERNAL | {"starts_on": day(start), "ends_on": day(end) if end is not None else None}
            saved = self.replace(editor, path, fields)
            self.assertEqual(saved.status, 200, saved.text())
            after = reader.get(path).json()
            self.assertEqual((after["id"], after["time_group"]), (moving, group))
            if start == 5:
                ids = self.ids(reader)
                self.assertGreater(ids.index(moving), ids.index(other))
        for invalid in [{"starts_on": day(1), "ends_on": day(0)}, {"ends_on": day(1)},
                        {"source_url": "relative/path"}]:
            reply = self.replace(editor, path, EXTERNAL | invalid)
            self.assertEqual(reply.status, 422, reply.text())
        self.assertEqual(reader.get(path).json()["starts_on"], day(-2))

    def login_from_cabinet(self, page, role, marker):
        page.goto("/")
        page.get_by_role("button", name=role).click()
        expect(page.locator("#profile-name")).to_contain_text(marker)

    def screenshot(self, page, name):
        if directory := os.getenv("FTTC_CATALOG_SCREENSHOTS"):
            page.screenshot(path=Path(directory) / f"36-{name}.png", full_page=True, animations="disabled")

    def create_from_form(self, page, fields, capture=False):
        page.get_by_role("link", name="Создать карточку").click()
        page.get_by_label("Название", exact=True).fill(fields["title"])
        page.get_by_role("combobox", name="Каталог", exact=True).select_option(fields["catalog_kind"])
        page.get_by_label("Ссылка на источник", exact=True).fill(fields["source_url"])
        if fields["starts_on"]:
            page.get_by_label("Начало", exact=True).fill(fields["starts_on"])
        if fields["ends_on"]:
            page.get_by_label("Окончание", exact=True).fill(fields["ends_on"])
        if capture:
            self.screenshot(page, "editor")
        with page.expect_response(lambda r: r.url == BASE + API and r.request.method == "POST") as response:
            page.get_by_role("button", name="Сохранить черновик").click()
        self.assertEqual(response.value.status, 201)
        # Navigation can release the POST response body in Chromium. Read the
        # resulting card's permalink after its heading is visible.
        expect(page.get_by_role("heading", name=fields["title"], exact=True)).to_be_visible()
        card_id = str(UUID(page.url.rsplit("/", 1)[1]))
        self.created.add(card_id)
        self.assertEqual(page.url, f"{BASE}/catalogs/{card_id}")
        page.get_by_role("button", name="Опубликовать", exact=True).click()
        expect(page.get_by_role("button", name="Снять с публикации")).to_be_visible()
        return card_id

    def test_cabinet_publish_open_reschedule_and_withdraw(self):
        editor = self.context().new_page()
        teacher = self.context().new_page()
        self.login_from_cabinet(editor, "Войти как редактор", "SYN-EDITOR")
        self.login_from_cabinet(teacher, "Войти как преподаватель", "SYN-PROFILE-A")
        editor.get_by_role("link", name="Возможности", exact=True).click()
        start = self.today + timedelta(days=14)
        internal = INTERNAL | {"starts_on": start.isoformat(), "ends_on": (start + timedelta(days=3)).isoformat()}
        external = EXTERNAL | {"starts_on": (start + timedelta(days=7)).isoformat()}
        first = self.create_from_form(editor, internal, capture=True)
        editor.get_by_role("link", name="К каталогу").click()
        second = self.create_from_form(editor, external)
        teacher.get_by_role("link", name="Возможности", exact=True).click()

        def link_order():
            return [link for link in teacher.locator("a").all_text_contents()
                    if link in (internal["title"], external["title"])]

        expect(teacher.get_by_role("link", name=external["title"], exact=True)).to_be_visible()
        self.assertEqual(link_order(), [internal["title"], external["title"]])
        self.screenshot(teacher, "list")
        for card_id, fields in [(first, internal), (second, external)]:
            link = teacher.get_by_role("link", name=fields["title"], exact=True)
            self.assertEqual(link.get_attribute("href"), f"/catalogs/{card_id}")
            link.click()
            teacher.reload()
            expect(teacher.get_by_role("heading", name=fields["title"], exact=True)).to_be_visible()
            for date in (fields["starts_on"], fields["ends_on"]):
                if date:
                    expect(teacher.locator(f'time[datetime="{date}"]')).to_be_visible()
            expect(teacher.locator(f'a[href="{fields["source_url"]}"]')).to_be_visible()
            expect(teacher.get_by_role("button", name="Редактировать")).to_have_count(0)
            self.screenshot(teacher, fields["catalog_kind"])
            teacher.get_by_role("link", name="К каталогу").click()

        editor.get_by_role("button", name="Редактировать").click()
        editor.get_by_label("Начало", exact=True).fill((start - timedelta(days=1)).isoformat())
        editor.get_by_role("button", name="Сохранить изменения").click()
        expect(editor.get_by_role("heading", name=external["title"], exact=True)).to_be_visible()
        teacher.reload()
        expect(teacher.get_by_role("link", name=external["title"], exact=True)).to_be_visible()
        self.assertEqual(link_order(), [external["title"], internal["title"]])
        teacher.get_by_role("link", name=external["title"], exact=True).click()
        expect(teacher.get_by_role("heading", name=external["title"], exact=True)).to_be_visible()
        editor.get_by_role("button", name="Снять с публикации").click()
        expect(editor.get_by_role("button", name="Опубликовать", exact=True)).to_be_visible()
        teacher.get_by_role("button", name="Обновить", exact=True).click()
        expect(teacher.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        expect(teacher.get_by_text(external["title"], exact=True)).to_have_count(0)
        teacher.reload()
        expect(teacher.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        teacher.goto("/catalogs")
        expect(teacher.get_by_role("link", name=internal["title"], exact=True)).to_be_visible()
        expect(teacher.get_by_text(external["title"], exact=True)).to_have_count(0)
        editor.reload()
        editor.get_by_role("button", name="Редактировать").click()
        expect(editor.get_by_label("Название", exact=True)).to_have_value(external["title"])
        teacher.get_by_role("link", name="В кабинет").click()
        expect(teacher.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        teacher.goto(f"/?plan={PLAN}")
        expect(teacher.locator("#plan-goal")).to_contain_text("SYN-GOAL-A")

    def test_stale_form_survives_read_failure_until_access_is_revoked(self):
        first = self.context("editor")
        second = self.context("editor")
        card_id = self.create(first.request, EXTERNAL)
        path = f"{API}/{card_id}"
        first_form, second_form = first.new_page(), second.new_page()
        for page in (first_form, second_form):
            page.goto(f"/catalogs/{card_id}")
            page.get_by_role("button", name="Редактировать").click()
        edited_title = "Черновик второй формы"
        title = second_form.get_by_label("Название", exact=True)
        title.fill(edited_title)

        new_date = self.today + timedelta(days=3)
        first_form.get_by_label("Начало", exact=True).fill(new_date.isoformat())
        first_form.get_by_role("button", name="Сохранить изменения").click()
        expect(first_form.locator(f'time[datetime="{new_date}"]')).to_be_visible()

        def refetch(expected_status):
            with second_form.expect_response(lambda res: res.url == BASE + path
                                             and res.request.method == "GET") as response:
                second_form.evaluate("window.dispatchEvent(new Event('focus'))")
            self.assertEqual(response.value.status, expected_status, response.value.text())
            return response.value

        # Inject only the transient read failure. Subsequent reads, both writes
        # and the access change run through FastAPI and PostgreSQL.
        second_form.route(BASE + path, lambda route: route.fulfill(status=503, json={"detail": "SYN-503"}),
                          times=1)
        refetch(503)
        expect(second_form.get_by_role("alert")).to_contain_text("SYN-503")
        expect(title).to_have_value(edited_title)
        with second_form.expect_response(BASE + path) as recovered:
            second_form.get_by_role("button", name="Повторить запрос").click()
        self.assertEqual(recovered.value.status, 200)
        fresh = recovered.value.json()
        self.assertEqual(fresh["starts_on"], new_date.isoformat())
        expect(title).to_have_value(edited_title)
        with second_form.expect_response(lambda res: res.request.method == "PUT"
                                         and res.url.startswith(BASE + path + "?")) as conflict:
            second_form.get_by_role("button", name="Сохранить изменения").click()
        self.assertEqual(conflict.value.status, 409, conflict.value.text())
        expect(second_form.get_by_role("alert")).to_contain_text("Карточка изменилась")
        expect(title).to_have_value(edited_title)
        with self.db.begin() as conn:
            saved = conn.execute(text("""
                SELECT id, title, starts_on, version FROM hub.catalog_cards WHERE id = :id
            """), {"id": card_id}).one()
            self.assertEqual((str(saved.id), saved.title, saved.starts_on, saved.version),
                             (card_id, EXTERNAL["title"], new_date, fresh["version"]))
            editor_id = second.request.get("/api/me").json()["id"]
            conn.execute(text("DELETE FROM hub.catalog_editors WHERE profile_id = :id"), {"id": editor_id})
        def restore_editor():
            with self.db.begin() as conn:
                conn.execute(text("INSERT INTO hub.catalog_editors VALUES (:id) ON CONFLICT DO NOTHING"),
                             {"id": editor_id})
        self.addCleanup(restore_editor)
        refetch(404)
        expect(second_form.get_by_role("heading", name="Карточка недоступна")).to_be_visible()
        expect(title).to_have_count(0)

    def test_expired_session_removes_rendered_draft(self):
        editor = self.context("editor")
        page = editor.new_page()
        card_id = self.create(editor.request, INTERNAL)
        # Finish the initial background session check before expiring the
        # session. This scenario specifically exercises the manual refresh.
        with page.expect_response(BASE + "/api/notifications") as initial:
            page.goto(f"/catalogs/{card_id}")
        self.assertEqual(initial.value.status, 200)
        expect(page.get_by_role("heading", name=INTERNAL["title"], exact=True)).to_be_visible()
        profile = editor.request.get("/api/me").json()["id"]
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.sessions SET expires_at = now() WHERE profile_id = :id"),
                         {"id": profile})
        page.get_by_role("button", name="Обновить", exact=True).click()
        expect(page.get_by_text("Требуется вход", exact=True)).to_be_visible()
        expect(page.get_by_text(INTERNAL["title"], exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Редактировать")).to_have_count(0)

    def test_delayed_draft_response_during_profile_switch(self):
        shared = self.context()
        cabinet = shared.new_page()
        self.login_from_cabinet(cabinet, "Войти как редактор", "SYN-EDITOR")
        secret = "SYN-PRIVATE-DRAFT-36"
        card_id = self.create(shared.request, INTERNAL | {"title": secret})
        path = f"{API}/{card_id}"
        tab = shared.new_page()
        held = []

        def hold_first(route):
            if not held:
                held.append((route, route.fetch()))
                tab.evaluate("window.realDraftResponseReady = true")
            else:
                route.continue_()

        tab.route(BASE + path, hold_first)
        tab.add_init_script("""
            const observer = new MutationObserver(() => {
                if (document.body?.textContent.includes('SYN-PRIVATE-DRAFT-36'))
                    sessionStorage.setItem('test-draft-was-shown', 'yes');
            });
            observer.observe(document, {subtree: true, childList: true, characterData: true});
        """)
        with tab.expect_request(BASE + path):
            tab.goto(f"/catalogs/{card_id}")
        # Read the body from FastAPI under the editor's real cookie; retain the
        # original HTTP 200 until another tab has switched the shared session.
        tab.wait_for_function("window.realDraftResponseReady === true")
        self.assertEqual(len(held), 1)
        route, reply = held[0]
        self.assertEqual((reply.status, reply.json()["title"]), (200, secret))
        cabinet.get_by_role("button", name="Выйти").click()
        cabinet.get_by_role("button", name="Войти как преподаватель").click()
        expect(cabinet.locator("#profile-name")).to_contain_text("SYN-PROFILE-A")
        self.assertEqual(shared.request.get(path).status, 404)
        route.fulfill(response=reply)
        expect(tab.get_by_text("Карточка недоступна", exact=True)).to_be_visible()
        # Wait through a render after the held response, including DOM mutations
        # that were already replaced before this assertion.
        tab.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        self.assertIsNone(tab.evaluate("sessionStorage.getItem('test-draft-was-shown')"))
        expect(tab.get_by_text(secret, exact=True)).to_have_count(0)

    def test_review_readiness_history_and_reader_contract(self):
        editor = self.context("editor").request
        reader = self.context("teacher-a").request
        queue = API + "/review"
        for endpoint in (queue, API + "/editor-options"):
            self.assertEqual(self.context().request.get(endpoint).status, 401)
            self.assertEqual(reader.get(endpoint).status, 404)
            self.assertEqual(self.context("admin").request.get(endpoint).status, 404)

        def pending():
            response = editor.get(queue)
            self.assertEqual(response.status, 200, response.text())
            return {c["id"]: c["review"] for c in response.json()["items"]}

        draft = self.create(editor, INTERNAL | {"catalog_kind": None, "source_url": None})
        path = f"{API}/{draft}"
        status = path + "/publication"
        self.assertEqual(reader.get(path).status, 404)
        item = pending()[draft]
        self.assertEqual(item, editor.get(path).json()["review"])
        self.assertEqual(item["state"], "draft")
        self.assertEqual(item["edited_by"], editor.get("/api/me").json()["display_name"])
        self.assertEqual(item["blockers"], ["Выберите каталог", "Добавьте ссылку на источник"])
        self.assertEqual(item["warnings"], ["дата", "тип", "треки"])
        for method, url, body in [(editor.put, status, {"published": True}),
                                  (editor.patch, path, {"title": "SYN-PATCH"})]:
            self.assertEqual(method(url, headers=EDIT, data=body).status, 422)
        failure = editor.put(status, headers=EDIT, params={"version": 1}, data={"published": True})
        self.assertEqual(failure.status, 409)
        self.assertEqual(failure.json()["detail"], ". ".join(item["blockers"]))
        for invalid in ({"card_type": "Вебинар"}, {"tracks": ["extra_4"]},
                        {"tracks": ["learning"] * 2}, {"edited_by": "SYN-FORGED"}):
            self.assertEqual(self.replace(editor, path, INTERNAL | invalid, version=1).status, 422)
        fields = INTERNAL | {"tracks": ["learning", "extra_1"], "card_type": "Курс"}
        self.assertEqual(self.replace(editor, path, fields, version=1).status, 200)
        self.assertEqual(pending()[draft]["warnings"], ["дата"])
        for reply in [editor.put(status, headers=EDIT, params={"version": 1}, data={"published": True}),
                      editor.patch(path, headers=EDIT, params={"version": 1}, data={"title": "SYN-LOST"})]:
            self.assertEqual(reply.status, 409)
            self.assertEqual(reply.headers["x-fttc-conflict"], "stale-version")
        self.assertEqual(self.replace(editor, path, EXTERNAL, version=2).status, 422)
        self.assertEqual(self.replace(editor, path, INTERNAL, version=2).status, 200)
        self.publish(editor, draft)
        self.publish(editor, draft)  # no state change, no spurious revision
        self.assertNotIn(draft, pending())
        visible = reader.get(path).json()
        self.assertEqual(visible["version"], 4)
        self.assertFalse(visible["can_edit"])
        for card in [visible, next(c for c in reader.get(API).json()["items"] if c["id"] == draft)]:
            self.assertFalse({"review", "edited_by", "actor_id", "state", "warnings", "blockers"} & card.keys())
        self.publish(editor, draft, False)
        self.assertEqual(reader.get(path).status, 404)
        self.assertEqual(editor.patch(path, headers=EDIT, params={"version": 5}, data={"title": "SYN-6"}).status, 200)
        saved = pending()[draft]
        self.assertEqual((saved["state"], saved["card_type"], saved["tracks"]),
                         ("withdrawn", "Курс", ["learning", "extra_1"]))
        with self.db.begin() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT version, action FROM hub.catalog_revisions WHERE card_id = :id ORDER BY version
            """), {"id": draft}).all(), [(1, "create"), (2, "edit"), (3, "edit"), (4, "publish"),
                                          (5, "withdraw"), (6, "edit")])
            # An older application can update a card between downgrade and re-upgrade.
            conn.execute(text("""
                UPDATE hub.catalog_cards SET version = version + 1, title = '  ', source_url = 'https://['
                WHERE id = :id
            """), {"id": draft})
        legacy = pending()[draft]
        self.assertEqual((legacy["state"], legacy["edited_by"]), ("unknown", None))
        self.assertEqual(legacy["blockers"], ["Укажите название", "Исправьте ссылку на источник (HTTP или HTTPS)"])
        self.assertEqual(editor.put(status, headers=EDIT, params={"version": 7}, data={"published": True}).status, 409)
        self.assertEqual(self.replace(editor, path, EXTERNAL, version=7).status, 200)
        self.assertEqual(pending()[draft]["state"], "unknown")

    def test_review_queue_edit_and_refresh(self):
        ctx = self.context("editor")
        page = ctx.new_page()
        page.goto("/catalogs/new")
        page.get_by_label("Название", exact=True).fill(EXTERNAL["title"])
        page.get_by_role("combobox", name="Каталог", exact=True).select_option("external")
        page.get_by_role("button", name="Сохранить черновик").click()
        expect(page.get_by_role("heading", name=EXTERNAL["title"])).to_be_visible()
        card_id = page.url.rsplit("/", 1)[1]
        self.created.add(card_id)
        expect(page.get_by_role("button", name="Опубликовать", exact=True)).to_be_disabled()
        expect(page.get_by_text("Добавьте ссылку на источник")).to_be_visible()
        other = self.create(ctx.request, INTERNAL)
        page.get_by_role("link", name="Очередь проверки").click()
        expect(page.get_by_role("link", name=INTERNAL["title"])).to_be_visible()
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.resource_type in ("document", "xhr") else None)
        # Both changes in a single turn must survive the router transition.
        page.locator(".review-filters select").evaluate_all("""([kind, state, readiness]) => {
            for (const [field, value] of [[kind, "external"], [readiness, "blocked"]]) {
                field.value = value;
                field.dispatchEvent(new Event("change", { bubbles: true }));
            }
        }""")
        expect(page.get_by_role("combobox", name="Каталог")).to_have_value("external")
        expect(page.get_by_role("combobox", name="Готовность")).to_have_value("blocked")
        expect(page.get_by_role("link", name=INTERNAL["title"])).to_have_count(0)
        link = page.get_by_role("link", name=EXTERNAL["title"])
        node = link.element_handle()
        self.assertEqual(requests, [])
        endpoint = BASE + API + "/review"
        held = []
        page.route(endpoint, lambda route: held.append(route), times=1)
        refresh = page.get_by_role("button", name="Обновить", exact=True)
        with page.expect_request(endpoint):
            refresh.click()
        expect(refresh).to_have_attribute("aria-busy", "true")
        refresh.dispatch_event("click")
        expect(link).to_be_visible()
        held[0].fulfill(status=503, json={"detail": "SYN-503"})
        expect(page.get_by_role("alert")).to_contain_text("SYN-503")
        expect(link).to_be_visible()
        page.get_by_role("button", name="Повторить запрос").click()
        expect(page.get_by_role("alert")).to_have_count(0)
        self.assertTrue(node.evaluate("node => node.isConnected"))
        self.assertEqual(requests, [endpoint, endpoint])
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.get_by_role("link", name="Исправить", exact=True).click()
        page.get_by_role("combobox", name="Тип", exact=True).select_option("Семинар")
        for name in ("Learning", "Дополнительный трек 1"):
            page.get_by_role("checkbox", name=name).check()
        page.get_by_label("Ссылка на источник").fill(EXTERNAL["source_url"])
        page.get_by_role("button", name="Сохранить изменения").click()
        expect(page.get_by_text("Можно публиковать", exact=True)).to_be_visible()
        page.get_by_role("button", name="Опубликовать", exact=True).click()
        page.get_by_role("button", name="Снять с публикации").click()
        expect(page.get_by_text("Снято с публикации", exact=True)).to_be_visible()
        page.get_by_role("link", name="Очередь проверки").click()
        expect(page.get_by_role("combobox", name="Готовность")).to_have_value("blocked")
        page.get_by_role("combobox", name="Готовность").select_option("ready")
        page.get_by_role("combobox", name="Статус").select_option("withdrawn")
        expect(link).to_be_visible()
        self.assertNotIn(f"{BASE}/catalogs/{card_id}", requests)
        self.assertNotIn(f"{BASE}{API}/{other}", requests)
        page.get_by_role("link", name="Исправить", exact=True).click()
        expect(page.get_by_role("combobox", name="Тип", exact=True)).to_have_value("Семинар")
        expect(page.get_by_role("checkbox", name="Learning")).to_be_checked()
        expect(page.get_by_role("checkbox", name="Дополнительный трек 1")).to_be_checked()

    def test_review_late_reply_after_revocation(self):
        ctx = self.context("editor")
        private = "SYN-UNPUBLISHED-38"
        self.create(ctx.request, INTERNAL | {"title": private})
        page = ctx.new_page()
        page.goto("/catalogs/review")
        expect(page.get_by_text(private)).to_be_visible()
        endpoint = BASE + API + "/review"
        held = []

        def hold(route):
            held.append((route, route.fetch()))
            page.evaluate("window.reviewHeld = true")

        page.route(endpoint, hold, times=1)
        with page.expect_request(endpoint):
            page.get_by_role("button", name="Обновить").click()
        page.wait_for_function("window.reviewHeld === true")
        route, response = held[0]
        self.assertIn(private, response.text())
        profile = ctx.request.get("/api/me").json()["id"]

        def restore():
            with self.db.begin() as conn:
                conn.execute(text("INSERT INTO hub.catalog_editors VALUES (:id) ON CONFLICT DO NOTHING"),
                             {"id": profile})
        self.addCleanup(restore)
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.catalog_editors WHERE profile_id = :id"), {"id": profile})
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.get_by_text("Очередь недоступна")).to_be_visible()
        route.fulfill(response=response)
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        expect(page.get_by_text(private)).to_have_count(0)
        expect(page.get_by_text("Очередь недоступна")).to_be_visible()

    def test_review_concurrent_edit_and_publication(self):
        ctx = self.context("editor")
        card = self.create(ctx.request, INTERNAL)
        cookie = ctx.cookies()[0]
        headers = EDIT | {"Content-Type": "application/json", "Cookie": f"{cookie['name']}={cookie['value']}"}

        def put(suffix, fields):
            request = Request(f"{BASE}{API}/{card}{suffix}?version=1", method="PUT", headers=headers,
                              data=json.dumps(fields).encode())
            try:
                with urlopen(request, timeout=20) as reply:
                    return reply.status
            except HTTPError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.db.begin() as lock, self.db.connect() as observer:
                lock.execute(text("LOCK TABLE hub.catalog_cards IN EXCLUSIVE MODE"))
                pid = lock.scalar(text("SELECT pg_backend_pid()"))
                first = pool.submit(put, "", EXTERNAL)
                second = pool.submit(put, "/publication", {"published": True})
                deadline = time.monotonic() + 10
                while observer.scalar(text("""
                    SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()
                        AND usename = 'fttc_app' AND :pid = ANY(pg_blocking_pids(pid))
                """), {"pid": pid}) < 2:
                    observer.commit()
                    if time.monotonic() >= deadline:
                        self.fail("Оба запроса должны одновременно ожидать разблокировки")
                    time.sleep(.03)
            self.assertCountEqual([first.result(), second.result()], [200, 409])
        result = ctx.request.get(f"{API}/{card}").json()
        self.assertEqual(result["version"], 2)
        self.assertIn((result["published"], result["title"]), [(True, INTERNAL["title"]), (False, EXTERNAL["title"])])
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("""
                SELECT count(*) FROM hub.catalog_revisions WHERE card_id = :id
            """), {"id": card}), 2)

    def test_review_slow_save_and_failed_reread(self):
        ctx = self.context("editor")
        card = self.create(ctx.request, INTERNAL | {"source_url": None})
        page = ctx.new_page()
        page.goto("/catalogs/review?state=obsolete")
        expect(page.get_by_role("combobox", name="Статус")).to_have_value("")
        page.get_by_role("link", name=INTERNAL["title"]).click()
        page.get_by_role("button", name="Редактировать").click()
        page.get_by_label("Ссылка на источник").fill(INTERNAL["source_url"])
        page.locator('[name="registration_until"]').fill("2030-03-12")
        endpoint = f"{BASE}{API}/{card}"
        held = []
        page.route(endpoint + "?version=1", lambda r: held.append(r), times=1)
        page.route(endpoint, lambda r: r.fulfill(status=503, json={"detail": "SYN-503"}), times=1)
        with page.expect_request(endpoint + "?version=1"):
            page.get_by_role("button", name="Сохранить изменения").click()
        expect(page.get_by_label("Название", exact=True)).to_be_disabled()
        expect(page.get_by_role("checkbox", name="Learning")).to_be_disabled()
        held[0].continue_()
        expect(page.get_by_role("alert")).to_contain_text("SYN-503")
        expect(page.locator('time[datetime="2030-03-12"]')).to_be_visible()
        expect(page.get_by_text("Добавьте ссылку на источник")).to_have_count(0)
        publish = page.get_by_role("button", name="Опубликовать", exact=True)
        expect(publish).to_be_disabled()
        page.get_by_role("button", name="Повторить запрос").click()
        expect(page.get_by_text("Можно публиковать", exact=True)).to_be_visible()
        publish.click()
        withdraw = page.get_by_role("button", name="Снять с публикации")
        expect(withdraw).to_be_enabled()
        page.route(endpoint, lambda r: r.fulfill(status=503, json={"detail": "SYN-503"}), times=1)
        withdraw.click()
        expect(page.get_by_role("alert")).to_contain_text("SYN-503")
        expect(page.get_by_text("Опубликовано", exact=True)).to_have_count(0)
        expect(publish).to_be_disabled()
        page.get_by_role("button", name="Повторить запрос").click()
        expect(page.get_by_text("Снято с публикации", exact=True)).to_be_visible()
        expect(publish).to_be_enabled()

        # An earlier withdrawal broadcast must not hide a newer publication
        # even if the subsequent authoritative read fails.
        publish.click()
        expect(withdraw).to_be_enabled()
        expect(page.get_by_text("Версия 5", exact=False)).to_be_visible()
        page.route(endpoint, lambda r: r.fulfill(status=503, json={"detail": "SYN-503"}), times=1)
        page.evaluate("""id => {
            const channel = new BroadcastChannel('fttc-catalog');
            channel.postMessage({id, update: 'withdrawn', version: 4});
            channel.close();
        }""", card)
        expect(page.get_by_role("alert")).to_contain_text("SYN-503")
        expect(withdraw).to_be_enabled()
        expect(page.get_by_text("Опубликовано", exact=True)).to_be_visible()
