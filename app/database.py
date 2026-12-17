import os
from typing import Literal

from dotenv import dotenv_values
from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError


def database_url(role: Literal["fttc_app", "fttc_migrator"]) -> URL:
    """Build a SQLAlchemy URL for the specified PostgreSQL login.

    The host defaults to the local Compose database; the server image sets FTTC_DB_HOST.
    """
    settings = dotenv_values(".env", interpolate=False) | dict(os.environ)
    return URL.create(
        "postgresql+psycopg",
        username=role,
        password=settings[f"{role.upper()}_PASSWORD"],
        host=settings.get("FTTC_DB_HOST", "127.0.0.1"),
        port=int(settings["FTTC_DB_PORT"]),
        database=settings["FTTC_DB_NAME"],
    )


def demo_database_url(role: Literal["fttc_app", "fttc_migrator"]) -> URL:
    """Accept only a TLS connection for this role to the dedicated demo DB."""
    try:
        url = make_url(os.environ[f"{role.upper()}_DEMO_URL"])
    except (KeyError, ValueError, ArgumentError):
        raise ValueError(f"Set a valid demo connection for {role}") from None
    if (url.drivername not in ("postgresql", "postgresql+psycopg")
            or url.username != role or not url.password or not url.host or url.database != "fttc_demo"
            or url.query.get("sslmode") != "verify-full"
            or not set(url.query) <= {"sslmode", "sslrootcert", "channel_binding", "connect_timeout"}
            or (role == "fttc_migrator" and "-pooler." in url.host)):
        raise ValueError(f"Expected a verified TLS connection to fttc_demo as {role}")
    return url.set(drivername="postgresql+psycopg")
