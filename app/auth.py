import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, text

COOKIE = "fttc_local_session"
DEMO_COOKIE = "__Host-fttc_demo_session"
LIFETIME = timedelta(hours=8)


SESSION_PROFILE = """
SELECT p.id, p.display_name, p.roles
FROM hub.sessions s JOIN hub.profiles p ON p.id = s.profile_id
WHERE s.token_hash = :digest AND s.expires_at > statement_timestamp()
  AND p.active AND p.provider = 'local-synthetic'
"""


class LocalLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: Literal["teacher-a", "teacher-b", "supervisor-a", "supervisor-b", "admin", "editor"]


class Profile(BaseModel):
    id: UUID
    display_name: str
    roles: list[str]
    manages_references: bool = False


def session_digest(request: Request, token: str) -> bytes:
    key = getattr(request.app.state, "demo_session_key", None)
    if key is not None:
        return hmac.digest(key, token.encode("ascii"), "sha256")
    return hashlib.sha256(token.encode("ascii")).digest()


def cookie_settings(request: Request) -> dict:
    if getattr(request.app.state, "demo_session_key", None) is not None:
        return dict(key=DEMO_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return dict(key=COOKIE, path="/api", secure=False, httponly=True, samesite="strict")


def cookie_hash(request: Request) -> bytes | None:
    token = request.cookies.get(cookie_settings(request)["key"])
    if not token or len(token) != 43 or not token.isascii():
        return None
    return session_digest(request, token)


def require_local_action(request: Request, action: str) -> None:
    origin = request.headers.get("origin")
    expected_origin = request.app.state.public_origin or str(request.base_url).rstrip("/")
    if (request.headers.get("X-FTTC-Action") != action
            or (origin is not None and origin != expected_origin)):
        raise HTTPException(403, "Изменяющий запрос отклонён")


def edit_action(request: Request):
    require_local_action(request, "edit")


# The Origin check and missing-header 403 match the established #31 PATCH route.
EDIT_HEADER = {"parameters": [{"name": "X-FTTC-Action", "in": "header", "required": True,
                               "schema": {"type": "string", "enum": ["edit"]}}]}


def issue_session(engine: Engine, account: str, request: Request, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        inserted = conn.execute(text("""
            INSERT INTO hub.sessions (token_hash, profile_id, expires_at)
            SELECT :digest, id, now() + :ttl FROM hub.profiles
            WHERE provider = 'local-synthetic' AND subject = :account AND active
            RETURNING profile_id
        """), {"digest": session_digest(request, token),
               "ttl": LIFETIME, "account": account}).scalar_one_or_none()
        if inserted is None:
            raise HTTPException(403, "Тестовый профиль недоступен")
        conn.execute(text("""
            DELETE FROM hub.sessions WHERE token_hash = :previous OR expires_at <= now()
        """), {"previous": cookie_hash(request)})
    response.set_cookie(value=token, max_age=int(LIFETIME.total_seconds()), **cookie_settings(request))


def auth_router(engine: Engine | None, *, local_login: bool) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/auth/options")
    def options() -> dict[str, bool]:
        return {"local_login": local_login}

    @router.get("/me")
    def me(request: Request) -> Profile:
        digest = cookie_hash(request)
        if engine is None or digest is None:
            raise HTTPException(401, "Требуется вход")
        with engine.connect() as conn:
            row = conn.execute(text(f"""
                SELECT actor.*, EXISTS (SELECT FROM taxonomy.editors e WHERE e.profile_id = actor.id)
                    AS manages_references FROM ({SESSION_PROFILE}) actor
            """), {"digest": digest}).mappings().one_or_none()
        if row is None:
            raise HTTPException(401, "Требуется вход")
        return Profile(**row)

    # Pilot has no identity provider yet. It cannot issue or use local sessions.
    if engine is None:
        return router

    if local_login:
        @router.post("/auth/local-login", status_code=204)
        def login(body: LocalLogin, request: Request) -> Response:
            require_local_action(request, "session")
            response = Response(status_code=204)
            issue_session(engine, body.account, request, response)
            return response

    @router.post("/auth/logout", status_code=204)
    def logout(request: Request) -> Response:
        require_local_action(request, "session")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM hub.sessions WHERE token_hash = :digest"),
                         {"digest": cookie_hash(request)})
        response = Response(status_code=204)
        response.delete_cookie(**cookie_settings(request))
        return response

    return router
