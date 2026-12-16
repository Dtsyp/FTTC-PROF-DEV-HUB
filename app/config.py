import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values


@dataclass(frozen=True)
class OidcSettings:
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    local_login: bool
    oidc: OidcSettings | None = None


def read_oidc(section: dict) -> OidcSettings:
    # The secret never lives in a committed config: it comes from .env or the server environment.
    secret = (dotenv_values(".env", interpolate=False) | dict(os.environ)).get("FTTC_OIDC_CLIENT_SECRET")
    if not secret:
        raise ValueError("Для входа через OIDC задайте FTTC_OIDC_CLIENT_SECRET")
    return OidcSettings(section["issuer"].rstrip("/"), section["client_id"], secret, section["redirect_uri"])


def read_config(path: Path) -> Settings:
    with path.open("rb") as stream:
        config = tomllib.load(stream)
    host = config["server"]["host"]
    mode = config.get("auth", {}).get("mode", "pilot")
    if mode not in ("pilot", "local-synthetic", "oidc"):
        raise ValueError("Неизвестный режим входа")
    if mode == "local-synthetic" and host != "127.0.0.1":
        raise ValueError("Для тестового входа требуется адрес 127.0.0.1")
    oidc = read_oidc(config["oidc"]) if mode == "oidc" else None
    return Settings(host, config["server"]["port"], mode == "local-synthetic", oidc)
