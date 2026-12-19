"""Run after npm --prefix frontend run build:preview."""
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


class PreviewTest(unittest.TestCase):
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
