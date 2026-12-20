"""Exercise the public demo boundary against a disposable local PostgreSQL 17."""
import base64
from contextlib import closing, contextmanager
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from dotenv import dotenv_values
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text
import uvicorn

from app.database import database_url, demo_database_url
from app.demo import application
from app.demo_seed import initialize


HOST = "127.0.0.1"
ORIGIN = "https://" + HOST


class DemoGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_url = database_url("fttc_app")
        if (test_url.host, test_url.database) != ("127.0.0.1", "fttc_test"):
            raise RuntimeError("Start the disposable local fttc_test cluster first")
        settings = dotenv_values(".env", interpolate=False) | dict(os.environ)
        admin_url = test_url.set(username="postgres", password=settings["FTTC_ADMIN_PASSWORD"])
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        cls.addClassCleanup(admin.dispose)

        def drop_test_database():
            with admin.connect() as conn:
                conn.exec_driver_sql("DROP DATABASE fttc_demo")

        with admin.connect() as conn:
            # A pre-existing demo DB makes CREATE fail before cleanup is registered.
            conn.exec_driver_sql("CREATE DATABASE fttc_demo OWNER fttc_migrator")
        cls.addClassCleanup(drop_test_database)
        with admin.connect() as conn:
            conn.exec_driver_sql("REVOKE ALL ON DATABASE fttc_demo FROM PUBLIC")
            conn.exec_driver_sql("GRANT CONNECT ON DATABASE fttc_demo TO fttc_app")
        cls.app_url = test_url.set(database="fttc_demo")

        def upgrade(target):
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", target], check=True,
                           env=os.environ | {"FTTC_DB_NAME": "fttc_demo"})

        upgrade("0008_pilot_meetings")
        cls.migrator = create_engine(database_url("fttc_migrator").set(database="fttc_demo"))
        cls.addClassCleanup(cls.migrator.dispose)
        with cls.migrator.begin() as conn:
            if not initialize(conn):
                raise RuntimeError("Expected an empty test database")

            cls.original = conn.execute(text("""
                INSERT INTO hub.meetings (employee_id, plan_id, author_id, meeting_date,
                                          agreements, staff_comment, request_id)
                SELECT owner_id, id, supervisor_id, '2026-05-15', 'До выпуска', 'Личное', gen_random_uuid()
                FROM hub.plans JOIN hub.supervision ON employee_id = owner_id
                RETURNING id, author_id
            """)).one()
        upgrade("head")

        cls.password = secrets.token_urlsafe(32)
        temporary = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.cert, cls.key = temporary / "cert.pem", temporary / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST},IP:127.0.0.1",
                        "-keyout", str(cls.key), "-out", str(cls.cert)], check=True, stderr=subprocess.DEVNULL)
        cls.tls = ssl.create_default_context(cafile=str(cls.cert))

    @contextmanager
    def serve(self, commit):
        env = {"FTTC_DEMO_PASSWORD": self.password, "RENDER_GIT_COMMIT": commit, "RENDER_EXTERNAL_HOSTNAME": HOST}
        # Local Compose has no PostgreSQL TLS endpoint. Keep its DB transport confined to this test.
        with patch.dict(os.environ, env), patch("app.demo.demo_database_url", return_value=self.app_url):
            app = application()
        with closing(socket.socket()) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            self.port = listener.getsockname()[1]
            runner = uvicorn.Server(uvicorn.Config(app, ssl_certfile=self.cert, ssl_keyfile=self.key,
                                                    log_level="error", access_log=False, proxy_headers=False))
            thread = threading.Thread(target=runner.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not runner.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Demo failed to start")
                    time.sleep(0.03)
                yield
            finally:
                runner.should_exit = True
                thread.join(10)
                self.assertFalse(thread.is_alive())

    def request(self, path, *, password=None, method="GET", headers=None, body=None):
        headers = {"Host": HOST} | (headers or {})
        if password is not None:
            token = base64.b64encode(f"demo:{password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        with closing(HTTPSConnection("127.0.0.1", self.port, context=self.tls, timeout=5)) as client:
            client.request(method, path, headers=headers, body=body)
            response = client.getresponse()
            return response.status, response.headers, response.read()

    def test_all_routes_require_password_and_trusted_origin(self):
        with self.serve("a" * 40):
            self.assertEqual(self.request("/healthz")[0], 200)
            direct = str(uuid4())
            for path in ("/", "/api/notifications", "/openapi.json", "/api/me", "/api/demo/version",
                         "/meetings/" + direct, "/api/meetings/" + direct):
                for password in (None, "incorrect"):
                    with self.subTest(path=path, has_password=password is not None):
                        status, headers, body = self.request(path, password=password)
                        self.assertEqual(status, 401)
                        self.assertNotIn("WWW-Authenticate", headers)
                        self.assertIn("no-store", headers["Cache-Control"])
                        self.assertFalse(body)
            self.assertEqual(self.request("/", password=self.password, headers={"Host": "other.example.test"})[0], 400)
            self.assertEqual(self.request("/api/me", password=self.password)[0], 401)
            for path in ("/", "/plans", "/team", "/calendar", "/catalogs/review",
                         "/meetings/" + direct, "/notifications/" + direct):
                with self.subTest(page=path):
                    status, headers, body = self.request(path, headers={"Accept": "text/html"})
                    self.assertEqual(status, 401)
                    self.assertIn("Вход в кабинет".encode(), body)
                    self.assertNotIn("WWW-Authenticate", headers)
            status, _, shell = self.request("/login")
            self.assertEqual(status, 200)
            self.assertIn(b"/demo-assets/assets/", shell)
            self.assertNotIn(b"/catalogs/assets/", shell)
            private_bundle = next(Path("app/static/catalogs/assets").glob("index-*.js")).name
            self.assertEqual(self.request("/catalogs/assets/" + private_bundle)[0], 401)
            self.assertEqual(self.request("/demo-assets/assets/" + private_bundle)[0], 404)
            self.assertEqual(self.request("/demo-assets/assets/../login.html")[0], 404)
            form = {"account": "teacher-a", "password": self.password}
            headers = {"Content-Type": "application/json", "X-FTTC-Action": "session"}
            for origin in (None, "null", "https://other.example.test"):
                supplied = headers | ({"Origin": origin} if origin else {})
                self.assertEqual(self.request("/api/demo/login", method="POST", headers=supplied, body=json.dumps(form))[0], 403)
            headers["Origin"] = ORIGIN
            invalid = {"password": self.password, "unexpected": True}
            status, _, response = self.request("/api/demo/login", method="POST", headers=headers, body=json.dumps(invalid))
            self.assertEqual(status, 422)
            self.assertNotIn(self.password.encode(), response)
            for changes, wanted in (({"password": "wrong"}, 401), ({"password": chr(0xD800)}, 401), ({"account": "unknown"}, 422),
                                    ({"password": "a" * 4097}, 413)):
                status, failed_headers, failed_body = self.request("/api/demo/login", method="POST", headers=headers,
                                                                  body=json.dumps(form | changes))
                self.assertNotIn(self.password.encode(), failed_body)
                self.assertEqual(status, wanted)
                self.assertNotIn("Set-Cookie", failed_headers)
                self.assertNotIn("WWW-Authenticate", failed_headers)
            self.assertEqual(self.request("/api/demo/login", method="POST", headers={"Origin": ORIGIN},
                                          body=json.dumps(form))[0], 403)
            status, success, _ = self.request("/api/demo/login", method="POST", headers=headers, body=json.dumps(form))
            self.assertEqual(status, 204)
            cookie = success["Set-Cookie"]
            for assertion in ("__Host-fttc_demo_session=", "Secure", "HttpOnly", "Path=/", "SameSite=strict"):
                self.assertIn(assertion, cookie)
            authenticated = {"Cookie": cookie.split(";")[0]}
            current = self.request("/api/me", headers=authenticated)
            self.assertEqual(current[0], 200)
            self.assertEqual(json.loads(self.request("/api/auth/options", headers=authenticated)[2]), {"local_login": False})
            switch = authenticated | {"Origin": ORIGIN, "X-FTTC-Action": "session", "Content-Type": "application/json"}
            status, denied_headers, _ = self.request("/api/auth/local-login", method="POST", headers=switch,
                                                      body=json.dumps({"account": "supervisor-a"}))
            self.assertIn(status, (404, 405))
            self.assertNotIn("Set-Cookie", denied_headers)
            self.assertEqual(self.request("/api/me", headers=authenticated)[2], current[2])
            for origin in ({}, {"Origin": "https://other.example.test"}):
                invalid = authenticated | {"X-FTTC-Action": "session"} | origin
                self.assertEqual(self.request("/api/auth/logout", method="POST", headers=invalid)[0], 403)
                self.assertEqual(self.request("/api/me", headers=authenticated)[0], 200)
            logout = authenticated | {"Origin": ORIGIN, "X-FTTC-Action": "session"}
            self.assertEqual(self.request("/api/auth/logout", method="POST", headers=logout)[0], 204)
            self.assertEqual(self.request("/api/me", headers=authenticated)[0], 401)
            self.assertEqual(self.request("/api/notifications", headers=authenticated)[0], 401)
            self.assertEqual(self.request("/api/auth/local-login", method="POST", headers=logout)[0], 401)

    def sign_in(self, page, account):
        labels = {"teacher-a": "Преподаватель А", "supervisor-a": "Руководитель А"}
        page.get_by_role("combobox", name="Профиль").click()
        page.get_by_role("option", name=labels[account], exact=True).click()
        page.get_by_label("Демопароль", exact=True).fill(self.password)
        page.get_by_role("button", name="Войти в кабинет").click()

    @contextmanager
    def browser(self, playwright):
        # The URL, Host, Origin and Secure cookie all use standard HTTPS port 443.
        browser = playwright.chromium.launch(args=["--no-proxy-server",
            f"--testing-fixed-https-port={self.port}"])
        try:
            context = browser.new_context(base_url=ORIGIN, ignore_https_errors=True)
            yield context.new_page()
        finally:
            browser.close()

    def test_login_in_another_tab_changes_the_open_profile(self):
        with self.serve("d" * 40), sync_playwright() as playwright, self.browser(playwright) as first:
            second = first.context.new_page()
            first.goto("/")
            second.goto("/login")
            # Both tabs reload the cabinet and request the new profile over HTTPS.
            self.sign_in(first, "teacher-a")
            expect(first.locator("#profile-name")).to_contain_text("SYN-PROFILE-A", timeout=15_000)
            self.sign_in(second, "supervisor-a")
            expect(second.locator("#profile-name")).to_contain_text("SYN-PROFILE-SUP-A", timeout=15_000)
            expect(first.locator("#profile-name")).to_contain_text("SYN-PROFILE-SUP-A", timeout=15_000)

    def test_meeting_survives_release_and_reseed(self):
        agreed = "Сверить программу практикума."
        private = "Обсудить наблюдения руководителя."
        with sync_playwright() as playwright:
            with self.serve("b" * 40), self.browser(playwright) as page:
                page.goto("/")
                self.sign_in(page, "supervisor-a")
                page.get_by_role("link", name="Встречи 1-на-1", exact=True).click()
                page.get_by_label("Сотрудник", exact=True).select_option(index=1)
                page.get_by_label("Учебный год", exact=True).select_option(index=1)
                expect(page.get_by_role("row").filter(has_text="Практикум по обратной связи")).to_be_visible()
                expect(page.get_by_role("row").filter(has_text="Семинар по формирующему оцениванию")).to_be_visible()
                page.get_by_label("Дата встречи", exact=True).fill("2026-12-08")
                page.get_by_label("Договорённости", exact=True).fill(agreed)
                page.get_by_label("Служебный комментарий", exact=True).fill(private)
                with page.expect_response(lambda r: r.url.endswith("/meetings") and r.request.method == "POST") as saved:
                    page.get_by_role("button", name="Сохранить встречу").click()
                self.assertEqual(saved.value.status, 201)
                meeting = saved.value.json()["id"]
                self.assertEqual(json.loads(self.request("/api/demo/version", password=self.password)[2])["sha"], "b" * 40)

            with self.migrator.begin() as conn:
                self.assertFalse(initialize(conn))
            with self.serve("c" * 40), self.browser(playwright) as page:
                self.assertEqual(json.loads(self.request("/api/demo/version", password=self.password)[2])["sha"], "c" * 40)
                page.goto("/")
                page.get_by_label("Демопароль").fill("неверный")
                page.get_by_role("button", name="Войти в кабинет").click()
                expect(page.get_by_role("alert")).to_contain_text("Неверный демопароль")
                self.sign_in(page, "teacher-a")
                expect(page.locator("#profile-name")).to_contain_text("SYN-PROFILE-A", timeout=15_000)
                page.goto("/meetings/" + meeting)
                self.assertEqual(page.evaluate(
                    "(id) => fetch('/api/meeting-comments/' + id).then(r => r.status)", meeting), 404)
                expect(page.get_by_text(private, exact=True)).to_have_count(0)
                page.goto("/")
                page.get_by_role("button", name="Выйти", exact=True).click()
                expect(page.get_by_role("heading", name="Вход в кабинет")).to_be_visible()
                link = "/meetings/" + meeting + "?view=history#entry"
                page.goto(link)
                self.sign_in(page, "supervisor-a")
                expect(page).to_have_url(ORIGIN + link)
                expect(page.get_by_text(agreed, exact=True)).to_be_visible()
                expect(page.get_by_text(private, exact=True)).to_be_visible()
                self.assertEqual(page.evaluate(
                    "(id) => fetch('/api/meetings/' + id).then(r => r.json()).then(m => m.id)", meeting), meeting)
            with self.migrator.connect() as conn:
                self.assertEqual(conn.scalar(text("SELECT count(*) FROM hub.meetings")), 2)

    def test_upgrade_preserves_meeting_and_its_grant(self):
        with self.migrator.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT author_id, agreements, staff_comment, reader_id
                FROM hub.meetings JOIN hub.meeting_comment_readers ON meeting_id = id
                WHERE id = :meeting
            """), {"meeting": self.original.id}).one(),
                (self.original.author_id, "До выпуска", "Личное", self.original.author_id))

    def test_database_url_requires_the_expected_role_database_and_tls(self):
        dsn = self.app_url.update_query_dict({"sslmode": "verify-full"})
        for url, valid in ((dsn, True), (dsn.set(username="fttc_migrator"), False),
                           (dsn.set(database="fttc_test"), False),
                           (dsn.update_query_dict({"sslmode": "disable"}), False)):
            with patch.dict(os.environ, {"FTTC_APP_DEMO_URL": url.render_as_string(hide_password=False)}):
                if valid:
                    self.assertEqual(demo_database_url("fttc_app"), dsn)
                else:
                    with self.assertRaises(ValueError):
                        demo_database_url("fttc_app")
