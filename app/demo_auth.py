"""The public demo sign-in operation, also used for offline OpenAPI generation."""
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, SecretStr

from .auth import LocalLogin, issue_session

router = APIRouter()


class DemoLogin(LocalLogin):
    password: SecretStr


class LoginError(BaseModel):
    detail: str


@router.post("/api/demo/login", status_code=204, response_class=Response,
             openapi_extra={"parameters": [{"name": "X-FTTC-Action", "in": "header", "required": True,
                                            "schema": {"type": "string", "enum": ["session"]}}]},
             responses={status: {"model": LoginError} for status in (401, 403, 413, 415, 422, 503)})
def demo_login(body: DemoLogin, request: Request) -> Response:
    provided = body.password.get_secret_value()
    if not provided.isascii() or not secrets.compare_digest(provided.encode("ascii"), request.app.state.demo_password):
        raise HTTPException(401, "Неверный демопароль. Проверьте пароль из приглашения.")
    response = Response(status_code=204)
    issue_session(request.app.state.demo_engine, body.account, request, response)
    return response
