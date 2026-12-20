"""Applications and invitations share one project lock and one active pair."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, edit_action
from .notifications import notify
from .scope import SessionQuery, session_query


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ApplicationInput(Command):
    project_version: int = Field(ge=1, strict=True)
    previous_id: UUID | None
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000,
                                              pattern=r"^[^\x00]*$")] | None = None


class InvitationInput(Command):
    request_id: UUID
    recipient: UUID
    project_version: int = Field(ge=1, strict=True)
    profile_version: int = Field(ge=1, strict=True)


class Application(BaseModel):
    id: UUID
    kind: Literal["application", "invitation"]
    status: Literal["pending", "withdrawn", "accepted", "rejected", "closed", "left", "removed", "promoted"]
    message: str | None
    transfer: UUID | None


class Person(BaseModel):
    id: UUID
    profile: UUID
    name: str
    eligible: bool


class Applicant(Person):
    kind: Literal["application", "invitation"]
    message: str | None


class Member(Person):
    transfer: UUID | None


class Team(BaseModel):
    pending: list[Applicant]
    members: list[Member]


class PersonalStatus(BaseModel):
    can_apply: bool
    current: Application | None


class Resolution(Command):
    status: Literal["accepted", "rejected", "withdrawn", "left", "removed"]


class TransferInput(Command):
    request_id: UUID
    membership: UUID
    project_version: int = Field(ge=1, strict=True)


class TransferDecision(Command):
    status: Literal["accepted", "rejected", "closed"]


def overview(query: SessionQuery, project_id: UUID):
    # Single snapshot. No prior applicant messages go to a successor.
    row = query.one("""
        SELECT p.id, p.author_id = actor.id AS owner, 'teacher' = ANY(actor.roles) AS teacher,
            CASE WHEN p.author_id = actor.id THEN
                (SELECT jsonb_agg(jsonb_build_object(
                    'id', a.id, 'kind', a.kind, 'name', u.display_name, 'profile', u.id,
                    'message', CASE WHEN a.status = 'pending' THEN a.message END,
                    'transfer', t.id, 'status', a.status,
                    'eligible', u.active AND 'teacher' = ANY(u.roles)) ORDER BY a.position)
                 FROM hub.project_applications a JOIN hub.profiles u ON u.id = a.applicant_id
                 LEFT JOIN hub.project_transfers t ON t.membership_id = a.id AND t.status = 'pending'
                 WHERE a.project_id = p.id AND a.status IN ('pending','accepted'))
            END AS team,
            CASE WHEN p.author_id <> actor.id AND 'teacher' = ANY(actor.roles) THEN
                (SELECT jsonb_build_object('id', a.id, 'kind', a.kind, 'status', a.status,
                                           'message', a.message, 'transfer', t.id)
                 FROM hub.project_applications a
                 LEFT JOIN hub.project_transfers t ON t.membership_id = a.id AND t.status = 'pending'
                 WHERE a.project_id = p.id AND a.applicant_id = actor.id
                 ORDER BY a.position DESC LIMIT 1)
            END AS current
        FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :project AND (p.published OR p.author_id = actor.id)
    """, project=project_id)
    if row["owner"]:
        rows = row["team"] or []
        return Team(pending=[r for r in rows if r["status"] == "pending"],
                    members=[r for r in rows if r["status"] == "accepted"])
    current = row["current"]
    return PersonalStatus(current=current, can_apply=row["teacher"] and
                          (not current or current["status"] not in ("pending", "accepted")))


def lock_published(query: SessionQuery, project_id: UUID, *, owner: bool | None = None):
    return query.one("""
        SELECT p.id, p.version, p.author_id, actor.id AS viewer
        FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :project AND p.published
          AND (CAST(:owner AS boolean) IS NULL OR (p.author_id = actor.id) = :owner)
          AND (p.author_id = actor.id OR 'teacher' = ANY(actor.roles))
        FOR UPDATE OF p
    """, project=project_id, owner=owner)


def invite(query: SessionQuery, project_id: UUID, body: InvitationInput):
    project = lock_published(query, project_id, owner=True)
    if project["version"] != body.project_version:
        raise HTTPException(409, "Проект изменился. Проверьте условия.")
    # The profile lock serializes the opt-out with a new invitation.
    if not query.rows("""
        SELECT c.id FROM hub.colleague_profiles c JOIN hub.profiles u ON u.id = c.id CROSS JOIN actor
        WHERE c.id = :recipient AND c.visible AND c.version = :version AND u.active
          AND u.provider = 'local-synthetic' AND 'teacher' = ANY(u.roles)
          AND c.id <> actor.id AND 'teacher' = ANY(actor.roles) FOR SHARE OF c
    """, recipient=body.recipient, version=body.profile_version):
        raise HTTPException(404, "Профиль недоступен или изменился. Проверьте результаты поиска.",
                            headers={"X-FTTC-Conflict": "stale-recipient"})
    created = query.rows("""
        INSERT INTO hub.project_applications (project_id, applicant_id, kind, request_id)
        SELECT p.id, :recipient, 'invitation', :request FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :project AND p.author_id = actor.id AND p.published AND 'teacher' = ANY(actor.roles)
        ON CONFLICT DO NOTHING RETURNING id
    """, project=project_id, recipient=body.recipient, request=body.request_id)
    if created:
        notify(query, project_id, created[0]["id"], body.recipient, "invitation")
    elif not query.rows("""
        SELECT id FROM hub.project_applications WHERE project_id = :project
          AND applicant_id = :recipient AND request_id = :request
    """, project=project_id, recipient=body.recipient, request=body.request_id):
        raise HTTPException(409, "Участник уже в команде или ожидается решение.")


def resolve(query: SessionQuery, project_id: UUID, application_id: UUID, body: Resolution):
    project = lock_published(query, project_id)
    target = body.status
    row = query.one("""
        SELECT a.id, a.applicant_id, a.status, a.kind, actor.id = p.author_id AS owner
        FROM hub.project_applications a JOIN hub.projects p ON p.id = a.project_id CROSS JOIN actor
        WHERE p.id = :project AND a.id = :application AND p.published
          AND (p.author_id = actor.id OR (a.applicant_id = actor.id AND 'teacher' = ANY(actor.roles)))
        FOR UPDATE OF a
    """, project=project_id, application=application_id)
    leaving = target in ("left", "removed")
    if leaving:
        owner_action = target == "removed"
    elif target == "withdrawn":
        owner_action = row["kind"] == "invitation"
    else:
        owner_action = row["kind"] == "application"
    if row["owner"] != owner_action:
        raise HTTPException(404, "Объект недоступен")
    if row["status"] == target:
        return
    if row["status"] != ("accepted" if leaving else "pending"):
        raise HTTPException(409, "Статус участия уже изменился.")
    changed = query.rows("""
        UPDATE hub.project_applications a SET status = :target
        FROM actor, hub.projects p, hub.profiles u
        WHERE a.id = :application AND a.project_id = :project AND p.id = a.project_id AND p.published
          AND u.id = a.applicant_id AND actor.id = :viewer
          AND (p.author_id = actor.id OR (u.id = actor.id AND 'teacher' = ANY(actor.roles)))
          AND (:target <> 'accepted' OR (u.active AND 'teacher' = ANY(u.roles)
            AND EXISTS (SELECT FROM hub.profiles author WHERE author.id = p.author_id AND author.active)))
        RETURNING a.id
    """, project=project_id, application=application_id, target=target, viewer=project["viewer"])
    if not changed:
        raise HTTPException(409, "Профиль преподавателя изменился.")
    if leaving:
        query.rows("""
            UPDATE hub.project_transfers SET status = 'closed'
            WHERE membership_id = :id AND status = 'pending' RETURNING id
        """, id=application_id)
    if target != "withdrawn":
        recipient = row["applicant_id"] if owner_action else project["author_id"]
        kind = target if leaving or owner_action else "invitation_" + target
        notify(query, project_id, application_id, recipient, kind, owner=not owner_action)


def offer_transfer(query: SessionQuery, project_id: UUID, body: TransferInput):
    project = lock_published(query, project_id, owner=True)
    if project["version"] != body.project_version:
        raise HTTPException(409, "Условия проекта изменились.")
    member = query.one("""
        SELECT a.id, u.id AS recipient FROM hub.project_applications a
        JOIN hub.profiles u ON u.id = a.applicant_id
        WHERE a.id = :id AND a.project_id = :project AND a.status = 'accepted'
          AND u.active AND 'teacher' = ANY(u.roles)
    """, id=body.membership, project=project_id)
    created = query.rows("""
        INSERT INTO hub.project_transfers (id, project_id, author_id, membership_id, version)
        SELECT :request, p.id, actor.id, :membership, p.version FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :project AND p.author_id = actor.id AND p.published
        ON CONFLICT DO NOTHING RETURNING id
    """, project=project_id, membership=body.membership, request=body.request_id)
    if created:
        notify(query, project_id, body.request_id, member["recipient"], "transfer")
    elif not query.rows("""
        SELECT id FROM hub.project_transfers WHERE id = :request AND project_id = :project
          AND membership_id = :member
    """, request=body.request_id, project=project_id, member=body.membership):
        raise HTTPException(409, "Уже есть предложение передачи проекта.")


def answer_transfer(query: SessionQuery, project_id: UUID, proposal: UUID, body: TransferDecision):
    # A repeated acceptance must also work after the project becomes the recipient's draft.
    query.one("""
        SELECT p.id FROM hub.projects p CROSS JOIN actor
        WHERE p.id = :id AND (p.author_id = actor.id OR (p.published AND 'teacher' = ANY(actor.roles)))
        FOR UPDATE OF p
    """, id=project_id)
    row = query.one("""
        SELECT t.id, t.status, t.author_id FROM hub.project_transfers t
        JOIN hub.project_applications a ON a.id = t.membership_id
        JOIN hub.projects p ON p.id = t.project_id CROSS JOIN actor
        WHERE t.id = :proposal AND t.project_id = :project AND a.project_id = p.id
          AND ((:cancel AND actor.id = t.author_id AND p.author_id = actor.id)
            OR (NOT :cancel AND a.applicant_id = actor.id AND 'teacher' = ANY(actor.roles)
              AND (p.published OR p.author_id = actor.id)))
    """, proposal=proposal, project=project_id, cancel=body.status == "closed")
    if row["status"] == body.status:
        return
    if row["status"] != "pending":
        raise HTTPException(409, "Передача проекта уже завершена.")
    if body.status == "accepted":
        if not query.connection.scalar(text("SELECT hub.take_project(:project, :proposal, :digest)"),
                                       dict(project=project_id, proposal=proposal, digest=query.digest)):
            raise HTTPException(409, "Условия передачи изменились.")
    else:
        query.one("UPDATE hub.project_transfers SET status = :status WHERE id = :id RETURNING id",
                  status=body.status, id=proposal)
        if body.status == "rejected":
            notify(query, project_id, proposal, row["author_id"], "transfer_rejected", owner=True)


def application_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/{object_id}")
    edit = {"status_code": 204, "dependencies": [Depends(edit_action)], "openapi_extra": EDIT_HEADER,
            "responses": {409: {"description": "Изменилось состояние проекта, участника или заявки"}}}

    @router.get("/applications", response_model=Team | PersonalStatus)
    def applications(object_id: UUID, request: Request):
        with session_query(engine, request) as query:
            return overview(query, object_id)

    @router.post("/applications", **edit)
    def apply(object_id: UUID, body: ApplicationInput, request: Request):
        with session_query(engine, request) as query:
            project = lock_published(query, object_id, owner=False)
            if project["version"] != body.project_version:
                raise HTTPException(409, "Проект изменился. Проверьте условия и повторите заявку.")
            latest = query.one("""
                SELECT actor.id, a.id AS previous_id, a.status, a.kind FROM actor
                LEFT JOIN LATERAL (
                    SELECT id, status, kind FROM hub.project_applications
                    WHERE project_id = :project AND applicant_id = actor.id
                    ORDER BY position DESC LIMIT 1
                ) a ON true
                WHERE 'teacher' = ANY(actor.roles)
            """, project=object_id)
            if latest["status"] == "pending" and latest["kind"] == "invitation":
                raise HTTPException(409, "У вас уже есть приглашение. Ответьте на него.")
            if latest["status"] in ("pending", "accepted"):
                return
            if latest["previous_id"] != body.previous_id:
                raise HTTPException(409, "Статус изменился. Проверьте последнюю заявку.")
            created = query.one("""
                INSERT INTO hub.project_applications (project_id, applicant_id, message)
                SELECT p.id, actor.id, :message FROM hub.projects p CROSS JOIN actor
                WHERE p.id = :project AND p.published AND p.author_id <> actor.id
                  AND 'teacher' = ANY(actor.roles) RETURNING id
            """, project=object_id, message=body.message)
            notify(query, object_id, created["id"], project["author_id"], "application", owner=True)

    @router.put("/applications/{application_id}", **edit)
    def decide(object_id: UUID, application_id: UUID, body: Resolution, request: Request):
        with session_query(engine, request) as query:
            resolve(query, object_id, application_id, body)

    @router.post("/invitations", **edit)
    def invitation(object_id: UUID, body: InvitationInput, request: Request):
        with session_query(engine, request) as query:
            invite(query, object_id, body)

    @router.post("/transfers", **edit)
    def transfer(object_id: UUID, body: TransferInput, request: Request):
        with session_query(engine, request) as query:
            offer_transfer(query, object_id, body)

    @router.put("/transfers/{proposal}", **edit)
    def answer(object_id: UUID, proposal: UUID, body: TransferDecision, request: Request):
        with session_query(engine, request) as query:
            answer_transfer(query, object_id, proposal, body)

    return router
