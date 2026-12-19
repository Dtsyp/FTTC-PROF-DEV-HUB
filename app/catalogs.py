"""Manually curated catalog cards and their publication lifecycle."""
from datetime import date
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from .auth import EDIT_HEADER, edit_action
from .scope import SessionQuery, session_query


CatalogKind = Literal["internal", "external"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300,
                                         pattern=r"^[^\x00]*$")]


class CatalogFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title
    catalog_kind: CatalogKind | None
    starts_on: date | None
    ends_on: date | None
    source_url: HttpUrl | None

    @model_validator(mode="after")
    def valid_period(self) -> Self:
        if self.ends_on is not None and (self.starts_on is None or self.ends_on < self.starts_on):
            raise ValueError("Укажите начало периода и окончание не раньше начала")
        return self


class Publication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    published: bool = Field(strict=True)


class CatalogConflict(BaseModel):
    detail: str


class CardEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300, pattern=r"^[^\x00]*$")


class CardTitle(BaseModel):
    id: UUID
    title: str


class CatalogCard(CardTitle):
    version: int = Field(ge=1)
    catalog_kind: CatalogKind | None
    starts_on: date | None
    ends_on: date | None
    source_url: str | None
    published: bool
    favorite: bool
    time_group: Literal["current", "past", "unknown"]
    can_edit: bool


class CatalogList(BaseModel):
    items: list[CatalogCard]
    can_edit: bool


VIEWER = """
    SELECT actor.id, 'teacher' = ANY(actor.roles) AS teacher, (editor.profile_id IS NOT NULL) AS can_edit FROM actor
    LEFT JOIN hub.catalog_editors editor ON editor.profile_id = actor.id
"""
CARD_COLUMNS = """
    item.id, item.title, item.catalog_kind, item.starts_on, item.ends_on, item.source_url,
    item.published, item.version, viewer.can_edit,
    item.published AND viewer.teacher AND EXISTS (
        SELECT FROM hub.catalog_favorites f WHERE f.owner_id = viewer.id AND f.card_id = item.id
    ) AS favorite,
    CASE WHEN item.starts_on IS NULL THEN 'unknown'
         WHEN coalesce(item.ends_on, item.starts_on) < (now() AT TIME ZONE 'Europe/Moscow')::date
             THEN 'past'
         ELSE 'current' END AS time_group
"""
VISIBLE = "(item.published OR viewer.can_edit)"
DETAIL = f"""
    SELECT {CARD_COLUMNS} FROM ({VIEWER}) viewer
    JOIN hub.catalog_cards item ON {VISIBLE} AND item.id = :id
"""
EDITOR = "actor JOIN hub.catalog_editors editor ON editor.profile_id = actor.id"


def write_card(query: SessionQuery, statement: str, **params):
    try:
        return query.one(statement, **params)
    except IntegrityError as exc:
        if getattr(exc.orig, "diag", None) and exc.orig.diag.constraint_name == "catalog_publication":
            raise HTTPException(409, "Для публикации нужны название, вид каталога и источник") from exc
        raise


def catalog_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/catalog-cards")
    edit = [Depends(edit_action)]

    @router.get("", response_model=CatalogList)
    def list_cards(request: Request):
        # The outer actor row retains editor capability even when its catalog is empty.
        with session_query(engine, request) as query:
            return query.one(f"""
                SELECT viewer.id, viewer.can_edit, ARRAY(
                    SELECT to_jsonb(card) FROM (
                        SELECT {CARD_COLUMNS} FROM hub.catalog_cards item WHERE {VISIBLE}
                    ) card
                    ORDER BY CASE card.time_group WHEN 'current' THEN 0 WHEN 'past' THEN 1 ELSE 2 END,
                             CASE WHEN card.time_group = 'current' THEN card.starts_on END,
                             CASE WHEN card.time_group = 'past' THEN card.starts_on END DESC,
                             card.id
                ) AS items FROM ({VIEWER}) viewer
            """)

    @router.get("/{object_id}", response_model=CatalogCard)
    def get_card(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(DETAIL, id=object_id)

    def favorite(query: SessionQuery, card_id: UUID, save: bool):
        # Publication cannot change between verification and write. Resolve the
        # actor again after any wait, including for an idempotent replay.
        query.one("""
            SELECT c.id FROM hub.catalog_cards c CROSS JOIN actor
            WHERE c.id = :card AND c.published AND 'teacher' = ANY(actor.roles)
            FOR SHARE OF c
        """, card=card_id)
        if save:
            query.rows("""
                INSERT INTO hub.catalog_favorites (owner_id, card_id)
                SELECT actor.id, :card FROM actor WHERE 'teacher' = ANY(actor.roles)
                ON CONFLICT DO NOTHING RETURNING card_id AS id
            """, card=card_id)
        else:
            query.rows("""
                DELETE FROM hub.catalog_favorites f USING actor
                WHERE f.card_id = :card AND f.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
                RETURNING f.card_id AS id
            """, card=card_id)
        query.one("SELECT id FROM actor WHERE 'teacher' = ANY(roles)")

    @router.put("/{object_id}/favorite", status_code=204, dependencies=edit, openapi_extra=EDIT_HEADER)
    def save_favorite(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            favorite(query, object_id, True)

    @router.delete("/{object_id}/favorite", status_code=204, dependencies=edit, openapi_extra=EDIT_HEADER)
    def remove_favorite(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            favorite(query, object_id, False)

    @router.post("", response_model=CatalogCard, status_code=201, dependencies=edit, openapi_extra=EDIT_HEADER)
    def create_card(body: CatalogFields, request: Request):
        with session_query(engine, request) as query:
            created = query.one(f"""
                INSERT INTO hub.catalog_cards (title, catalog_kind, starts_on, ends_on, source_url)
                SELECT :title, :catalog_kind, :starts_on, :ends_on, :source_url FROM {EDITOR}
                RETURNING id
            """, **body.model_dump(mode="json"))
            return query.one(DETAIL, id=created["id"])

    @router.put("/{object_id}", response_model=CatalogCard, dependencies=edit, openapi_extra=EDIT_HEADER,
                responses={409: {
                    "model": CatalogConflict,
                    "description": "Карточку изменили либо сохранение нарушает условия публикации",
                    "headers": {"X-FTTC-Conflict": {
                        "description": "Присутствует при несовпадении версии редактируемой карточки",
                        "schema": {"type": "string", "enum": ["stale-version"]},
                    }},
                }})
    def replace_fields(object_id: UUID, version: Annotated[int, Query(ge=1)],
                       body: CatalogFields, request: Request):
        with session_query(engine, request) as query:
            current = query.one(f"""
                SELECT item.id, item.version FROM hub.catalog_cards AS item CROSS JOIN {EDITOR}
                WHERE item.id = :id FOR UPDATE OF item
            """, id=object_id)
            if current["version"] != version:
                raise HTTPException(409, "Карточку уже изменили. Откройте актуальную версию",
                                    headers={"X-FTTC-Conflict": "stale-version"})
            write_card(query, f"""
                UPDATE hub.catalog_cards AS item SET title = :title, catalog_kind = :catalog_kind,
                    starts_on = :starts_on, ends_on = :ends_on, source_url = :source_url,
                    version = item.version + 1
                FROM {EDITOR} WHERE item.id = :id RETURNING item.id
            """, id=object_id, **body.model_dump(mode="json"))
            return query.one(DETAIL, id=object_id)

    @router.put("/{object_id}/publication", response_model=CatalogCard, dependencies=edit, openapi_extra=EDIT_HEADER,
                responses={409: {"model": CatalogConflict, "description": "Заполните обязательные поля"}})
    def set_publication(object_id: UUID, body: Publication, request: Request):
        with session_query(engine, request) as query:
            write_card(query, f"""
                UPDATE hub.catalog_cards AS item SET published = :published,
                    version = item.version + CASE WHEN item.published <> :published THEN 1 ELSE 0 END
                FROM {EDITOR} WHERE item.id = :id RETURNING item.id
            """, id=object_id, published=body.published)
            return query.one(DETAIL, id=object_id)

    @router.patch("/{object_id}", response_model=CardTitle, dependencies=edit, openapi_extra=EDIT_HEADER)
    def edit_title(object_id: UUID, body: CardEdit, request: Request):
        with session_query(engine, request) as query:
            return write_card(query, f"""
                UPDATE hub.catalog_cards AS item SET title = :title, version = item.version + 1
                FROM {EDITOR} WHERE item.id = :id RETURNING item.id, item.title
            """, id=object_id, title=body.title)

    return router
