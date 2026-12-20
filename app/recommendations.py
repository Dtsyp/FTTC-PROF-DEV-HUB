"""Explainable suggestions for a teacher's own annual plan."""
import hashlib
import json
import re
import unicodedata
from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import Engine

from .catalog_review import DEADLINE_JOIN, LABEL_JOIN
from .catalogs import CatalogKind
from .scope import SessionQuery, session_query

RULE = "v1"
STOP = frozenset("""
    для как или это что при про без над под чтобы через после перед между также свой свои свою
    мой моя мои его она они мне еще только год году этот этом хочу нужно буду быть можно
    the and for with from this that into are was will have has about not your our you their
""".split())


def words(value: str) -> set[str]:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return set(re.findall(r"[^\W\d_]{3,}", value)) - STOP


class Suggestion(BaseModel):
    id: UUID
    version: int
    title: str
    catalog_kind: CatalogKind
    card_type: str | None
    starts_on: date | None
    ends_on: date | None
    registration_until: date | None
    reason: str
    rule: Literal["v1"]


class Opportunity(Suggestion):
    source_url: str
    plan_id: UUID
    participation_id: UUID | None
    planning_version: int | None


class Selection(BaseModel):
    run_id: UUID
    start_year: int
    ready: bool
    items: list[Suggestion]


def rank(facts: dict, today: str) -> tuple[int, str, str] | None:
    """Replay using ISO calendar days and only the persisted matching evidence."""
    start, end, deadline = facts["starts_on"], facts["ends_on"], facts["registration_until"]
    last = end or start
    if facts["active"] or facts["marked"] or (last and last < today) or (deadline and deadline < today):
        return None
    if not (deadline or last) or not (facts["tracks"] or facts["words"]):
        return None
    priority = 2 * bool(facts["tracks"]) + bool(facts["words"])
    event = start if start and start >= today else last
    due = min(deadline, last) if deadline and last else deadline or event
    return -priority, due, facts["id"]


def explanation(facts: dict, tracks: dict) -> str:
    reasons = []
    if facts["tracks"]:
        reasons.append("Трек ИПР «" + tracks[facts["tracks"][0]] + "»")
    if facts["words"]:
        reasons.append("В названии есть слово из цели «" + facts["words"][0] + "»")
    return ". ".join(reasons) + "."


# One statement for permissions, plan, exact published revisions and participation
# across *all* years. A supervisor's permission to read a plan does not apply here.
INPUTS = f"""
    SELECT plan.id, plan.owner_id, plan.start_year, plan.goal,
        clock.today,
        (SELECT jsonb_object_agg(t.code, t.name) FROM taxonomy.plan_labels t
         WHERE t.plan_id = plan.id AND t.category = 'track' AND (t.code = 'learning' OR EXISTS (
             SELECT FROM hub.plan_tracks pt WHERE pt.plan_id = plan.id AND pt.code = t.code
         ))) AS tracks,
        run.evidence AS previous,
        ARRAY(SELECT to_jsonb(card) FROM (
            SELECT item.id, item.version, item.title, item.starts_on, item.ends_on,
                   item.catalog_kind, CASE WHEN item.id = :card THEN item.source_url END AS source_url,
                   rev.card_type, coalesce(rev.tracks, '{{}}') AS tracks,
                   deadline.registration_until, p.id AS participation_id, p.planning_version,
                   p.active, p.marked, p.version AS mark_version
            FROM hub.catalog_cards item {LABEL_JOIN} {DEADLINE_JOIN}
            LEFT JOIN hub.participation_state p ON p.card_id = item.id AND p.owner_id = actor.id
            WHERE item.published AND (item.id = :card OR (
                CAST(:card AS uuid) IS NULL
                AND EXISTS (SELECT FROM hub.plan_tracks WHERE plan_id = plan.id)
                AND p.active IS NOT TRUE AND p.marked IS NOT TRUE
                AND coalesce(item.ends_on, item.starts_on, deadline.registration_until) >= clock.today
                AND (deadline.registration_until IS NULL OR deadline.registration_until >= clock.today)
            ))
            ORDER BY item.id
        ) card) AS cards
    FROM actor JOIN hub.plans plan ON plan.owner_id = actor.id
    CROSS JOIN (SELECT (statement_timestamp() AT TIME ZONE 'Europe/Moscow')::date AS today) clock
    LEFT JOIN hub.recommendation_runs run ON run.plan_id = plan.id AND run.id = :run
    WHERE 'teacher' = ANY(actor.roles) AND plan.start_year IS NOT NULL
      AND (CAST(:plan AS uuid) IS NULL OR plan.id = :plan)
      AND (CAST(:run AS uuid) IS NULL OR run.id IS NOT NULL)
"""


def evaluate(row: dict) -> dict:
    tracks = row["tracks"]
    ready = len(tracks) > 1
    tokens = words(row["goal"])
    candidates = {}
    for card in row["cards"]:
        facts = {k: card[k] for k in (
            "id", "version", "starts_on", "ends_on", "registration_until", "participation_id",
            "planning_version", "active", "marked", "mark_version",
        )}
        facts["tracks"] = sorted(tracks.keys() & set(card["tracks"])) if ready else []
        facts["words"] = sorted(words(card["title"]) & tokens) if ready else []
        if facts["tracks"] or facts["words"]:
            candidates[card["id"]] = facts
    # Private content version, never used as a client token or sent to logs.
    version = hashlib.sha256(f'{row["id"]}:{row["goal"]}'.encode()).hexdigest()
    return {"rule": RULE, "day": row["today"].isoformat(), "goal_version": version,
            "owner": str(row["owner_id"]), "year": row["start_year"], "tracks": tracks,
            "candidates": candidates}


def ordered(evidence: dict) -> list[str]:
    keys = (rank(facts, evidence["day"]) for facts in evidence["candidates"].values())
    return [key[2] for key in sorted(key for key in keys if key)]


def find_or_insert(query: SessionQuery, plan: UUID, evidence: dict) -> UUID | None:
    payload = json.dumps(evidence, sort_keys=True, ensure_ascii=False)
    params = {"plan": plan, "fingerprint": hashlib.sha256(payload.encode()).digest()}
    existing = query.rows("""
        SELECT r.id FROM hub.recommendation_runs r JOIN hub.plans p ON p.id = r.plan_id CROSS JOIN actor
        WHERE r.plan_id = :plan AND r.fingerprint = :fingerprint
          AND p.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
    """, **params)
    if existing:
        return existing[0]["id"]
    query.rows("""
        INSERT INTO hub.recommendation_runs (plan_id, fingerprint, evidence)
        SELECT p.id, :fingerprint, CAST(:payload AS jsonb) FROM hub.plans p CROSS JOIN actor
        WHERE p.id = :plan AND p.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
        ON CONFLICT DO NOTHING RETURNING id
    """, **params, payload=payload)
    return None


def selection(query: SessionQuery, plan: UUID, compact: bool) -> Selection:
    # An INSERT may wait for a plan edit (FK) or another reader (unique index).
    # Read the inputs again after that wait, including permission and publication.
    # A stable poll takes one pass and sends only the fingerprint to PostgreSQL.
    for _ in range(3):
        row = query.one(INPUTS, plan=plan, card=None, run=None)
        evidence = evaluate(row)
        run_id = find_or_insert(query, plan, evidence)
        if run_id is not None:
            cards = {card["id"]: card for card in row["cards"]}
            items = [Suggestion(**cards[key], rule=RULE,
                                reason=explanation(evidence["candidates"][key], row["tracks"]))
                     for key in ordered(evidence)[:3 if compact else None]]
            return Selection(run_id=run_id, start_year=row["start_year"],
                             ready=len(row["tracks"]) > 1, items=items)
    raise HTTPException(409, "Условия подбора изменились. Повторите запрос.")


def verify(query: SessionQuery, run: UUID, card_id: UUID, plan: UUID | None = None,
           *, replay: bool = False) -> Opportunity:
    row = query.one(INPUTS, plan=plan, run=run, card=card_id)
    old, current = row["previous"], evaluate(row)
    key = str(card_id)
    original = old["candidates"].get(key)
    facts = current["candidates"].get(key)
    if not original or not row["cards"] or not rank(original, old["day"]):
        raise HTTPException(404, "Рекомендация недоступна")
    # An exact retry of the original PUT already has an active participation.
    # Its immutable selection and card version are checked by plan_card.
    if replay and facts and not original["participation_id"]:
        facts.update({k: None for k in ("participation_id", "planning_version", "active", "marked", "mark_version")})
    if (any(old[k] != current[k] for k in ("rule", "owner", "year", "goal_version", "tracks"))
            or original != facts or not rank(facts, current["day"])):
        raise HTTPException(409, "Условия изменились. Откройте подборку заново.")
    return Opportunity(**row["cards"][0], plan_id=row["id"], rule=RULE,
                       reason=explanation(facts, row["tracks"]))


def recommendation_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/plans/{plan_id}/recommendations")
    def recommendations(plan_id: UUID, request: Request, compact: bool = False) -> Selection:
        with session_query(engine, request) as query:
            return selection(query, plan_id, compact)

    @router.get("/recommendations/{run_id}/{card_id}")
    def opportunity(run_id: UUID, card_id: UUID, request: Request) -> Opportunity:
        with session_query(engine, request) as query:
            return verify(query, run_id, card_id)

    return router
