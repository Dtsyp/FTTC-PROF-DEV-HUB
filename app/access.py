"""HTTP access to the pilot objects, using the caller's live database session."""
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine

from .auth import require_local_action
from .scope import SUPERVISED, session_query


class CardEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300, pattern=r"^[^\x00]*$")


# All queries below consume the same authenticated actor CTE. A row in
# supervision represents a current assignment. Transfer updates that row.
EMPLOYEES = f"""
    SELECT item.id, item.display_name
    FROM hub.profiles item CROSS JOIN actor
    WHERE item.active AND item.id IN ({SUPERVISED})
"""
COMMENTS = f"""
    SELECT item.id, item.archived, item.staff_comment
    FROM hub.meetings item CROSS JOIN actor
    JOIN hub.meeting_comment_readers g ON g.reader_id = actor.id
    WHERE item.employee_id IN ({SUPERVISED}) AND g.meeting_id = item.id
"""
PROJECTS = """
    SELECT item.id, item.title FROM hub.projects item CROSS JOIN actor
    WHERE item.published
"""


def access_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")

    def read_routes(path: str, scoped_select: str):
        def collection(request: Request):
            with session_query(engine, request) as query:
                items = query.rows(scoped_select)
            return {"items": [dict(row) for row in items], "total": len(items)}

        def detail(object_id: UUID, request: Request):
            with session_query(engine, request) as query:
                return query.one(scoped_select + " AND item.id = :id", id=object_id)

        router.add_api_route(path, collection, methods=["GET"], name=f"list_{path[1:]}")
        router.add_api_route(path + "/{object_id}", detail, methods=["GET"], name=f"read_{path[1:]}")

    read_routes("/employees", EMPLOYEES)
    read_routes("/meeting-comments", COMMENTS)
    read_routes("/projects", PROJECTS)

    @router.patch("/catalog-cards/{object_id}")
    def edit_card(object_id: UUID, body: CardEdit, request: Request):
        require_local_action(request, "edit")
        with session_query(engine, request) as query:
            return query.one("""
                UPDATE hub.catalog_cards AS item SET title = :title
                FROM actor JOIN hub.catalog_editors e ON e.profile_id = actor.id
                WHERE item.id = :id RETURNING item.id, item.title
            """, id=object_id, title=body.title)

    return router
