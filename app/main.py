from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import access_router
from .auth import LOCAL_PROVIDER, auth_router
from .catalogs import catalog_router
from .config import OidcSettings
from .database import database_url
from .meetings import meeting_router
from .oidc import oidc_router
from .participations import participation_router
from .plans import plan_router
from .projects import project_router


class Health(BaseModel):
    status: Literal["ok"]


def create_app(*, local_login: bool = False, oidc: OidcSettings | None = None) -> FastAPI:
    if local_login and oidc is not None:
        raise ValueError("Тестовый вход и OIDC не включаются одновременно")
    signs_in = local_login or oidc is not None
    engine = create_engine(database_url("fttc_app"), hide_parameters=True) if signs_in else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if engine is not None:
            engine.dispose()

    api = FastAPI(title="FTTC PROF DEV HUB", lifespan=lifespan)
    api.state.auth_provider = LOCAL_PROVIDER if local_login else oidc.issuer if oidc else None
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

    api.include_router(auth_router(engine, local_login=local_login, oidc_login=oidc is not None))
    if oidc is not None:
        api.include_router(oidc_router(engine, oidc))
    api.include_router(access_router(engine))
    api.include_router(plan_router(engine))
    api.include_router(meeting_router(engine))
    api.include_router(participation_router(engine))
    api.include_router(project_router(engine))
    api.include_router(catalog_router(engine))

    static = Path(__file__).parent / "static"

    @api.get("/meetings", include_in_schema=False)
    @api.get("/meetings/{object_id:uuid}", include_in_schema=False)
    @api.get("/portfolio", include_in_schema=False)
    @api.get("/participations", include_in_schema=False)
    @api.get("/participations/{object_id:uuid}", include_in_schema=False)
    @api.get("/catalogs", include_in_schema=False)
    @api.get("/catalogs/new", include_in_schema=False)
    @api.get("/catalogs/{object_id:uuid}", include_in_schema=False)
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
