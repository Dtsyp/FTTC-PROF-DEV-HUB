from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import access_router
from .achievements import achievement_router
from .auth import auth_router
from .catalogs import catalog_router
from .database import database_url, require_staff_database
from .config import OidcSettings, https_url
from .oidc import oidc_router
from .meetings import meeting_router
from .outcomes import outcome_router
from .participations import participation_router
from .portfolio_evidence import evidence_router
from .reference_data import reference_router
from .plans import plan_router
from .annual_details import annual_router
from .plan_drafts import draft_router
from .projects import project_router
from .colleagues import colleague_router
from .notifications import notification_router
from .recommendations import recommendation_router


class Health(BaseModel):
    status: Literal["ok"]


def create_app(*, local_login: bool = False, public_origin: str | None = None,
               oidc: OidcSettings | None = None) -> FastAPI:
    if (local_login and public_origin) or (oidc and not public_origin):
        raise ValueError("Несовместимые режимы входа")
    static = Path(__file__).parent / "static"
    if public_origin:
        https_url(public_origin, origin=True)
        if not (static / "catalogs" / "index.html").is_file():
            raise RuntimeError("Отсутствует сборка кабинета")
    engine = (create_engine(database_url("fttc_app"), hide_parameters=True, pool_pre_ping=True)
              if local_login or public_origin else None)

    if local_login and engine.url.database != "fttc_test":
        raise ValueError("Для тестового входа нужна отдельная БД fttc_test")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            if public_origin:
                with engine.connect() as conn:
                    require_staff_database(conn)
                    conn.execute(text("SELECT profile_id FROM hub.credentials LIMIT 0"))
            yield
        finally:
            if engine is not None:
                engine.dispose()

    api = FastAPI(title="FTTC PROF DEV HUB", lifespan=lifespan, openapi_url=None)
    api.state.public_origin = public_origin
    api.state.auth_provider = "local-synthetic" if local_login else "staff"
    hosts = [urlsplit(public_origin).hostname] if public_origin else ["127.0.0.1", "localhost"]
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/auth/"):
            return JSONResponse({"detail": "Проверьте данные для входа"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @api.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError):
        return JSONResponse({"detail": "Кабинет временно недоступен. Повторите попытку позже."}, status_code=503)

    @api.middleware("http")
    async def prevent_profile_caching(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if public_origin:
            response.headers["X-Content-Type-Options"] = "nosniff"
            is_oidc = request.url.path.startswith("/api/auth/oidc/")
            response.headers["Referrer-Policy"] = "no-referrer" if is_oidc else "same-origin"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; "
                "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    @api.get("/api/health")
    async def health() -> Health:
        return Health(status="ok")

    api.include_router(auth_router(engine, local_login=local_login, itmo=bool(oidc)))
    if oidc:
        api.include_router(oidc_router(engine, oidc))
    api.include_router(access_router(engine))
    api.include_router(achievement_router(engine))
    api.include_router(reference_router(engine))
    api.include_router(plan_router(engine))
    api.include_router(annual_router(engine))
    api.include_router(draft_router(engine))
    api.include_router(meeting_router(engine))
    api.include_router(outcome_router(engine))
    api.include_router(participation_router(engine))
    api.include_router(evidence_router(engine))
    api.include_router(project_router(engine))
    api.include_router(colleague_router(engine))
    api.include_router(notification_router(engine))
    api.include_router(catalog_router(engine))
    api.include_router(recommendation_router(engine))

    @api.get("/", include_in_schema=False)
    def start_page():
        if engine is None:
            return FileResponse(static / "index.html", headers={"Cache-Control": "no-cache"})
        return frontend_page()

    @api.get("/recommendations/{object_id:uuid}", include_in_schema=False)
    @api.get("/references", include_in_schema=False)
    @api.get("/plans", include_in_schema=False)
    @api.get("/team", include_in_schema=False)
    @api.get("/outcomes", include_in_schema=False)
    @api.get("/outcomes/{object_id:uuid}", include_in_schema=False)
    @api.get("/meetings", include_in_schema=False)
    @api.get("/meetings/{object_id:uuid}", include_in_schema=False)
    @api.get("/calendar", include_in_schema=False)
    @api.get("/portfolio", include_in_schema=False)
    @api.get("/portfolio/new", include_in_schema=False)
    @api.get("/portfolio/{object_id:uuid}", include_in_schema=False)
    @api.get("/participations", include_in_schema=False)
    @api.get("/participations/{object_id:uuid}", include_in_schema=False)
    @api.get("/catalogs", include_in_schema=False)
    @api.get("/catalogs/new", include_in_schema=False)
    @api.get("/catalogs/review", include_in_schema=False)
    @api.get("/catalogs/{object_id:uuid}", include_in_schema=False)
    @api.get("/colleagues", include_in_schema=False)
    @api.get("/notifications/{object_id:uuid}", include_in_schema=False)
    @api.get("/notifications", include_in_schema=False)
    @api.get("/projects", include_in_schema=False)
    @api.get("/projects/new", include_in_schema=False)
    @api.get("/projects/{object_id:uuid}", include_in_schema=False)
    def frontend_page():
        entry = static / "catalogs" / "index.html"
        if not entry.is_file():
            raise HTTPException(503, "Кабинет временно недоступен")
        return FileResponse(entry, headers={"Cache-Control": "no-cache"})

    if engine is None:
        api.mount("/", StaticFiles(directory=static, html=True))
    else:
        api.mount("/catalogs/assets", StaticFiles(directory=static / "catalogs" / "assets",
                                                  check_dir=bool(public_origin)))
    return api


app = create_app()
