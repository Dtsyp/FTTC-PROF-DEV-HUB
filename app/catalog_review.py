"""Classification and editor checks for the manual catalog workflow."""
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, HttpUrl, ValidationError

from .notification_events import enqueue
from .reference_data import lock_choices
from .scope import SessionQuery

EDITOR = "actor JOIN hub.catalog_editors editor ON editor.profile_id = actor.id"
CARD_TYPES = {
    "internal": ["Курс", "Стажировка", "Проект", "Грант", "Мероприятие", "Другое"],
    "external": ["Конференция", "Семинар", "Вебинар", "Другое"],
}


class EditorOptions(BaseModel):
    types: dict[str, list[str]]
    tracks: dict[str, str]


class Review(BaseModel):
    state: Literal["draft", "withdrawn", "unknown", "published"]
    edited_by: str | None
    card_type: str | None
    tracks: list[str]
    blockers: list[str]
    warnings: list[str]


# A gap (e.g. an edit by a rolled-back application) gives no proof of status
# or authorship. Only a revision of the exact card version can supply either.
LABEL_JOIN = """
    LEFT JOIN hub.catalog_revisions rev ON rev.card_id = item.id AND rev.version = item.version
"""
DEADLINE_JOIN = """
    LEFT JOIN hub.registration_deadlines deadline
        ON deadline.card_id = item.id AND deadline.version = item.version
"""
REVISION_JOIN = LABEL_JOIN + DEADLINE_JOIN + """
    LEFT JOIN hub.catalog_logistics loc ON loc.card_id = item.id AND loc.version = item.version
    LEFT JOIN hub.profiles author ON {permission} AND author.id = rev.edited_by
"""
REVISION_COLUMNS = """
    CASE WHEN item.published THEN 'published' ELSE coalesce(rev.state, 'unknown') END AS state,
    loc.venue, loc.event_format, deadline.registration_until, author.display_name AS edited_by, rev.card_type, coalesce(rev.tracks, '{}') AS tracks
"""


def blockers(card: dict) -> list[str]:
    reasons = []
    if not card["title"].strip():
        reasons.append("Укажите название")
    elif len(card["title"]) > 300:
        reasons.append("Сократите название до 300 символов")
    if card["catalog_kind"] not in CARD_TYPES:
        reasons.append("Выберите каталог")
    if not card["source_url"]:
        reasons.append("Добавьте ссылку на источник")
    else:
        try:
            HttpUrl(card["source_url"])
        except ValidationError:
            reasons.append("Исправьте ссылку на источник (HTTP или HTTPS)")
    return reasons


def require_ready(card: dict) -> None:
    if errors := blockers(card):
        raise HTTPException(409, ". ".join(errors))


def review(card: dict) -> Review:
    warnings = [label for key, label in (("starts_on", "дата"), ("card_type", "тип"), ("tracks", "треки"))
                if not card[key]]
    return Review(state=card["state"], edited_by=card["edited_by"], card_type=card["card_type"],
                  tracks=card["tracks"], blockers=blockers(card), warnings=warnings)


TRACK_NAMES = "(SELECT jsonb_object_agg(code, name) FROM taxonomy.latest WHERE category = 'track')"
ACTIVE_TRACK_NAMES = "(SELECT jsonb_object_agg(code, name) FROM taxonomy.latest WHERE category = 'track' AND active)"


def options(query: SessionQuery) -> EditorOptions:
    row = query.one(f"""
        SELECT actor.id, {ACTIVE_TRACK_NAMES} AS tracks FROM {EDITOR}
    """)
    return EditorOptions(types=CARD_TYPES, tracks=row["tracks"] or {})


def check_labels(query: SessionQuery, card: dict, saved=()) -> None:
    if card["card_type"] is not None and card["card_type"] not in CARD_TYPES.get(card["catalog_kind"], ()):
        raise HTTPException(422, "Выберите тип из списка для этого каталога")
    tracks = card["tracks"]
    if tracks:
        lock_choices(query)
    if len(set(tracks)) != len(tracks) or (tracks and not set(tracks) - set(saved) <= options(query).tracks.keys()):
        raise HTTPException(422, "Выберите треки из справочника без повторов")


def lock_card(query: SessionQuery, card_id: UUID, version: int) -> dict:
    query.one(f"""
        SELECT item.id FROM hub.catalog_cards item CROSS JOIN {EDITOR}
        WHERE item.id = :id FOR UPDATE OF item
    """, id=card_id)
    # Recheck the live permission and read the winning revision after any wait.
    card = query.one(f"""
        SELECT item.id, item.version, item.title, item.catalog_kind, item.source_url, item.published,
               {REVISION_COLUMNS}
        FROM hub.catalog_cards item {REVISION_JOIN.format(permission="true")} CROSS JOIN {EDITOR}
        WHERE item.id = :id
    """, id=card_id)
    if card["version"] != version:
        raise HTTPException(409, "Карточку уже изменили. Откройте актуальную версию",
                            headers={"X-FTTC-Conflict": "stale-version"})
    return card


def record(query: SessionQuery, card_id: UUID, action: str, fields: dict) -> None:
    revision = query.one(f"""
        INSERT INTO hub.catalog_revisions (
            card_id, version, action, actor_id, edited_by, state, title,
            catalog_kind, starts_on, ends_on, source_url, card_type, tracks
        )
        SELECT item.id, item.version, :action, actor.id,
               CASE WHEN :action IN ('create', 'edit') THEN actor.id ELSE prev.edited_by END,
               CASE WHEN item.published THEN 'published'
                    WHEN :action = 'withdraw' THEN 'withdrawn'
                    WHEN :action = 'create' THEN 'draft'
                    ELSE coalesce(prev.state, 'unknown') END,
               item.title, item.catalog_kind, item.starts_on, item.ends_on, item.source_url,
               :card_type, :tracks
        FROM {EDITOR} CROSS JOIN hub.catalog_cards item
        LEFT JOIN hub.catalog_revisions prev ON prev.card_id = item.id AND prev.version = item.version - 1
        WHERE item.id = :id RETURNING card_id AS id, version, state
    """, id=card_id, action=action, card_type=fields["card_type"], tracks=fields["tracks"])
    if fields.get("registration_until"):
        query.one(f"""
            INSERT INTO hub.registration_deadlines (card_id, version, registration_until)
            SELECT item.id, item.version, :until FROM {EDITOR} CROSS JOIN hub.catalog_cards item
            WHERE item.id = :id RETURNING card_id AS id
        """, id=card_id, until=fields["registration_until"])
    if fields["venue"] or fields["event_format"]:
        query.one("""
            INSERT INTO hub.catalog_logistics (card_id, version, venue, event_format)
            SELECT :card, :version, :venue, :format FROM actor RETURNING card_id AS id
        """, card=card_id, version=revision["version"], venue=fields["venue"], format=fields["event_format"])
    if revision["state"] == "published":
        notify_change(query, card_id, revision["version"], fields)


def notify_change(query: SessionQuery, card_id: UUID, version: int, fields: dict):
    # Under lock_card, compare publications, skipping any intermediate drafts.
    # Pre-revision cards have neither field. A first publication has no earlier plans.
    prior = query.rows("""
        SELECT r.card_id AS id, l.venue, l.event_format
        FROM hub.catalog_revisions r LEFT JOIN hub.catalog_logistics l USING (card_id, version)
        WHERE r.card_id = :card AND r.version < :version AND r.state = 'published'
        ORDER BY r.version DESC LIMIT 1
    """, card=card_id, version=version)
    previous = prior[0] if prior else {}
    changed = [key for key in ("venue", "event_format") if previous.get(key) != fields[key]]
    if not changed:
        return
    recipients = query.rows("""
        SELECT p.owner_id AS id FROM hub.participation_state p
        JOIN hub.profiles u ON u.id = p.owner_id AND u.active AND 'teacher' = ANY(u.roles)
        WHERE p.card_id = :card AND p.active AND p.planned_card_version < :version
    """, card=card_id, version=version)
    kind = "catalog_" + (changed[0] if len(changed) == 1 else "both")
    enqueue(query.connection, kind, card_id, version, [r["id"] for r in recipients])
