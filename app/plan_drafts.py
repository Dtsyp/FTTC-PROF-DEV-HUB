"""Owner-only draft projection and explicit adoption into an annual plan."""
import hashlib
import json
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from .auth import EDIT_HEADER, edit_action
from .outcomes import CURRENT, SCOPE, PublishedLine, Revision, lock, recipient_query
from .plans import Activity, DETAIL, Input, locked_plan, require_activity_track
from .scope import SessionQuery, session_query


class DraftSuggestion(PublishedLine):
    line_id: UUID
    release_id: UUID
    version: int
    revision: int
    meeting_date: date
    activity_id: UUID | None
    confirmed: bool


class DraftLink(BaseModel):
    id: UUID
    start_year: int
    plan_id: UUID | None
    available: bool


class PlanDraft(BaseModel):
    id: UUID
    start_year: int
    revision: int
    note: str
    plan_id: UUID | None
    plan_version: str | None
    lines: list[DraftSuggestion]


class DraftNote(Input):
    revision: Revision
    note: str = Field(max_length=2000, pattern=r"^[^\x00]*$")


class Choice(Input):
    line_id: UUID
    release_id: UUID
    revision: Revision
    activity: Activity | None = None


class Adoption(Input):
    plan_id: UUID
    start_year: int = Field(strict=True, ge=1000, le=9998)
    plan_version: str = Field(pattern="^[a-f0-9]{64}$")
    revision: Revision
    choices: list[Choice] = Field(min_length=1, max_length=30)


# Keep private fields out of annual_activities, the supervisor's comparison and
# the client plan cache. Every read reuses the current Meetings field allowlist.
DRAFTS = f"""
    SELECT d.id, d.start_year, d.note, d.revision, p.id AS plan_id, suggestions.lines
    FROM hub.plan_drafts d CROSS JOIN actor
    LEFT JOIN hub.plans p ON (p.owner_id, p.start_year) = (d.owner_id, d.start_year)
    CROSS JOIN LATERAL (
        SELECT coalesce(jsonb_agg(line || jsonb_build_object(
            'release_id', src.id, 'version', src.version, 'revision', src.revision,
            'meeting_date', src.meeting_date, 'activity_id', c.activity_id,
            'confirmed', coalesce((c.release_id, c.revision) = (src.id, src.revision), false)
                         OR confirm.activity_id IS NOT NULL
        ) ORDER BY src.meeting_date DESC, src.id, ord), '[]') AS lines
        FROM ({recipient_query(for_plan=True)}) src
        JOIN hub.meetings m ON m.id = src.meeting_id AND m.employee_id = d.owner_id
        JOIN hub.plans original ON original.id = m.plan_id AND original.start_year + 1 = d.start_year
        CROSS JOIN LATERAL jsonb_array_elements(src.lines) WITH ORDINALITY AS items(line, ord)
        LEFT JOIN hub.plan_choices c ON c.plan_id = p.id AND c.meeting_id = m.id
            AND c.line_id = (line->>'line_id')::uuid
        LEFT JOIN hub.plan_confirmations confirm ON confirm.activity_id = c.activity_id
            AND (confirm.release_id, confirm.revision) = (src.id, src.revision)
        WHERE src.draft_id = d.id AND src.target_year = d.start_year
            AND line->>'kind' = 'recommendation' AND line ? 'line_id'
    ) suggestions
    WHERE d.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
        AND (d.note <> '' OR jsonb_array_length(suggestions.lines) > 0)
"""


def plan_version(query: SessionQuery, plan_id: UUID) -> str:
    # A change to an activity need not touch the parent plan row.
    snapshot = query.one(DETAIL + " WHERE plan.editable", id=plan_id)
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest()


def changed():
    raise HTTPException(409, "ИПР или рекомендации изменились. Проверьте актуальные данные и повторите выбор.")


def lock_draft(query: SessionQuery, draft: UUID):
    query.one("""
        SELECT d.id FROM hub.plan_drafts d CROSS JOIN actor WHERE d.id = :draft
        AND d.owner_id = actor.id AND 'teacher' = ANY(actor.roles) FOR UPDATE OF d
    """, draft=draft)


def apply(query: SessionQuery, draft: UUID, body: Adoption):
    keys = {choice.line_id for choice in body.choices}
    if len(keys) != len(body.choices):
        raise HTTPException(422, "Строка выбрана дважды")
    # Acquire meeting locks in a fixed order, then draft and annual plan. Never
    # rely on pre-lock rights, even for a replay of an already accepted batch.
    releases = {choice.release_id for choice in body.choices}
    meetings = query.rows("""
        SELECT r.meeting_id AS id FROM hub.outcome_releases r JOIN hub.plan_deliveries x ON x.release_id = r.id
        CROSS JOIN actor WHERE x.draft_id = :draft AND r.employee_id = actor.id
            AND r.id = ANY(:releases)
    """, draft=draft, releases=list(releases))
    if len(meetings) != len(releases):
        raise HTTPException(404, "Предложение недоступно")
    for meeting in meetings:
        lock(query, meeting["id"])
    lock_draft(query, draft)
    plan = locked_plan(query, body.plan_id)
    current = query.one(DRAFTS + " AND d.id = :draft", draft=draft)
    if current["plan_id"] != plan["id"] or plan["start_year"] != body.start_year:
        changed()
    lines = {line["line_id"]: line for line in current["lines"]}
    pending = []
    for choice in body.choices:
        line = lines.get(str(choice.line_id))
        if not line or line["withdrawn"] or (line["release_id"], line["revision"]) != (
                str(choice.release_id), choice.revision):
            changed()
        activity = choice.activity
        if line["confirmed"]:
            if activity:
                prior = query.one("""
                    SELECT a.id, a.title, a.track, a.kind, a.due_date, a.description
                    FROM hub.plan_activities a JOIN hub.plan_choices c ON c.activity_id = a.id
                    WHERE a.id = :activity AND a.plan_id = :plan AND c.release_id = :release
                """, activity=line["activity_id"], plan=plan["id"], release=choice.release_id)
                if any(prior[key] != value for key, value in activity.model_dump().items()):
                    changed()
            continue
        if bool(line["activity_id"]) == bool(activity):
            changed()
        if activity:
            require_activity_track(query, plan["id"], activity.track)
        pending.append((choice, line["activity_id"]))
    if not pending:
        return
    if current["revision"] != body.revision or plan_version(query, plan["id"]) != body.plan_version:
        changed()
    for choice, existing in pending:
        params = dict(release=choice.release_id, revision=choice.revision)
        if existing:
            query.one("""
                INSERT INTO hub.plan_confirmations (activity_id, release_id, revision)
                SELECT :activity, :release, :revision FROM actor RETURNING activity_id AS id
            """, activity=existing, **params)
        else:
            added = query.one("""
                INSERT INTO hub.plan_activities (plan_id, title, kind, track, due_date, description)
                SELECT :plan, :title, :kind, :track, :due_date, :description FROM actor RETURNING id
            """, plan=plan["id"], **choice.activity.model_dump())
            query.one("""
                INSERT INTO hub.plan_choices (plan_id, meeting_id, line_id, activity_id, release_id, revision)
                SELECT :plan, r.meeting_id, :line, :activity, r.id, :revision
                FROM hub.outcome_releases r CROSS JOIN actor WHERE r.id = :release
                RETURNING activity_id AS id
            """, plan=plan["id"], line=choice.line_id, activity=added["id"], **params)


def draft_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/plan-drafts")
    edit = dict(dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER, status_code=204)

    @router.get("")
    def drafts(request: Request) -> list[DraftLink]:
        with session_query(engine, request) as query:
            return query.rows(f"""
                SELECT target.id, target.start_year, p.id AS plan_id, coalesce(live.available, false) AS available
                FROM hub.plan_drafts target CROSS JOIN actor
                LEFT JOIN hub.plans p ON (p.owner_id,p.start_year) = (target.owner_id,target.start_year)
                CROSS JOIN LATERAL (
                    SELECT bool_or(NOT (pos = ANY(changes.withdrawn))) AS available
                    {SCOPE} {CURRENT}
                    JOIN hub.plans original ON original.id = m.plan_id AND original.start_year + 1 = target.start_year
                    CROSS JOIN LATERAL unnest(r.selected) pos
                    WHERE actor.id = e.id AND r.employee_id = e.id AND r.author_id = a.id
                        AND delivery.draft_id = target.id AND r.target_year = target.start_year
                        AND NOT (pos = ANY(changes.hidden)) AND d.lines->pos->>'kind' = 'recommendation'
                ) live
                WHERE actor.id = target.owner_id AND 'teacher' = ANY(actor.roles)
                    AND (target.note <> '' OR live.available IS NOT NULL)
            """)

    @router.get("/{draft}", response_model_exclude_unset=True)
    def detail(draft: UUID, request: Request) -> PlanDraft:
        with session_query(engine, request) as query:
            row = query.one(DRAFTS + " AND d.id = :draft", draft=draft)
            return PlanDraft(**row, plan_version=plan_version(query, row["plan_id"]) if row["plan_id"] else None)

    @router.put("/{draft}/note", **edit)
    def note(draft: UUID, body: DraftNote, request: Request):
        with session_query(engine, request) as query:
            lock_draft(query, draft)
            current = query.one(DRAFTS + " AND d.id = :draft", draft=draft)
            if current["note"] == body.note:
                return
            if current["revision"] != body.revision:
                changed()
            query.one("""
                UPDATE hub.plan_drafts d SET note = :note, revision = revision + 1 FROM actor
                WHERE d.id = :draft AND d.owner_id = actor.id RETURNING d.id
            """, draft=draft, note=body.note)

    @router.post("/{draft}/apply", **edit)
    def adopt(draft: UUID, body: Adoption, request: Request):
        with session_query(engine, request) as query:
            apply(query, draft, body)

    return router
