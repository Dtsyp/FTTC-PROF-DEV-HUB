"""Transactional inbox. Store event references, never messages or contact URLs."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, edit_action
from .outcomes import RECIPIENT
from .reminders import REMINDER_EVENTS, ReminderSetting, ReminderStatus, configure, prepare_reminders, setting
from .scope import SessionQuery, session_query


class Notice(BaseModel):
    id: UUID
    project_id: UUID | None
    title: str
    kind: str
    created_at: datetime
    seen: bool


class Destination(BaseModel):
    section: Literal["projects", "catalogs", "outcomes", "portfolio"]
    target_id: UUID


def notify(query: SessionQuery, project: UUID, event: UUID, recipient: UUID, kind: str, *, owner=False):
    query.connection.execute(text("""
        INSERT INTO hub.notifications (project_id, event_id, recipient_id, kind, for_owner)
        VALUES (:project, :event, :recipient, :kind, :owner)
        ON CONFLICT (recipient_id, event_id, kind) DO NOTHING
    """), dict(project=project, event=event, recipient=recipient, kind=kind, owner=owner))


# An event fixes the audience at publication. A fresh scope can narrow it, never
# widen it. In particular, cancelling and re-planning must not revive old changes.
EVENTS = f"""
    {REMINDER_EVENTS}
    UNION ALL
    SELECT e.id, e.kind, e.occurred_at, c.title, 'catalogs' AS section, c.id AS target_id
    FROM hub.notification_events e JOIN actor ON actor.id = e.recipient_id
    JOIN hub.catalog_cards c ON c.id = e.object_id AND c.published
    JOIN hub.participation_state p ON p.owner_id = actor.id AND p.card_id = c.id
    WHERE e.kind IN ('catalog_venue','catalog_event_format','catalog_both')
      AND 'teacher' = ANY(actor.roles) AND p.active AND p.planned_card_version < e.version
    UNION ALL
    SELECT e.id, e.kind, e.occurred_at, p.title, 'portfolio', b.id
    FROM hub.notification_events e JOIN actor ON actor.id = e.recipient_id
    JOIN evidence.current b ON b.id = e.object_id AND b.owner_id = actor.id AND b.version = e.version
    JOIN hub.catalog_participations p ON p.id = b.participation_id AND p.owner_id = actor.id
    WHERE e.kind = 'participation' AND 'teacher' = ANY(actor.roles)
      AND b.state IN ('confirmed','refused','revoked')
    UNION ALL
    SELECT e.id, e.kind, e.occurred_at, 'Открыть итоги встречи', 'outcomes', r.id
    FROM hub.notification_events e JOIN actor ON actor.id = e.recipient_id
    JOIN hub.outcome_releases r ON r.meeting_id = e.object_id AND r.version = e.version
    WHERE e.kind = 'outcome' AND r.id IN (SELECT id FROM ({RECIPIENT}) permitted)
"""


def deliver_pending(query: SessionQuery):
    # Pull delivery: the receipt itself acknowledges the event. A failed transaction
    # leaves it pending, concurrent reads race only on the existing unique key.
    approved = prepare_reminders(query)
    query.rows(f"""
        INSERT INTO hub.notifications (recipient_id, event_id, kind, for_owner)
        SELECT actor.id, e.id, e.kind, false FROM ({EVENTS}) e CROSS JOIN actor
        WHERE (e.kind <> 'event_reminder' OR EXISTS (
            SELECT FROM hub.notification_events r WHERE r.id = e.id AND r.object_id = ANY(CAST(:approved AS uuid[]))))
          AND NOT EXISTS (SELECT FROM hub.notifications n
            WHERE n.recipient_id = actor.id AND n.event_id = e.id AND n.kind = e.kind)
        ORDER BY e.id
        ON CONFLICT (recipient_id, event_id, kind) DO NOTHING RETURNING id
    """, approved=approved)


VISIBLE = f"""
    SELECT n.id, n.project_id, p.title, n.kind, n.created_at, n.seen,
           'projects' AS section, p.id AS target_id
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
    UNION ALL
    SELECT n.id, n.project_id, e.title, n.kind, e.occurred_at, n.seen, e.section, e.target_id
    FROM hub.notifications n JOIN actor ON actor.id = n.recipient_id
    JOIN ({EVENTS}) e ON e.id = n.event_id AND e.kind = n.kind
    WHERE n.project_id IS NULL
"""


def notification_router(engine: Engine | None):
    router = APIRouter(prefix="/api/notifications")

    @router.get("")
    def inbox(request: Request) -> list[Notice]:
        with session_query(engine, request) as query:
            deliver_pending(query)
            return sorted(query.rows(VISIBLE), key=lambda item: item["created_at"], reverse=True)

    @router.get("/reminder")
    def reminder_status(request: Request) -> ReminderStatus:
        with session_query(engine, request) as query:
            return setting(query)

    @router.put("/reminder", dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def set_reminder(body: ReminderSetting, request: Request) -> ReminderStatus:
        with session_query(engine, request) as query:
            return configure(query, body)

    @router.get("/{notice_id}/destination")
    def destination(notice_id: UUID, request: Request) -> Destination:
        with session_query(engine, request) as query:
            return query.one(f"SELECT * FROM ({VISIBLE}) visible WHERE id = :id", id=notice_id)

    @router.put("/{notice_id}/seen", status_code=204, dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def mark_seen(notice_id: UUID, request: Request):
        with session_query(engine, request) as query:
            query.one(f"""
                UPDATE hub.notifications SET seen = true WHERE id = :id
                AND id IN (SELECT id FROM ({VISIBLE}) visible) RETURNING id
            """, id=notice_id)

    return router
