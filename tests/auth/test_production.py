"""Exercise the production routes with isolated, disposable staff records."""
import secrets
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.accounts import manage
from app.database import database_url
from app.main import create_app
from app.oidc import Provider
from app.passwords import hasher
from tests.auth.test_oidc_tokens import SETTINGS

ORIGIN = "https://hub.example.invalid"
HEADERS = {"Origin": ORIGIN, "X-FTTC-Action": "session"}
LOGIN = "/api/auth/login"


class StaffLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = create_engine(database_url("fttc_migrator"), hide_parameters=True)
        cls.addClassCleanup(cls.db.dispose)
        with cls.db.connect() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                raise RuntimeError("Use fttc_test only")
        cls.secret = secrets.token_urlsafe(30)
        cls.encoded = hasher.hash(cls.secret)

    def setUp(self):
        self.login = "staff-" + secrets.token_hex(8)
        self.profile = self.action("create", name="Сотрудник", role=["teacher", "supervisor"])
        self.addCleanup(self.remove)
        self.body = {"login": self.login.upper(), "password": self.secret}

    def action(self, action, **kwargs):
        with self.db.begin() as conn:
            return manage(conn, SimpleNamespace(action=action, login=self.login, **kwargs), self.encoded)

    def remove(self):
        with self.db.begin() as conn:
            conn.execute(text("DELETE FROM hub.profiles WHERE id = :id"), {"id": self.profile})

    def client(self, oidc=None):
        app = create_app(public_origin=ORIGIN, oidc=oidc)
        # The startup guard is tested separately. Never enable production on a shared test DB.
        with patch("app.main.require_staff_database"):
            return self.enterContext(TestClient(app, base_url=ORIGIN, follow_redirects=False))

    def test_guard(self):
        with self.assertRaisesRegex(RuntimeError, "отдельная БД сотрудников"):
            with TestClient(create_app(public_origin=ORIGIN), base_url=ORIGIN):
                self.fail("Production accepted fttc_test")

    def test_password_session_and_revocation(self):
        c = self.client()
        self.assertEqual(c.get("/api/auth/options").json(), {"password": True, "itmo": False})
        for path in ("/index.html", "/health.js", "/docs", "/openapi.json", "/api/auth/oidc/login"):
            self.assertEqual(c.get(path).status_code, 404)
        self.assertEqual(c.post("/api/auth/local-login", json={"account": "admin"}).status_code, 404)
        for origin in ("", "https://wrong.invalid"):
            self.assertEqual(c.post(LOGIN, json=self.body, headers=HEADERS | {"Origin": origin}).status_code, 403)
        malformed = c.post(LOGIN, json=self.body | {"roles": ["admin"]}, headers=HEADERS)
        self.assertEqual(malformed.status_code, 422)
        self.assertNotIn(self.secret, malformed.text)
        reply = c.post(LOGIN, json=self.body, headers=HEADERS)
        self.assertEqual(reply.status_code, 204)
        for flag in ("Secure", "HttpOnly", "SameSite=strict", "__Host-fttc_session="):
            self.assertIn(flag, reply.headers["set-cookie"])
        self.assertEqual(c.get("/api/me").json()["id"], str(self.profile))
        self.assertEqual(c.get("/api/colleagues/sharing").status_code, 200)
        self.assertEqual(c.get("/api/colleagues/sharing", headers={"X-FTTC-Profile": "wrong"}).status_code, 401)
        self.action("password")
        self.assertEqual(c.get("/api/me").status_code, 401)
        self.assertEqual(c.post(LOGIN, json=self.body, headers=HEADERS).status_code, 204)
        self.action("disable")
        self.assertEqual(c.get("/api/me").status_code, 401)
        self.assertEqual(c.post(LOGIN, json=self.body, headers=HEADERS).status_code, 401)
        self.action("enable")
        self.assertEqual(c.get("/api/me").status_code, 401)

    def test_throttle_persists_and_expires(self):
        c = self.client()
        unknown = c.post(LOGIN, json=self.body | {"login": "unknown"}, headers=HEADERS)
        self.assertEqual(unknown.status_code, 401)
        for _ in range(5):
            denied = c.post(LOGIN, json=self.body | {"password": "incorrect"}, headers=HEADERS)
            self.assertEqual(denied.status_code, 401)
            self.assertEqual(denied.json(), unknown.json())
        self.assertEqual(c.post(LOGIN, json=self.body, headers=HEADERS).status_code, 401)
        with self.db.begin() as conn:
            conn.execute(text("UPDATE hub.credentials SET blocked_until = now() WHERE profile_id = :id"),
                         {"id": self.profile})
        self.assertEqual(c.post(LOGIN, json=self.body, headers=HEADERS).status_code, 204)

    def test_itmo_uses_verified_link_only(self):
        c = self.client(SETTINGS)
        self.assertEqual(c.get("/api/auth/options").json(), {"password": True, "itmo": True})
        self.assertEqual(c.post(LOGIN, json=self.body, headers=HEADERS).status_code, 204)
        expected = c.get("/api/me").json()
        subject = secrets.token_urlsafe(20)
        metadata = {"authorization_endpoint": "https://id.example.invalid/authorize"}

        def attempt(invalid=False):
            with patch.object(Provider, "metadata", return_value=metadata):
                start = c.get("/api/auth/oidc/login")
            params = parse_qs(urlsplit(start.headers["location"]).query)
            self.assertEqual(params["code_challenge_method"], ["S256"])
            with patch.object(Provider, "identity", return_value=(SETTINGS.issuer, subject)):
                result = c.get("/api/auth/oidc/callback", params={
                    "state": "ошибка" if invalid else params["state"][0], "code": "example"})
            return result.headers["location"]

        self.assertEqual(c.post("/api/auth/logout", headers=HEADERS).status_code, 204)
        self.assertEqual(attempt(), "/?login=denied")
        self.assertEqual(c.get("/api/me").status_code, 401)
        with patch("app.accounts.read_config", return_value=SimpleNamespace(oidc=SETTINGS)):
            self.action("link", subject=subject, config=None)
        self.assertEqual(attempt(True), "/?login=failed")
        self.assertEqual(attempt(), "/?login=success")
        self.assertEqual(c.get("/api/me").json(), expected)
        self.action("unlink")
        self.assertEqual(c.get("/api/me").status_code, 401)
        self.assertEqual(attempt(), "/?login=denied")
