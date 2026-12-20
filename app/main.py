from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import access_router
from .achievements import achievement_router
from .auth import auth_router
from .catalogs import catalog_router
from .database import database_url
from .demo_auth import router as demo_login_router
from .meetings import meeting_router
from .outcomes import outcome_router
from .participations import participation_router
from .portfolio_evidence import evidence_router
from .reference_data import reference_router
from .plans import plan_router
from .plan_drafts import draft_router
from .projects import project_router
from .colleagues import colleague_router
from .notifications import notification_router
from .recommendations import recommendation_router


class Health(BaseModel):
    status: Literal["ok"]


def create_app(*, local_login: bool = False, demo_url: URL | None = None,
               public_origin: str | None = None) -> FastAPI:
    url = database_url("fttc_app") if local_login else demo_url
    engine = create_engine(url, hide_parameters=True, pool_pre_ping=True) if url else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if demo_url is not None:
            with engine.connect() as conn:
                identity = conn.execute(text("""
                    SELECT current_user, current_database(), current_setting('server_version_num')::int / 10000,
                           has_database_privilege(current_database(), 'CREATE'),
                           pg_has_role(current_user, 'fttc_migrator', 'MEMBER'),
                           has_schema_privilege('hub', 'CREATE')
                    FROM hub.profiles
                    WHERE active AND provider = 'local-synthetic'
                      AND to_regclass('taxonomy.editors') IS NOT NULL
                      AND to_regclass('hub.reminder_status') IS NOT NULL
                    LIMIT 1
                """)).one_or_none()
                if identity != ("fttc_app", "fttc_demo", 17, False, False, False):
                    raise RuntimeError("Check demo DB role, migrations and initial data")
        yield
        if engine is not None:
            engine.dispose()

    api = FastAPI(title="FTTC PROF DEV HUB", lifespan=lifespan)
    api.state.public_origin = public_origin
    if demo_url is not None:
        api.state.demo_engine = engine
        api.include_router(demo_login_router)

        @api.exception_handler(RequestValidationError)
        async def validation_error(request: Request, exc: RequestValidationError):
            if request.url.path == "/api/demo/login":
                # The default 422 body can echo the submitted password.
                return JSONResponse({"detail": "Выберите профиль и введите демопароль."}, status_code=422)
            return await request_validation_exception_handler(request, exc)
    if local_login:
        api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @api.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError):
        return JSONResponse({"detail": "База кабинета недоступна"}, status_code=503)

    @api.middleware("http")
    async def prevent_profile_caching(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @api.get("/api/health")
    async def health() -> Health:
        return Health(status="ok")

    api.include_router(auth_router(engine, local_login=local_login))
    api.include_router(access_router(engine))
    api.include_router(achievement_router(engine))
    api.include_router(reference_router(engine))
    api.include_router(plan_router(engine))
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

    static = Path(__file__).parent / "static"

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
            raise HTTPException(503, "Соберите клиент командой npm --prefix frontend run build")
        return FileResponse(entry, headers={"Cache-Control": "no-cache"})

    api.mount("/", StaticFiles(directory=static, html=True))
    return api


app = create_app()
