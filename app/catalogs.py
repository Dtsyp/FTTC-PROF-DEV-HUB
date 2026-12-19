"""Manually curated catalog cards and their publication lifecycle."""
from datetime import date
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from .catalog_review import (
    CARD_TYPES, EDITOR, LABEL_JOIN, TRACK_NAMES, REVISION_COLUMNS, REVISION_JOIN, EditorOptions, Review, check_labels, lock_card,
    options, record, require_ready, review,
)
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
    card_type: str | None = None
    tracks: list[str] = Field(default_factory=list)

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
    title: Title


class CardTitle(BaseModel):
    id: UUID
    title: str


class CatalogCard(CardTitle):
    card_type: str | None
    tracks: list[str]
    version: int = Field(ge=1)
    catalog_kind: CatalogKind | None
    starts_on: date | None
    ends_on: date | None
    source_url: str | None
    published: bool
    favorite: bool
    time_group: Literal["current", "past", "unknown"]
    can_edit: bool


class CardDetail(CatalogCard):
    track_names: dict[str, str]
    review: Review | None = None


class ReviewItem(CatalogCard):
    review: Review


class ReviewQueue(BaseModel):
    items: list[ReviewItem]


class CatalogList(BaseModel):
    types: list[str]
    track_names: dict[str, str]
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
    SELECT {CARD_COLUMNS}, {REVISION_COLUMNS}, coalesce({TRACK_NAMES}, '{{}}') AS track_names
    FROM ({VIEWER}) viewer
    JOIN hub.catalog_cards item ON {VISIBLE} AND item.id = :id
    {REVISION_JOIN.format(permission="viewer.can_edit")}
"""
Version = Annotated[int, Query(ge=1)]
CONFLICT = {409: {
    "model": CatalogConflict,
    "description": "Карточку изменили либо сохранение нарушает условия публикации",
    "headers": {"X-FTTC-Conflict": {
        "description": "Присутствует при несовпадении версии редактируемой карточки",
        "schema": {"type": "string", "enum": ["stale-version"]},
    }},
}}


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
            result = query.one(f"""
                SELECT viewer.id, viewer.can_edit, coalesce({TRACK_NAMES}, '{{}}') AS track_names, ARRAY(
                    SELECT to_jsonb(card) FROM (
                        SELECT {CARD_COLUMNS}, rev.card_type, coalesce(rev.tracks, '{{}}') AS tracks
                        FROM hub.catalog_cards item {LABEL_JOIN} WHERE {VISIBLE}
                    ) card
                    ORDER BY CASE card.time_group WHEN 'current' THEN 0 WHEN 'past' THEN 1 ELSE 2 END,
                             CASE WHEN card.time_group = 'current' THEN card.starts_on END,
                             CASE WHEN card.time_group = 'past' THEN card.starts_on END DESC,
                             card.id
                ) AS items FROM ({VIEWER}) viewer
            """)
            result["types"] = list(dict.fromkeys(t for group in CARD_TYPES.values() for t in group))
            return result

    @router.get("/editor-options", response_model=EditorOptions)
    def editor_options(request: Request):
        with session_query(engine, request) as query:
            return options(query)

    @router.get("/review", response_model=ReviewQueue)
    def review_queue(request: Request):
        with session_query(engine, request) as query:
            result = query.one(f"""
                SELECT viewer.id, ARRAY(
                    SELECT to_jsonb(card) FROM (
                        SELECT {CARD_COLUMNS}, {REVISION_COLUMNS}
                        FROM hub.catalog_cards item {REVISION_JOIN.format(permission="true")}
                        WHERE NOT item.published
                        ORDER BY rev.recorded_at DESC NULLS LAST, item.id
                    ) card
                ) AS items FROM ({VIEWER}) viewer WHERE viewer.can_edit
            """)
            return {"items": [card | {"review": review(card)} for card in result["items"]]}

    @router.get("/{object_id}", response_model=CardDetail, response_model_exclude_unset=True)
    def get_card(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            card = query.one(DETAIL, id=object_id)
            if card["can_edit"]:
                card["review"] = review(card)
            return card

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
            fields = body.model_dump(mode="json")
            check_labels(query, fields)
            created = query.one(f"""
                INSERT INTO hub.catalog_cards (title, catalog_kind, starts_on, ends_on, source_url)
                SELECT :title, :catalog_kind, :starts_on, :ends_on, :source_url FROM {EDITOR}
                RETURNING id
            """, **fields)
            record(query, created["id"], "create", fields)
            return query.one(DETAIL, id=created["id"])

    @router.put("/{object_id}", response_model=CatalogCard, dependencies=edit, openapi_extra=EDIT_HEADER,
                responses=CONFLICT)
    def replace_fields(object_id: UUID, version: Version, body: CatalogFields, request: Request):
        with session_query(engine, request) as query:
            current = lock_card(query, object_id, version)
            fields = body.model_dump(mode="json")
            # Older clients omit the classification. Only explicit null / [] clears it.
            for key in ("card_type", "tracks"):
                if key not in body.model_fields_set:
                    fields[key] = current[key]
            check_labels(query, fields)
            if current["published"]:
                require_ready(fields)
            write_card(query, f"""
                UPDATE hub.catalog_cards AS item SET title = :title, catalog_kind = :catalog_kind,
                    starts_on = :starts_on, ends_on = :ends_on, source_url = :source_url,
                    version = item.version + 1
                FROM {EDITOR} WHERE item.id = :id RETURNING item.id
            """, id=object_id, **fields)
            record(query, object_id, "edit", fields)
            return query.one(DETAIL, id=object_id)

    @router.put("/{object_id}/publication", response_model=CatalogCard, dependencies=edit,
                openapi_extra=EDIT_HEADER, responses=CONFLICT)
    def set_publication(object_id: UUID, version: Version, body: Publication, request: Request):
        with session_query(engine, request) as query:
            current = lock_card(query, object_id, version)
            if body.published:
                require_ready(current)
            if body.published != current["published"]:
                write_card(query, f"""
                    UPDATE hub.catalog_cards AS item SET published = :published, version = item.version + 1
                    FROM {EDITOR} WHERE item.id = :id RETURNING item.id
                """, id=object_id, published=body.published)
                record(query, object_id, "publish" if body.published else "withdraw", current)
            return query.one(DETAIL, id=object_id)

    @router.patch("/{object_id}", response_model=CardTitle, dependencies=edit, openapi_extra=EDIT_HEADER,
                  responses=CONFLICT)
    def edit_title(object_id: UUID, version: Version, body: CardEdit, request: Request):
        with session_query(engine, request) as query:
            current = lock_card(query, object_id, version)
            if current["published"]:
                require_ready(current | {"title": body.title})
            result = write_card(query, f"""
                UPDATE hub.catalog_cards AS item SET title = :title, version = item.version + 1
                FROM {EDITOR} WHERE item.id = :id RETURNING item.id, item.title
            """, id=object_id, title=body.title)
            record(query, object_id, "edit", current)
            return result

    return router
