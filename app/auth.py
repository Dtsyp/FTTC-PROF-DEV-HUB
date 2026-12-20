import hashlib
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, Engine, text

from .passwords import Credentials, authenticate

COOKIE = "fttc_local_session"
LIFETIME = timedelta(hours=8)


SESSION_PROFILE = """
SELECT p.id, p.display_name, p.roles
FROM hub.sessions s JOIN hub.profiles p ON p.id = s.profile_id
WHERE s.token_hash = :digest AND s.expires_at > statement_timestamp()
  AND p.active AND p.provider = :session_provider
"""


class LocalLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: Literal["teacher-a", "teacher-b", "supervisor-a", "supervisor-b", "admin", "editor"]


class Profile(BaseModel):
    id: UUID
    display_name: str
    roles: list[str]
    manages_references: bool = False


def cookie_name(request: Request) -> str:
    return "__Host-fttc_session" if request.app.state.public_origin else COOKIE


def cookie_hash(request: Request) -> bytes | None:
    token = request.cookies.get(cookie_name(request))
    if not token or len(token) != 43 or not token.isascii():
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


def require_local_action(request: Request, action: str) -> None:
    origin = request.headers.get("origin")
    public = request.app.state.public_origin
    expected = public or str(request.base_url).rstrip("/")
    check_origin = public is not None or origin is not None
    if request.headers.get("X-FTTC-Action") != action or (check_origin and origin != expected):
        raise HTTPException(403, "Изменяющий запрос отклонён")


def edit_action(request: Request):
    require_local_action(request, "edit")


# The Origin check and missing-header 403 match the established #31 PATCH route.
EDIT_HEADER = {"parameters": [{"name": "X-FTTC-Action", "in": "header", "required": True,
                               "schema": {"type": "string", "enum": ["edit"]}}]}


def start_session(conn: Connection, request: Request, response: Response, profile_id: UUID):
    token = secrets.token_urlsafe(32)
    conn.execute(text("""
        INSERT INTO hub.sessions (token_hash, profile_id, expires_at)
        VALUES (:digest, :id, now() + :ttl)
    """), {"digest": hashlib.sha256(token.encode("ascii")).digest(), "id": profile_id, "ttl": LIFETIME})
    conn.execute(text("""
        DELETE FROM hub.sessions WHERE token_hash = :previous OR expires_at <= now()
    """), {"previous": cookie_hash(request)})
    secure = bool(request.app.state.public_origin)
    response.set_cookie(cookie_name(request), token, max_age=int(LIFETIME.total_seconds()),
                        httponly=True, secure=secure, samesite="strict", path="/" if secure else "/api")


class LoginOptions(BaseModel):
    password: bool
    itmo: bool
    accounts: list[tuple[str, str]] | None = None


def auth_router(engine: Engine | None, *, local_login: bool, itmo: bool) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/auth/options", response_model_exclude_none=True)
    def options() -> LoginOptions:
        if local_login:
            return LoginOptions(password=False, itmo=False, accounts=[
                ("teacher-a", "Войти как преподаватель"), ("supervisor-a", "Войти как руководитель"),
                ("editor", "Войти как редактор"), ("teacher-b", "Войти под профилем преподавателя Б"),
                ("admin", "Войти как ответственный за справочники"),
                ("supervisor-b", "Войти под профилем руководителя Б"),
            ])
        return LoginOptions(password=engine is not None, itmo=itmo)

    @router.get("/me")
    def me(request: Request) -> Profile:
        digest = cookie_hash(request)
        if engine is None or digest is None:
            raise HTTPException(401, "Требуется вход")
        with engine.connect() as conn:
            row = conn.execute(text(f"""
                SELECT actor.*, EXISTS (SELECT FROM taxonomy.editors e WHERE e.profile_id = actor.id)
                    AS manages_references FROM ({SESSION_PROFILE}) actor
            """), {"digest": digest, "session_provider": request.app.state.auth_provider}).mappings().one_or_none()
        if row is None:
            raise HTTPException(401, "Требуется вход")
        return Profile(**row)

    if engine is None:
        return router

    if local_login:
        @router.post("/auth/local-login", status_code=204)
        def login(body: LocalLogin, request: Request) -> Response:
            require_local_action(request, "session")
            response = Response(status_code=204)
            with engine.begin() as conn:
                profile = conn.scalar(text("""
                    SELECT id FROM hub.profiles
                    WHERE provider = 'local-synthetic' AND subject = :account AND active
                """), {"account": body.account})
                if profile is None:
                    raise HTTPException(403, "Профиль недоступен")
                start_session(conn, request, response, profile)
            return response
    else:
        @router.post("/auth/login", status_code=204)
        def password_login(body: Credentials, request: Request) -> Response:
            require_local_action(request, "session")
            response = Response(status_code=204)
            authenticate(engine, body, lambda conn, profile: start_session(conn, request, response, profile))
            return response

    @router.post("/auth/logout", status_code=204)
    def logout(request: Request) -> Response:
        require_local_action(request, "session")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM hub.sessions WHERE token_hash = :digest"),
                         {"digest": cookie_hash(request)})
        response = Response(status_code=204)
        secure = bool(request.app.state.public_origin)
        response.delete_cookie(cookie_name(request), httponly=True, secure=secure, samesite="strict",
                               path="/" if secure else "/api")
        return response

    return router
