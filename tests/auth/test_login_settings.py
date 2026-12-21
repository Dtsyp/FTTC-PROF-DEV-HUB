import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.config import read_config


class LoginSettingsTest(unittest.TestCase):
    def config(self, content):
        path = Path(self.enterContext(TemporaryDirectory())) / "settings.toml"
        path.write_text(content, encoding="utf-8")
        return read_config(path)

    def test_password_only_then_add_itmo(self):
        manual = Path("production.example.toml").read_text(encoding="utf-8")
        settings = self.config(manual)
        self.assertFalse(settings.local_login)
        self.assertIsNone(settings.oidc)
        both = manual + '\n[oidc]\nissuer = "https://id.example.org"\nclient_id = "hub"\n'
        with patch.dict(os.environ, {"FTTC_OIDC_CLIENT_SECRET": ""}):
            with self.assertRaises(ValueError):
                self.config(both)
        secret = secrets.token_urlsafe(24)
        with patch.dict(os.environ, {"FTTC_OIDC_CLIENT_SECRET": secret}):
            settings = self.config(both)
            self.assertFalse(settings.local_login)
            self.assertEqual(settings.oidc.redirect_uri, settings.public_origin + "/api/auth/oidc/callback")
            self.assertNotIn(secret, repr(settings))
            with self.assertRaises(ValueError):
                self.config(both.replace("https://id.", "http://id."))

    def test_public_origin_and_local_profiles_are_isolated(self):
        manual = Path("production.example.toml").read_text(encoding="utf-8")
        for value in ("http://hub.example.org", "https://user@hub.example.org", "https://hub.example.org/path",
                      "https://hub.example.org:443", "https://hub.example.org?token=1"):
            with self.subTest(value), self.assertRaises(ValueError):
                self.config(manual.replace("https://hub.example.org", value))
        local = Path("local-login.example.toml").read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            self.config(local.replace("127.0.0.1", "0.0.0.0"))
        with self.assertRaises(ValueError):
            self.config(local + "\n[oidc]\n")
