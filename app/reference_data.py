"""Versioned choices. Only the live assignment permits reading or appending the log."""
import re
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, edit_action
from .scope import SessionQuery, session_query

Category = Literal["track", "kind", "year", "fostering", "autumn", "spring", "conference"]
ANNUAL = {"fostering", "autumn", "spring", "conference"}
EDITOR = "actor JOIN taxonomy.editors e ON e.profile_id = actor.id"
CONFLICT = "Значение уже изменилось. Откройте последнюю версию и сверьте правки."


class Details(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int | None = Field(default=None, ge=1000, le=9998, strict=True)
    section: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")
    description: str = Field(default="", max_length=2000, pattern=r"^[^\x00]*$")
    capacity: int | None = Field(default=None, ge=1, le=10000, strict=True)
    staffing: str = Field(default="", max_length=100, pattern=r"^[^\x00]*$")


class ReferenceValue(Details):
    model_config = ConfigDict(extra="ignore")
    category: Category
    code: str
    name: str
    active: bool
    starts_on: date | None
    ends_on: date | None
    version: int


class ReferenceRevision(ReferenceValue):
    effective_on: date
    changed_at: datetime
    author: str | None


class ReferenceChange(Details):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(strict=True, ge=0, lt=2147483647)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120,
                                           pattern=r"^[^\x00-\x1f]*$")]
    active: bool = Field(strict=True)
    starts_on: date | None = None
    ends_on: date | None = None

    @model_validator(mode="after")
    def interval(self):
        if bool(self.starts_on) != bool(self.ends_on) or (self.starts_on and self.ends_on < self.starts_on):
            raise ValueError("Нужны обе границы в хронологическом порядке")
        return self


class ImportEntry(Details):
    category: Literal["track", "fostering", "autumn", "spring", "conference"]
    code: str = Field(pattern=r"^fltc_[a-z0-9_]{1,35}$")
    name: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f]+$")

    @model_validator(mode="after")
    def valid(self):
        if not self.name.strip() or (self.category in ANNUAL) != (self.year is not None):
            raise ValueError("Проверьте название и учебный год")
        if self.category == "track" and (self.section or self.description or self.staffing):
            raise ValueError("У трека нет годовых полей")
        return self


def lock_choices(query: SessionQuery):
    # The following statement gets a fresh READ COMMITTED snapshot after waiting.
    query.connection.execute(text("SELECT pg_advisory_xact_lock_shared(32, 1)"))


def active_choices(query: SessionQuery, category: Category) -> dict[str, str]:
    return dict(query.connection.execute(text("""
        SELECT code, name FROM taxonomy.latest WHERE category = :category AND active
        ORDER BY (code = 'learning') DESC, code
    """), {"category": category}).all())


def revise(query: SessionQuery, category: Category, code: str, body: ReferenceChange):
    query.one(f"SELECT actor.id FROM {EDITOR}")
    query.connection.execute(text("SELECT pg_advisory_xact_lock(32, 1)"))
    query.one(f"SELECT actor.id FROM {EDITOR}")
    previous = query.connection.execute(text("""
        SELECT * FROM taxonomy.latest WHERE category = :category AND code = :code
    """), dict(category=category, code=code)).mappings().one_or_none()
    if (previous["version"] if previous else 0) != body.expected_version:
        raise HTTPException(409, CONFLICT)
    if (category in ANNUAL) != (body.year is not None):
        raise HTTPException(422, "Укажите учебный год для годового списка")
    if category not in ANNUAL and (body.description or body.section or body.staffing):
        raise HTTPException(422, "Дополнительные сведения доступны только для годового списка")
    if body.capacity is not None:
        if category != "fostering":
            raise HTTPException(422, "Лимит мест доступен только для задач Fostering")
        occupied = query.connection.scalar(text("""
            SELECT occupied FROM taxonomy.task_places WHERE code=:code
        """), {"code": code}) or 0
        if body.capacity < occupied:
            raise HTTPException(409, f"Уже занято мест: {occupied}. Сначала измените состав команды")
    if category == "year":
        if not code.isascii() or not code.isdecimal() or len(code) != 4 or not 1000 <= int(code) <= 9998:
            raise HTTPException(422, "Укажите год начала от 1000 до 9998")
        if body.starts_on is None and (not previous or previous["starts_on"] is not None):
            raise HTTPException(422, "Укажите обе границы периода")
        if body.starts_on and body.starts_on.year != int(code):
            raise HTTPException(422, "Год начала периода должен совпадать с кодом")
    elif category in ANNUAL or category == "track":
        if body.starts_on or (not previous and not re.fullmatch(r"(?:ref|fltc)_[a-z0-9_]{1,35}", code)):
            raise HTTPException(422, "Недопустимый код или границы периода")
        if previous and body.year != previous["year"]:
            raise HTTPException(422, "Создайте новую запись для другого учебного года")
        if body.active and query.connection.scalar(text("""
            SELECT EXISTS(SELECT FROM taxonomy.versions WHERE category=:category
                AND code<>:code AND year IS NOT DISTINCT FROM CAST(:year AS int)
                AND lower(trim(name))=lower(:name))
        """), dict(category=category, code=code, year=body.year, name=body.name)):
            raise HTTPException(409, "Такое название уже есть в истории другой позиции. Выберите другое название")
    elif not previous or body.starts_on:
        raise HTTPException(422, "Выберите существующий код без границ периода")
    if not body.active and category == "track":
        if code == "learning" or not active_choices(query, "track").keys() - {"learning", code}:
            raise HTTPException(409, "Оставьте обязательный Learning и хотя бы один дополнительный трек")
    fields = body.model_dump(exclude={"expected_version"})
    if previous and (category != "year" or previous["author"]) and all(previous[key] == value for key, value in fields.items()):
        return
    query.one(f"""
        INSERT INTO taxonomy.versions (category, code, version, name, active, starts_on, ends_on, author, year, section, description, staffing, capacity)
        SELECT :category, :code, :version, :name, :active, :starts_on, :ends_on, actor.id,
               :year, :section, :description, :staffing, :capacity FROM {EDITOR}
        RETURNING author AS id
    """, category=category, code=code, version=body.expected_version + 1, **fields)


def reference_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/references")

    @router.post("/import", dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def load_entries(entries: Annotated[list[ImportEntry], Field(min_length=1, max_length=200)],
                     request: Request, retire_placeholders: bool = False) -> dict[str, int]:
        with session_query(engine, request) as query:
            query.one(f"SELECT actor.id FROM {EDITOR}")
            query.connection.execute(text("SELECT pg_advisory_xact_lock(32, 1)"))
            query.one(f"SELECT actor.id FROM {EDITOR}")
            created = retired = 0
            for entry in entries:
                if query.connection.scalar(text("""
                    SELECT 1 FROM taxonomy.latest WHERE category=:category AND code=:code
                """), dict(category=entry.category, code=entry.code)):
                    continue  # Repeated imports never overwrite edits or reactivate archived values.
                body = ReferenceChange(expected_version=0, active=True,
                                       **entry.model_dump(exclude={"code", "category"}))
                revise(query, entry.category, entry.code, body)
                created += 1
            if retire_placeholders and any(e.category == "track" for e in entries):
                for row in query.connection.execute(text("""
                    SELECT code, name, version FROM taxonomy.latest WHERE category='track'
                        AND active AND author IS NULL AND code IN ('extra_1','extra_2','extra_3')
                        AND name IN ('Дополнительный трек ' || right(code,1), 'Тестовый трек ' || right(code,1))
                """)).mappings().all():
                    revise(query, "track", row["code"], ReferenceChange(
                        name=row["name"], expected_version=row["version"], active=False))
                    retired += 1
            return {"created": created, "skipped": len(entries) - created, "retired": retired}

    @router.get("/years")
    def years(request: Request) -> list[ReferenceValue]:
        with session_query(engine, request) as query:
            return query.rows("""
                SELECT v.code AS id, v.* FROM taxonomy.latest v CROSS JOIN actor
                WHERE v.category = 'year' AND v.active AND v.author IS NOT NULL AND 'teacher' = ANY(actor.roles)
            """)

    @router.get("/{category}")
    def history(category: Category, request: Request) -> list[ReferenceRevision]:
        with session_query(engine, request) as query:
            return query.one(f"""
                SELECT actor.id, coalesce(jsonb_agg(to_jsonb(v) || jsonb_build_object('author', p.display_name)
                    ORDER BY (v.code = 'learning') DESC, v.code, v.version DESC)
                    FILTER (WHERE v.code IS NOT NULL), '[]') AS items
                FROM {EDITOR} LEFT JOIN taxonomy.versions v ON v.category = :category
                LEFT JOIN hub.profiles p ON p.id = v.author GROUP BY actor.id
            """, category=category)["items"]

    @router.put("/{category}/{code}", dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER,
                status_code=204)
    def change(category: Category, code: str, body: ReferenceChange, request: Request):
        with session_query(engine, request) as query:
            revise(query, category, code, body)

    return router
