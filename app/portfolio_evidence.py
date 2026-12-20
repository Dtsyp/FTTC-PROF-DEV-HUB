"""Private portfolio projection and narrowly delegated matching decisions."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, edit_action
from .catalogs import CatalogKind
from .evidence import lock_owner, result_for
from .notification_events import enqueue
from .participations import OWN
from .plans import Input
from .scope import session_query


class Revision(BaseModel):
    version: int
    state: str
    recorded_at: datetime


class Basis(BaseModel):
    id: UUID
    version: int
    state: Literal["confirmed", "missing", "review", "revoked", "refused"]
    catalog_kind: CatalogKind
    participation_id: UUID
    marked: bool
    field: str | None
    role: str | None
    history: list[Revision]


class EvidenceItem(BaseModel):
    id: UUID
    result_id: UUID | None
    title: str
    manual_id: UUID | None
    manual_version: int | None
    bases: list[Basis]
    confirmed: bool


class Match(BaseModel):
    id: UUID
    version: int
    catalog_kind: CatalogKind
    title: str
    starts_on: date | None
    role: str
    existing_role: str | None
    manual_title: str | None
    manual_role: str | None
    manual_date: date | None
    manual_version: int | None
    result_id: UUID | None


class EvidenceReview(Input):
    version: int = Field(strict=True, ge=1, lt=2**63)
    result_id: UUID | None
    accepted: bool = Field(strict=True)


# Only a delegated revision is visible. Revoking a grant removes the row on the next read.
QUEUE = """
    SELECT e.id, e.owner_id, e.version, e.edition_id, e.role, p.title, p.catalog_kind, p.starts_on,
           m.id AS manual_id, m.title AS manual_title, m.role AS manual_role,
           m.starts_on AS manual_date, m.version AS manual_version,
           r.id AS result_id, r.role AS existing_role
    FROM evidence.current e JOIN evidence.grants g ON (g.basis_id,g.version)=(e.id,e.version)
    JOIN hub.catalog_participations p ON p.id=e.participation_id
    LEFT JOIN hub.manual_achievements m ON (m.owner_id,m.id,m.version)=(e.owner_id,e.manual_id,e.manual_version)
    LEFT JOIN evidence.results r ON r.owner_id=e.owner_id AND r.edition_id=e.edition_id
    CROSS JOIN actor
    WHERE g.reviewer=actor.id AND actor.id<>e.owner_id AND e.state='review'
"""


def decide(query, basis_id, body):
    params = dict(id=basis_id, version=body.version)
    scope = QUEUE + " AND e.id=:id AND e.version=:version"
    owner = query.one(scope, **params)["owner_id"]
    lock_owner(query.connection, owner)
    row = query.one(scope, **params)
    if row["result_id"] != body.result_id:
        raise HTTPException(409, "Состав результата изменился. Обновите очередь.")
    result = None
    if body.accepted:
        result = result_for(query.connection, owner, row["edition_id"], row["role"])
        if row["manual_id"]:
            link = dict(owner=owner, result=result, manual=row["manual_id"], rev=row["manual_version"])
            query.connection.execute(text("""
                INSERT INTO evidence.links (result_id, owner_id, manual_id, manual_version)
                SELECT :result,:owner,:manual,:rev WHERE NOT EXISTS (
                    SELECT FROM evidence.links WHERE owner_id=:owner AND
                      ((manual_id=:manual AND result_id<>:result) OR (result_id=:result AND manual_id<>:manual))
                ) AND :rev = (
                    SELECT max(version) FROM hub.manual_achievements WHERE owner_id=:owner AND id=:manual)
                ON CONFLICT DO NOTHING
            """), link)
            if not query.connection.scalar(text("""
                SELECT 1 FROM evidence.links WHERE result_id=:result AND owner_id=:owner
                  AND manual_id=:manual AND manual_version=:rev AND NOT EXISTS (
                    SELECT FROM hub.manual_achievements WHERE owner_id=:owner AND id=:manual AND version>:rev)
            """), link):
                raise HTTPException(409, "Запись изменена или связана с другим результатом. Нужна новая сверка.")
    # Re-read session and grant after waits. The grant is pinned to this revision.
    query.one("""
        INSERT INTO evidence.reviews (basis_id,version,reviewer,accepted,result_id)
        SELECT g.basis_id,g.version,actor.id,:accepted,:result
        FROM evidence.grants g CROSS JOIN actor
        WHERE g.basis_id=:id AND g.version=:version AND g.reviewer=actor.id AND actor.id<>:owner
        RETURNING basis_id AS id
    """, **params, accepted=body.accepted, result=result, owner=owner)
    enqueue(query.connection, "participation", basis_id, body.version, [owner])


def portfolio(query):
    query.one("SELECT id FROM actor WHERE 'teacher'=ANY(roles)")
    rows = query.rows(f"""
        SELECT e.*, p.title, p.catalog_kind, p.marked, l.manual_id AS linked_id,
               l.manual_version AS linked_version, r.id AS canonical,
               ARRAY(SELECT jsonb_build_object('version',h.version,'state',
                         CASE WHEN d.accepted THEN 'confirmed' WHEN NOT d.accepted THEN 'refused'
                              ELSE h.state END, 'recorded_at',h.recorded_at)
                     FROM evidence.history h LEFT JOIN evidence.reviews d USING (basis_id,version)
                     WHERE h.basis_id=e.id ORDER BY h.version DESC) AS history
        FROM evidence.current e JOIN hub.participation_state p ON p.id=e.participation_id
        LEFT JOIN evidence.results r ON r.id=e.result_id AND r.owner_id=p.owner_id
        LEFT JOIN LATERAL (
            SELECT manual_id,manual_version FROM evidence.links WHERE result_id=r.id
            ORDER BY manual_version DESC LIMIT 1
        ) l ON true
        CROSS JOIN actor WHERE {OWN}
    """)
    groups = {}
    for row in rows:
        key = row["canonical"] or row["edition_id"] or row["id"]
        group = groups.setdefault(key, EvidenceItem(
            id=key, result_id=row["canonical"], title=row["title"], manual_id=row["linked_id"],
            manual_version=row["linked_version"], bases=[], confirmed=False))
        group.bases.append(Basis(**row))
        group.confirmed |= row["state"] == "confirmed"
    return list(groups.values())


def evidence_router(engine: Engine | None):
    router = APIRouter(prefix="/api/portfolio")

    @router.get("/evidence")
    def mine(request: Request) -> list[EvidenceItem]:
        with session_query(engine, request) as query:
            return portfolio(query)

    @router.get("/reviews")
    def queue(request: Request) -> list[Match]:
        with session_query(engine, request) as query:
            return query.rows(QUEUE)

    @router.put("/reviews/{basis_id}", dependencies=[Depends(edit_action)],
                openapi_extra=EDIT_HEADER, status_code=204)
    def review(basis_id: UUID, body: EvidenceReview, request: Request):
        with session_query(engine, request) as query:
            decide(query, basis_id, body)

    return router
