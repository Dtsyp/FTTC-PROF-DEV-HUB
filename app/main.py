from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import access_router
from .auth import auth_router
from .database import database_url
from .plans import plan_router


class Health(BaseModel):
    status: Literal["ok"]


def create_app(*, local_login: bool = False) -> FastAPI:
    engine = create_engine(database_url("fttc_app"), hide_parameters=True) if local_login else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if engine is not None:
            engine.dispose()

    api = FastAPI(title="FTTC PROF DEV HUB", lifespan=lifespan)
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

    api.include_router(auth_router(engine))
    api.include_router(access_router(engine))
    api.include_router(plan_router(engine))
    api.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return api


app = create_app()
