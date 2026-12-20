import os
from typing import Literal

from dotenv import dotenv_values
from sqlalchemy import Connection, URL, text


def database_url(role: Literal["fttc_app", "fttc_migrator"]) -> URL:
    """Build a SQLAlchemy URL for the specified PostgreSQL login."""
    settings = dotenv_values(".env", interpolate=False) | dict(os.environ)
    host = settings.get("FTTC_DB_HOST", "127.0.0.1")
    tls = {} if host in ("127.0.0.1", "localhost") else {"sslmode": "verify-full"}
    if tls and settings.get("FTTC_DB_CA"):
        tls["sslrootcert"] = settings["FTTC_DB_CA"]
    return URL.create(
        "postgresql+psycopg",
        username=role,
        password=settings[f"{role.upper()}_PASSWORD"],
        host=host, query=tls,
        port=int(settings["FTTC_DB_PORT"]),
        database=settings["FTTC_DB_NAME"],
    )


def require_staff_database(conn: Connection):
    if conn.scalar(text("""
        SELECT current_database() = 'fttc_test' OR EXISTS (
            SELECT FROM hub.profiles WHERE provider <> 'staff'
        )
    """)):
        raise RuntimeError("Для запуска нужна отдельная БД сотрудников без тестовых профилей")
    if conn.engine.url.password in ("local-app-example", "local-migrator-example", "local-admin-example", "", None):
        raise RuntimeError("Замените пример пароля базы данных")
