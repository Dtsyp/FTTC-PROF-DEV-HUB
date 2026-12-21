"""Consume authoritative catalog snapshots. There is deliberately no HTTP import."""
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator
from sqlalchemy import Connection, text

from .catalogs import CatalogKind
from .notification_events import enqueue
from .plans import Input


class Decision(Input):
    delivery_id: UUID
    basis_id: UUID
    owner_id: UUID
    participation_id: UUID
    catalog: CatalogKind
    version: int = Field(strict=True, gt=0, lt=2**63)
    action: Literal["confirm", "supplement", "refuse", "revoke"]
    edition_id: UUID | None = None  # trusted cross-catalog edition, never a URL
    role: str | None = Field(None, max_length=200, pattern=r"^[^\x00]*$")
    manual_id: UUID | None = None
    disputed: bool = False

    @field_validator("role")
    @classmethod
    def normalize(cls, value):
        return (value or "").strip().casefold() or None


def lock_owner(conn: Connection, owner_id: UUID):
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 47))"),
                 {"key": str(owner_id)})


def result_for(conn, owner, edition, role):
    params = dict(owner=owner, edition=edition, role=role)
    existing = conn.scalar(text("""
        SELECT id FROM evidence.results WHERE owner_id=:owner AND edition_id=:edition
    """), params)
    return existing or conn.scalar(text("""
        INSERT INTO evidence.results (owner_id, edition_id, role)
        VALUES (:owner,:edition,:role) RETURNING id
    """), params)


def apply_decision(conn: Connection, event: Decision) -> str:
    """Caller owns the transaction. Only the trusted catalog adapter can write the inbox."""
    # A delivery ID is global, including across owners. Use a separate lock namespace.
    conn.execute(text("SELECT pg_advisory_xact_lock(47, hashtext(:delivery))"),
                 {"delivery": str(event.delivery_id)})
    lock_owner(conn, event.owner_id)
    params = event.model_dump()
    payload = event.model_dump_json(exclude={"delivery_id"})
    # Reused keys with changed contents are invalid, including a re-addressed delivery.
    prior = conn.execute(text("""
        SELECT payload = CAST(:payload AS jsonb) AS identical, outcome
        FROM evidence.deliveries
        WHERE id=:delivery_id OR (basis_id=:basis_id AND version=:version)
        ORDER BY (id=:delivery_id) DESC LIMIT 1
    """), dict(params, payload=payload)).mappings().first()
    if prior and not prior["identical"]:
        raise ValueError("Конфликт ключа доставки или версии основания")
    if prior:
        outcome = prior["outcome"]
    else:
        outcome = consume(conn, event, params)
    conn.execute(text("""
        INSERT INTO evidence.deliveries (id,basis_id,version,payload,outcome)
        VALUES (:delivery_id,:basis_id,:version,CAST(:payload AS jsonb),:outcome)
        ON CONFLICT (id) DO NOTHING
    """), dict(params, payload=payload, outcome=outcome))
    return outcome


def consume(conn, event, params):
    # One import kind here (attendance). A participation belongs to a single catalog.
    conn.execute(text("""
        INSERT INTO evidence.sources (id,owner_id,participation_id)
        SELECT :basis_id,owner_id,id FROM hub.catalog_participations
        WHERE id=:participation_id AND owner_id=:owner_id AND catalog_kind=:catalog
        ON CONFLICT DO NOTHING
    """), params)
    if not conn.scalar(text("""
        SELECT 1 FROM evidence.sources s JOIN hub.catalog_participations p ON p.id=s.participation_id
        WHERE s.id=:basis_id AND s.owner_id=:owner_id AND s.participation_id=:participation_id
          AND p.catalog_kind=:catalog
    """), params):
        raise ValueError("Основание не соответствует участию")
    old = conn.execute(text("SELECT * FROM evidence.current WHERE id=:basis_id"), params).mappings().first()
    if old and event.version <= old["version"]:
        return "stale"
    if event.action == "supplement":
        if not old or event.version != old["version"] + 1:
            raise ValueError("Повторите дополнение после доставки предыдущей версии")
        if old["state"] != "missing":
            return "ignored"
    if old and old["edition_id"]:
        if event.edition_id and event.edition_id != old["edition_id"]:
            raise ValueError("Другая редакция выпуска требует отдельного участия")
        params["edition_id"] = old["edition_id"]
    params.update(field=None, result_id=None, manual_version=None)
    if event.action in ("refuse", "revoke"):
        state = "refused" if event.action == "refuse" else "revoked"
        params.update(manual_id=None, role=None)
    else:
        if old and event.action == "supplement":
            params["role"] = event.role or old["role"]
            params["manual_id"] = old["manual_id"]
            params["disputed"] |= old["disputed"]
        state = classify(conn, params)
    conn.execute(text("""
        INSERT INTO evidence.history (basis_id, owner_id, version, edition_id, role, manual_id,
                                      manual_version, disputed, state, field, result_id)
        VALUES (:basis_id,:owner_id,:version,:edition_id,:role,:manual_id,:manual_version,:disputed,
                :state,:field,:result_id)
    """), dict(params, state=state))
    if event.action != "supplement":
        conn.execute(text("""
            INSERT INTO evidence.outbox (event_type,basis_id,version,correlation_id)
            VALUES (:topic,:basis_id,:version,:delivery_id)
        """), dict(params, topic="participation." + event.action))
    if state in ("confirmed", "refused", "revoked"):
        enqueue(conn, "participation", event.basis_id, event.version, [event.owner_id])
    return state


def classify(conn, params):
    if params["manual_id"]:
        params["manual_version"] = conn.scalar(text("""
            SELECT max(version) FROM hub.manual_achievements
            WHERE owner_id=:owner_id AND id=:manual_id
        """), params)
        if not params["manual_version"]:
            raise ValueError("Ручная запись недоступна")
    if not params["edition_id"] or not params["role"]:
        params["field"] = "выпуск" if not params["edition_id"] else "роль"
        return "missing"
    result = conn.execute(text("""
        SELECT r.id, r.role, l.manual_id, l.manual_version FROM evidence.results r
        LEFT JOIN evidence.links l ON l.result_id=r.id
        WHERE r.owner_id=:owner_id AND r.edition_id=:edition_id ORDER BY l.manual_version DESC LIMIT 1
    """), params).mappings().first()
    if (params["disputed"] or (result and result["role"] != params["role"])
            or (params["manual_id"] and (not result or result["manual_id"] != params["manual_id"]
                                        or result["manual_version"] != params["manual_version"]))):
        return "review"
    params["result_id"] = result_for(conn, params["owner_id"], params["edition_id"], params["role"])
    return "confirmed"
