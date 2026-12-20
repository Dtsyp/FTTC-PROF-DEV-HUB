"""Local #47 scenario. No external transport and no public confirmation endpoint."""
import argparse
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import create_engine, text

from .config import read_config
from .database import database_url
from .evidence import Decision, apply_decision
from .meeting_fixtures import CARD, prepare
from .seed import seed_profiles

EDITION = UUID("00000047-0000-4000-8000-000000000001")
MANUAL = uuid5(EDITION, "manual")
INTERNAL = uuid5(EDITION, "internal")


def examples(conn):
    if conn.scalar(text("SELECT current_database()")) != "fttc_test":
        raise ValueError("Требуется база fttc_test")
    seed_profiles(conn)
    ids = dict(conn.execute(text("""
        SELECT replace(subject,'-','_'), id FROM hub.profiles WHERE provider='local-synthetic'
    """)).all())
    prepare(conn, ids)
    params = dict(ids, manual=MANUAL, card=INTERNAL, external=CARD)
    conn.execute(text("""
        INSERT INTO hub.catalog_cards (id,title,catalog_kind,starts_on,source_url,published)
        VALUES (:card,'Практика оценивания · ИТМО','internal','2026-06-03','https://example.invalid/47',true)
        ON CONFLICT DO NOTHING
    """), params)
    conn.execute(text("""
        INSERT INTO hub.manual_achievements
            (owner_id,id,version,request_id,kind,title,starts_on,organization,role,track)
        VALUES (:teacher_a,:manual,1,gen_random_uuid(),'event','Формирующее оценивание в языковом классе',
                '2026-06-03','ИТМО','Докладчик','learning') ON CONFLICT DO NOTHING
    """), params)
    conn.execute(text("""
        INSERT INTO hub.plans (owner_id,start_year,goal)
        VALUES (:teacher_b,2025,'Изучить методы оценивания') ON CONFLICT DO NOTHING
    """), params)
    conn.execute(text("""
        INSERT INTO hub.plan_tracks (plan_id,code)
        SELECT id,'extra_1' FROM hub.plans WHERE owner_id=:teacher_b AND start_year=2025
        ON CONFLICT DO NOTHING
    """), params)
    conn.execute(text("""
        INSERT INTO hub.catalog_participations
            (owner_id,plan_id,card_id,track,kind,due_date,title,catalog_kind,source_url,starts_on,card_version)
        SELECT y.owner_id,y.id,c.id,'learning','event','2026-06-03',c.title,c.catalog_kind,
               c.source_url,c.starts_on,c.version
        FROM hub.plans y CROSS JOIN hub.catalog_cards c
        WHERE y.owner_id IN (:teacher_a,:teacher_b) AND y.start_year=2025 AND c.id=:card
        ON CONFLICT DO NOTHING
    """), params)
    events = []
    for name, catalog in (("teacher_a","external"), ("teacher_a","internal"), ("teacher_b","internal")):
        owner = ids[name]
        participation = conn.scalar(text("""
            SELECT id FROM hub.catalog_participations WHERE owner_id=:owner AND card_id=:card
        """), dict(owner=owner, card=CARD if catalog == "external" else INTERNAL))
        events.append(Decision(
            delivery_id=uuid5(participation,"confirm"), basis_id=uuid5(participation,"attendance"),
            participation_id=participation, owner_id=owner, catalog=catalog, edition_id=EDITION,
            role="Докладчик" if name == "teacher_a" else None, version=1, action="confirm",
            manual_id=MANUAL if catalog == "external" else None,
        ))
    return events, ids["editor"]


def run(conn, action):
    (external, internal, incomplete), editor = examples(conn)
    if action == "prepare":
        for event in (external, internal, incomplete):
            print(event.catalog, apply_decision(conn, event))
        conn.execute(text("""
            INSERT INTO evidence.grants (basis_id,version,reviewer) VALUES (:id,1,:editor)
            ON CONFLICT DO NOTHING
        """), dict(id=external.basis_id, editor=editor))
    else:
        event = internal if action == "revoke-internal" else external
        update = dict(delivery_id=uuid5(event.basis_id,action))
        if action != "late":
            update.update(action="revoke", version=2, role=None, manual_id=None)
        print(apply_decision(conn, event.model_copy(update=update)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("action", choices=["prepare", "revoke-internal", "revoke-external", "late"])
    args = parser.parse_args()
    if not read_config(args.config).local_login:
        parser.error("Нужен режим local-synthetic")
    engine = create_engine(database_url("fttc_migrator"), hide_parameters=True)
    with engine.begin() as connection:
        run(connection, args.action)
