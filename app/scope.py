"""Execute an object operation and its live-session scope on one connection."""
from contextlib import contextmanager

from fastapi import HTTPException, Request
from sqlalchemy import Connection, Engine, text

from .auth import SESSION_PROFILE, cookie_hash


SUPERVISED = """
    SELECT s.employee_id
    FROM hub.supervision s
    WHERE s.supervisor_id = actor.id AND 'supervisor' = ANY(actor.roles)
"""


class SessionQuery:
    def __init__(self, connection: Connection, digest: bytes, expected: str | None, provider: str):
        self.connection = connection
        self.digest = digest
        self.expected = expected
        self.provider = provider

    def rows(self, statement: str, **params):
        # Zero actor rows means expired session. A NULL object means no match.
        query = text(f"""
            WITH actor AS ({SESSION_PROFILE}
                AND (CAST(:expected_actor AS text) IS NULL OR p.id::text = :expected_actor)
            ), accessible AS ({statement})
            SELECT accessible.* FROM actor LEFT JOIN accessible ON true
            ORDER BY accessible.id
        """)
        rows = self.connection.execute(query, {
            **params, "digest": self.digest, "expected_actor": self.expected, "session_provider": self.provider,
        }).mappings().all()
        if not rows:
            raise HTTPException(401, "Требуется вход")
        return rows if rows[0]["id"] is not None else []

    def one(self, statement: str, **params):
        rows = self.rows(statement, **params)
        if not rows:
            raise HTTPException(404, "Объект недоступен")
        return dict(rows[0])


@contextmanager
def session_query(engine: Engine | None, request: Request):
    digest = cookie_hash(request)
    if engine is None or digest is None:
        raise HTTPException(401, "Требуется вход")
    with engine.begin() as connection:
        # A stale tab must not submit its form under a replacement session.
        # The optional header can only narrow the authenticated scope.
        yield SessionQuery(connection, digest, request.headers.get("X-FTTC-Profile"),
                           request.app.state.auth_provider)
