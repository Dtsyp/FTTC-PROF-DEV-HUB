"""Published projects and their author's private workspace."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, UrlConstraints, field_validator
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from .auth import EDIT_HEADER, edit_action
from .scope import SessionQuery, session_query


class ProjectFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]*$")]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000,
                                                   pattern=r"^[^\x00]*$")] | None = None
    contact_url: Annotated[HttpUrl, UrlConstraints(allowed_schemes=["https"], host_required=True)] | None = None

    @field_validator("contact_url", mode="before")
    @classmethod
    def absolute_link(cls, value):
        if isinstance(value, str) and (not value.lower().startswith("https://")
                                      or "\\" in value or any(c.isspace() for c in value)):
            raise ValueError("Укажите полную HTTPS-ссылку")
        return value

    @field_validator("contact_url")
    @classmethod
    def contact_without_credentials(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url and (url.username is not None or url.password is not None):
            raise ValueError("Укажите HTTPS-ссылку без логина и пароля")
        return url


class ProjectSummary(BaseModel):
    id: UUID
    title: str
    published: bool


class Project(ProjectSummary):
    description: str | None
    contact_url: str | None
    version: int
    can_edit: bool


class ProjectList(BaseModel):
    items: list[ProjectSummary]
    total: int


class ProjectPublication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    published: bool = Field(strict=True)


Version = Annotated[int, Query(ge=1)]
DETAIL = """
    SELECT p.id, p.title, p.description, p.contact_url, p.published, p.version,
           p.author_id = actor.id AS can_edit
    FROM hub.projects p CROSS JOIN actor
    WHERE p.id = :id AND (p.published OR p.author_id = actor.id)
"""


def change_project(query: SessionQuery, object_id: UUID, version: int, assignments: str, **values):
    locked = query.one("""
        SELECT p.id, p.version, p.published FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :id AND p.author_id = actor.id FOR UPDATE OF p
    """, id=object_id)
    if locked["version"] != version:
        raise HTTPException(409, "Проект изменился после открытия. Загрузите актуальную версию",
                            headers={"X-FTTC-Conflict": "stale-version"})
    if values.get("published") == locked["published"]:
        return query.one(DETAIL, id=object_id)
    try:
        query.one(f"""
            UPDATE hub.projects p SET {assignments}
            FROM actor WHERE p.id = :id AND p.author_id = actor.id RETURNING p.id
        """, id=object_id, **values)
    except IntegrityError as exc:
        if exc.orig.diag.constraint_name == "project_publication":
            raise HTTPException(409, "Для публикации укажите название, описание и ссылку для связи") from exc
        raise
    return query.one(DETAIL, id=object_id)


def project_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/projects")
    edit = [Depends(edit_action)]

    @router.get("", response_model=ProjectList)
    def list_projects(request: Request, mine: bool = False):
        scope = "p.author_id = actor.id" if mine else "p.published"
        with session_query(engine, request) as query:
            rows = query.rows(f"""
                SELECT p.id, p.title, p.published FROM hub.projects p CROSS JOIN actor WHERE {scope}
            """)
            return {"items": rows, "total": len(rows)}

    @router.get("/{object_id}", response_model=Project)
    def read_project(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(DETAIL, id=object_id)

    @router.post("", status_code=201, response_model=Project, dependencies=edit, openapi_extra=EDIT_HEADER)
    def create_project(body: ProjectFields, request: Request):
        with session_query(engine, request) as query:
            created = query.one("""
                INSERT INTO hub.projects (author_id, title, description, contact_url)
                SELECT actor.id, :title, :description, :contact_url FROM actor RETURNING id
            """, **body.model_dump(mode="json"))
            return query.one(DETAIL, id=created["id"])

    @router.put("/{object_id}", response_model=Project, dependencies=edit, openapi_extra=EDIT_HEADER,
                responses={409: {"description": "Конфликт версии или неполная опубликованная карточка"}})
    def edit_project(object_id: UUID, version: Version, body: ProjectFields, request: Request):
        with session_query(engine, request) as query:
            return change_project(query, object_id, version, """
                title = :title, description = :description, contact_url = :contact_url, version = p.version + 1
            """, **body.model_dump(mode="json"))

    @router.put("/{object_id}/publication", response_model=Project, dependencies=edit, openapi_extra=EDIT_HEADER,
                responses={409: {"description": "Конфликт версии или не заполнены поля для публикации"}})
    def publish_project(object_id: UUID, version: Version, body: ProjectPublication, request: Request):
        with session_query(engine, request) as query:
            return change_project(query, object_id, version, """
                published = :published, version = p.version + 1
            """, published=body.published)

    return router
