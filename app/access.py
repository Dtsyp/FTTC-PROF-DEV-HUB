"""HTTP access to the pilot objects, using the caller's live database session."""
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import Engine

from .scope import SUPERVISED, session_query


# All queries below consume the same authenticated actor CTE. A row in
# supervision represents a current assignment. Transfer updates that row.
EMPLOYEES = f"""
    SELECT item.id, item.display_name
    FROM hub.profiles item CROSS JOIN actor
    WHERE item.active AND item.id IN ({SUPERVISED})
"""
# Shared by the legacy comment API and the annual meeting history.
READABLE_MEETING = f"""
    item.employee_id IN ({SUPERVISED}) AND EXISTS (
        SELECT FROM hub.meeting_comment_readers g WHERE g.meeting_id = item.id AND g.reader_id = actor.id
    )
"""
COMMENTS = f"""
    SELECT item.id, item.archived, item.staff_comment
    FROM hub.meetings item CROSS JOIN actor
    WHERE {READABLE_MEETING}
"""


class Employee(BaseModel):
    id: UUID
    display_name: str


class EmployeeList(BaseModel):
    items: list[Employee]
    total: int


def access_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")

    def read_routes(path: str, scoped_select: str, collection_model=None, detail_model=None):
        def collection(request: Request):
            with session_query(engine, request) as query:
                items = query.rows(scoped_select)
            return {"items": [dict(row) for row in items], "total": len(items)}

        def detail(object_id: UUID, request: Request):
            with session_query(engine, request) as query:
                return query.one(scoped_select + " AND item.id = :id", id=object_id)

        router.add_api_route(path, collection, methods=["GET"], response_model=collection_model, name=f"list_{path[1:]}")
        router.add_api_route(path + "/{object_id}", detail, methods=["GET"], response_model=detail_model, name=f"read_{path[1:]}")

    read_routes("/employees", EMPLOYEES, EmployeeList, Employee)
    read_routes("/meeting-comments", COMMENTS)

    return router
