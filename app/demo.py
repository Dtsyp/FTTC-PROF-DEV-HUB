"""HTTPS demo served behind Render's proxy. The local launch path stays loopback-only."""
import base64
from dataclasses import dataclass, field
import hmac
import os
from pathlib import Path
import re
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from .auth import SESSION_PROFILE, cookie_hash
from .database import demo_database_url
from .main import create_app


LOGIN_DIST = Path(__file__).with_name("demo_login_dist")
ASSET_PREFIX = "/demo-assets/assets/"
LOGIN_HEADERS = {
    "Cache-Control": "private, no-store", "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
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
        # Use only the registered cabinet pages. APIs and assets never return login HTML.
        self.pages = tuple(route.path_regex for route in app.routes
                           if getattr(route, "name", None) in ("start_page", "frontend_page"))
        self.login_document = LOGIN_DIST / "login.html"
        if not self.login_document.is_file():
            raise RuntimeError("Build the demo login with npm --prefix frontend run build")
        self.login_assets = StaticFiles(directory=LOGIN_DIST / "assets")
        password = settings.password.encode("ascii")
        app.state.demo_password = password
        self.version_credentials = base64.b64encode(b"demo:" + password)
        # Rotating the shared password also invalidates previously issued demo sessions.
        app.state.demo_session_key = hmac.digest(password, b"fttc-demo-session-v1", "sha256")

    def has_session(self, digest):
        with self.app.state.demo_engine.connect() as conn:
            return conn.execute(text(SESSION_PROFILE), {"digest": digest}).first() is not None

    async def sign_in(self, request: Request, scope: Scope, receive: Receive, send: Send):
        if request.headers.get("x-fttc-action") != "session":
            return await JSONResponse({"detail": "Запрос входа отклонён."}, 403)(scope, receive, send)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return await JSONResponse({"detail": "Ожидается JSON."}, 415)(scope, receive, send)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return await JSONResponse({"detail": "Слишком длинные данные формы."}, 413)(scope, receive, send)
            body.extend(chunk)
        # Forward the bounded body once to FastAPI's standard typed request handler.
        delivered = False

        async def read_body():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        return await self.app(scope, read_body, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        scope = dict(scope, scheme="https", app=self.app)
        request = Request(scope, receive)
        path, method = scope["path"], scope["method"]

        async def private_response(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        if path == "/healthz" and method in ("GET", "HEAD"):
            return await Response(status_code=200)(scope, receive, send)
        if request.headers.get("host") != self.settings.hostname:
            return await Response(status_code=400)(scope, receive, send)
        if method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") != self.origin:
            return await Response(status_code=403)(scope, receive, private_response)
        if path.startswith(ASSET_PREFIX) and method in ("GET", "HEAD"):
            try:
                asset = await self.login_assets.get_response(path.removeprefix(ASSET_PREFIX), scope)
            except StarletteHTTPException as error:
                asset = Response(status_code=error.status_code)
            return await asset(scope, receive, send)
        version = path == "/api/demo/version" and method == "GET"
        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        probe = version and scheme.lower() == "basic" and secrets.compare_digest(
            credential.encode("latin1"), self.version_credentials
        )
        try:
            if path == "/api/demo/login" and method == "POST":
                return await self.sign_in(request, scope, receive, private_response)
            digest = cookie_hash(request)
            if probe or (digest and await run_in_threadpool(self.has_session, digest)):
                if version:
                    response = JSONResponse({"sha": self.settings.commit})
                elif path in ("/login", "/index.html") and method in ("GET", "HEAD"):
                    response = RedirectResponse("/", status_code=303)
                else:
                    return await self.app(scope, receive, private_response)
            elif method in ("GET", "HEAD") and (
                path == "/login" or ("text/html" in request.headers.get("accept", "") and
                                     (path == "/index.html" or any(page.fullmatch(path) for page in self.pages)))
            ):
                response = FileResponse(self.login_document, status_code=200 if path == "/login" else 401, headers=LOGIN_HEADERS)
            else:
                response = Response(status_code=401, headers={"X-FTTC-Demo-Login": "required"})
        except SQLAlchemyError:
            response = JSONResponse({"detail": "База кабинета недоступна"}, status_code=503)
        except ClientDisconnect:
            return
        await response(scope, receive, private_response)


def application():
    settings = DemoSettings(os.environ["RENDER_EXTERNAL_HOSTNAME"], os.environ["RENDER_GIT_COMMIT"],
                            os.environ["FTTC_DEMO_PASSWORD"])
    return DemoGate(create_app(demo_url=demo_database_url("fttc_app"),
                               public_origin="https://" + settings.hostname), settings)
