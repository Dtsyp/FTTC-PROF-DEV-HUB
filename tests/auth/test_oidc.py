import subprocess
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text

from app.database import database_url
from app.oidc import ATTEMPT, ATTEMPT_PATH
from tests.http_server import server

OIDC = "http://127.0.0.1:18031"
LOCAL = "http://127.0.0.1:18032"
ISSUER = "http://127.0.0.1:58080/realms/fttc"
# Fixed user ids from dev/keycloak/fttc-realm.json are the OIDC "sub" values.
TEACHER = ("teacher-oidc", "local-teacher-example", "00000099-0000-4000-8000-00000000000a")
OUTSIDER = ("outsider-oidc", "local-outsider-example", "00000099-0000-4000-8000-00000000000b")
SESSION = {"X-FTTC-Action": "session"}


class OidcLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Для этого теста требуется отдельная база fttc_test")
            # Until invitations exist (ADR-0006), an admitted participant is a pre-created profile.
            conn.execute(text("""
                INSERT INTO hub.profiles (provider, subject, display_name, roles)
                VALUES (:issuer, :subject, 'Преподаватель · SYN-OIDC-A', '{teacher}')
                ON CONFLICT (provider, subject) DO UPDATE SET active = true
            """), {"issuer": ISSUER, "subject": TEACHER[2]})
        subprocess.run([sys.executable, "-m", "app.seed", "local-login.example.toml"], check=True)
        cls.enterClassContext(server("oidc.example.toml", OIDC))
        cls.enterClassContext(server("local-login.example.toml", LOCAL))
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def context(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        return context

    def sign_in(self, page, account):
        username, password, _ = account
        page.goto(OIDC)
        page.get_by_role("button", name="Войти через ITMO ID").click()
        page.wait_for_url(lambda url: url.startswith(ISSUER) or url.startswith(OIDC + "/"))
        if page.url.startswith(ISSUER):
            page.fill("#username", username)
            page.fill("#password", password)
            page.click("#kc-login")
        page.wait_for_url(OIDC + "/**")

    def sessions(self):
        with self.db.connect() as conn:
            return conn.scalar(text("SELECT count(*) FROM hub.sessions"))

    def test_admitted_teacher_signs_in_again_and_out(self):
        user = self.context()
        page = user.new_page()
        self.sign_in(page, TEACHER)
        expect(page.locator("#profile-name")).to_contain_text("SYN-OIDC-A")
        profile = user.request.get(OIDC + "/api/me").json()
        self.assertEqual(profile["roles"], ["teacher"])
        session, = [c for c in user.cookies() if c["path"] == "/api"]
        self.assertTrue(session["httpOnly"])
        self.assertEqual(session["sameSite"], "Strict")
        self.assertFalse([c for c in user.cookies() if c["name"] == ATTEMPT])

        page.get_by_role("button", name="Выйти").click()
        expect(page.get_by_role("button", name="Войти через ITMO ID")).to_be_visible()
        self.assertEqual(user.request.get(OIDC + "/api/me").status, 401)
        # The provider session is still open, so the second sign-in skips the form.
        self.sign_in(page, TEACHER)
        self.assertEqual(user.request.get(OIDC + "/api/me").json(), profile)

    def test_participant_without_profile_is_denied(self):
        before = self.sessions()
        page = self.context().new_page()
        self.sign_in(page, OUTSIDER)
        expect(page.locator("#profile-message")).to_contain_text("Доступ к пилоту не выдан")
        self.assertNotIn("login=", page.url)
        self.assertEqual(page.request.get(OIDC + "/api/me").status, 401)
        self.assertEqual(self.sessions(), before)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.profiles WHERE subject = :s"),
                                         {"s": OUTSIDER[2]}), 0)

    def test_forged_or_replayed_callback_is_rejected(self):
        user = self.context()
        callback = OIDC + ATTEMPT_PATH + "/callback"
        before = self.sessions()
        for params, cookie in [
            ({"code": "x", "state": "x"}, None),                       # no attempt cookie
            ({"code": "x", "state": "forged"}, "attempt-value"),        # state not derived from cookie
        ]:
            user.clear_cookies()
            if cookie:
                user.add_cookies([{"name": ATTEMPT, "value": cookie, "url": OIDC + ATTEMPT_PATH}])
            response = user.request.get(callback, params=params, max_redirects=0)
            self.assertEqual(response.status, 303)
            self.assertEqual(response.headers["location"], "/?login=failed")

        # A real attempt with a code the provider never issued fails at the token exchange.
        user.clear_cookies()
        start = user.request.get(OIDC + ATTEMPT_PATH + "/login", max_redirects=0)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        response = user.request.get(callback, params={"code": "bogus", "state": query["state"][0]},
                                    max_redirects=0)
        self.assertEqual(response.headers["location"], "/?login=failed")
        self.assertEqual(self.sessions(), before)

    def test_sessions_do_not_cross_login_modes(self):
        user = self.context()
        self.assertEqual(user.request.post(LOCAL + "/api/auth/local-login", headers=SESSION,
                                           data={"account": "teacher-a"}).status, 204)
        # Cookies are scoped to hosts, not ports: the OIDC server receives the synthetic session.
        self.assertTrue(user.cookies(OIDC + "/api/me"))
        self.assertEqual(user.request.get(OIDC + "/api/me").status, 401)
        self.assertEqual(user.request.get(OIDC + "/api/plans").status, 401)
        refused = user.request.post(OIDC + "/api/auth/local-login", headers=SESSION, data={"account": "teacher-a"})
        self.assertIn(refused.status, (404, 405))

        page = user.new_page()
        self.sign_in(page, TEACHER)
        self.assertEqual(user.request.get(LOCAL + "/api/me").status, 401)

    def test_deactivation_closes_open_session(self):
        user = self.context()
        self.sign_in(user.new_page(), TEACHER)
        self.assertEqual(user.request.get(OIDC + "/api/me").status, 200)
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.profiles SET active = false WHERE provider = :i AND subject = :s"),
                         {"i": ISSUER, "s": TEACHER[2]})
        try:
            self.assertEqual(user.request.get(OIDC + "/api/me").status, 401)
            page = self.context().new_page()
            self.sign_in(page, TEACHER)
            expect(page.locator("#profile-message")).to_contain_text("Доступ к пилоту не выдан")
        finally:
            with self.db.begin() as conn:
                conn.execute(text("UPDATE hub.profiles SET active = true WHERE provider = :i AND subject = :s"),
                             {"i": ISSUER, "s": TEACHER[2]})
