import unittest

from playwright.sync_api import expect, sync_playwright

BASE_URL = "http://127.0.0.1:8000"
HEALTH_URL = f"{BASE_URL}/api/health"


class StartPageTest(unittest.TestCase):
    def setUp(self):
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.status = self.page.get_by_role("status")
        self.retry = self.page.get_by_role("button", name="Проверить ещё раз")

    def test_live_response_disconnect_and_recovery(self):
        self.page.clock.install()
        with self.page.expect_response(HEALTH_URL) as check:
            self.page.goto(BASE_URL)
        response = check.value
        self.assertEqual(response.request.method, "GET")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        expect(self.status).to_contain_text("FastAPI доступен")
        expect(self.status).to_contain_text('HTTP 200 · {"status":"ok"}')

        self.page.route(HEALTH_URL, lambda route: route.abort("connectionrefused"))
        self.page.clock.fast_forward(10_000)
        expect(self.status).to_have_text("Нет ответа от FastAPI")

        self.page.unroute(HEALTH_URL)
        self.retry.click()
        expect(self.status).to_contain_text("FastAPI доступен")

    def test_invalid_responses_do_not_show_success(self):
        for status, body, message in (
            (503, '{"status":"ok"}', "Ошибка ответа API"),
            (200, '{"status":"error"}', "Неожиданный ответ API"),
            (200, "invalid JSON", "Некорректный JSON в ответе API"),
        ):
            with self.subTest(status=status, body=body):
                self.page.route(
                    HEALTH_URL,
                    lambda route: route.fulfill(status=status, content_type="application/json", body=body),
                )
                self.page.goto(BASE_URL)
                expect(self.status).to_contain_text(message)
                expect(self.status).not_to_contain_text("FastAPI доступен")
                self.page.unroute(HEALTH_URL)


if __name__ == "__main__":
    unittest.main()
