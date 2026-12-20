"""Teacher plans share one owner/assignment scope across years and activities."""
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, require_local_action
from .reference_data import active_choices, lock_choices
from .scope import SUPERVISED, SessionQuery, session_query

OWN = "(item.owner_id = actor.id AND 'teacher' = ANY(actor.roles))"
VISIBLE = f"({OWN} OR item.owner_id IN ({SUPERVISED}))"
SUMMARY = f"""
    SELECT item.id, item.owner_id, owner.display_name AS owner_name,
           item.start_year, item.goal, period.name AS period_name,
           period.starts_on AS period_start, period.ends_on AS period_end, {OWN} AS editable
    FROM hub.plans item JOIN hub.profiles owner ON owner.id = item.owner_id
    LEFT JOIN taxonomy.plan_labels period ON period.plan_id = item.id AND period.category = 'year'
    CROSS JOIN actor
    WHERE {VISIBLE}
"""
DETAIL = f"""
    SELECT plan.*,
        (SELECT jsonb_agg(jsonb_build_object(
            'code', t.code, 'name', t.name, 'active', live.active, 'selected', t.code = 'learning' OR pt.code IS NOT NULL
         ) ORDER BY (t.code = 'learning') DESC, t.code)
         FROM taxonomy.latest live
         LEFT JOIN taxonomy.plan_labels pinned ON pinned.plan_id = plan.id
           AND pinned.category='track' AND pinned.code=live.code
         JOIN taxonomy.versions t ON t.category='track' AND t.code=live.code
           AND t.version=coalesce(pinned.version,live.version)
         LEFT JOIN hub.plan_tracks pt ON pt.code = t.code AND pt.plan_id = plan.id
         WHERE live.category='track' AND (live.active OR pt.code IS NOT NULL)
        ) AS tracks,
        COALESCE((SELECT jsonb_agg(to_jsonb(a) - 'plan_id' ORDER BY a.due_date, a.id)
                  FROM hub.annual_activities a WHERE a.plan_id = plan.id), '[]') AS activities
    FROM ({SUMMARY} AND item.id = :id) plan
"""


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanCreate(Input):
    start_year: int = Field(strict=True, ge=1000, le=9998)


class PlanEdit(Input):
    goal: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]*$")


class TrackSelection(Input):
    extra_tracks: list[str] = Field(min_length=1, max_length=3)


ActivityKind = Literal["training", "event", "project"]


Description = Annotated[
    str, StringConstraints(max_length=2000, pattern=r"^[^\x00]*$"),
    AfterValidator(lambda value: value.strip() or None),
]


class DescriptionEdit(Input):
    description: Description | None
    expected_description: Description | None


class PlanActivity(BaseModel):
    id: UUID
    track: str
    kind: ActivityKind
    title: str
    description: str | None
    due_date: date
    source: Literal["manual", "catalog"]
    result: str | None
    marked: bool
    card_id: UUID | None
    version: int | None


class ActivityDetail(PlanActivity):
    plan_id: UUID


class PlanTrack(BaseModel):
    code: str
    name: str
    selected: bool
    active: bool = True


class AnnualPlan(BaseModel):
    id: UUID
    owner_id: UUID
    owner_name: str
    start_year: int | None
    period_name: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    goal: str
    editable: bool
    tracks: list[PlanTrack]
    activities: list[PlanActivity]


class Activity(Input):
    description: Description | None = None
    track: str
    kind: ActivityKind
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300,
                                          pattern=r"^[^\x00]*$")]
    due_date: date


class Result(Input):
    result: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000,
                                            pattern=r"^[^\x00]*$")]


def locked_plan(query: SessionQuery, plan_id: UUID):
    # After the lock is acquired, subsequent statements see the last writer's commit.
    return query.one(f"""
        SELECT item.id, item.start_year FROM hub.plans item CROSS JOIN actor
        WHERE item.id = :id AND {OWN} FOR UPDATE OF item
    """, id=plan_id)


def selected_extras(query: SessionQuery, plan_id: UUID):
    return set(query.connection.scalars(text("""
        SELECT code FROM hub.plan_tracks WHERE plan_id = :id
    """), {"id": plan_id}))


def annual_only(plan):
    if plan["start_year"] is None:
        raise HTTPException(409, "У архивного ИПР не указан учебный год")


def require_activity_track(query: SessionQuery, plan_id: UUID, track: str):
    lock_choices(query)
    locked_plan(query, plan_id)
    if track not in active_choices(query, "track"):
        raise HTTPException(409, "Трек недоступен для новой активности")
    extras = selected_extras(query, plan_id)
    if not extras or track not in extras | {"learning"}:
        raise HTTPException(409, "Сохраните дополнительные треки и выберите трек из плана")


def plan_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/plans")

    @router.get("")
    def plans(request: Request):
        with session_query(engine, request) as query:
            items = query.rows(SUMMARY)
            return {"items": items, "total": len(items)}

    @router.get("/{plan_id}", response_model=AnnualPlan)
    def detail(plan_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(DETAIL, id=plan_id)

    @router.post("")
    def open_year(body: PlanCreate, request: Request, response: Response):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            lock_choices(query)
            if query.rows("""
                SELECT actor.id FROM actor JOIN taxonomy.latest v ON v.category = 'year' AND v.code = :year
                WHERE NOT v.active AND 'teacher' = ANY(actor.roles)
                AND NOT EXISTS (SELECT FROM hub.plans WHERE owner_id = actor.id AND start_year::text = :year)
            """, year=str(body.start_year)):
                raise HTTPException(409, "Этот учебный год в архиве. Выберите другой год")
            created = query.rows("""
                INSERT INTO hub.plans (owner_id, start_year, goal)
                SELECT actor.id, :year, '' FROM actor WHERE 'teacher' = ANY(actor.roles)
                ON CONFLICT (owner_id, start_year) DO NOTHING RETURNING id
            """, year=body.start_year)
            if created:
                response.status_code = 201
            # At READ COMMITTED a separate statement sees a concurrent winner.
            return query.one(SUMMARY + " AND item.owner_id = actor.id AND item.start_year = :year",
                             year=body.start_year)

    @router.patch("/{plan_id}")
    def edit_goal(plan_id: UUID, body: PlanEdit, request: Request):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            plan = locked_plan(query, plan_id)
            if plan["start_year"] is not None and not selected_extras(query, plan_id):
                raise HTTPException(409, "Сначала выберите дополнительный трек")
            return query.one(f"""
                UPDATE hub.plans AS item SET goal = :goal FROM actor
                WHERE item.id = :id AND {OWN} RETURNING item.id, item.goal
            """, id=plan_id, goal=body.goal)

    @router.put("/{plan_id}/tracks", status_code=204)
    def select_tracks(plan_id: UUID, body: TrackSelection, request: Request):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            annual_only(locked_plan(query, plan_id))
            conn = query.connection
            codes = set(body.extra_tracks)
            lock_choices(query)
            locked_plan(query, plan_id)
            available = (active_choices(query, "track").keys() - {"learning"}) | selected_extras(query, plan_id)
            if not codes <= available or len(codes) != len(body.extra_tracks):
                raise HTTPException(422, "Выберите дополнительные треки из справочника")
            params = {"id": plan_id, "codes": body.extra_tracks}
            if conn.scalar(text("""
                SELECT EXISTS (SELECT FROM hub.annual_activities WHERE plan_id = :id
                    AND track <> 'learning' AND NOT (track = ANY(:codes)))
            """), params):
                raise HTTPException(409, "Трек содержит активность и должен остаться в плане")
            conn.execute(text("""
                DELETE FROM hub.plan_tracks WHERE plan_id = :id AND NOT (code = ANY(:codes))
            """), params)
            conn.execute(text("""
                INSERT INTO hub.plan_tracks (plan_id, code)
                SELECT :id, unnest(CAST(:codes AS text[])) ON CONFLICT DO NOTHING
            """), params)

    @router.post("/{plan_id}/activities", status_code=201)
    def add_activity(plan_id: UUID, body: Activity, request: Request):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            annual_only(locked_plan(query, plan_id))
            require_activity_track(query, plan_id, body.track)
            return query.connection.execute(text("""
                INSERT INTO hub.plan_activities (plan_id, track, kind, title, due_date, description)
                VALUES (:id, :track, :kind, :title, :due_date, :description) RETURNING id
            """), {"id": plan_id, **body.model_dump()}).mappings().one()

    @router.get("/{plan_id}/activities/{activity_id}", response_model=ActivityDetail)
    def activity_detail(plan_id: UUID, activity_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(f"""
                SELECT a.* FROM ({SUMMARY} AND item.id = :plan) plan
                JOIN hub.annual_activities a ON a.plan_id = plan.id WHERE a.id = :activity
            """, plan=plan_id, activity=activity_id)

    @router.patch("/{plan_id}/activities/{activity_id}", status_code=204)
    def record_result(plan_id: UUID, activity_id: UUID, body: Result, request: Request):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            locked_plan(query, plan_id)
            query.one("""
                UPDATE hub.plan_activities SET result = :result
                WHERE id = :activity AND plan_id = :plan RETURNING id
            """, activity=activity_id, plan=plan_id, result=body.result)

    @router.put("/{plan_id}/activities/{activity_id}/description", status_code=204, openapi_extra=EDIT_HEADER,
                responses={409: {"description": "Описание изменилось после открытия формы"}})
    def edit_description(plan_id: UUID, activity_id: UUID, body: DescriptionEdit, request: Request):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            locked_plan(query, plan_id)
            current = query.one("""
                SELECT id, description FROM hub.plan_activities
                WHERE id = :activity AND plan_id = :plan FOR UPDATE
            """, activity=activity_id, plan=plan_id)
            if current["description"] == body.description:
                return
            if current["description"] != body.expected_description:
                raise HTTPException(409, "Описание уже изменено. Скопируйте черновик и откройте форму заново.")
            query.one(f"""
                UPDATE hub.plan_activities a SET description = :description
                FROM hub.plans item CROSS JOIN actor
                WHERE a.id = :activity AND a.plan_id = :plan AND item.id = a.plan_id AND {OWN}
                RETURNING a.id
            """, activity=activity_id, plan=plan_id, description=body.description)

    return router
