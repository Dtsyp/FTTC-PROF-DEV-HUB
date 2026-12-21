"""A teacher's plan and self-report share a stable identity across catalog revisions."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from .auth import EDIT_HEADER, edit_action
from .catalogs import CatalogKind
from .plans import ActivityKind, Input, annual_only, locked_plan, require_activity_track
from .recommendations import verify as verify_recommendation
from .scope import SessionQuery, session_query


class Planning(Input):
    recommendation_id: UUID | None = None
    plan_id: UUID
    track: str
    kind: ActivityKind
    due_date: date
    card_version: int = Field(strict=True, ge=1)


class PlanVersion(Input):
    planning_version: int = Field(strict=True, ge=0)


class PlanningEdit(PlanVersion):
    track: str
    due_date: date


class Replanning(Planning, PlanVersion):
    pass


class MarkChange(Input):
    planning_version: int = Field(default=0, strict=True, ge=0)
    marked: bool = Field(strict=True)
    version: int = Field(strict=True, ge=0)


class Mark(BaseModel):
    marked: bool
    version: int
    changed_at: datetime


class PlanningEntry(BaseModel):
    version: int
    action: Literal["plan", "edit", "cancel", "replan"]
    plan_id: UUID
    start_year: int
    track: str
    track_name: str
    kind: ActivityKind
    due_date: date
    card_version: int
    changed_at: datetime


class PublishedCard(BaseModel):
    title: str
    version: int
    starts_on: date | None
    ends_on: date | None
    source_url: str


class CalendarEntry(BaseModel):
    id: UUID
    title: str
    catalog_kind: CatalogKind
    starts_on: date | None
    ends_on: date | None
    original_start: date | None
    original_end: date | None
    available: bool
    marked: bool
    due_date: date


class Participation(BaseModel):
    active: bool
    planning_version: int
    planning_history: list[PlanningEntry]
    current_card: PublishedCard | None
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
           CASE WHEN c.id IS NOT NULL THEN jsonb_build_object(
               'version', c.version, 'title', c.title, 'starts_on', c.starts_on,
               'ends_on', c.ends_on, 'source_url', c.source_url) END AS current_card,
           ARRAY(SELECT to_jsonb(h) || jsonb_build_object('start_year', y.start_year, 'track_name', tr.name)
                 FROM hub.planning_history h
                 JOIN hub.plans y ON y.id = h.plan_id JOIN taxonomy.plan_labels tr
                   ON tr.plan_id = h.plan_id AND tr.category = 'track' AND tr.code = h.track
                 WHERE h.participation_id = p.id ORDER BY h.version) AS planning_history,
           ARRAY(SELECT jsonb_build_object('version', m.version, 'marked', m.marked, 'changed_at', m.changed_at)
                 FROM hub.participation_marks m WHERE m.participation_id = p.id ORDER BY m.version) AS history
    FROM hub.participation_state p
    LEFT JOIN hub.catalog_cards c ON c.id = p.card_id AND c.published
    JOIN hub.plans plan ON plan.id = p.plan_id
    JOIN taxonomy.plan_labels t ON t.plan_id = p.plan_id AND t.category = 'track' AND t.code = p.track
    CROSS JOIN actor WHERE {OWN}
"""


BY_ID = PERSONAL + " AND p.id = :id"
STALE = "План уже изменился. Проверьте личную запись."


def check_selection(record, selection: Planning):
    # The legacy PUT can only replay the original, never restore a cancelled plan.
    if record["planning_version"] != 0:
        raise HTTPException(409, STALE)
    if any(record[field] != getattr(selection, field) for field in ('plan_id', 'track', 'kind', 'due_date')):
        raise HTTPException(409, "Мероприятие уже запланировано с другими параметрами. Откройте личную запись.")
    return record


def published_card(query: SessionQuery, card_id: UUID, card_version: int):
    card = query.one("""
        SELECT c.id, c.version FROM hub.catalog_cards c CROSS JOIN actor
        WHERE c.id = :card AND c.published AND 'teacher' = ANY(actor.roles) FOR SHARE OF c
    """, card=card_id)
    if card["version"] != card_version:
        raise HTTPException(409, "Карточка изменилась. Обновите её и проверьте срок.")


def plan_card(query: SessionQuery, card_id: UUID, selection: Planning):
    annual_only(locked_plan(query, selection.plan_id))
    by_card = PERSONAL + " AND p.card_id = :card"
    existing = query.rows(by_card, card=card_id)
    if existing:
        if selection.recommendation_id:
            published_card(query, card_id, selection.card_version)
            verify_recommendation(query, selection.recommendation_id, card_id, selection.plan_id, replay=True)
            return check_selection(query.one(by_card, card=card_id), selection)
        return check_selection(existing[0], selection)
    require_activity_track(query, selection.plan_id, selection.track)
    published_card(query, card_id, selection.card_version)
    if selection.recommendation_id:
        verify_recommendation(query, selection.recommendation_id, card_id, selection.plan_id)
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


def locked_participation(query: SessionQuery, record_id: UUID, expected: int, target: UUID | None = None):
    # Serialize with marks and track selection, including moves between two years.
    first = query.one(f"""
        SELECT p.id, p.plan_id FROM hub.participation_state p CROSS JOIN actor
        WHERE p.id = :id AND {OWN}
    """, id=record_id)
    source = first["plan_id"]
    for plan_id in sorted({source, target or source}):
        annual_only(locked_plan(query, plan_id))
    # A fresh statement after waiting rechecks both the session and the effective plan.
    current = query.one(BY_ID, id=record_id)
    if current["plan_id"] != source or current["planning_version"] != expected:
        raise HTTPException(409, STALE)
    return current


def change_plan(query: SessionQuery, record_id: UUID, body: PlanVersion):
    target = body.plan_id if isinstance(body, Replanning) else None
    current = locked_participation(query, record_id, body.planning_version, target)
    if current["marked"]:
        raise HTTPException(409, "Участие уже отмечено. Если это ошибка, сначала снимите отметку.")
    if current["active"] == isinstance(body, Replanning):
        raise HTTPException(409, STALE)

    choice = {key: current[key] for key in ("plan_id", "track", "kind", "due_date")}
    choice["card_version"] = current["planned_card_version"]
    if isinstance(body, Replanning):
        action = "replan"
        require_activity_track(query, body.plan_id, body.track)
        published_card(query, current["card_id"], body.card_version)
        if body.recommendation_id:
            verify_recommendation(query, body.recommendation_id, current["card_id"], body.plan_id)
        choice.update(body.model_dump(exclude={"planning_version", "recommendation_id"}))
    elif isinstance(body, PlanningEdit):
        action = "edit"
        if current["track"] != body.track:
            require_activity_track(query, current["plan_id"], body.track)
        if current["track"] == body.track and current["due_date"] == body.due_date:
            return current
        choice.update(track=body.track, due_date=body.due_date)
    else:
        action = "cancel"

    query.one(f"""
        INSERT INTO hub.planning_changes
            (participation_id, owner_id, version, action, plan_id, track, kind, due_date, card_version)
        SELECT p.id, actor.id, :version, :action, :plan_id, :track, :kind, :due_date, :card_version
        FROM hub.catalog_participations p CROSS JOIN actor
        WHERE p.id = :id AND {OWN} RETURNING participation_id AS id
    """, id=record_id, version=body.planning_version + 1, action=action, **choice)
    return query.one(BY_ID, id=record_id)


def participation_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")
    edit = [Depends(edit_action)]

    @router.get("/participation-plans", response_model=list[ParticipationPlan])
    def plan_options(request: Request):
        with session_query(engine, request) as query:
            return query.rows("""
                SELECT plan.id, plan.start_year,
                       ARRAY(SELECT jsonb_build_object('code', t.code, 'name', t.name)
                             FROM taxonomy.plan_labels t WHERE t.plan_id = plan.id AND t.category = 'track'
                               AND t.active AND (t.code = 'learning' OR EXISTS (
                                 SELECT FROM hub.plan_tracks pt WHERE pt.plan_id = plan.id AND pt.code = t.code
                             )) ORDER BY (t.code = 'learning') DESC, t.name) AS tracks
                FROM hub.plans plan CROSS JOIN actor
                WHERE plan.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
                  AND plan.start_year IS NOT NULL AND EXISTS (SELECT FROM hub.plan_tracks WHERE plan_id = plan.id)
            """)

    @router.get("/calendar", response_model=list[CalendarEntry])
    def calendar(request: Request):
        # Use the entire published period, even when the editor cleared either
        # date. Unpublished cards contribute only the owner's original snapshot.
        with session_query(engine, request) as query:
            return query.rows(f"""
                SELECT p.id, coalesce(c.title, p.title) AS title,
                       coalesce(c.catalog_kind, p.catalog_kind) AS catalog_kind,
                       CASE WHEN c.id IS NULL THEN p.starts_on ELSE c.starts_on END AS starts_on,
                       CASE WHEN c.id IS NULL THEN p.ends_on ELSE c.ends_on END AS ends_on,
                       p.starts_on AS original_start, p.ends_on AS original_end,
                       c.id IS NOT NULL AS available, p.marked, p.due_date
                FROM hub.participation_state p
                LEFT JOIN hub.catalog_cards c ON c.id = p.card_id AND c.published
                CROSS JOIN actor WHERE {OWN} AND p.active
            """)

    @router.get("/participations", response_model=list[Participation])
    def mine(request: Request, card_id: UUID | None = None, marked_only: bool = False):
        sql = PERSONAL
        if card_id is not None:
            sql += " AND p.card_id = :card"
        if marked_only:
            sql += " AND p.active AND p.marked"
        with session_query(engine, request) as query:
            return query.rows(sql, card=card_id)

    @router.get("/participations/{record_id}", response_model=Participation)
    def detail(record_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(BY_ID, id=record_id)

    @router.put("/catalog-cards/{card_id}/participation", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def plan(card_id: UUID, body: Planning, request: Request):
        with session_query(engine, request) as query:
            return plan_card(query, card_id, body)

    @router.put("/participations/{record_id}/cancel", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def cancel_participation(record_id: UUID, body: PlanVersion, request: Request):
        with session_query(engine, request) as query:
            return change_plan(query, record_id, body)

    @router.put("/participations/{record_id}/edit", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def edit_participation(record_id: UUID, body: PlanningEdit, request: Request):
        with session_query(engine, request) as query:
            return change_plan(query, record_id, body)

    @router.put("/participations/{record_id}/replan", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def replan_participation(record_id: UUID, body: Replanning, request: Request):
        with session_query(engine, request) as query:
            return change_plan(query, record_id, body)

    @router.put("/participations/{record_id}/mark", response_model=Participation,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def set_mark(record_id: UUID, body: MarkChange, request: Request):
        with session_query(engine, request) as query:
            current = locked_participation(query, record_id, body.planning_version)
            if not current["active"]:
                raise HTTPException(409, "План отменён. Сначала запланируйте участие заново.")
            if current["marked"] == body.marked:
                return current
            if current["version"] != body.version:
                raise HTTPException(409, "Отметка уже изменилась. Проверьте текущее состояние.")
            query.one(f"""
                INSERT INTO hub.participation_marks (participation_id, version, marked)
                SELECT p.id, :version, :marked FROM hub.catalog_participations p CROSS JOIN actor
                WHERE p.id = :id AND {OWN} RETURNING participation_id AS id
            """, id=record_id, version=body.version + 1, marked=body.marked)
            return query.one(BY_ID, id=record_id)

    return router
