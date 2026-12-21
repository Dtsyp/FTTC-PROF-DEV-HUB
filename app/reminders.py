"""One Moscow calendar rule, consumed only by the personal inbox."""
from uuid import UUID

from pydantic import StrictBool
from sqlalchemy import text

from .evidence import lock_owner
from .notification_events import enqueue
from .plans import Input
from .scope import SessionQuery


class ReminderSetting(Input):
    enabled: StrictBool


SETTING = """
    SELECT actor.id, coalesce(s.enabled, true) AS enabled,
           (SELECT paused FROM hub.reminder_status) AS paused
    FROM actor LEFT JOIN hub.reminder_settings s ON s.owner_id = actor.id
    WHERE 'teacher' = ANY(actor.roles)
"""


class ReminderStatus(ReminderSetting):
    paused: bool


def setting(query: SessionQuery):
    current = query.one(SETTING)
    return ReminderStatus(enabled=current["enabled"], paused=current["paused"])


def lock_recipient(query: SessionQuery, owner: UUID):
    # Serialize first opt-out (even without a settings row) and evidence decisions.
    lock_owner(query.connection, owner)
    query.connection.execute(text("SELECT hub.lock_reminder_session(:digest)"), {"digest": query.digest})


def configure(query: SessionQuery, body: ReminderSetting):
    lock_recipient(query, query.one(SETTING)["id"])
    query.rows("""
        INSERT INTO hub.reminder_settings AS s (owner_id, enabled, changed_at)
        SELECT id, :enabled, hub.reminder_now() FROM actor
        WHERE 'teacher' = ANY(roles) AND (NOT :enabled OR EXISTS (
            SELECT FROM hub.reminder_settings WHERE owner_id = actor.id))
        ON CONFLICT (owner_id) DO UPDATE SET enabled = excluded.enabled, changed_at = excluded.changed_at
        WHERE s.enabled <> excluded.enabled RETURNING owner_id AS id
    """, enabled=body.enabled)
    return setting(query)


DUE = """
    SELECT j.* FROM hub.reminder_jobs j JOIN actor ON actor.id = j.owner_id
    WHERE 'teacher' = ANY(actor.roles) AND NOT j.quarantined
      AND j.due_at <= hub.reminder_now() AND hub.reminder_now() < j.expires_at
"""

REMINDER_EVENTS = f"""
    SELECT e.id, e.kind, j.due_at AS occurred_at,
           j.title || ' · ' || to_char(j.starts_on, 'DD.MM.YYYY') AS title,
           'catalogs' AS section, j.card_id AS target_id
    FROM hub.notification_events e JOIN ({DUE}) j
      ON j.id = e.object_id AND j.owner_id = e.recipient_id AND j.deadline_version = e.version
    WHERE e.kind = 'event_reminder'
"""


def prepare_reminders(query: SessionQuery) -> list[UUID]:
    candidates = query.rows(DUE + """
        AND NOT EXISTS (
            SELECT FROM hub.notification_events e JOIN hub.notifications n
              ON n.event_id = e.id AND n.kind = e.kind AND n.recipient_id = e.recipient_id
            WHERE e.kind = 'event_reminder' AND e.recipient_id = j.owner_id
              AND e.object_id = j.id AND e.version = j.deadline_version
        )
    """)
    if not candidates:
        return []

    lock_recipient(query, candidates[0]["owner_id"])
    # Same lock order as change_plan. A new READ COMMITTED statement after waits
    # sees the winning cancel, replan, mark, publication or permission change.
    for table, key in (("plans", "plan_id"), ("catalog_cards", "card_id")):
        query.rows(f"""
            SELECT id FROM hub.{table} WHERE id = ANY(:ids) ORDER BY id FOR SHARE
        """, ids=[row[key] for row in candidates])

    def identity(row):
        return (row["id"], row["plan_id"], row["planning_version"], row["card_id"],
                row["card_version"], row["deadline_version"])

    locked = {identity(row) for row in candidates}
    approved = []
    for row in query.rows(DUE):
        if identity(row) in locked:
            enqueue(query.connection, "event_reminder", row["id"], row["deadline_version"], [row["owner_id"]])
            approved.append(row["id"])
    return approved
