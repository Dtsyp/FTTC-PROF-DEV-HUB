"""Prepare or transfer the synthetic one-to-one meeting scenario in fttc_test."""
import argparse
from pathlib import Path
from uuid import UUID

from sqlalchemy import Connection, create_engine, text

from .config import read_config
from .database import database_url
from .seed import seed_profiles

CARD = "00000050-0000-4000-8000-000000000001"
ACTIVITY = "00000050-0000-4000-8000-000000000002"


def prepare(conn: Connection, ids: dict) -> None:
    conn.execute(text("""
        INSERT INTO hub.supervision (employee_id, supervisor_id)
        VALUES (:teacher_a, :supervisor_a) ON CONFLICT DO NOTHING
    """), ids)
    conn.execute(text("""
        INSERT INTO hub.catalog_editors (profile_id) VALUES (:editor) ON CONFLICT DO NOTHING
    """), ids)
    conn.execute(text("""
        INSERT INTO hub.plans (owner_id, start_year, goal)
        VALUES (:teacher_a, 2025, 'Освоить формирующее оценивание') ON CONFLICT DO NOTHING
    """), ids)
    plan = conn.scalar(text("""
        SELECT id FROM hub.plans WHERE owner_id = :teacher_a AND start_year = 2025
    """), ids)
    params = dict(ids, plan=plan, card=CARD, activity=ACTIVITY)
    conn.execute(text("""
        INSERT INTO hub.plan_tracks (plan_id, code) SELECT :plan, 'extra_1'
        WHERE NOT EXISTS (SELECT FROM hub.plan_tracks WHERE plan_id = :plan)
        ON CONFLICT DO NOTHING
    """), params)
    conn.execute(text("""
        INSERT INTO hub.plan_activities (id, plan_id, track, kind, title, due_date, result)
        VALUES (:activity, :plan, 'learning', 'training', 'Практикум по обратной связи',
                '2026-05-22', 'Подготовлена рубрика для устных ответов')
        ON CONFLICT DO NOTHING
    """), params)
    conn.execute(text("""
        INSERT INTO hub.catalog_cards (id, title, catalog_kind, starts_on, source_url, published)
        VALUES (:card, 'Семинар по формирующему оцениванию', 'external', '2026-06-03',
                'https://example.invalid/assessment-seminar', true)
        ON CONFLICT DO NOTHING
    """), params)
    # Only the original planning insert can add the initial mark. A later
    # correction, including a withdrawn mark, survives another preparation.
    conn.execute(text("""
        WITH created AS (
            INSERT INTO hub.catalog_participations
                (owner_id, plan_id, card_id, track, kind, due_date, title, catalog_kind,
                 source_url, starts_on, ends_on, card_version)
            SELECT :teacher_a, :plan, c.id, 'learning', 'event', '2026-06-03', c.title, c.catalog_kind,
                   c.source_url, c.starts_on, c.ends_on, c.version
            FROM hub.catalog_cards c WHERE c.id = :card AND c.published
            ON CONFLICT (owner_id, card_id) DO NOTHING RETURNING id
        )
        INSERT INTO hub.participation_marks (participation_id, version, marked)
        SELECT id, 1, true FROM created
    """), params)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("prepare", help="Подготовить пример для сравнения")
    actions.add_parser("transfer", help="Передать преподавателя А руководителю Б")
    actions.add_parser("grant", help="Дать Б доступ к конкретной встрече А").add_argument("meeting_id", type=UUID)
    args = parser.parse_args()
    if not read_config(args.config).local_login:
        parser.error("Требуется режим local-synthetic")
    engine = create_engine(database_url("fttc_migrator"), hide_parameters=True)
    try:
        with engine.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                parser.error("Требуется отдельная синтетическая БД fttc_test")
            if args.action == "prepare":
                seed_profiles(conn)
            ids = dict(conn.execute(text("""
                SELECT replace(subject, '-', '_'), id FROM hub.profiles
                WHERE provider = 'local-synthetic'
                  AND subject IN ('teacher-a', 'supervisor-a', 'supervisor-b', 'editor')
            """)).all())
            if len(ids) != 4:
                parser.error("Сначала подготовьте пример командой prepare")
            if args.action == "prepare":
                prepare(conn, ids)
            elif args.action == "transfer":
                assigned = conn.execute(text("""
                    UPDATE hub.supervision SET supervisor_id = :supervisor_b
                    WHERE employee_id = :teacher_a AND supervisor_id IN (:supervisor_a, :supervisor_b)
                """), ids)
                if assigned.rowcount != 1:
                    parser.error("Ожидалось назначение преподавателя А руководителю А или Б")
            else:
                params = dict(ids, meeting=args.meeting_id)
                target = conn.scalar(text("""
                    SELECT m.id FROM hub.meetings m
                    JOIN hub.supervision s ON s.employee_id = m.employee_id
                    WHERE m.id = :meeting AND m.employee_id = :teacher_a AND m.author_id = :supervisor_a
                      AND s.supervisor_id = :supervisor_b FOR SHARE OF s
                """), params)
                if target is None:
                    parser.error("Нужна встреча руководителя А с преподавателем А после передачи Б")
                conn.execute(text("""
                    INSERT INTO hub.meeting_comment_readers (reader_id, meeting_id)
                    VALUES (:supervisor_b, :meeting) ON CONFLICT DO NOTHING
                """), params)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
