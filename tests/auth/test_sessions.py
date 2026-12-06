import hashlib
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url

LOCAL = "http://127.0.0.1:18029"
PILOT = "http://127.0.0.1:18030"
HEADERS = {"X-FTTC-Action": "session"}
LOGIN = "/api/auth/local-login"


def seed():
    subprocess.run([sys.executable, "-m", "app.seed", "local-login.example.toml"], check=True)


@contextmanager
def server(config: str, url: str):
    # Exercise the distributed configurations and their normal CLI entry point.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "server.toml"
        path.write_text(Path(config).read_text().replace("port = 8000", f"port = {urlsplit(url).port}"))
        process = subprocess.Popen([sys.executable, "-m", "app", str(path)])
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError(f"Кабинет завершился при запуске {config}")
                try:
                    with urlopen(url + "/api/health", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise RuntimeError(f"Кабинет не запустился с {config}")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


class SessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Для этого теста требуется отдельная база fttc_test")
        seed()
        cls.enterClassContext(server("local-login.example.toml", LOCAL))
        cls.enterClassContext(server("local.example.toml", PILOT))
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def context(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        return context

    def login(self, context, account):
        response = context.request.post(LOCAL + LOGIN, headers=HEADERS, data={"account": account})
        self.assertEqual(response.status, 204)

    def test_two_browsers_logout_and_replay(self):
        teacher, supervisor = self.context(), self.context()
        self.assertEqual(teacher.request.get(LOCAL + "/api/me").status, 401)
        pages = [teacher.new_page(), supervisor.new_page()]
        for page, button, marker in (
            (pages[0], "Войти как преподаватель", "SYN-PROFILE-A"),
            (pages[1], "Войти как руководитель", "SYN-PROFILE-SUP-A"),
        ):
            page.goto(LOCAL)
            with page.expect_response(lambda res: res.url == LOCAL + "/api/me" and res.status == 200) as me:
                page.get_by_role("button", name=button).click()
            self.assertIn(marker, me.value.json()["display_name"])
            expect(page.locator("#profile-name")).to_contain_text(marker)
        first = teacher.request.get(LOCAL + "/api/me").json()
        second = supervisor.request.get(LOCAL + "/api/me").json()
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(first["roles"], ["teacher"])
        self.assertCountEqual(second["roles"], ["teacher", "supervisor"])
        self.assertNotIn("SYN-PROFILE-SUP-A", pages[0].locator("body").inner_text())
        self.assertNotIn("SYN-PROFILE-A", pages[1].locator("body").inner_text())
        forged = teacher.request.get(LOCAL + "/api/me", params={"id": second["id"], "role": "supervisor"},
                                     headers={"X-User-Id": second["id"], "X-Role": "supervisor"})
        self.assertEqual(forged.json(), first)
        self.assertEqual(forged.headers["cache-control"], "no-store")

        replay = self.context()
        replay.add_cookies(teacher.cookies())
        self.assertEqual(replay.request.get(LOCAL + "/api/me").status, 200)
        pages[0].get_by_role("button", name="Выйти").click()
        expect(pages[0].get_by_role("button", name="Войти как преподаватель")).to_be_visible()
        self.assertEqual(teacher.request.get(LOCAL + "/api/me").status, 401)
        self.assertEqual(replay.request.get(LOCAL + "/api/me").status, 401)
        pages[1].reload()
        expect(pages[1].locator("#profile-name")).to_contain_text("SYN-PROFILE-SUP-A")
        self.assertEqual(supervisor.request.get(LOCAL + "/api/me").json(), second)

    def test_logout_timeout_allows_retry(self):
        user = self.context()
        self.login(user, "teacher-a")
        page = user.new_page()
        page.goto(LOCAL)
        logout = page.get_by_role("button", name="Выйти")
        # Hold the request until the page aborts it. The server still has the session.
        pending = []
        page.route("**/api/auth/logout", lambda route: pending.append(route))
        logout.click()
        expect(page.locator("#profile-message")).to_contain_text("Сервер не подтвердил выход", timeout=10_000)
        expect(logout).to_be_enabled()
        self.assertEqual(user.request.get(LOCAL + "/api/me").status, 200)
        pending.pop().abort()
        page.unroute("**/api/auth/logout")
        logout.click()
        expect(page.get_by_role("button", name="Войти как преподаватель")).to_be_visible()
        self.assertEqual(user.request.get(LOCAL + "/api/me").status, 401)

    def test_pilot_refuses_local_login_and_existing_session(self):
        user = self.context()
        self.login(user, "teacher-a")
        self.assertEqual(user.request.get(LOCAL + "/api/me").status, 200)
        # Cookies are scoped to hosts, not ports. This request sends the live local cookie.
        self.assertTrue(user.cookies(PILOT + "/api/me"))
        self.assertEqual(user.request.get(PILOT + "/api/me").status, 401)
        with self.db.connect() as conn:
            count = conn.scalar(text("SELECT count(*) FROM hub.sessions"))
        response = user.request.post(PILOT + LOGIN, headers=HEADERS, data={"account": "teacher-a"})
        self.assertIn(response.status, (404, 405))
        self.assertFalse("set-cookie" in response.headers)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.sessions")), count)
        page = user.new_page()
        page.goto(PILOT)
        expect(page.locator("#profile-message")).to_contain_text("Вход в пилот пока не подключён")
        expect(page.locator("#local-login")).to_be_hidden()

    def test_rotation_expiry_and_request_checks(self):
        user = self.context()
        for headers, status in [({}, 403), (HEADERS | {"Origin": "https://example.invalid"}, 403),
                                (HEADERS | {"Host": "example.invalid"}, 400)]:
            denied = user.request.post(LOCAL + LOGIN, headers=headers, data={"account": "teacher-a"})
            self.assertEqual(denied.status, status)
            self.assertFalse("set-cookie" in denied.headers)
        self.assertEqual(user.request.post(LOCAL + LOGIN, headers=HEADERS,
                                          data={"account": "teacher-a", "role": "admin"}).status, 422)
        self.login(user, "teacher-a")
        old = self.context()
        old.add_cookies(user.cookies())
        self.login(user, "supervisor-a")
        self.assertEqual(old.request.get(LOCAL + "/api/me").status, 401)
        cookie, = user.cookies()
        self.assertTrue(cookie["httpOnly"])
        self.assertEqual(cookie["sameSite"], "Strict")
        self.assertEqual(user.request.post(LOCAL + "/api/auth/logout").status, 403)
        self.assertEqual(user.request.get(LOCAL + "/api/me").status, 200)
        with self.db.begin() as conn:
            # The stored lookup key is a digest. No test output includes either credential.
            changed = conn.execute(text("""
                UPDATE hub.sessions SET expires_at = now() WHERE token_hash = :digest
            """), {"digest": hashlib.sha256(cookie["value"].encode("ascii")).digest()})
            self.assertEqual(changed.rowcount, 1)
        self.assertEqual(user.request.get(LOCAL + "/api/me").status, 401)

    def test_seed_preserves_id_and_deactivation(self):
        user = self.context()
        self.login(user, "teacher-a")
        profile = user.request.get(LOCAL + "/api/me").json()
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.profiles SET active = false WHERE id = :id"), {"id": profile["id"]})
        try:
            seed()
            self.assertEqual(user.request.get(LOCAL + "/api/me").status, 401)
            self.assertEqual(user.request.post(LOCAL + LOGIN, headers=HEADERS,
                                              data={"account": "teacher-a"}).status, 403)
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET active = true WHERE id = :id"), {"id": profile["id"]})
        self.login(user, "teacher-a")
        self.assertEqual(user.request.get(LOCAL + "/api/me").json(), profile)
