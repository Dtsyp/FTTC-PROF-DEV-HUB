"""Producers enqueue references on the same connection as the business write."""
from uuid import UUID

from sqlalchemy import Connection, text


def enqueue(conn: Connection, kind: str, object_id: UUID, version: int, recipients: list[UUID]):
    if recipients:
        conn.execute(text("""
            INSERT INTO hub.notification_events (recipient_id, kind, object_id, version)
            SELECT recipient, :kind, :object, :version FROM unnest(CAST(:recipients AS uuid[])) recipient
            ON CONFLICT (recipient_id, kind, object_id, version) DO NOTHING
        """), dict(recipients=recipients, kind=kind, object=object_id, version=version))
