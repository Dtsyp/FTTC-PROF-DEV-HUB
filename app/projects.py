"""Published projects and their author's private workspace."""
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, UrlConstraints, field_validator
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from .auth import EDIT_HEADER, edit_action
from .project_applications import application_router
from .reference_data import lock_choices
from .scope import SessionQuery, session_query


Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000,
                                                pattern=r"^[^\x00]*$")]


class ProjectSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Description | None = None
    roles: Description | None = None
    deadline: date | None = None
    track: Description | None = None


class Archive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archived: bool = Field(strict=True)


class ProjectFields(BaseModel):
    spec: ProjectSpec | None = None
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
    archived: bool | None = None
    id: UUID
    title: str
    published: bool


class Project(ProjectSummary):
    spec: ProjectSpec | None = None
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
           p.author_id = actor.id AS can_edit, s.archived,
           CASE WHEN s.project_id IS NOT NULL THEN
             jsonb_build_object('goal',s.goal,'roles',s.roles,'deadline',s.deadline,'track',s.track)
           END AS spec
    FROM hub.projects p LEFT JOIN hub.project_specs s ON s.project_id = p.id CROSS JOIN actor
    WHERE p.id = :id AND (p.published OR p.author_id = actor.id)
"""


def detail(query: SessionQuery, object_id: UUID):
    row = query.one(DETAIL, id=object_id)
    if row["spec"] is None:
        del row["spec"], row["archived"]
    return row


def save_spec(query: SessionQuery, object_id: UUID, spec: ProjectSpec | None):
    if spec is None:
        return
    lock_choices(query)
    saved = query.rows("""
        INSERT INTO hub.project_specs (project_id, goal, roles, deadline, track)
        SELECT p.id, :goal, :roles, :deadline, :track FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :id AND p.author_id = actor.id
          AND (CAST(:track AS text) IS NULL OR EXISTS (
              SELECT FROM taxonomy.latest WHERE category = 'track' AND code = :track AND active
          ) OR EXISTS (SELECT FROM hub.project_specs WHERE project_id = p.id AND track = :track))
        ON CONFLICT (project_id) DO UPDATE SET goal = excluded.goal, roles = excluded.roles,
            deadline = excluded.deadline, track = excluded.track RETURNING project_id AS id
    """, id=object_id, **spec.model_dump())
    if not saved:
        raise HTTPException(422, "Выберите трек из списка")


def change_project(query: SessionQuery, object_id: UUID, version: int, assignments: str,
                   spec: ProjectSpec | None = None, archive: bool | None = None, **values):
    locked = query.one("""
        SELECT p.id, p.version, p.published FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :id AND p.author_id = actor.id FOR UPDATE OF p
    """, id=object_id)
    archived = bool(query.rows("SELECT project_id AS id FROM hub.project_specs WHERE project_id = :id AND archived",
                               id=object_id))
    if archive is not None and archived == archive:
        return detail(query, object_id)
    if archived and archive is None:
        raise HTTPException(409, "Сначала верните проект из архива")
    if locked["version"] != version:
        raise HTTPException(409, "Проект изменился после открытия. Загрузите актуальную версию",
                            headers={"X-FTTC-Conflict": "stale-version"})
    if values.get("published") == locked["published"]:
        return detail(query, object_id)
    try:
        query.one(f"""
            UPDATE hub.projects p SET {assignments}
            FROM actor WHERE p.id = :id AND p.author_id = actor.id RETURNING p.id
        """, id=object_id, **values)
    except IntegrityError as exc:
        if exc.orig.diag.constraint_name == "project_publication":
            raise HTTPException(409, "Для публикации укажите название, описание и ссылку для связи") from exc
        raise
    if archive is not None:
        query.one("""
            INSERT INTO hub.project_specs (project_id, archived)
            SELECT p.id, :archive FROM hub.projects p CROSS JOIN actor
            WHERE p.id = :id AND p.author_id = actor.id
            ON CONFLICT (project_id) DO UPDATE SET archived = excluded.archived RETURNING project_id AS id
        """, id=object_id, archive=archive)
    save_spec(query, object_id, spec)
    return detail(query, object_id)


def project_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/projects")
    edit = [Depends(edit_action)]

    @router.get("", response_model=ProjectList, response_model_exclude_unset=True)
    def list_projects(request: Request, mine: bool = False):
        scope = "p.author_id = actor.id" if mine else "p.published"
        with session_query(engine, request) as query:
            rows = query.rows(f"""
                SELECT p.id, p.title, p.published, s.archived FROM hub.projects p
                LEFT JOIN hub.project_specs s ON s.project_id = p.id CROSS JOIN actor WHERE {scope}
            """)
            items = [dict(row) if row["archived"] else {k: row[k] for k in ("id", "title", "published")}
                     for row in rows]
            return {"items": items, "total": len(items)}

    @router.get("/tracks")
    def tracks(request: Request) -> dict[str, str]:
        with session_query(engine, request) as query:
            return {r["id"]: r["name"] for r in query.rows("SELECT code AS id, name FROM taxonomy.latest WHERE category = 'track' AND active")}

    @router.get("/{object_id}", response_model=Project, response_model_exclude_unset=True)
    def read_project(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return detail(query, object_id)

    @router.post("", status_code=201, response_model=Project, response_model_exclude_unset=True,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def create_project(body: ProjectFields, request: Request):
        with session_query(engine, request) as query:
            created = query.one("""
                INSERT INTO hub.projects (author_id, title, description, contact_url)
                SELECT actor.id, :title, :description, :contact_url FROM actor RETURNING id
            """, **body.model_dump(mode="json", exclude={"spec"}))
            save_spec(query, created["id"], body.spec)
            return detail(query, created["id"])

    @router.put("/{object_id}", response_model=Project, response_model_exclude_unset=True,
                dependencies=edit, openapi_extra=EDIT_HEADER,
                responses={409: {"description": "Конфликт версии или неполная опубликованная карточка"}})
    def edit_project(object_id: UUID, version: Version, body: ProjectFields, request: Request):
        with session_query(engine, request) as query:
            return change_project(query, object_id, version, """
                title = :title, description = :description, contact_url = :contact_url, version = p.version + 1
            """, spec=body.spec, **body.model_dump(mode="json", exclude={"spec"}))

    @router.put("/{object_id}/publication", response_model=Project, response_model_exclude_unset=True,
                dependencies=edit, openapi_extra=EDIT_HEADER,
                responses={409: {"description": "Конфликт версии или не заполнены поля для публикации"}})
    def publish_project(object_id: UUID, version: Version, body: ProjectPublication, request: Request):
        with session_query(engine, request) as query:
            return change_project(query, object_id, version, """
                published = :published, version = p.version + 1
            """, published=body.published)

    @router.put("/{object_id}/archive", response_model=Project, response_model_exclude_unset=True,
                dependencies=edit, openapi_extra=EDIT_HEADER)
    def archive_project(object_id: UUID, version: Version, body: Archive, request: Request):
        with session_query(engine, request) as query:
            return change_project(query, object_id, version, "published = false, version = p.version + 1",
                                  archive=body.archived)

    router.include_router(application_router(engine))
    return router
