import hashlib
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, text

COOKIE = "fttc_local_session"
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


def cookie_hash(request: Request) -> bytes | None:
    token = request.cookies.get(COOKIE)
    if not token or len(token) != 43 or not token.isascii():
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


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


def auth_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/auth/options")
    def options() -> dict[str, bool]:
        return {"local_login": engine is not None}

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

    @router.post("/auth/local-login", status_code=204)
    def login(body: LocalLogin, request: Request) -> Response:
        require_local_action(request, "session")
        token = secrets.token_urlsafe(32)
        with engine.begin() as conn:
            inserted = conn.execute(text("""
                INSERT INTO hub.sessions (token_hash, profile_id, expires_at)
                SELECT :digest, id, now() + :ttl FROM hub.profiles
                WHERE provider = 'local-synthetic' AND subject = :account AND active
                RETURNING profile_id
            """), {"digest": hashlib.sha256(token.encode("ascii")).digest(),
                   "ttl": LIFETIME, "account": body.account}).scalar_one_or_none()
            if inserted is None:
                raise HTTPException(403, "Тестовый профиль недоступен")
            conn.execute(text("""
                DELETE FROM hub.sessions WHERE token_hash = :previous OR expires_at <= now()
            """), {"previous": cookie_hash(request)})
        response = Response(status_code=204)
        response.set_cookie(COOKIE, token, max_age=int(LIFETIME.total_seconds()),
                            httponly=True, secure=bool(request.app.state.public_origin), samesite="strict", path="/api")
        return response

    @router.post("/auth/logout", status_code=204)
    def logout(request: Request) -> Response:
        require_local_action(request, "session")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM hub.sessions WHERE token_hash = :digest"),
                         {"digest": cookie_hash(request)})
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, httponly=True, secure=bool(request.app.state.public_origin), samesite="strict", path="/api")
        return response

    return router
