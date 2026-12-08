import os
from typing import Literal

from dotenv import dotenv_values
from sqlalchemy import URL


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
