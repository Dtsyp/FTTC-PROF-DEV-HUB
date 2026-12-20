"""Private, versioned portfolio entries independent of catalog marks and annual plans."""
import json
import re
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator, model_validator
from sqlalchemy import Engine, text

from .track_suggestions import Acceptance, SuggestionInput, SuggestionView, calculate, decision
from .auth import EDIT_HEADER, edit_action
from .evidence import lock_owner
from .reference_data import active_choices, lock_choices
from .scope import SessionQuery, session_query

KINDS = json.loads(Path(__file__).with_name("achievement_types.json").read_text(encoding="utf-8"))
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300,
                                         pattern=r"^[^\x00]*$")]


class AchievementFields(BaseModel):
    kind: Label
    title: Label
    starts_on: date
    ends_on: date | None = None
    organization: Label
    role: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200,
                                            pattern=r"^[^\x00]*$")]
    track: Label
    link: HttpUrl | None = None

    @field_validator("kind")
    @classmethod
    def known_kind(cls, value):
        if value not in KINDS:
            raise ValueError("Выберите тип достижения из списка")
        return value

    @field_validator("starts_on", "ends_on", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if value is not None and not isinstance(value, date) and (
            not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        ):
            raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД")
        return value

    @model_validator(mode="after")
    def valid_period(self):
        if self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("Дата окончания раньше начала")
        return self

    @field_validator("link", mode="before")
    @classmethod
    def absolute_link(cls, value):
        if isinstance(value, str) and not re.fullmatch(r"https?://[^/\\\s?#]+[^\\\s\x00-\x1f]*", value, re.I):
            raise ValueError("Укажите полную HTTP- или HTTPS-ссылку")
        return value

    @field_validator("link")
    @classmethod
    def safe_link(cls, value):
        if value and len(str(value)) > 2083:
            raise ValueError("Слишком длинная ссылка после кодирования")
        if value and (value.username is not None or value.password is not None):
            raise ValueError("Ссылка должна быть без логина и пароля")
        return value


class AchievementCreate(AchievementFields):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_profile: UUID
    accepted: Acceptance | None = None


class AchievementEdit(AchievementCreate):
    version: int = Field(strict=True, ge=1, lt=2147483647)


class Achievement(AchievementFields):
    ends_on: date | None
    link: HttpUrl | None
    id: UUID
    version: int
    origin: Literal["manual"]
    kind_name: str
    track_name: str


class AchievementOptions(BaseModel):
    kinds: dict[str, str]
    tracks: dict[str, str]


OWN = """
    FROM hub.manual_achievements a
    JOIN taxonomy.achievement_values tr ON (tr.owner_id,tr.id,tr.revision) = (a.owner_id,a.id,a.version)
        AND tr.category = 'track'
    JOIN taxonomy.versions t ON (t.category,t.code,t.version) = (tr.category,tr.code,tr.version)
    JOIN taxonomy.achievement_values kr ON (kr.owner_id,kr.id,kr.revision) = (a.owner_id,a.id,a.version)
        AND kr.category = 'kind'
    JOIN taxonomy.versions k ON (k.category,k.code,k.version) = (kr.category,kr.code,kr.version)
    CROSS JOIN actor
    WHERE a.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
"""
LATEST = "SELECT DISTINCT ON (a.id) a.*, t.name AS track_name, k.name AS kind_name " + OWN
ORDER = " ORDER BY a.id, a.version DESC"
CONFLICT = "Запись уже изменилась. Откройте сохранённую версию и сверьте правки."


def present(row) -> Achievement:
    return Achievement(**row)


def current(query: SessionQuery, object_id: UUID) -> Achievement:
    return present(query.one(LATEST + " AND a.id = :id" + ORDER, id=object_id))


def save(query: SessionQuery, body: AchievementCreate, object_id: UUID | None = None) -> Achievement:
    actor = query.one("SELECT id FROM actor WHERE 'teacher' = ANY(roles) AND id = :profile",
                      profile=body.expected_profile)
    lock_owner(query.connection, actor["id"])
    lock_choices(query)
    previous = None

    version = 1
    if isinstance(body, AchievementEdit) and object_id is not None:
        # Only an existing owner's object may receive a revision. A stale edit can
        # only replay its own exact receipt, never append over a newer version.
        previous = current(query, object_id)
        if body.version > previous.version:
            raise HTTPException(409, CONFLICT)
        version = body.version + 1

    # Replaying a receipt is not a new choice. The uniqueness check below still
    # compares all fields, including object and version, before returning it.
    if not query.connection.scalar(text("SELECT 1 FROM hub.tracks WHERE code = :code"), {"code": body.track}):
        raise HTTPException(422, "Выберите действующий трек")
    if not query.connection.scalar(text("""
        SELECT 1 FROM hub.manual_achievements WHERE owner_id = :owner AND request_id = :request
    """), {"owner": actor["id"], "request": body.request_id}):
        if (not previous or body.track != previous.track) and body.track not in active_choices(query, "track"):
            raise HTTPException(422, "Выберите действующий трек")
        if (not previous or body.kind != previous.kind) and body.kind not in active_choices(query, "kind"):
            raise HTTPException(422, "Выберите действующий тип достижения")

    fields = body.model_dump(include=set(AchievementFields.model_fields))
    fields["link"] = str(body.link) if body.link else None
    # Concurrent commands for the same next version or request compete on the
    # two unique indexes. A new statement sees the winner under READ COMMITTED.
    inserted = query.connection.scalar(text("""
        INSERT INTO hub.manual_achievements
            (owner_id, id, version, request_id, kind, title, starts_on, ends_on, organization, role, track, link)
        VALUES (:owner, :id, :version, :request, :kind, :title, :starts_on, :ends_on, :organization, :role, :track, :link)
        ON CONFLICT DO NOTHING RETURNING id
    """), dict(fields, owner=actor["id"], id=object_id or uuid4(), version=version, request=body.request_id))
    if not inserted:
        receipts = query.rows("SELECT a.* " + OWN + " AND a.request_id = :request", request=body.request_id)
        if not receipts:
            raise HTTPException(409, CONFLICT)
        saved = receipts[0]
        accepted = query.connection.scalar(text("""
            SELECT decision->'accepted' FROM hub.achievement_decisions
            WHERE owner_id = :owner AND id = :id AND version = :version
        """), dict(owner=actor["id"], id=saved["id"], version=saved["version"]))
        if (accepted != (body.accepted.model_dump() if body.accepted else None)
                or saved["version"] != version or (object_id and saved["id"] != object_id)
                or any(saved[k] != v for k, v in fields.items())):
            raise HTTPException(409, "Этим запросом уже сохранены другие данные. Проверьте портфолио.")
        inserted = saved["id"]
    else:
        view = calculate(query, "achievement", body.kind, body.title)
        query.one("""
            INSERT INTO hub.achievement_decisions (owner_id, id, version, decision)
            SELECT actor.id, :id, :version, CAST(:snapshot AS jsonb)
            FROM actor WHERE actor.id = :owner AND 'teacher' = ANY(actor.roles)
            RETURNING id
        """, owner=actor["id"], id=inserted, version=version, snapshot=decision(view, body.accepted, [body.track]))
    # Re-check the session after a possible wait on the unique index. A denial
    # raises inside the transaction and rolls the write back.
    return current(query, inserted)


def achievement_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/achievements")

    @router.post("/track-suggestions")
    def suggest(body: SuggestionInput, request: Request) -> SuggestionView:
        with session_query(engine, request) as query:
            if body.object_id:
                current(query, body.object_id)
            else:
                query.one("SELECT id FROM actor WHERE 'teacher' = ANY(roles)")
            return calculate(query, "achievement", body.kind, body.title)

    @router.get("/options")
    def options(request: Request) -> AchievementOptions:
        with session_query(engine, request) as query:
            query.one("SELECT id FROM actor WHERE 'teacher' = ANY(roles)")
            return AchievementOptions(kinds=active_choices(query, "kind"), tracks=active_choices(query, "track"))

    @router.get("")
    def portfolio(request: Request) -> list[Achievement]:
        with session_query(engine, request) as query:
            items = query.rows(LATEST + ORDER)
            return sorted((present(row) for row in items), key=lambda item: item.starts_on, reverse=True)

    @router.get("/{object_id}")
    def detail(object_id: UUID, request: Request) -> Achievement:
        with session_query(engine, request) as query:
            return current(query, object_id)

    @router.post("", status_code=201, dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def create(body: AchievementCreate, request: Request) -> Achievement:
        with session_query(engine, request) as query:
            return save(query, body)

    @router.put("/{object_id}", dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def edit(object_id: UUID, body: AchievementEdit, request: Request) -> Achievement:
        with session_query(engine, request) as query:
            return save(query, body, object_id)

    return router
