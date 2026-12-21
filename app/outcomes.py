"""Explicit publication of structured meeting outcomes."""
import json
from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import Engine

from .auth import EDIT_HEADER, edit_action
from .meetings import MeetingText
from .notification_events import enqueue
from .plans import Input
from .plan_delivery import TransferStatus, deliver
from .reference_data import lock_choices
from .scope import SessionQuery, session_query

Revision = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
Index = Annotated[int, Field(strict=True, ge=0, lt=30)]


SharedField = Literal["responsible", "due_date", "status", "track", "reason", "card_id"]
FieldMap = dict[str, list[SharedField]]


class OutcomeLine(Input):
    kind: Literal["agreement", "recommendation"]
    text: MeetingText
    responsible: Literal["employee", "author"]
    due_date: date
    status: Literal["open", "active", "done"]
    track: MeetingText | None = None
    reason: MeetingText | None = None
    card_id: UUID | None = None

    @model_validator(mode="after")
    def reason_required(self) -> Self:
        if self.kind == "recommendation" and not self.reason:
            raise ValueError("Для рекомендации укажите основание")
        return self


class DraftLine(OutcomeLine):
    line_id: UUID | None = None


class Draft(Input):
    version: Revision
    lines: list[DraftLine] = Field(min_length=1, max_length=30)


class Approval(Input):
    version: Revision
    previous_release: UUID | None = None
    previous_revision: Revision | None = None
    selected: list[Index] = Field(min_length=1, max_length=30)
    target_year: int = Field(strict=True, ge=1000, le=9998)
    fields: FieldMap = Field(max_length=30)
    card_versions: dict[str, Revision] = Field(default_factory=dict, max_length=30)

    @model_validator(mode="after")
    def check_mask(self) -> Self:
        if len(set(self.selected)) != len(self.selected) or set(self.fields) != {str(i) for i in self.selected}:
            raise ValueError("Проверьте выбор строк и полей")
        for names in self.fields.values():
            if len(names) != len(set(names)):
                raise ValueError("Поле выбрано дважды")
            names.sort()
        return self


class Retry(Input):
    release_id: UUID
    revision: Revision


class Change(Retry):
    line: Index


class Hide(Change):
    field: SharedField | None = None


class Acknowledgement(Input):
    revision: Revision


class Feedback(Acknowledgement):
    message: MeetingText


class Answer(BaseModel):
    acknowledged: bool
    feedback: str | None


class Release(Answer):
    transfer_status: TransferStatus
    id: UUID
    revision: int
    version: int
    lines: list[OutcomeLine]
    selected: list[int]
    withdrawn: list[int]
    hidden: list[int]
    fields: FieldMap
    removed: FieldMap
    card_versions: dict[str, int]
    target_year: int


class OutcomeWorkspace(BaseModel):
    version: int
    lines: list[DraftLine]
    release: Release | None
    tracks: dict[str, str]
    archived_tracks: list[str]
    cards: dict[str, str]
    card_versions: dict[str, int]


class PublishedLine(BaseModel):
    kind: Literal["agreement", "recommendation"]
    text: str
    withdrawn: bool
    responsible: Literal["employee", "author"] | None = None
    due_date: date | None = None
    status: Literal["open", "active", "done"] | None = None
    track: str | None = None
    reason: str | None = None
    card_id: UUID | None = None


class PrintableOutcome(BaseModel):
    id: UUID
    revision: int
    meeting_date: date
    target_year: int
    lines: list[PublishedLine]


class OutcomeNotice(BaseModel):
    id: UUID
    revision: int
    acknowledged: bool


class OutcomeInbox(BaseModel):
    unread: int
    items: list[OutcomeNotice]


class ReplyRecord(BaseModel):
    revision: int
    action: Literal["feedback", "ack"]
    message: str | None
    sent_at: datetime


class ReleaseRecord(BaseModel):
    id: UUID
    version: int
    target_year: int
    transfer_status: TransferStatus
    published_at: datetime
    fields: FieldMap
    lines: list[OutcomeLine]
    replies: list[ReplyRecord]
    changes: list["ChangeRecord"]


class ChangeRecord(BaseModel):
    revision: int
    action: Literal["hide", "withdraw"]
    field: SharedField | None
    line: int
    changed_at: datetime


class PublishedOutcome(PrintableOutcome, Answer):
    draft_id: UUID | None
    transfer_status: TransferStatus


# Both participants must retain their authority. A grant for another supervisor
# on the same meeting is never authority over the author's publication.
SCOPE = """
    FROM hub.outcome_sets o JOIN hub.meetings m ON m.id = o.meeting_id
    JOIN hub.supervision s ON (s.employee_id, s.supervisor_id) = (m.employee_id, m.author_id)
    JOIN hub.meeting_comment_readers g ON (g.meeting_id, g.reader_id) = (m.id, m.author_id)
    JOIN hub.profiles a ON a.id = m.author_id AND a.active AND 'supervisor' = ANY(a.roles)
    JOIN hub.profiles e ON e.id = m.employee_id AND e.active AND 'teacher' = ANY(e.roles)
        AND e.provider = a.provider
    CROSS JOIN actor
"""

# Select the latest release *before* applying the link or visibility filter.
CURRENT = """
    LEFT JOIN LATERAL (
        SELECT * FROM hub.outcome_releases WHERE meeting_id = m.id ORDER BY version DESC LIMIT 1
    ) r ON true
    LEFT JOIN hub.plan_deliveries delivery ON delivery.release_id = r.id
    LEFT JOIN hub.outcome_drafts d ON (d.meeting_id, d.version) = (r.meeting_id, r.version)
    CROSS JOIN LATERAL (
        SELECT count(*) AS revision,
               coalesce(array_agg(line) FILTER (WHERE action = 'hide' AND field IS NULL), '{}') AS hidden,
               coalesce(array_agg(line) FILTER (WHERE action = 'withdraw'), '{}') AS withdrawn
        FROM hub.outcome_changes WHERE release_id = r.id
    ) changes
    LEFT JOIN hub.outcome_replies ack ON ack.release_id = r.id AND ack.revision = changes.revision
        AND ack.action = 'ack'
    LEFT JOIN hub.outcome_replies feedback ON feedback.release_id = r.id AND feedback.revision = changes.revision
        AND feedback.action = 'feedback'
"""
ANSWER = """
    changes.revision, ack.sent_at IS NOT NULL AS acknowledged, feedback.message AS feedback
"""
AUTHOR = f"""
    SELECT m.id, coalesce(latest.version, 0) AS version, coalesce(latest.lines, '[]') AS lines,
           r.id AS release_id, r.version AS published_version, d.lines AS published_lines,
           r.selected, r.fields, r.card_versions, r.target_year,
           coalesce((SELECT jsonb_object_agg(line, names) FROM (
               SELECT line, array_agg(field ORDER BY field) names FROM hub.outcome_changes
               WHERE release_id = r.id AND field IS NOT NULL GROUP BY line
           ) removed), '{{}}') AS removed,
           coalesce(delivery.status,'not_requested') AS transfer_status,
           changes.hidden, changes.withdrawn, {ANSWER}
    {SCOPE} {CURRENT}
    LEFT JOIN LATERAL (
        SELECT v.version, (SELECT jsonb_agg((v.lines->k.position) || jsonb_build_object('line_id', k.line_id)
                ORDER BY k.position) FROM hub.outcome_line_keys k
                WHERE (k.meeting_id,k.version) = (v.meeting_id,v.version)) AS lines
        FROM hub.outcome_drafts v WHERE v.meeting_id = m.id ORDER BY version DESC LIMIT 1
    ) latest ON true
    WHERE actor.id = a.id AND m.id = :meeting
"""
# No private meeting fields, draft, positions or other releases in the employee projection.
def recipient_query(*, for_plan=False):
    # Project the stable key at the original position, before filtering hidden rows.
    extra = "'line_id', k.line_id," if for_plan else ""
    context = "r.meeting_id, r.version," if for_plan else ""
    return f"""
    SELECT {context} r.id, m.meeting_date, r.target_year, {ANSWER}, visible.lines,
           CASE WHEN visible.recommended THEN delivery.draft_id END AS draft_id,
           coalesce(CASE WHEN visible.recommended THEN delivery.status END,'not_requested') AS transfer_status
    {SCOPE} {CURRENT}
    CROSS JOIN LATERAL (
        SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
            {extra} 'kind', entry->'kind', 'text', entry->'text', 'withdrawn', pos = ANY(changes.withdrawn),
            'responsible', CASE WHEN allowed ? 'responsible' THEN entry->'responsible' END,
            'due_date', CASE WHEN allowed ? 'due_date' THEN entry->'due_date' END,
            'status', CASE WHEN allowed ? 'status' THEN entry->'status' END,
            'track', CASE WHEN allowed ? 'track' THEN t.name END,
            'reason', CASE WHEN allowed ? 'reason' THEN entry->'reason' END,
            'card_id', CASE WHEN allowed ? 'card_id' THEN card.id END
        )) ORDER BY pos) AS lines, bool_or(entry->>'kind' = 'recommendation') AS recommended
        FROM unnest(r.selected) pos
        LEFT JOIN hub.outcome_line_keys k ON (k.meeting_id,k.version,k.position) = (r.meeting_id,r.version,pos)
        CROSS JOIN LATERAL (
            SELECT d.lines -> pos AS entry, (r.fields -> pos::text) - ARRAY(
                SELECT field FROM hub.outcome_changes
                WHERE release_id = r.id AND line = pos AND field IS NOT NULL
            ) AS allowed
        ) line_data
        LEFT JOIN taxonomy.plan_labels t ON t.plan_id = m.plan_id AND t.category = 'track'
            AND t.code = entry->>'track'
        LEFT JOIN hub.catalog_cards card ON card.id = (entry->>'card_id')::uuid AND card.published
            AND card.version = (r.card_versions ->> pos::text)::bigint
        WHERE NOT (pos = ANY(changes.hidden))
    ) visible
    WHERE actor.id = e.id AND r.employee_id = e.id AND r.author_id = a.id AND visible.lines IS NOT NULL
"""


RECIPIENT = recipient_query()


# Only the currently authorised author can retrieve the history, never the recipient.
HISTORY = f"""
    SELECT r.id, r.version, r.target_year, coalesce(x.status,'not_requested') AS transfer_status, r.published_at, r.fields, d.lines,
        coalesce((SELECT jsonb_agg(to_jsonb(c) - 'release_id' ORDER BY revision)
                  FROM hub.outcome_changes c WHERE c.release_id = r.id), '[]') AS changes,
        coalesce((SELECT jsonb_agg(to_jsonb(f) - 'release_id' - 'employee_id' ORDER BY sent_at)
                  FROM hub.outcome_replies f WHERE f.release_id = r.id), '[]') AS replies
    {SCOPE}
    JOIN hub.outcome_releases r ON r.meeting_id = m.id
    LEFT JOIN hub.plan_deliveries x ON x.release_id = r.id
    JOIN hub.outcome_drafts d ON (d.meeting_id, d.version) = (r.meeting_id, r.version)
    WHERE actor.id = a.id AND m.id = :meeting AND r.author_id = a.id AND r.employee_id = e.id
"""


def conflict():
    raise HTTPException(409, "Итоги изменились. Обновите страницу итогов и проверьте версию.")


def lock(query: SessionQuery, meeting: UUID):
    query.one("SELECT hub.lock_outcome(:meeting, :digest) AS id FROM actor", meeting=meeting)


def author_state(query: SessionQuery, meeting: UUID, *, writing=False):
    if writing:
        lock(query, meeting)
    row = query.one(AUTHOR, meeting=meeting)
    release = None
    if row["release_id"]:
        release = Release(id=row["release_id"], transfer_status=row["transfer_status"], version=row["published_version"], lines=row["published_lines"],
                          fields=row["fields"], card_versions=row["card_versions"],
                          removed=row["removed"], target_year=row["target_year"],
                          selected=row["selected"], hidden=row["hidden"], withdrawn=row["withdrawn"],
                          revision=row["revision"], acknowledged=row["acknowledged"], feedback=row["feedback"])
    return row["version"], row["lines"], release


def check_references(query: SessionQuery, lines: list[OutcomeLine]) -> dict[UUID, int]:
    cards = sorted({line.card_id for line in lines if line.card_id})
    found = query.rows("""
        SELECT id, version FROM hub.catalog_cards WHERE id = ANY(:ids) AND published ORDER BY id FOR SHARE
    """, ids=cards) if cards else []
    if len(found) != len(cards):
        raise HTTPException(422, "Возможность недоступна. Проверьте ссылку.")
    return {card["id"]: card["version"] for card in found}


def change_release(query: SessionQuery, meeting: UUID, body: Change, action: str):
    _, _, release = author_state(query, meeting, writing=True)
    if not release or release.id != body.release_id or release.revision != body.revision:
        conflict()
    if body.line not in release.selected or body.line in release.hidden:
        raise HTTPException(404, "Строка недоступна")
    field = body.field if isinstance(body, Hide) else None
    key = str(body.line)
    if field and (field not in release.fields[key] or field in release.removed.get(key, [])):
        raise HTTPException(404, "Поле недоступно")
    if action == "withdraw" and (release.lines[body.line].kind != "recommendation"
                                 or body.line in release.withdrawn):
        raise HTTPException(422, "Можно отозвать только действующую рекомендацию")
    query.one("""
        INSERT INTO hub.outcome_changes (release_id, revision, line, action, field)
        SELECT :release_id, :revision + 1, :line, :action, :field FROM actor RETURNING release_id AS id
    """, action=action, field=field, **body.model_dump(exclude={"field"}))


def reply(query: SessionQuery, release: UUID, revision: int, message: str | None = None):
    meeting = query.one("""
        SELECT r.meeting_id AS id FROM hub.outcome_releases r
        JOIN hub.meetings m ON m.id = r.meeting_id CROSS JOIN actor
        WHERE r.id = :release AND actor.id = m.employee_id
    """, release=release)
    lock(query, meeting["id"])
    current = query.one(RECIPIENT + " AND r.id = :release", release=release)
    if current["revision"] != revision or (message and current["feedback"] not in (None, message)):
        conflict()
    query.rows("""
        INSERT INTO hub.outcome_replies (release_id, revision, employee_id, action, message)
        SELECT :release, :revision, actor.id, :action, :message FROM actor
        ON CONFLICT DO NOTHING RETURNING release_id AS id
    """, release=release, revision=revision, action="ack" if message is None else "feedback", message=message)


def meeting_tracks(query: SessionQuery, meeting: UUID):
    return query.rows("""
        SELECT t.code AS id, t.name, t.active FROM taxonomy.plan_labels t
        JOIN hub.meetings m ON m.plan_id = t.plan_id WHERE m.id = :id AND t.category = 'track'
    """, id=meeting)


def outcome_router(engine: Engine | None) -> APIRouter:
    router = APIRouter(prefix="/api")
    edit = dict(dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER, status_code=204)
    path = "/meetings/{meeting}/outcomes"

    @router.get(path)
    def workspace(meeting: UUID, request: Request) -> OutcomeWorkspace:
        with session_query(engine, request) as query:
            version, lines, release = author_state(query, meeting)
            tracks = meeting_tracks(query, meeting)
            cards = query.rows("SELECT id, title, version FROM hub.catalog_cards WHERE published")
            return OutcomeWorkspace(version=version, lines=lines, release=release,
                                    tracks={t["id"]: t["name"] for t in tracks},
                                    archived_tracks=[t["id"] for t in tracks if not t["active"]],
                                    cards={str(c["id"]): c["title"] for c in cards},
                                    card_versions={str(c["id"]): c["version"] for c in cards})

    @router.get(path + "/history", response_model=list[ReleaseRecord])
    def release_history(meeting: UUID, request: Request):
        with session_query(engine, request) as query:
            query.one(AUTHOR, meeting=meeting)
            return query.rows(HISTORY, meeting=meeting)

    @router.put(path + "/draft", **edit)
    def draft(meeting: UUID, body: Draft, request: Request):
        with session_query(engine, request) as query:
            version, previous, _ = author_state(query, meeting, writing=True)
            if version != body.version:
                conflict()
            available = {UUID(line["line_id"]) for line in previous}
            keys = [line.line_id or uuid4() for line in body.lines]
            if len(set(keys)) != len(keys) or any(line.line_id and line.line_id not in available for line in body.lines):
                raise HTTPException(422, "Строка не относится к текущей редакции")
            prior = {UUID(line["line_id"]): line.get("track") for line in previous}
            lock_choices(query)
            choices = {row["id"] for row in meeting_tracks(query, meeting) if row["active"]}
            if any(line.track and line.track != prior.get(line.line_id) and line.track not in choices
                   for line in body.lines):
                raise HTTPException(422, "Выберите действующий трек")
            check_references(query, body.lines)
            query.one("""
                INSERT INTO hub.outcome_drafts (meeting_id, version, lines)
                SELECT :meeting, :version, CAST(:lines AS jsonb) FROM actor RETURNING meeting_id AS id
            """, meeting=meeting, version=version + 1, lines=json.dumps([
                line.model_dump(mode="json", exclude={"line_id"}) for line in body.lines
            ]))
            query.rows("""
                INSERT INTO hub.outcome_line_keys (meeting_id, version, position, line_id)
                SELECT :meeting, :version, ord - 1, key FROM actor,
                    unnest(CAST(:keys AS uuid[])) WITH ORDINALITY AS ids(key, ord)
                RETURNING line_id AS id
            """, meeting=meeting, version=version + 1, keys=keys)

    @router.post(path + "/publish", **edit)
    def publish(meeting: UUID, body: Approval, request: Request):
        with session_query(engine, request) as query:
            version, lines, release = author_state(query, meeting, writing=True)
            selected = sorted(body.selected)
            if release and release.version == body.version:
                if (selected != release.selected or body.fields != release.fields
                        or body.target_year != release.target_year or body.card_versions != release.card_versions):
                    conflict()
                deliver(query, release.id)
                return
            if body.version != version or (release and release.version == version):
                conflict()
            # A concurrent revocation invalidates an already open preview, even
            # when the draft itself has not changed. A replay above never grants.
            previous = (release.id, release.revision) if release else (None, None)
            if previous != (body.previous_release, body.previous_revision):
                conflict()
            if selected[-1] >= len(lines):
                raise HTTPException(422, "Проверьте выбор строк")
            chosen = {}
            for index in selected:
                line = DraftLine.model_validate(lines[index])
                allowed = body.fields[str(index)]
                if any(getattr(line, field) is None for field in allowed):
                    raise HTTPException(422, "Нельзя открыть незаполненное поле")
                if "card_id" not in allowed:
                    line.card_id = None
                chosen[index] = line
            versions = check_references(query, list(chosen.values()))
            cards = {str(i): versions[line.card_id] for i, line in chosen.items() if line.card_id}
            if cards != body.card_versions:
                raise HTTPException(409, "Карточка изменилась. Проверьте её перед публикацией.")
            saved = query.one("""
                INSERT INTO hub.outcome_releases (meeting_id, version, selected, fields, card_versions,
                                                  target_year, employee_id, author_id)
                SELECT m.id, :version, :selected, CAST(:fields AS jsonb), CAST(:cards AS jsonb),
                       :target_year, m.employee_id, actor.id
                FROM hub.meetings m JOIN actor ON actor.id = m.author_id WHERE m.id = :meeting RETURNING id, employee_id
            """, meeting=meeting, version=version, selected=selected, fields=json.dumps(body.fields),
                      cards=json.dumps(cards), target_year=body.target_year)
            enqueue(query.connection, "outcome", meeting, version, [saved["employee_id"]])
            if any(line.kind == "recommendation" for line in chosen.values()):
                query.one("""
                    INSERT INTO hub.plan_deliveries (release_id) SELECT :release FROM actor
                    RETURNING release_id AS id
                """, release=saved["id"])
                deliver(query, saved["id"])

    @router.post(path + "/retry", **edit)
    def retry(meeting: UUID, body: Retry, request: Request):
        with session_query(engine, request) as query:
            _, _, release = author_state(query, meeting, writing=True)
            if not release or (release.id, release.revision) != (body.release_id, body.revision):
                conflict()
            if not any(i not in release.hidden and i not in release.withdrawn and
                       release.lines[i].kind == "recommendation" for i in release.selected):
                raise HTTPException(409, "Действующих рекомендаций для передачи нет")
            deliver(query, release.id)

    @router.post(path + "/withdraw", **edit)
    def withdraw(meeting: UUID, body: Change, request: Request):
        with session_query(engine, request) as query:
            change_release(query, meeting, body, "withdraw")

    @router.post(path + "/hide", **edit)
    def hide(meeting: UUID, body: Hide, request: Request):
        with session_query(engine, request) as query:
            change_release(query, meeting, body, "hide")

    @router.get("/outcomes/inbox")
    def inbox(request: Request) -> OutcomeInbox:
        with session_query(engine, request) as query:
            notices = query.rows(f"SELECT id, revision, acknowledged FROM ({RECIPIENT}) visible")
            return OutcomeInbox(unread=sum(not n["acknowledged"] for n in notices), items=notices)

    @router.get("/outcomes/{release}/print", response_model=PrintableOutcome, response_model_exclude_unset=True)
    def printable(release: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(RECIPIENT + " AND r.id = :release", release=release)

    @router.get("/outcomes", response_model=list[PublishedOutcome], response_model_exclude_unset=True)
    def my_outcomes(request: Request):
        with session_query(engine, request) as query:
            return query.rows(RECIPIENT)

    @router.get("/outcomes/{release}", response_model=PublishedOutcome, response_model_exclude_unset=True)
    def my_release(release: UUID, request: Request):
        with session_query(engine, request) as query:
            return query.one(RECIPIENT + " AND r.id = :release", release=release)

    @router.post("/outcomes/{release}/ack", **edit)
    def acknowledge(release: UUID, body: Acknowledgement, request: Request):
        with session_query(engine, request) as query:
            reply(query, release, body.revision)

    @router.post("/outcomes/{release}/feedback", **edit)
    def feedback(release: UUID, body: Feedback, request: Request):
        with session_query(engine, request) as query:
            reply(query, release, body.revision, body.message)

    return router
