"""ID token checks that a real provider never exercises: every token here is forged locally."""
import io
import json
import time
import unittest
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import OidcSettings
from app.oidc import LoginRejected, Provider, derive

SETTINGS = OidcSettings("https://id.example.invalid/realms/itmo", "fttc-hub", "client-secret-example-long-enough-for-test",
                        "https://hub.example.invalid/api/auth/oidc/callback")
ATTEMPT = "attempt-example"
PROVIDER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class StubKeys:
    def get_signing_key_from_jwt(self, token):
        return jwt.PyJWK.from_dict(json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PROVIDER_KEY.public_key())))


def claims(**changes):
    now = int(time.time())
    values = {"iss": SETTINGS.issuer, "aud": SETTINGS.client_id, "sub": "subject-a", "azp": SETTINGS.client_id,
              "iat": now, "exp": now + 300, "nonce": derive(ATTEMPT, "nonce")}
    values.update(changes)
    return {k: v for k, v in values.items() if v is not None}


class IdTokenTest(unittest.TestCase):
    def identity(self, token):
        provider = Provider(SETTINGS)
        provider._metadata = {"token_endpoint": "https://id.example.invalid/token"}
        provider._keys = StubKeys()
        reply = io.BytesIO(json.dumps({"id_token": token}).encode())
        with mock.patch("app.oidc.urlopen", return_value=reply) as exchange:
            result = provider.identity(ATTEMPT, "code-example")
        sent = exchange.call_args.args[0]
        self.assertIn(b"code_verifier=" + derive(ATTEMPT, "pkce").encode(), sent.data)
        return result

    def test_valid_token_returns_issuer_and_subject(self):
        token = jwt.encode(claims(), PROVIDER_KEY, algorithm="RS256")
        self.assertEqual(self.identity(token), (SETTINGS.issuer, "subject-a"))

    def test_forged_tokens_are_rejected(self):
        now = int(time.time())
        forged = {
            "foreign signing key": jwt.encode(claims(), OTHER_KEY, algorithm="RS256"),
            "client secret as HMAC key": jwt.encode(claims(), SETTINGS.client_secret, algorithm="HS256"),
            "other audience": jwt.encode(claims(aud="other-client"), PROVIDER_KEY, algorithm="RS256"),
            "other issuer": jwt.encode(claims(iss="https://evil.example.invalid"), PROVIDER_KEY, algorithm="RS256"),
            "expired": jwt.encode(claims(iat=now - 900, exp=now - 600), PROVIDER_KEY, algorithm="RS256"),
            "nonce of another attempt": jwt.encode(claims(nonce=derive("other", "nonce")), PROVIDER_KEY,
                                                   algorithm="RS256"),
            "missing nonce": jwt.encode(claims(nonce=None), PROVIDER_KEY, algorithm="RS256"),
            "other authorized party": jwt.encode(claims(azp="other-client"), PROVIDER_KEY, algorithm="RS256"),
        }
        for case, token in forged.items():
            with self.subTest(case), self.assertRaises((jwt.InvalidTokenError, LoginRejected)):
                self.identity(token)
