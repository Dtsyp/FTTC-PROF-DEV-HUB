"""Password verification for pre-provisioned accounts only."""
import secrets
from collections.abc import Callable
from functools import lru_cache
from threading import BoundedSemaphore
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import Connection, Engine, text

hasher = PasswordHasher()
_slots = BoundedSemaphore(2)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=256)


@lru_cache(maxsize=1)
def dummy_hash():
    return hasher.hash(secrets.token_urlsafe(32))


def authenticate(engine: Engine, body: Credentials, on_success: Callable[[Connection, UUID], None]) -> None:
    # Bound simultaneous Argon2 work per worker, including unknown names.
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "Повторите попытку позже")
    try:
        with engine.begin() as conn:
            row = conn.execute(text("""
                SELECT c.profile_id, c.password_hash, c.blocked_until > clock_timestamp() AS blocked
                FROM hub.credentials c JOIN hub.profiles p ON p.id = c.profile_id
                WHERE c.login = :login AND p.active AND p.provider = 'staff' FOR UPDATE OF c
            """), {"login": body.login.strip().lower()}).mappings().one_or_none()
            allowed = row is not None and not row["blocked"]
            try:
                valid = hasher.verify(row["password_hash"] if allowed else dummy_hash(),
                                      body.password.get_secret_value())
            except VerifyMismatchError:
                valid = False
            if allowed and valid:
                conn.execute(text("""
                    UPDATE hub.credentials SET failures = 0, blocked_until = NULL WHERE profile_id = :id
                """), {"id": row["profile_id"]})
                return on_success(conn, row["profile_id"])
            if allowed:
                conn.execute(text("""
                    UPDATE hub.credentials SET
                        failures = (failures + 1) % 5,
                        blocked_until = CASE WHEN failures >= 4 THEN clock_timestamp() + interval '15 minutes' END
                    WHERE profile_id = :id
                """), {"id": row["profile_id"]})
        # Commit the counter before raising an HTTP error.
        raise HTTPException(401, "Не удалось войти. Проверьте логин и пароль или повторите попытку позже.")
    finally:
        _slots.release()
