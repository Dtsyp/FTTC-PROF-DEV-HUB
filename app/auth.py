import hashlib
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, Engine, text

COOKIE = "fttc_local_session"
LIFETIME = timedelta(hours=8)
LOCAL_PROVIDER = "local-synthetic"


# A session is valid only for the identity provider of the running mode:
# a synthetic session is refused by an OIDC server and vice versa.
SESSION_PROFILE = """
SELECT p.id, p.display_name, p.roles
FROM hub.sessions s JOIN hub.profiles p ON p.id = s.profile_id
WHERE s.token_hash = :digest AND s.expires_at > statement_timestamp()
  AND p.active AND p.provider = :provider
"""


class LocalLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: Literal["teacher-a", "teacher-b", "supervisor-a", "supervisor-b", "admin", "editor"]


class Profile(BaseModel):
    id: UUID
    display_name: str
    roles: list[str]


def cookie_hash(request: Request) -> bytes | None:
    token = request.cookies.get(COOKIE)
    if not token or len(token) != 43 or not token.isascii():
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


def session_provider(request: Request) -> str | None:
    return request.app.state.auth_provider


def start_session(conn: Connection, request: Request, response: Response, profile_id: UUID,
                  *, secure: bool = False) -> None:
    """Replace the caller's previous session with a new one for an already authorised profile."""
    token = secrets.token_urlsafe(32)
    conn.execute(text("""
        INSERT INTO hub.sessions (token_hash, profile_id, expires_at) VALUES (:digest, :profile, now() + :ttl)
    """), {"digest": hashlib.sha256(token.encode("ascii")).digest(), "profile": profile_id, "ttl": LIFETIME})
    conn.execute(text("""
        DELETE FROM hub.sessions WHERE token_hash = :previous OR expires_at <= now()
    """), {"previous": cookie_hash(request)})
    response.set_cookie(COOKIE, token, max_age=int(LIFETIME.total_seconds()),
                        httponly=True, samesite="strict", path="/api", secure=secure)


def require_local_action(request: Request, action: str) -> None:
    origin = request.headers.get("origin")
    if (request.headers.get("X-FTTC-Action") != action
            or (origin is not None and origin != str(request.base_url).rstrip("/"))):
        raise HTTPException(403, "Изменяющий запрос отклонён")


def edit_action(request: Request):
    require_local_action(request, "edit")


# The Origin check and missing-header 403 match the established #31 PATCH route.
EDIT_HEADER = {"parameters": [{"name": "X-FTTC-Action", "in": "header", "required": True,
                               "schema": {"type": "string", "enum": ["edit"]}}]}


def auth_router(engine: Engine | None, *, local_login: bool = False, oidc_login: bool = False) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/auth/options")
    def options() -> dict[str, bool]:
        return {"local_login": local_login, "oidc_login": oidc_login}

    @router.get("/me")
    def me(request: Request) -> Profile:
        digest = cookie_hash(request)
        if engine is None or digest is None:
            raise HTTPException(401, "Требуется вход")
        with engine.connect() as conn:
            row = conn.execute(text(SESSION_PROFILE), {
                "digest": digest, "provider": session_provider(request)}).mappings().one_or_none()
        if row is None:
            raise HTTPException(401, "Требуется вход")
        return Profile(**row)

    # Pilot has no identity provider. It cannot issue or use sessions.
    if engine is None:
        return router

    if local_login:
        @router.post("/auth/local-login", status_code=204)
        def login(body: LocalLogin, request: Request) -> Response:
            require_local_action(request, "session")
            response = Response(status_code=204)
            with engine.begin() as conn:
                profile = conn.scalar(text("""
                    SELECT id FROM hub.profiles WHERE provider = :provider AND subject = :account AND active
                """), {"provider": LOCAL_PROVIDER, "account": body.account})
                if profile is None:
                    raise HTTPException(403, "Тестовый профиль недоступен")
                start_session(conn, request, response, profile)
            return response

    @router.post("/auth/logout", status_code=204)
    def logout(request: Request) -> Response:
        require_local_action(request, "session")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM hub.sessions WHERE token_hash = :digest"),
                         {"digest": cookie_hash(request)})
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, httponly=True, samesite="strict", path="/api")
        return response

    return router
