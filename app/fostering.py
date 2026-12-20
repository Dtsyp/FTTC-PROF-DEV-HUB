"""Team allocation for saved annual choices. A decision is never an achievement."""
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .plans import OWN
from .reference_data import lock_choices
from .scope import SUPERVISED, SessionQuery


class TaskApplication(BaseModel):
    code: str
    name: str
    task_version: int
    annual_version: int
    active: bool
    capacity: int | None
    occupied: int
    revision: int
    status: Literal["selected", "pending", "approved", "declined", "withdrawn", "removed"]


class TaskAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["apply", "withdraw", "approve", "decline", "remove"]
    expected_revision: int = Field(strict=True, ge=0, lt=2147483647)
    annual_version: int = Field(strict=True, gt=0, le=2147483647)
    task_version: int = Field(strict=True, gt=0, le=2147483647)


# The lateral input "last" is the latest annual record within the caller's scope.
# The historical name belongs to the plan. The limit belongs to the whole task.
APPLICATIONS = """
    ARRAY(SELECT jsonb_build_object(
        'code', pick.code, 'name', pinned.name, 'task_version', pick.version,
        'annual_version', last.version, 'active', live.active, 'capacity', live.capacity,
        'occupied', coalesce(places.occupied,0), 'revision', coalesce(d.revision,0),
        'status', CASE WHEN d.task_version=pick.version THEN d.status ELSE 'selected' END)
      FROM jsonb_to_recordset(last.data->'choices') AS pick(category text,code text,version int)
      JOIN taxonomy.versions pinned USING(category,code,version)
      JOIN taxonomy.latest live ON live.category=pick.category AND live.code=pick.code
      LEFT JOIN taxonomy.current_decisions d ON d.plan_id=last.plan_id AND d.code=pick.code
      LEFT JOIN taxonomy.task_places places ON places.code=pick.code
      WHERE pick.category='fostering' ORDER BY pinned.name)
"""

TRANSITIONS = {
    "apply": ({"selected", "withdrawn", "declined", "removed"}, "pending"),
    "withdraw": ({"pending", "approved"}, "withdrawn"),
    "approve": ({"pending"}, "approved"),
    "decline": ({"pending"}, "declined"),
    "remove": ({"approved"}, "removed"),
}


def decide(query: SessionQuery, plan_id: UUID, code: str, body: TaskAction):
    manager = body.action in ("approve", "decline", "remove")
    access = f"item.owner_id IN ({SUPERVISED})" if manager else OWN
    scope = f"""
        FROM hub.plans item JOIN hub.profiles employee ON employee.id=item.owner_id AND employee.active
        CROSS JOIN actor WHERE item.id=:plan AND {access}
    """
    plan = query.one(f"SELECT item.id, item.owner_id {scope} FOR UPDATE OF item", plan=plan_id)
    lock_choices(query)
    # Separate transactions for different plans can compete for the same final seat.
    query.connection.execute(text("SELECT pg_advisory_xact_lock(126, hashtext(:code))"), {"code": code})
    if manager:
        query.one("""
            SELECT hub.lock_meeting_assignment(:employee, actor.id) AS id FROM actor
            WHERE 'supervisor'=ANY(actor.roles)
        """, employee=plan["owner_id"])
    query.one(f"SELECT item.id {scope}", plan=plan_id)
    row = query.one(f"""
        SELECT last.plan_id AS id, actor.id AS viewer, d.actor_id, {APPLICATIONS} AS applications
        FROM actor CROSS JOIN LATERAL (
            SELECT plan_id, version, data FROM taxonomy.annual_details
            WHERE plan_id=:plan ORDER BY version DESC LIMIT 1
        ) last LEFT JOIN taxonomy.current_decisions d ON d.plan_id=last.plan_id AND d.code=:code
    """, plan=plan_id, code=code)
    task = next((TaskApplication(**a) for a in row["applications"] if a["code"] == code), None)
    if task is None or task.task_version != body.task_version:
        raise HTTPException(409, "Выбор изменился. Проверьте задачи учебного года")
    allowed, target = TRANSITIONS[body.action]
    if (task.revision == body.expected_revision + 1 and task.status == target
            and row["viewer"] == row["actor_id"]):
        return
    if task.revision != body.expected_revision or task.status not in allowed:
        raise HTTPException(409, "Статус заявки изменился. Проверьте актуальный состав")
    if body.action == "apply" and task.annual_version != body.annual_version:
        raise HTTPException(409, "ИПР изменился. Проверьте сохранённый выбор")
    if body.action in ("apply", "approve") and not task.active:
        raise HTTPException(409, "Задача в архиве. Новые назначения закрыты")
    if target == "approved" and task.capacity is not None and task.occupied >= task.capacity:
        raise HTTPException(409, "Свободных мест нет. Заявка осталась на рассмотрении")
    query.one(f"""
        INSERT INTO taxonomy.task_decisions(plan_id,code,task_version,revision,status,actor_id)
        SELECT item.id,:code,:version,:revision,:target,actor.id {scope}
        RETURNING plan_id AS id
    """, plan=plan_id, code=code, version=task.task_version, revision=task.revision + 1, target=target)
