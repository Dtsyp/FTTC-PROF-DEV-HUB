"""Transactional inbox. Store event references, never messages or contact URLs."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, edit_action
from .scope import SessionQuery, session_query


class Notice(BaseModel):
    id: UUID
    project_id: UUID
    title: str
    kind: str
    created_at: datetime
    seen: bool


def notify(query: SessionQuery, project: UUID, event: UUID, recipient: UUID, kind: str, *, owner=False):
    query.connection.execute(text("""
        INSERT INTO hub.notifications (project_id, event_id, recipient_id, kind, for_owner)
        VALUES (:project, :event, :recipient, :kind, :owner)
        ON CONFLICT (recipient_id, event_id, kind) DO NOTHING
    """), dict(project=project, event=event, recipient=recipient, kind=kind, owner=owner))


VISIBLE = """
    SELECT n.id, n.project_id, p.title, n.kind, n.created_at, n.seen
    FROM hub.notifications n JOIN hub.projects p ON p.id = n.project_id CROSS JOIN actor
    WHERE n.recipient_id = actor.id AND p.published
      AND ((n.for_owner AND p.author_id = actor.id)
        OR (NOT n.for_owner AND 'teacher' = ANY(actor.roles)))
      AND (n.kind NOT IN ('invitation','application') OR EXISTS (
          SELECT FROM hub.project_applications a WHERE a.id = n.event_id AND a.status = 'pending'
            AND (n.for_owner OR a.applicant_id = actor.id)))
      AND (n.kind <> 'transfer' OR EXISTS (
          SELECT FROM hub.project_transfers t JOIN hub.project_applications a ON a.id = t.membership_id
          WHERE t.id = n.event_id AND t.status = 'pending' AND a.applicant_id = actor.id))
"""


def notification_router(engine: Engine | None):
    router = APIRouter(prefix="/api/notifications")

    @router.get("")
    def inbox(request: Request) -> list[Notice]:
        with session_query(engine, request) as query:
            return sorted(query.rows(VISIBLE), key=lambda item: item["created_at"], reverse=True)

    @router.put("/{notice_id}/seen", status_code=204, dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def mark_seen(notice_id: UUID, request: Request):
        with session_query(engine, request) as query:
            query.one(f"""
                UPDATE hub.notifications SET seen = true WHERE id = :id
                AND id IN (SELECT id FROM ({VISIBLE}) visible) RETURNING id
            """, id=notice_id)

    return router
