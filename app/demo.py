"""HTTPS demo served behind Render's proxy. The local launch path stays loopback-only."""
import base64
from dataclasses import dataclass, field
import hmac
import os
from pathlib import Path
import re
import secrets
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from .auth import LocalLogin, SESSION_PROFILE, cookie_hash, issue_session
from .database import demo_database_url
from .main import create_app


LOGIN_FILES = Path(__file__).with_name("demo_login")
LOGIN_ASSETS = {"/demo-assets/login.css": "login.css", "/demo-assets/login.js": "login.js"}
CABINET_PATH = re.compile(r"/(?:login|index\.html|(?:catalogs|projects|participations|portfolio|meetings)(?:/(?:new|[0-9a-fA-F-]{36}))?)?")
LOGIN_HEADERS = {
    "Cache-Control": "private, no-store", "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


@dataclass(frozen=True)
class DemoSettings:
    hostname: str
    commit: str
    password: str = field(repr=False)

    def __post_init__(self):
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", self.hostname):
            raise ValueError("Invalid demo hostname")
        if not re.fullmatch("[0-9a-f]{40}", self.commit):
            raise ValueError("Missing release commit")
        if not self.password.isascii() or len(self.password) < 24:
            raise ValueError("Set a random demo password (at least 24 ASCII characters)")


class DemoGate:
    def __init__(self, app: FastAPI, settings: DemoSettings):
        self.app = app
        self.settings = settings
        self.origin = "https://" + settings.hostname
        self.template = (LOGIN_FILES / "login.html").read_text(encoding="utf-8")
        password = settings.password.encode("ascii")
        self.version_credentials = base64.b64encode(b"demo:" + password)
        # Rotating the shared password also invalidates previously issued demo sessions.
        app.state.demo_session_key = hmac.digest(password, b"fttc-demo-session-v1", "sha256")

    def login_page(self, status=200, error="", account="teacher-a"):
        html = self.template.replace("<!-- error -->", f'<p role="alert" class="error">{error}</p>' if error else "")
        # account is a validated LocalLogin or the default, never raw form input.
        html = html.replace(f'value="{account}"', f'value="{account}" selected')
        return HTMLResponse(html, status_code=status, headers=LOGIN_HEADERS)

    def has_session(self, digest):
        with self.app.state.demo_engine.connect() as conn:
            return conn.execute(text(SESSION_PROFILE), {"digest": digest}).first() is not None

    async def login(self, request: Request):
        if request.headers.get("origin") != self.origin:
            return self.login_page(403, "Откройте страницу входа на самом демостенде.")
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            return self.login_page(415, "Отправьте пароль через форму входа.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return self.login_page(413, "Слишком длинные данные формы.")
            body.extend(chunk)
        try:
            form = parse_qs(body.decode("ascii"), strict_parsing=True, max_num_fields=2, keep_blank_values=True)
            [account], [password] = form["account"], form["password"]
            profile = LocalLogin(account=account)
        except (ValueError, KeyError):
            return self.login_page(400, "Выберите профиль и введите демопароль.")
        if not secrets.compare_digest(password.encode(), self.settings.password.encode("ascii")):
            return self.login_page(401, "Неверный демопароль. Проверьте пароль из приглашения.", account)
        # The form posts to its own allowlisted path. No client-supplied redirect target.
        target = "/" if request.url.path == "/login" else request.url.path
        if request.url.query:
            target += "?" + request.url.query
        response = RedirectResponse(self.origin + target, status_code=303, headers={"Cache-Control": "no-store"})
        try:
            await run_in_threadpool(issue_session, self.app.state.demo_engine, profile.account, request, response)
        except HTTPException:
            return self.login_page(403, "Профиль недоступен. Выберите другой профиль.", account)
        return response

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        scope = dict(scope, scheme="https", app=self.app)
        request = Request(scope, receive)
        path, method = scope["path"], scope["method"]
        document = CABINET_PATH.fullmatch(path) is not None

        async def private_response(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        if path == "/healthz" and method in ("GET", "HEAD"):
            return await Response(status_code=200)(scope, receive, send)
        if request.headers.get("host") != self.settings.hostname:
            return await Response(status_code=400)(scope, receive, send)
        if path in LOGIN_ASSETS and method in ("GET", "HEAD"):
            return await FileResponse(LOGIN_FILES / LOGIN_ASSETS[path], headers=LOGIN_HEADERS)(scope, receive, send)
        version = path == "/api/demo/version" and method == "GET"
        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        probe = version and scheme.lower() == "basic" and secrets.compare_digest(
            credential.encode("latin1"), self.version_credentials
        )
        try:
            if document and method == "POST":
                response = await self.login(request)
            else:
                digest = cookie_hash(request)
                if probe or (digest and await run_in_threadpool(self.has_session, digest)):
                    if version:
                        response = JSONResponse({"sha": self.settings.commit})
                    elif path == "/login" and method in ("GET", "HEAD"):
                        response = RedirectResponse("/", status_code=303)
                    else:
                        return await self.app(scope, receive, private_response)
                elif document and method in ("GET", "HEAD") and (path == "/login" or "text/html" in request.headers.get("accept", "")):
                    response = self.login_page(200 if path == "/login" else 401)
                else:
                    response = Response(status_code=401, headers={"X-FTTC-Demo-Login": "required"})
        except SQLAlchemyError:
            response = (self.login_page(503, "Не удалось подключиться к кабинету. Попробуйте ещё раз.")
                        if document else JSONResponse({"detail": "База кабинета недоступна"}, status_code=503))
        except ClientDisconnect:
            return
        await response(scope, receive, private_response)


def application():
    settings = DemoSettings(os.environ["RENDER_EXTERNAL_HOSTNAME"], os.environ["RENDER_GIT_COMMIT"],
                            os.environ["FTTC_DEMO_PASSWORD"])
    return DemoGate(create_app(demo_url=demo_database_url("fttc_app"),
                               public_origin="https://" + settings.hostname), settings)
