"""Read-only classification. The owning module validates and records the decision."""
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .scope import SessionQuery


@dataclass(frozen=True)
class Rules:
    version: int
    # Keys are stable kind codes, catalog types or exact topic labels.
    rows: tuple[tuple[str, str, str], ...]


RULES = Rules(1, (
    ("achievement", "training", "learning"),
    ("catalog", "Курс", "learning"),
    ("topic", "обучение", "learning"),
    ("topic", "повышение квалификации", "learning"),
))


class SuggestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object_id: UUID | None = None
    kind: str | None = Field(default=None, max_length=300, pattern=r"^[^\x00]*$")
    title: str = Field(default="", max_length=300)


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    codes: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=32)
    fingerprint: str = Field(pattern="^[a-f0-9]{64}$")


class Option(BaseModel):
    code: str
    name: str
    track_version: int
    reasons: list[str]


class Suggestions(BaseModel):
    version: int
    kind_version: int | None
    options: list[Option]

    def fingerprint(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


class SuggestionView(Suggestions):
    # Client precondition only. Never used as permission to read or write.
    key: str


def calculate(query: SessionQuery, source: Literal["achievement", "catalog"],
              kind: str | None, title: str) -> SuggestionView:
    active = {(r.category, r.code): r for r in query.connection.execute(text("""
        SELECT category, code, name, version FROM taxonomy.latest
        WHERE active AND (category = 'track' OR (category = 'kind' AND code = :kind))
    """), {"kind": kind})}
    entry = active.get(("kind", kind)) if source == "achievement" else None
    # A label may stand alone or introduce the title. Never search arbitrary substrings.
    topic = " ".join(title.partition(":")[0].casefold().split())
    matches: dict[str, Option] = {}
    for field, value, code in RULES.rows:
        track = active.get(("track", code))
        if not track:
            continue
        if field == "topic" and value == topic:
            reason = f"Тема в названии — «{value}»"
        elif field == source and value == kind and (entry or source == "catalog"):
            reason = f"Выбран тип «{entry.name if entry else kind}»"
        else:
            continue
        option = matches.setdefault(code, Option(code=code, name=track.name, track_version=track.version, reasons=[]))
        option.reasons.append(reason)
    result = Suggestions(version=RULES.version, kind_version=entry.version if entry else None,
                         options=list(matches.values()))
    return SuggestionView(**result.model_dump(), key=result.fingerprint())


def decision(view: SuggestionView, accepted: Acceptance | None, selected: list[str],
             previous: list[str] | None = None) -> str:
    if accepted:
        codes = set(accepted.codes)
        if len(codes) != len(accepted.codes):
            raise HTTPException(422, "Не повторяйте принятые треки.")
        if accepted.fingerprint != view.key or not codes <= {o.code for o in view.options}:
            raise HTTPException(409, "Подсказка изменилась. Пересчитайте её или выберите трек вручную.")
        if not codes.union(previous or ()) <= set(selected):
            raise HTTPException(422, "Принятие должно добавить трек и сохранить прежние отметки.")
    return Decision(suggestion=view, accepted=accepted, selected=selected).model_dump_json()


class Decision(BaseModel):
    suggestion: SuggestionView
    accepted: Acceptance | None
    selected: list[str]
