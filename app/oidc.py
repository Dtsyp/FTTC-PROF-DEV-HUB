"""Sign-in through an OpenID Connect provider: ITMO ID on the site, Keycloak in development."""
import base64
import hashlib
import json
import logging
import secrets
from urllib.parse import quote, urlencode
from urllib.request import Request as HttpRequest, urlopen

import jwt
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import Engine, text

from .auth import start_session
from .config import OidcSettings

ATTEMPT = "fttc_oidc_attempt"
ATTEMPT_PATH = "/api/auth/oidc"
ATTEMPT_SECONDS = 600
TIMEOUT = 10
# Only asymmetric signatures: the client secret must never verify an ID token.
ALGORITHMS = ["RS256", "PS256", "ES256"]

log = logging.getLogger(__name__)


class LoginRejected(Exception):
    pass


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def derive(attempt: str, purpose: str) -> str:
    # state, nonce and the PKCE verifier all come from the HttpOnly attempt cookie,
    # so the callback needs no server-side storage and cannot be replayed in another browser.
    return b64url(hashlib.sha256(f"{purpose}:{attempt}".encode("ascii")).digest())


class Provider:
    def __init__(self, settings: OidcSettings):
        self.settings = settings
        self._metadata: dict | None = None
        self._keys: jwt.PyJWKClient | None = None

    def metadata(self) -> dict:
        if self._metadata is None:
            with urlopen(self.settings.issuer + "/.well-known/openid-configuration", timeout=TIMEOUT) as response:
                metadata = json.load(response)
            if metadata.get("issuer") != self.settings.issuer:
                raise LoginRejected("discovery issuer mismatch")
            self._keys = jwt.PyJWKClient(metadata["jwks_uri"], timeout=TIMEOUT)
            self._metadata = metadata
        return self._metadata

    def authorization_url(self, attempt: str) -> str:
        verifier = derive(attempt, "pkce")
        return self.metadata()["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code",
            "client_id": self.settings.client_id,
            "redirect_uri": self.settings.redirect_uri,
            "scope": "openid profile email",
            "state": derive(attempt, "state"),
            "nonce": derive(attempt, "nonce"),
            "code_challenge": b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
            "code_challenge_method": "S256",
        })

    def identity(self, attempt: str, code: str) -> tuple[str, str]:
        """Exchange the code and return the verified (issuer, subject) pair."""
        s = self.settings
        credentials = base64.b64encode(f"{quote(s.client_id, safe='')}:{quote(s.client_secret, safe='')}".encode())
        exchange = HttpRequest(self.metadata()["token_endpoint"], method="POST", data=urlencode({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": s.redirect_uri,
            "code_verifier": derive(attempt, "pkce"),
        }).encode("ascii"), headers={"Authorization": "Basic " + credentials.decode("ascii"),
                                     "Content-Type": "application/x-www-form-urlencoded",
                                     "Accept": "application/json"})
        with urlopen(exchange, timeout=TIMEOUT) as response:
            id_token = json.load(response)["id_token"]
        key = self._keys.get_signing_key_from_jwt(id_token)
        claims = jwt.decode(id_token, key.key, algorithms=ALGORITHMS, audience=s.client_id, issuer=s.issuer,
                            leeway=30, options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]})
        if not secrets.compare_digest(str(claims["nonce"]), derive(attempt, "nonce")):
            raise LoginRejected("nonce mismatch")
        if claims.get("azp", s.client_id) != s.client_id:
            raise LoginRejected("authorized party mismatch")
        return claims["iss"], claims["sub"]


def oidc_router(engine: Engine, settings: OidcSettings) -> APIRouter:
    router = APIRouter(prefix=ATTEMPT_PATH, include_in_schema=False)
    provider = Provider(settings)
    secure = settings.redirect_uri.startswith("https://")

    def finish(result: str | None) -> RedirectResponse:
        response = RedirectResponse("/" if result is None else f"/?login={result}", status_code=303)
        response.delete_cookie(ATTEMPT, path=ATTEMPT_PATH, httponly=True, samesite="lax", secure=secure)
        return response

    @router.get("/login")
    def login() -> RedirectResponse:
        attempt = secrets.token_urlsafe(32)
        try:
            target = provider.authorization_url(attempt)
        except Exception as exc:
            log.warning("OIDC provider unavailable: %s", type(exc).__name__)
            return finish("unavailable")
        response = RedirectResponse(target, status_code=303)
        # Lax: the provider returns the browser with a cross-site top-level GET.
        response.set_cookie(ATTEMPT, attempt, max_age=ATTEMPT_SECONDS, path=ATTEMPT_PATH,
                            httponly=True, samesite="lax", secure=secure)
        return response

    @router.get("/callback")
    def callback(request: Request) -> RedirectResponse:
        attempt = request.cookies.get(ATTEMPT)
        state, code = request.query_params.get("state"), request.query_params.get("code")
        if (not attempt or not state or not code
                or not secrets.compare_digest(state, derive(attempt, "state"))):
            return finish("failed")
        try:
            issuer, subject = provider.identity(attempt, code)
        except Exception as exc:
            # The token and the code are never logged.
            log.warning("OIDC callback rejected: %s", type(exc).__name__)
            return finish("failed")
        response = finish(None)
        with engine.begin() as conn:
            profile = conn.scalar(text("""
                SELECT id FROM hub.profiles WHERE provider = :issuer AND subject = :subject AND active
            """), {"issuer": issuer, "subject": subject})
            if profile is None:
                return finish("denied")
            start_session(conn, request, response, profile, secure=secure)
        return response

    return router
