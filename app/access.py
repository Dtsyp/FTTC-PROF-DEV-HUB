"""HTTP access to the pilot objects, using the caller's live database session."""
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, text

from .auth import SESSION_PROFILE, cookie_hash, require_local_action


class PlanEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]*$")


class CardEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300, pattern=r"^[^\x00]*$")


# All queries below consume the same authenticated actor CTE. A row in
# supervision represents a current assignment. Transfer updates that row.
SUPERVISED = """
    SELECT s.employee_id
    FROM hub.supervision s
    WHERE s.supervisor_id = actor.id AND 'supervisor' = ANY(actor.roles)
"""
EMPLOYEES = f"""
    SELECT item.id, item.display_name
    FROM hub.profiles item CROSS JOIN actor
    WHERE item.active AND item.id IN ({SUPERVISED})
"""
OWN_PLAN = "item.owner_id = actor.id AND 'teacher' = ANY(actor.roles)"
PLANS = f"""
    SELECT item.id, item.goal FROM hub.plans item CROSS JOIN actor
    WHERE (({OWN_PLAN}) OR item.owner_id IN ({SUPERVISED}))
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

    def authorized_rows(request: Request, statement: str, **params):
        digest = cookie_hash(request)
        if engine is None or digest is None:
            raise HTTPException(401, "Требуется вход")

        # One statement (also for PATCH) orders the decision and object access
        # at the same PostgreSQL snapshot. A LEFT JOIN distinguishes an expired
        # session (zero rows) from a valid session with no matching object.
        query = text(f"""
            WITH actor AS ({SESSION_PROFILE}), accessible AS ({statement})
            SELECT accessible.* FROM actor LEFT JOIN accessible ON true
            ORDER BY accessible.id
        """)
        with engine.begin() as connection:
            rows = connection.execute(query, {"digest": digest, **params}).mappings().all()
        if not rows:
            raise HTTPException(401, "Требуется вход")
        return rows if rows[0]["id"] is not None else []

    def one(request: Request, statement: str, **params):
        rows = authorized_rows(request, statement, **params)
        if not rows:
            raise HTTPException(404, "Объект недоступен")
        return dict(rows[0])

    def read_routes(path: str, scoped_select: str):
        def collection(request: Request):
            items = authorized_rows(request, scoped_select)
            return {"items": [dict(row) for row in items], "total": len(items)}

        def detail(object_id: UUID, request: Request):
            return one(request, scoped_select + " AND item.id = :id", id=object_id)

        router.add_api_route(path, collection, methods=["GET"], name=f"list_{path[1:]}")
        router.add_api_route(path + "/{object_id}", detail, methods=["GET"], name=f"read_{path[1:]}")

    read_routes("/employees", EMPLOYEES)
    read_routes("/plans", PLANS)
    read_routes("/meeting-comments", COMMENTS)
    read_routes("/projects", PROJECTS)

    @router.patch("/plans/{object_id}")
    def edit_plan(object_id: UUID, body: PlanEdit, request: Request):
        require_local_action(request, "edit")
        return one(request, f"""
            UPDATE hub.plans AS item SET goal = :goal
            FROM actor WHERE item.id = :id AND {OWN_PLAN}
            RETURNING item.id, item.goal
        """, id=object_id, goal=body.goal)

    @router.patch("/catalog-cards/{object_id}")
    def edit_card(object_id: UUID, body: CardEdit, request: Request):
        require_local_action(request, "edit")
        return one(request, """
            UPDATE hub.catalog_cards AS item SET title = :title
            FROM actor JOIN hub.catalog_editors e ON e.profile_id = actor.id
            WHERE item.id = :id RETURNING item.id, item.title
        """, id=object_id, title=body.title)

    return router
