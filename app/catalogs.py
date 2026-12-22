"""Manually curated catalog cards and their publication lifecycle."""
import json
import re
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator, model_validator
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from .catalog_review import (
    CARD_TYPES, EDITOR, LABEL_JOIN, REVISION_COLUMNS, REVISION_JOIN, TRACK_NAMES,
    EditorOptions, Review, check_labels, lock_card, options, record, require_ready, review,
)
from .reference_data import lock_choices
from .track_suggestions import Acceptance, SuggestionInput, SuggestionView, calculate, decision
from .auth import EDIT_HEADER, edit_action
from .scope import SessionQuery, session_query


CatalogKind = Literal["internal", "external"]
# Reviewed, bidirectional equivalents; never infer links between different event types.
CATALOG_SYNONYMS = json.dumps([
    {"words": " ".join(group), "alternatives": " | ".join(group)}
    for group in json.loads(Path(__file__).with_name("catalog_synonyms.json").read_text(encoding="utf-8"))
], ensure_ascii=False)
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300,
                                         pattern=r"^[^\x00]*$")]


class CatalogFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title
    catalog_kind: CatalogKind | None
    starts_on: date | None
    ends_on: date | None
    source_url: HttpUrl | None
    venue: Title | None = None
    event_format: Title | None = Field(default=None, max_length=100)
    registration_until: date | None = None
    card_type: str | None = None
    tracks: list[str] = Field(default_factory=list)
    accepted: Acceptance | None = None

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


class SavedCard(CatalogCard):
    venue: str | None = None
    event_format: str | None = None
    registration_until: date | None


class CardDetail(SavedCard):
    track_names: dict[str, str]
    review: Review | None = None


class ReviewItem(CatalogCard):
    review: Review


class ReviewQueue(BaseModel):
    items: list[ReviewItem]


FilterValue = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[^\x00]+$")]


class CatalogSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(default="", max_length=300, pattern=r"^[^\x00]*$")
    sort: Literal["date", "relevance", "title"] = "date"
    kind: CatalogKind | None = None
    favorites: bool = Field(default=False, strict=True)
    dates: Literal["current", "past", "unknown"] | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    types: list[FilterValue] = Field(default_factory=list, max_length=32)
    tracks: list[FilterValue] = Field(default_factory=list, max_length=32)

    @field_validator("starts_on", "ends_on", mode="before")
    @classmethod
    def calendar_day(cls, value):
        if value is None:
            return None
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Укажите календарную дату в формате ГГГГ-ММ-ДД")
        return value

    @model_validator(mode="after")
    def valid_dates(self) -> Self:
        if self.starts_on and self.ends_on and self.starts_on > self.ends_on:
            raise ValueError("Дата окончания не может быть раньше начала периода")
        if self.dates == "unknown" and (self.starts_on or self.ends_on):
            raise ValueError("Для поиска без даты очистите границы периода")
        return self


class CatalogList(BaseModel):
    total: int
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


def find_cards(query: SessionQuery, filters: CatalogSearch) -> dict:
    # Outer actor row preserves permissions and dictionaries for an empty result.
    # pg_c_utf8 (PostgreSQL 17) gives consistent Cyrillic case mapping even under C.
    result = query.one(f"""
        SELECT viewer.id, viewer.can_edit, coalesce({TRACK_NAMES}, '{{}}') AS track_names, ARRAY(
            WITH synonym_rules AS MATERIALIZED (
                SELECT to_tsvector('russian', phrase.words) || to_tsvector('english', phrase.words) AS document,
                       to_tsquery('russian', phrase.alternatives) || to_tsquery('english', phrase.alternatives) AS query
                FROM jsonb_to_recordset(CAST(:synonyms AS jsonb)) AS phrase(words text, alternatives text)
            ), tokens AS MATERIALIZED (
                SELECT original.word, original.query || coalesce((
                    SELECT CAST(string_agg('(' || rule.query::text || ')', ' | ') AS tsquery)
                    FROM synonym_rules rule WHERE rule.document @@ original.query
                ), ''::tsquery) AS query
                FROM (
                    SELECT word, plainto_tsquery('russian', lower(word COLLATE "pg_c_utf8"))
                                 || plainto_tsquery('english', lower(word COLLATE "pg_c_utf8")) AS query
                    FROM unnest(CAST(:words AS text[])) AS input(word)
                ) original
            )
            SELECT to_jsonb(card) - 'document' FROM (
                SELECT {CARD_COLUMNS}, rev.card_type, coalesce(rev.tracks, '{{}}') AS tracks,
                       search.document
                FROM hub.catalog_cards item {LABEL_JOIN}
                LEFT JOIN hub.catalog_logistics loc ON loc.card_id = item.id AND loc.version = item.version
                CROSS JOIN LATERAL (
                    SELECT CASE WHEN cardinality(CAST(:words AS text[])) = 0 THEN ''::tsvector ELSE
                        setweight(to_tsvector('russian', lower(item.title COLLATE "pg_c_utf8")), 'A')
                        || setweight(to_tsvector('english', lower(item.title COLLATE "pg_c_utf8")), 'A')
                        || setweight(to_tsvector('russian', lower(concat_ws(' ', rev.card_type, loc.venue,
                            loc.event_format, (
                                SELECT string_agg(t.name, ' ' ORDER BY t.code) FROM taxonomy.latest t
                                WHERE t.category = 'track' AND t.code = ANY(rev.tracks)
                            )) COLLATE "pg_c_utf8")), 'B')
                        || setweight(to_tsvector('english', lower(concat_ws(' ', rev.card_type, loc.venue,
                            loc.event_format, (
                                SELECT string_agg(t.name, ' ' ORDER BY t.code) FROM taxonomy.latest t
                                WHERE t.category = 'track' AND t.code = ANY(rev.tracks)
                            )) COLLATE "pg_c_utf8")), 'B') END AS document
                ) search WHERE {VISIBLE}
            ) card
            WHERE (CAST(:kind AS text) IS NULL OR card.catalog_kind = :kind)
              AND (NOT :favorites OR card.favorite)
              AND (CAST(:dates AS text) IS NULL OR card.time_group = :dates)
              AND (CAST(:starts_on AS date) IS NULL OR coalesce(card.ends_on, card.starts_on) >= :starts_on)
              AND (CAST(:ends_on AS date) IS NULL OR card.starts_on <= :ends_on)
              AND (cardinality(CAST(:types AS text[])) = 0
                   OR coalesce(card.card_type, 'none') = ANY(CAST(:types AS text[])))
              AND (cardinality(CAST(:tracks AS text[])) = 0 OR card.tracks && CAST(:tracks AS text[])
                   OR (cardinality(card.tracks) = 0 AND 'none' = ANY(CAST(:tracks AS text[]))))
              AND NOT EXISTS (
                  SELECT FROM tokens
                  WHERE strpos(lower(card.title COLLATE "pg_c_utf8"), lower(tokens.word COLLATE "pg_c_utf8")) = 0
                    AND NOT (card.document @@ tokens.query)
              )
            ORDER BY CASE WHEN :sort = 'relevance' AND cardinality(CAST(:words AS text[])) > 0 THEN
                         ts_rank(card.document, (
                            SELECT coalesce(CAST(string_agg('(' || tokens.query::text || ')', ' & ')
                                FILTER (WHERE numnode(tokens.query) > 0) AS tsquery), ''::tsquery)
                            FROM tokens
                         ), 32) END DESC,
                     CASE WHEN :sort = 'title' THEN lower(card.title COLLATE "pg_c_utf8") END COLLATE "pg_c_utf8",
                     CASE card.time_group WHEN 'current' THEN 0 WHEN 'past' THEN 1 ELSE 2 END,
                     CASE WHEN card.time_group = 'current' THEN card.starts_on END,
                     CASE WHEN card.time_group = 'past' THEN card.starts_on END DESC,
                     card.id
        ) AS items FROM ({VIEWER}) viewer
    """, words=filters.q.split(), synonyms=CATALOG_SYNONYMS, **filters.model_dump(exclude={"q"}))
    result["types"] = list(dict.fromkeys(t for group in CARD_TYPES.values() for t in group))
    result["total"] = len(result["items"])
    return result


def record_edit(query: SessionQuery, card_id: UUID, fields: dict, accepted: Acceptance | None,
                current: dict | None = None) -> None:
    # check_labels already locked non-empty choices. Empty manual selections need
    # the same snapshot boundary with the reference editor.
    if not fields["tracks"]:
        lock_choices(query)
    view = calculate(query, "catalog", fields["card_type"], fields["title"])
    snapshot = decision(view, accepted, fields["tracks"], current["tracks"] if current else None)
    record(query, card_id, "edit" if current else "create", fields)
    query.one(f"""
        INSERT INTO hub.catalog_decisions (card_id, version, decision)
        SELECT item.id, item.version, CAST(:snapshot AS jsonb)
        FROM {EDITOR} CROSS JOIN hub.catalog_cards item
        WHERE item.id = :id RETURNING card_id AS id
    """, id=card_id, snapshot=snapshot)


def catalog_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api/catalog-cards")
    edit = [Depends(edit_action)]

    @router.get("", response_model=CatalogList)
    def list_cards(request: Request):
        with session_query(engine, request) as query:
            return find_cards(query, CatalogSearch())

    @router.post("/search", response_model=CatalogList)
    def search_cards(request: Request, body: CatalogSearch):
        # Read only. Keep the free-text query out of browser history and URL logs.
        with session_query(engine, request) as query:
            return find_cards(query, body)

    @router.post("/track-suggestions")
    def suggest(body: SuggestionInput, request: Request) -> SuggestionView:
        with session_query(engine, request) as query:
            if body.object_id:
                query.one(f"SELECT item.id FROM hub.catalog_cards item CROSS JOIN {EDITOR} WHERE item.id = :id",
                          id=body.object_id)
            else:
                query.one(f"SELECT actor.id FROM {EDITOR}")
            return calculate(query, "catalog", body.kind, body.title)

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

    @router.post("", response_model=SavedCard, status_code=201, dependencies=edit, openapi_extra=EDIT_HEADER)
    def create_card(body: CatalogFields, request: Request):
        with session_query(engine, request) as query:
            fields = body.model_dump(mode="json")
            check_labels(query, fields)
            created = query.one(f"""
                INSERT INTO hub.catalog_cards (title, catalog_kind, starts_on, ends_on, source_url)
                SELECT :title, :catalog_kind, :starts_on, :ends_on, :source_url FROM {EDITOR}
                RETURNING id
            """, **fields)
            record_edit(query, created["id"], fields, body.accepted)
            return query.one(DETAIL, id=created["id"])

    @router.put("/{object_id}", response_model=SavedCard, dependencies=edit, openapi_extra=EDIT_HEADER,
                responses=CONFLICT)
    def replace_fields(object_id: UUID, version: Version, body: CatalogFields, request: Request):
        with session_query(engine, request) as query:
            current = lock_card(query, object_id, version)
            fields = body.model_dump(mode="json")
            # Older clients omit the classification. Only explicit null / [] clears it.
            for key in ("card_type", "tracks", "registration_until", "venue", "event_format"):
                if key not in body.model_fields_set:
                    fields[key] = current[key]
            check_labels(query, fields, current["tracks"])
            if current["published"]:
                require_ready(fields)
            write_card(query, f"""
                UPDATE hub.catalog_cards AS item SET title = :title, catalog_kind = :catalog_kind,
                    starts_on = :starts_on, ends_on = :ends_on, source_url = :source_url,
                    version = item.version + 1
                FROM {EDITOR} WHERE item.id = :id RETURNING item.id
            """, id=object_id, **fields)
            record_edit(query, object_id, fields, body.accepted, current)
            return query.one(DETAIL, id=object_id)

    @router.put("/{object_id}/publication", response_model=SavedCard, dependencies=edit,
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
