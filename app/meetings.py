"""One-on-one meetings belong to the employee and their selected annual plan."""
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy import Engine

from .access import EMPLOYEES, READABLE_MEETING
from .auth import EDIT_HEADER, edit_action
from .plans import AnnualPlan, DETAIL, Input
from .scope import SUPERVISED, SessionQuery, session_query


class AnnualOption(BaseModel):
    id: UUID
    start_year: int


class AnnualOptions(BaseModel):
    items: list[AnnualOption]
    total: int


MeetingText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000,
                                              pattern=r"^[^\x00]*$")]


class MeetingCreate(Input):
    plan_id: UUID
    request_id: UUID
    meeting_date: date
    agreements: MeetingText
    staff_comment: MeetingText


class MeetingSaved(BaseModel):
    id: UUID
    created: bool


class Meeting(BaseModel):
    id: UUID
    employee_id: UUID
    plan_id: UUID | None
    start_year: int | None
    author_id: UUID | None
    author_name: str | None
    meeting_date: date | None
    agreements: str | None
    staff_comment: str
    archived: bool


class MeetingHistory(BaseModel):
    items: list[Meeting]
    total: int


ANNUAL = f"""
    SELECT p.id, p.start_year FROM hub.plans p CROSS JOIN actor
    WHERE p.owner_id = :employee AND p.owner_id IN ({SUPERVISED}) AND p.start_year IS NOT NULL
"""
HISTORY = f"""
    SELECT item.id, item.employee_id, item.plan_id, p.start_year, item.author_id,
           author.display_name AS author_name, item.meeting_date, item.agreements, item.staff_comment,
           item.archived
    FROM hub.meetings item
    LEFT JOIN hub.plans p ON p.id = item.plan_id
    LEFT JOIN hub.profiles author ON author.id = item.author_id CROSS JOIN actor
    WHERE {READABLE_MEETING}
"""


def save_meeting(query: SessionQuery, employee: UUID, body: MeetingCreate) -> MeetingSaved:
    # UPDATE/DELETE of this assignment either commits first, or waits until our transaction ends.
    query.one("""
        SELECT hub.lock_meeting_assignment(:employee, actor.id) AS id FROM actor
        WHERE 'supervisor' = ANY(actor.roles)
    """, employee=employee)
    # A separate statement rechecks the live session after any wait for the lock.
    params = {"employee": employee, **body.model_dump()}
    query.one(ANNUAL + " AND p.id = :plan_id", **params)
    created = query.rows("""
        INSERT INTO hub.meetings (employee_id, author_id, plan_id, meeting_date,
                                  agreements, staff_comment, request_id)
        SELECT :employee, actor.id, :plan_id, :meeting_date, :agreements, :staff_comment, :request_id
        FROM actor WHERE 'supervisor' = ANY(actor.roles)
        ON CONFLICT (author_id, request_id) DO NOTHING RETURNING id
    """, **params)
    if created:
        query.one("""
            INSERT INTO hub.outcome_sets (meeting_id)
            SELECT :meeting FROM actor RETURNING meeting_id AS id
        """, meeting=created[0]["id"])
        return MeetingSaved(id=created[0]["id"], created=True)

    # A concurrent winner is visible here at READ COMMITTED. Never recreate a revoked grant.
    previous = query.one(HISTORY + """
        AND item.author_id = actor.id AND item.request_id = :request_id
    """, request_id=body.request_id)
    submitted = {"employee_id": employee, **body.model_dump(exclude={"request_id"})}
    if any(previous[field] != value for field, value in submitted.items()):
        raise HTTPException(409, "Эта отправка уже сохранила встречу с другими данными")
    return MeetingSaved(id=previous["id"], created=False)


def meeting_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/employees/{employee_id}/annual-plans", response_model=AnnualOptions)
    def annual_options(employee_id: UUID, request: Request):
        with session_query(engine, request) as query:
            query.one(EMPLOYEES + " AND item.id = :id", id=employee_id)
            items = query.rows(ANNUAL, employee=employee_id)
            return {"items": items, "total": len(items)}

    @router.get("/employees/{employee_id}/annual-plans/{plan_id}", response_model=AnnualPlan)
    def comparison(employee_id: UUID, plan_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(f"""
                SELECT plan.* FROM ({DETAIL}) plan
                JOIN ({EMPLOYEES}) employee ON employee.id = plan.owner_id
                WHERE employee.id = :employee AND plan.start_year IS NOT NULL
            """, employee=employee_id, id=plan_id)

    @router.get("/employees/{employee_id}/meetings", response_model=MeetingHistory)
    def history(employee_id: UUID, request: Request):
        with session_query(engine, request) as query:
            query.one(EMPLOYEES + " AND item.id = :id", id=employee_id)
            items = query.rows(HISTORY + " AND item.employee_id = :employee", employee=employee_id)
            return {"items": items, "total": len(items)}

    @router.get("/meetings/{meeting_id}", response_model=Meeting)
    def detail(meeting_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(HISTORY + " AND item.id = :id", id=meeting_id)

    @router.post("/employees/{employee_id}/meetings", response_model=MeetingSaved, status_code=201,
                 responses={200: {"model": MeetingSaved, "description": "Эта отправка уже сохранена"}},
                 dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def create(employee_id: UUID, body: MeetingCreate, request: Request, response: Response):
        with session_query(engine, request) as query:
            receipt = save_meeting(query, employee_id, body)
            response.status_code = 201 if receipt.created else 200
            return receipt

    return router
