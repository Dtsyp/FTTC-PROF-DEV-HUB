"""Run after npm --prefix frontend run build:preview."""
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


class PreviewTest(unittest.TestCase):
    def test_personal_year_comparison_offline(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        page.get_by_role("link", name="Открыть ИПР").click()
        page.get_by_role("link", name="Сравнить годы").click()
        expect(page.locator(".year-goals p")).to_have_text([
            "Разработать практикум по академическому письму", "Научить студентов уверенно выступать на английском",
        ])
        tracks = page.locator(".year-track")
        expect(tracks.first.locator(".year-delta")).to_have_text(["+3", "+2", "+1"])
        expect(tracks.last.locator(".year-delta")).to_have_text(["+1", "-1", "+2"])
        tracks.last.get_by_role("button", name="Методика, Без результата").click()
        expect(tracks.last.locator("li")).to_have_count(2)
        for width in (320, 390, 768, 1360):
            page.set_viewport_size({"width": width, "height": 840})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            if width <= 390:
                years = page.locator(".year-controls option:checked").all_text_contents()
                for row in page.locator(".year-row:not(.year-heading)").all():
                    self.assertEqual(row.locator("div > small:visible").all_text_contents(), years)
        page.get_by_role("button", name="Руководитель", exact=True).click()
        expect(page.locator(".year-track")).to_have_count(0)
        expect(page.locator(".staff-row")).to_have_count(4)

    def test_track_columns_in_plan_and_comparison(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        page.get_by_role("link", name="Открыть ИПР").click()
        for table in (".plan-table", ".meeting-table"):
            if table == ".meeting-table":
                page.get_by_role("button", name="Руководитель", exact=True).click()
                page.get_by_role("link", name="План и факт").first.click()
            expect(page.locator(table)).to_be_visible()
            summaries = page.locator(".track-summary summary")
            summaries.first.click()
            expect(page.locator(".track-summary li").first).to_be_visible()
            page.evaluate("document.fonts.ready")
            for width in (320, 390, 768, 851, 1001, 1360):
                with self.subTest(table=table, width=width):
                    page.set_viewport_size({"width": width, "height": 900})
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    for summary in summaries.all():
                        tops = summary.locator("strong").evaluate_all(
                            "counts => counts.map(n => n.getBoundingClientRect().top)"
                        )
                        self.assertEqual(len(tops), 3)
                        self.assertLessEqual(max(tops) - min(tops), 1)
                    rows = page.locator(f".track-summary details[open] li, {table} tbody tr")
                    if width > 850:
                        rows = rows.or_(summaries).or_(page.locator(f"{table} thead tr"))
                    starts = rows.evaluate_all("""rows => rows.map(row =>
                        [...row.children].slice(0, 4).map(cell =>
                            cell.getBoundingClientRect().left + parseFloat(getComputedStyle(cell).paddingLeft)
                        ))""")
                    for column in zip(*starts, strict=True):
                        self.assertLessEqual(max(column) - min(column), 1)

    def test_standalone_roles_and_mobile_drawer(self):
        runtime = self.enterContext(sync_playwright())
        browser = runtime.chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 390, "height": 620}, offline=True)
        requests = []
        page.on("request", lambda req: requests.append(req.url) if req.url.startswith("http") else None)
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        expect(page.locator(".progress")).to_contain_text("3 из 6")
        page.get_by_role("link", name="Открыть ИПР").click()
        tracks = page.locator(".track-summary summary")
        expect(tracks).to_have_count(2)
        expect(tracks.first).to_contain_text("Вручную 0 · Самоотметки 2")
        expect(tracks.last).to_contain_text("Вручную 1 · Самоотметки 0")
        page.get_by_role("button", name="Добавить описание").last.click()
        page.get_by_role("textbox", name="Описание", exact=True).fill("SYN-DESC\n" + "я" * 180)
        page.get_by_role("button", name="Сохранить описание").click()
        expect(page.locator(".activity-description")).to_contain_text("SYN-DESC")
        page.get_by_role("button", name="Отметить результат").last.click()
        field = page.get_by_label("Результат", exact=True)
        expect(field).to_be_in_viewport()
        field.fill("SYN-PREVIEW")
        page.get_by_role("button", name="Сохранить результат").click()
        expect(page.locator(".plan-count")).to_contain_text("4 из 6")
        page.get_by_role("button", name="Руководитель", exact=True).click()
        expect(page.locator(".staff-row")).to_have_count(4)
        page.get_by_role("link", name="План и факт").first.click()
        expect(tracks.last).to_contain_text("Вручную 2 · Самоотметки 0")
        tracks.last.click()
        expect(page.locator(".track-summary details[open]")).to_contain_text("SYN-PREVIEW")
        expect(page.locator(".meeting-table")).to_contain_text("SYN-PREVIEW")
        expect(page.locator(".meeting-table")).to_contain_text("SYN-DESC")
        page.get_by_role("button", name="Показать полностью").click()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.get_by_role("link", name="История встреч").click()
        expect(page.locator(".meeting-history")).to_be_visible()
        page.get_by_role("button", name="Преподаватель", exact=True).click()
        expect(page.locator(".progress")).to_contain_text("4 из 6")
        expect(page.locator(".meeting-history")).to_have_count(0)
        page.reload()
        expect(page.locator(".progress")).to_contain_text("3 из 6")
        self.assertEqual(requests, [])

    def test_offline_replanning(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        requests = []
        page.on("request", lambda req: requests.append(req.url) if req.url.startswith("http") else None)
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        expect(page.locator(".progress")).to_contain_text("3 из 6")
        page.get_by_role("link", name="Моё участие").click()
        page.get_by_role("link", name="Обратная связь на занятиях по английскому").click()
        page.get_by_role("button", name="Отменить план").click()
        page.get_by_role("button", name="Запланировать снова").click()
        page.get_by_label("Годовой ИПР", exact=True).select_option(index=1)
        page.get_by_label("Трек", exact=True).select_option("learning")
        page.get_by_label("Срок в ИПР", exact=True).fill("2027-01-20")
        page.get_by_role("button", name="Запланировать", exact=True).click()
        expect(page.locator(".participation-history")).to_contain_text("Запланировано повторно")
        expect(page.locator(".participation-history li")).to_have_count(3)
        self.assertEqual(requests, [])

    def test_catalog_discovery_offline(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        requests = []
        page.on("request", lambda req: requests.append(req.url) if req.url.startswith("http") else None)
        page.clock.set_fixed_time("2026-12-15T12:00:00Z")
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        page.get_by_role("link", name="Возможности", exact=True).click()
        page.get_by_label("Поиск по карточкам").fill("письмо английском")
        page.get_by_label("С даты", exact=True).fill("2027-01-18")
        rows = page.locator(".catalog-result")
        expect(rows).to_have_count(2)
        rows.first.get_by_role("link").click()
        expect(page.locator("dd").get_by_text("Learning", exact=True)).to_be_visible()
        page.go_back()
        expect(rows).to_have_count(2)
        expect(page.get_by_label("С даты", exact=True)).to_have_value("2027-01-18")
        search = page.get_by_label("Поиск по карточкам")
        expect(search).to_have_value("письмо английском")
        search.fill("SYN-SEARCH-A")
        expect(page.locator(".empty")).to_be_visible()
        self.assertNotIn("SYN-SEARCH-A", page.url)
        page.get_by_role("button", name="Руководитель", exact=True).click()
        expect(page.locator(".staff-row")).to_have_count(4)
        page.go_back()
        expect(search).to_have_value("")
        self.assertEqual(requests, [])

    def test_offline_bilingual_search_uses_shared_dictionary(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        page.goto(Path('frontend/dist/FTTC-Cabinet.html').resolve().as_uri())
        page.get_by_role('link',name='Возможности',exact=True).click()
        search = page.get_by_label('Поиск по карточкам')
        rows = page.locator('.catalog-result h2 a')
        search.fill('курс')
        expect(rows).to_have_count(3)
        russian = rows.all_text_contents()
        search.fill('course')
        expect(rows).to_have_text(russian)
        search.fill('conference')
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text('Конференция')
        search.fill('webinar')
        expect(rows).to_have_count(2)
        search.fill('webinar несуществующийтермин')
        expect(rows).to_have_count(0)

    def test_offline_favorite_and_calendar(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.url.startswith("http") else None)
        page.clock.set_fixed_time("2026-12-15T12:00:00Z")
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        page.get_by_role("link", name="Возможности", exact=True).click()
        page.locator(".catalog-result").first.get_by_role("button").click()
        page.get_by_role("button", name="Избранное", exact=True).click()
        expect(page.locator(".catalog-result")).to_have_count(1)
        page.get_by_role("link", name="Календарь", exact=True).click()
        page.get_by_role("link", name="Обратная связь на занятиях по английскому").click()
        page.get_by_role("button", name="Отменить план").click()
        expect(page.get_by_text("План отменён", exact=True)).to_be_visible()
        page.go_back()
        expect(page.locator(".calendar-lists")).to_be_visible()
        expect(page.locator(".agenda")).not_to_contain_text("Обратная связь на занятиях по английскому")
        self.assertEqual(requests, [])

    def test_manual_portfolio_offline(self):
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True)
        requests = []
        page.on("request", lambda req: requests.append(req.url) if req.url.startswith("http") else None)
        page.goto(Path("frontend/dist/FTTC-Cabinet.html").resolve().as_uri())
        page.get_by_role("link", name="Портфолио", exact=True).click()
        page.get_by_text("Добавить достижение").click()
        page.locator('[name="kind"]').select_option("mentoring")
        page.locator('[name="track"]').select_option("learning")
        for name, value in (("title", "SYN-MENTOR"), ("role", "Куратор"),
                            ("starts_on", "2026-03-14"), ("organization", "Кафедра")):
            page.locator(f'[name="{name}"]').fill(value)
        page.get_by_text("Сохранить достижение").click()
        page.get_by_text("Редактировать", exact=True).click()
        page.locator('[name="role"]').fill("Наставник")
        page.get_by_text("Сохранить изменения").click()
        expect(page.get_by_text("Версия 2")).to_be_visible()
        page.get_by_text("К портфолио").click()
        expect(page.locator(".personal-entries")).to_contain_text("Наставник")
        page.get_by_role("button", name="Руководитель", exact=True).click()
        expect(page.get_by_text("SYN-MENTOR")).to_have_count(0)
        self.assertEqual(requests, [])
