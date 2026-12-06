"""A teacher's plan and self-report share a stable identity across catalog revisions."""
from datetime import date, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from .auth import EDIT_HEADER, edit_action
from .catalogs import CatalogKind
from .plans import ActivityKind, Input, annual_only, locked_plan, require_activity_track
from .scope import SessionQuery, session_query


class Planning(Input):
    plan_id: UUID
    track: str
    kind: ActivityKind
    due_date: date
    card_version: int = Field(strict=True, ge=1)


class MarkChange(Input):
    marked: bool = Field(strict=True)
    version: int = Field(strict=True, ge=0)


class Mark(BaseModel):
    marked: bool
    version: int
    changed_at: datetime


class Participation(BaseModel):
    id: UUID
    card_id: UUID
    plan_id: UUID
    start_year: int
    track: str
    track_name: str
    kind: ActivityKind
    due_date: date
    title: str
    catalog_kind: CatalogKind
    source_url: str
    starts_on: date | None
    ends_on: date | None
    card_version: int
    planned_at: datetime
    marked: bool
    version: int
    history: list[Mark]


class TrackOption(BaseModel):
    code: str
    name: str


class ParticipationPlan(BaseModel):
    id: UUID
    start_year: int
    tracks: list[TrackOption]


OWN = "p.owner_id = actor.id AND 'teacher' = ANY(actor.roles)"
PERSONAL = f"""
    SELECT p.*, plan.start_year, t.name AS track_name,
           ARRAY(SELECT jsonb_build_object('version', m.version, 'marked', m.marked, 'changed_at', m.changed_at)
                 FROM hub.participation_marks m WHERE m.participation_id = p.id ORDER BY m.version) AS history
    FROM hub.current_participations p
    JOIN hub.plans plan ON plan.id = p.plan_id
    JOIN hub.tracks t ON t.code = p.track
    CROSS JOIN actor WHERE {OWN}
"""


def check_selection(record, selection: Planning):
    if any(record[field] != getattr(selection, field) for field in ('plan_id', 'track', 'kind', 'due_date')):
        raise HTTPException(409, "Мероприятие уже запланировано с другими параметрами. Откройте личную запись.")
    return record


def plan_card(query: SessionQuery, card_id: UUID, selection: Planning):
    annual_only(locked_plan(query, selection.plan_id))
    by_card = PERSONAL + " AND p.card_id = :card"
    existing = query.rows(by_card, card=card_id)
    if existing:
        return check_selection(existing[0], selection)
    require_activity_track(query, selection.plan_id, selection.track)
    card = query.one("""
        SELECT c.id, c.version FROM hub.catalog_cards c CROSS JOIN actor
        WHERE c.id = :card AND c.published AND 'teacher' = ANY(actor.roles) FOR SHARE OF c
    """, card=card_id)
    if card["version"] != selection.card_version:
        raise HTTPException(409, "Карточка изменилась. Обновите её и проверьте срок.")
    query.rows("""
        INSERT INTO hub.catalog_participations (owner_id, plan_id, card_id, track, kind, due_date,
                                               title, catalog_kind, source_url, starts_on, ends_on, card_version)
        SELECT actor.id, plan.id, c.id, :track, :kind, :due_date,
               c.title, c.catalog_kind, c.source_url, c.starts_on, c.ends_on, c.version
        FROM actor JOIN hub.plans plan ON plan.owner_id = actor.id AND plan.id = :plan_id
        JOIN hub.catalog_cards c ON c.id = :card AND c.published AND c.version = :card_version
        WHERE 'teacher' = ANY(actor.roles)
        ON CONFLICT (owner_id, card_id) DO NOTHING RETURNING id
    """, card=card_id, **selection.model_dump())
    # Conflicting inserts into different plans can wait for each other in the unique index.
    return check_selection(query.one(by_card, card=card_id), selection)


def participation_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")
    edit = [Depends(edit_action)]

    @router.get("/participation-plans", response_model=list[ParticipationPlan])
    def plan_options(request: Request):
        with session_query(engine, request) as query:
            return query.rows("""
                SELECT plan.id, plan.start_year,
                       ARRAY(SELECT jsonb_build_object('code', t.code, 'name', t.name)
                             FROM hub.tracks t WHERE t.code = 'learning' OR EXISTS (
                                 SELECT FROM hub.plan_tracks pt WHERE pt.plan_id = plan.id AND pt.code = t.code
                             ) ORDER BY (t.code = 'learning') DESC, t.name) AS tracks
                FROM hub.plans plan CROSS JOIN actor
                WHERE plan.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
                  AND plan.start_year IS NOT NULL AND EXISTS (SELECT FROM hub.plan_tracks WHERE plan_id = plan.id)
            """)

    @router.get("/participations", response_model=list[Participation])
    def mine(request: Request, card_id: UUID | None = None, marked_only: bool = False):
        sql = PERSONAL
        if card_id is not None:
            sql += " AND p.card_id = :card"
        if marked_only:
            sql += " AND p.marked"
        with session_query(engine, request) as query:
            return query.rows(sql, card=card_id)

    @router.get("/participations/{record_id}", response_model=Participation)
    def detail(record_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(PERSONAL + " AND p.id = :id", id=record_id)

    @router.put("/catalog-cards/{card_id}/participation", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def plan(card_id: UUID, body: Planning, request: Request):
        with session_query(engine, request) as query:
            return plan_card(query, card_id, body)

    @router.put("/participations/{record_id}/mark", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def set_mark(record_id: UUID, body: MarkChange, request: Request):
        with session_query(engine, request) as query:
            query.one(f"""
                SELECT plan.id FROM actor JOIN hub.catalog_participations p ON {OWN}
                JOIN hub.plans plan ON plan.id = p.plan_id WHERE p.id = :id FOR UPDATE OF plan
            """, id=record_id)
            # A fresh READ COMMITTED statement sees the preceding holder's last mark.
            by_id = PERSONAL + " AND p.id = :id"
            current = query.one(by_id, id=record_id)
            if current["marked"] == body.marked:
                return current
            if current["version"] != body.version:
                raise HTTPException(409, "Отметка уже изменилась. Проверьте текущее состояние.")
            query.one(f"""
                INSERT INTO hub.participation_marks (participation_id, version, marked)
                SELECT p.id, :version, :marked FROM hub.catalog_participations p CROSS JOIN actor
                WHERE p.id = :id AND {OWN} RETURNING participation_id AS id
            """, id=record_id, version=body.version + 1, marked=body.marked)
            return query.one(by_id, id=record_id)

    return router
