"""Annual self-reported planning fields, separate from achievements and meeting notes."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Engine

from .auth import EDIT_HEADER, edit_action
from .fostering import APPLICATIONS, TaskApplication, TaskAction, decide
from .plans import OWN, VISIBLE, annual_only, locked_plan
from .reference_data import CONFLICT, ReferenceValue, lock_choices
from .scope import SUPERVISED, session_query

Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=r"^[^\x00]*$")]


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["fostering", "autumn", "spring", "conference"]
    code: str = Field(min_length=1, max_length=40)
    version: int = Field(gt=0, le=2147483647, strict=True)


class AnnualFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    signed: bool | None = Field(None, strict=True)
    january: Note = ""
    june: Note = ""
    schedule: Note = ""
    other: Note = ""
    comment: Note = ""
    choices: list[Pick] = Field(default_factory=list, max_length=200)


class AnnualChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0, lt=2147483647, strict=True)
    data: AnnualFields


class AnnualDetails(BaseModel):
    version: int
    data: AnnualFields
    options: list[ReferenceValue]
    applications: list[TaskApplication]


# Read the authorisation and private values in the same statement. Preserve pinned
# versions, even after a rename or retirement, until a teacher deselects them.
DETAILS = f"""
    SELECT item.id, item.start_year, coalesce(last.version,0) AS version,
           coalesce(last.data,'{{}}') AS data,
           {APPLICATIONS} AS applications,
           ARRAY(SELECT to_jsonb(v) || jsonb_build_object('active', current.active, 'capacity', current.capacity)
                 FROM taxonomy.latest current
                 LEFT JOIN jsonb_to_recordset(last.data->'choices')
                     AS pick(category text,code text,version int)
                     ON pick.category=current.category AND pick.code=current.code
                 JOIN taxonomy.versions v ON (v.category,v.code,v.version) =
                    (current.category,current.code,coalesce(pick.version,current.version))
                 WHERE current.year=item.start_year AND (current.active OR pick.version IS NOT NULL)
                 ORDER BY v.category,v.section,v.name) AS options
    FROM hub.plans item JOIN hub.profiles owner ON item.owner_id=owner.id AND owner.active CROSS JOIN actor
    LEFT JOIN LATERAL (
        SELECT plan_id,version,data FROM taxonomy.annual_details WHERE plan_id=item.id ORDER BY version DESC LIMIT 1
    ) last ON true
    WHERE item.id=:id AND {VISIBLE}
"""


class TeamRow(BaseModel):
    id: UUID
    display_name: str
    plan_id: UUID | None
    signed: bool | None
    tracks: list[str]
    choices: list[dict[str, str]]
    applications: list[TaskApplication]


def annual_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/plans")

    @router.get("/team/annual/{year}")
    def team(year: Annotated[int, Path(ge=1000, le=9998)], request: Request) -> list[TeamRow]:
        with session_query(engine, request) as query:
            query.one("SELECT id FROM actor WHERE 'supervisor'=ANY(roles)")
            return query.rows(f"""
                SELECT employee.id, employee.display_name, p.id AS plan_id,
                    (last.data->>'signed')::boolean AS signed,
                    {APPLICATIONS} AS applications,
                    ARRAY(SELECT label.name FROM taxonomy.plan_labels label
                          WHERE label.plan_id=p.id AND label.category='track'
                            AND (label.code='learning' OR EXISTS (
                              SELECT FROM hub.plan_tracks t WHERE t.plan_id=p.id AND t.code=label.code))
                          ORDER BY (label.code='learning') DESC, label.name) AS tracks,
                    ARRAY(SELECT jsonb_build_object('category',v.category,'code',v.code,'name',v.name)
                          FROM jsonb_to_recordset(last.data->'choices') AS pick(category text,code text,version int)
                          JOIN taxonomy.versions v USING (category,code,version) ORDER BY v.category,v.name) AS choices
                FROM hub.profiles employee CROSS JOIN actor
                LEFT JOIN hub.plans p ON p.owner_id=employee.id AND p.start_year=:year
                LEFT JOIN LATERAL (
                    SELECT plan_id,version,data FROM taxonomy.annual_details WHERE plan_id=p.id ORDER BY version DESC LIMIT 1
                ) last ON true
                WHERE employee.id IN ({SUPERVISED}) AND employee.active
            """, year=year)

    @router.get("/{plan_id}/annual")
    def get_fields(plan_id: UUID, request: Request) -> AnnualDetails:
        with session_query(engine, request) as query:
            row = query.one(DETAILS, id=plan_id)
            annual_only(row)
            return AnnualDetails.model_validate(row)

    @router.put("/{plan_id}/annual", dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER,
                status_code=204)
    def change(plan_id: UUID, request: Request, body: AnnualChange):
        with session_query(engine, request) as query:
            annual_only(locked_plan(query, plan_id))
            lock_choices(query)
            saved = AnnualDetails.model_validate(query.one(DETAILS, id=plan_id))
            if saved.data == body.data:
                return
            if saved.version != body.expected_version:
                raise HTTPException(409, CONFLICT)
            selected = {(v.category, v.code, v.version) for v in body.data.choices}
            if len(selected) != len(body.data.choices):
                raise HTTPException(422, "Не повторяйте одну позицию")
            if any(("fostering", a.code, a.task_version) not in selected
                   for a in saved.applications if a.status in ("pending", "approved")):
                raise HTTPException(409, "Сначала отзовите заявку или выйдите из команды")
            if not selected <= {(v.category, v.code, v.version) for v in saved.options}:
                raise HTTPException(409, "Список изменился. Проверьте выбор для этого учебного года")
            query.one(f"""
                INSERT INTO taxonomy.annual_details(plan_id,version,author,data)
                SELECT item.id,:version,actor.id,CAST(:data AS jsonb)
                FROM hub.plans item CROSS JOIN actor WHERE item.id=:id AND {OWN}
                RETURNING plan_id AS id
            """, id=plan_id, version=saved.version + 1, data=body.data.model_dump_json())

    @router.put("/{plan_id}/fostering/{code}", dependencies=[Depends(edit_action)],
                openapi_extra=EDIT_HEADER, status_code=204)
    def allocate(plan_id: UUID, code: Annotated[str, Path(pattern=r"^(ref|fltc)_[a-z0-9_]{1,35}$")],
                 body: TaskAction, request: Request):
        with session_query(engine, request) as query:
            decide(query, plan_id, code, body)

    return router
