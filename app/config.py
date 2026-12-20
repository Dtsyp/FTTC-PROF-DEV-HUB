import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class OidcSettings:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    local_login: bool
    public_origin: str | None = None
    oidc: OidcSettings | None = None


def https_url(value: str, *, origin: bool = False) -> str:
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.query or url.fragment or "\\" in value or any(c.isspace() for c in value)
            or (origin and url.path) or url.geturl() != value):
        raise ValueError("Ожидается HTTPS-адрес без параметров и учётных данных")
    if origin:
        canonical = "https://" + url.hostname
        if url.port and url.port != 443:
            canonical += f":{url.port}"
        if canonical != value or not value.isascii():
            raise ValueError("Укажите канонический public_origin без стандартного порта и в нижнем регистре")
    return value


def read_config(path: Path) -> Settings:
    with path.open("rb") as stream:
        config = tomllib.load(stream)
    host, port = config["server"]["host"], config["server"]["port"]
    mode = config.get("auth", {}).get("mode", "pilot")
    if mode not in ("pilot", "local-synthetic", "production"):
        raise ValueError("Неизвестный режим входа")
    if mode != "production":
        if host != "127.0.0.1" or "oidc" in config:
            raise ValueError("Локальный запуск доступен только на 127.0.0.1 без OIDC")
        return Settings(host, port, mode == "local-synthetic")
    origin = https_url(config["auth"]["public_origin"], origin=True)
    oidc = None
    if "oidc" in config:
        section = config["oidc"]
        secret = os.environ.get("FTTC_OIDC_CLIENT_SECRET")
        if not secret or not section.get("client_id", "").strip() or "client_secret" in section:
            raise ValueError("Задайте client_id и переменную окружения FTTC_OIDC_CLIENT_SECRET")
        oidc = OidcSettings(https_url(section["issuer"]), section["client_id"], secret,
                            origin + "/api/auth/oidc/callback")
    return Settings(host, port, False, origin, oidc)
