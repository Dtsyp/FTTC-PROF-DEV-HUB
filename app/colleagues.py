"""Opt-in, revision-bound public projections for project discovery."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import Engine, text

from .auth import EDIT_HEADER, edit_action
from .scope import SessionQuery, session_query

# A pilot vocabulary, not a rating or an inferred proficiency level.
SKILLS = {
    "writing": "Академическое письмо", "speaking": "Устная речь",
    "assessment": "Оценивание", "design": "Проектирование курсов",
    "digital": "Цифровые инструменты", "research": "Исследования",
    "mentoring": "Наставничество", "translation": "Перевод",
}


class Skills(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: list[str] = Field(max_length=len(SKILLS))

    @field_validator("skills")
    @classmethod
    def known(cls, value):
        if not set(value) <= SKILLS.keys():
            raise ValueError("Выберите компетенции из списка")
        return sorted(set(value))


class Share(Skills):
    id: UUID
    version: int = Field(ge=1, le=2147483647, strict=True)


class Sharing(Skills):
    profile: UUID
    version: int = Field(ge=0, strict=True)
    visible: bool = Field(strict=True)
    achievements: list[Share] = Field(max_length=200)


class SharingOptions(Sharing):
    vocabulary: dict[str, str]
    tracks: dict[str, str]


class ColleagueSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: Annotated[str, StringConstraints(strip_whitespace=True, max_length=150, pattern=r"^[^\x00]*$")] = ""
    skill: str | None = None
    track: str | None = None


class SharedAchievement(Skills):
    id: UUID
    title: str
    track: str


class Colleague(Skills):
    id: UUID
    name: str
    version: int
    achievements: list[SharedAchievement]


def preferences(query: SessionQuery):
    profile = query.one("""
        SELECT actor.id, coalesce(c.visible, false) AS visible, coalesce(c.version, 0) AS version,
               coalesce(c.skills, '{}') AS skills
        FROM actor LEFT JOIN hub.colleague_profiles c ON c.id = actor.id
        WHERE 'teacher' = ANY(actor.roles)
    """)
    shares = query.rows("""
        SELECT s.id, s.version, s.skills FROM hub.shared_achievements s CROSS JOIN actor
        WHERE s.owner_id = actor.id AND 'teacher' = ANY(actor.roles)
          AND NOT EXISTS (SELECT FROM hub.manual_achievements a WHERE a.owner_id = s.owner_id
                          AND a.id = s.id AND a.version > s.version)
    """)
    tracks = query.connection.execute(text("SELECT code, name FROM taxonomy.latest WHERE category = 'track' ORDER BY code"))
    return SharingOptions(profile=profile.pop("id"), **profile, achievements=shares,
                          vocabulary=SKILLS, tracks=dict(tracks.all()))


VISIBLE = """
    FROM hub.colleague_profiles c JOIN hub.profiles u ON u.id = c.id CROSS JOIN actor
    WHERE c.visible AND u.active AND u.provider = :session_provider AND u.id <> actor.id
      AND 'teacher' = ANY(u.roles) AND 'teacher' = ANY(actor.roles)
"""
SHARED = """
    FROM hub.shared_achievements s JOIN hub.manual_achievements a
      ON (a.owner_id,a.id,a.version) = (s.owner_id,s.id,s.version)
    WHERE s.owner_id = c.id AND NOT EXISTS (
        SELECT FROM hub.manual_achievements newer WHERE newer.owner_id = a.owner_id
          AND newer.id = a.id AND newer.version > a.version)
"""


def colleague_router(engine: Engine | None):
    router = APIRouter(prefix="/api/colleagues")

    @router.get("/sharing")
    def sharing(request: Request) -> SharingOptions:
        with session_query(engine, request) as query:
            return preferences(query)

    @router.put("/sharing", dependencies=[Depends(edit_action)], openapi_extra=EDIT_HEADER)
    def update_sharing(body: Sharing, request: Request) -> SharingOptions:
        with session_query(engine, request) as query:
            query.one("SELECT id FROM actor WHERE id = :profile AND 'teacher' = ANY(roles)", profile=body.profile)
            if len({s.id for s in body.achievements}) != len(body.achievements):
                raise HTTPException(422, "Достижение выбрано дважды")
            updated = query.rows("""
                INSERT INTO hub.colleague_profiles AS c (id, visible, skills)
                SELECT id, :visible, :skills FROM actor WHERE id = :profile AND 'teacher' = ANY(roles)
                  AND (:version = 0 OR EXISTS (SELECT FROM hub.colleague_profiles WHERE id = actor.id))
                ON CONFLICT (id) DO UPDATE SET visible = excluded.visible, skills = excluded.skills,
                    version = c.version + 1 WHERE c.version = :version
                RETURNING id
            """, profile=body.profile, visible=body.visible, skills=body.skills if body.visible else [],
                                 version=body.version)
            if not updated:
                raise HTTPException(409, "Настройки изменились в другой вкладке. Обновите их.")
            query.connection.execute(text("DELETE FROM hub.shared_achievements WHERE owner_id = :id"),
                                     {"id": body.profile})
            if not body.visible:
                query.rows("""
                    UPDATE hub.project_applications a SET status = 'closed' FROM actor
                    WHERE a.applicant_id = actor.id AND a.kind = 'invitation' AND a.status = 'pending'
                    RETURNING a.id
                """)
            elif body.achievements:
                params = [dict(owner=body.profile, **s.model_dump()) for s in body.achievements]
                query.connection.execute(text("""
                    INSERT INTO hub.shared_achievements (owner_id,id,version,skills)
                    SELECT owner_id,id,version,:skills FROM hub.manual_achievements
                    WHERE owner_id = :owner AND id = :id AND version = :version
                """), params)
            result = preferences(query)
            if body.visible and len(result.achievements) != len(body.achievements):
                raise HTTPException(409, "Достижение изменилось или недоступно. Обновите портфолио.")
            return result

    @router.post("/search")
    def search(body: ColleagueSearch, request: Request) -> list[Colleague]:
        with session_query(engine, request) as query:
            query.one("SELECT id FROM actor WHERE 'teacher' = ANY(roles)")
            # Match track, skill and title on the same visible entry. A private
            # title cannot contribute either a person or a point on the map.
            return query.rows(f"""
                SELECT c.id, u.display_name AS name, c.skills, c.version, matches.items AS achievements
                FROM (SELECT c.* {VISIBLE}) c JOIN hub.profiles u ON u.id = c.id
                CROSS JOIN LATERAL (
                    SELECT coalesce(jsonb_agg(jsonb_build_object(
                        'id', a.id, 'title', a.title, 'track', a.track, 'skills', s.skills)
                        ORDER BY a.title, a.id), '[]') AS items
                    {SHARED}
                      AND (CAST(:track AS text) IS NULL OR a.track = :track)
                      AND (CAST(:skill AS text) IS NULL OR :skill = ANY(s.skills))
                      AND strpos(lower((u.display_name || ' ' || a.title) COLLATE "pg_c_utf8"), :q) > 0
                ) matches
                WHERE matches.items <> '[]' OR (CAST(:track AS text) IS NULL
                  AND (CAST(:skill AS text) IS NULL OR :skill = ANY(c.skills))
                  AND strpos(lower(u.display_name COLLATE "pg_c_utf8"), :q) > 0)
            """, q=body.q.lower(), skill=body.skill, track=body.track)

    @router.get("/{profile_id}/achievements/{entry_id}")
    def achievement(profile_id: UUID, entry_id: UUID, request: Request) -> SharedAchievement:
        with session_query(engine, request) as query:
            return query.one(f"""
                SELECT detail.* FROM (SELECT c.id {VISIBLE} AND c.id = :profile) c
                CROSS JOIN LATERAL (SELECT a.id, a.title, a.track, s.skills {SHARED}
                    AND a.id = :entry) detail
            """, profile=profile_id, entry=entry_id)

    return router
