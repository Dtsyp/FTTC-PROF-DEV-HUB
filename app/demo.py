"""HTTPS demo served behind Render's proxy. The local launch path stays loopback-only."""
import base64
from dataclasses import dataclass, field
import os
import re
import secrets

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .database import demo_database_url
from .main import create_app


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
    def __init__(self, app: ASGIApp, settings: DemoSettings):
        self.app = app
        self.settings = settings
        self.credentials = base64.b64encode(("demo:" + settings.password).encode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        headers = Headers(scope=scope)
        if path == "/healthz" and scope["method"] in ("GET", "HEAD"):
            # Render can send its internal health-check Host. No app data or DB polling here.
            return await Response(status_code=200)(scope, receive, send)
        if headers.get("host") != self.settings.hostname:
            return await Response(status_code=400)(scope, receive, send)
        scheme, _, credential = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "basic" or not secrets.compare_digest(
            credential.encode("latin1"), self.credentials
        ):
            return await Response(status_code=401, headers={
                "WWW-Authenticate": 'Basic realm="FTTC demo"', "Cache-Control": "no-store",
            })(scope, receive, send)

        async def private_response(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        if path == "/api/demo/version" and scope["method"] == "GET":
            return await JSONResponse({"sha": self.settings.commit})(scope, receive, private_response)
        # Render terminates public TLS. Preserve HTTPS in framework-generated redirects.
        await self.app(dict(scope, scheme="https"), receive, private_response)


def application():
    settings = DemoSettings(os.environ["RENDER_EXTERNAL_HOSTNAME"], os.environ["RENDER_GIT_COMMIT"],
                            os.environ["FTTC_DEMO_PASSWORD"])
    return DemoGate(create_app(demo_url=demo_database_url("fttc_app"),
                               public_origin="https://" + settings.hostname), settings)
