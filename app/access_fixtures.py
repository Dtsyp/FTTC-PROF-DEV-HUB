"""Explicit transitions for the synthetic access demonstration in fttc_test."""
import argparse
from pathlib import Path

from sqlalchemy import Connection, create_engine, text

from .config import read_config
from .database import database_url
from .seed import seed_profiles

PLAN = "00000031-0000-4000-8000-000000000001"
ARCHIVE = "00000031-0000-4000-8000-000000000002"
CURRENT = "00000031-0000-4000-8000-000000000003"
PROJECT = "00000031-0000-4000-8000-000000000004"
CARD = "00000031-0000-4000-8000-000000000005"


def has_board(conn: Connection) -> bool:
    return conn.scalar(text("""
        SELECT EXISTS (SELECT FROM information_schema.columns
                       WHERE table_schema = 'hub' AND table_name = 'projects' AND column_name = 'version')
    """))


def reset(conn: Connection, ids: dict) -> None:
    conn.execute(text("""
        INSERT INTO hub.supervision (employee_id, supervisor_id)
        VALUES (:teacher_a, :supervisor_a), (:teacher_b, :supervisor_b)
        ON CONFLICT (employee_id) DO UPDATE SET supervisor_id = excluded.supervisor_id
    """), ids)
    conn.execute(text("""
        INSERT INTO hub.plans (id, owner_id, goal) VALUES (:plan, :teacher_a, 'SYN-GOAL-A')
        ON CONFLICT (id) DO UPDATE SET goal = excluded.goal
    """), ids)
    conn.execute(text("""
        INSERT INTO hub.meetings (id, employee_id, archived, staff_comment)
        VALUES (:archive, :teacher_a, true, 'SYN-COMMENT-ARCHIVE'),
               (:current, :teacher_a, false, 'SYN-COMMENT-CURRENT')
        ON CONFLICT (id) DO NOTHING
    """), ids)
    conn.execute(text("""
        DELETE FROM hub.meeting_comment_readers
        WHERE reader_id IN (:supervisor_a, :supervisor_b) AND meeting_id IN (:archive, :current)
    """), ids)
    conn.execute(text("""
        INSERT INTO hub.meeting_comment_readers (reader_id, meeting_id)
        VALUES (:supervisor_a, :archive), (:supervisor_a, :current), (:supervisor_b, :current)
    """), ids)
    if has_board(conn):
        guard = ""
        if conn.scalar(text("SELECT to_regclass('hub.project_specs')")):
            guard = "AND NOT EXISTS (SELECT FROM hub.project_specs WHERE project_id = p.id AND archived)"
        conn.execute(text(f"""
            INSERT INTO hub.projects AS p (id, author_id, title, published, description, contact_url)
            VALUES (:project, :teacher_a, 'SYN-PROJECT-A', true, 'Описание тестового проекта',
                    'https://example.invalid/contact/teacher-a')
            ON CONFLICT (id) DO UPDATE SET published = true,
                description = coalesce(p.description, excluded.description),
                contact_url = coalesce(p.contact_url, excluded.contact_url), version = p.version + 1
            WHERE NOT p.published AND p.author_id = excluded.author_id {guard}
        """), ids)
    else:
        conn.execute(text("""
            INSERT INTO hub.projects (id, author_id, title, published)
            VALUES (:project, :teacher_a, 'SYN-PROJECT-A', true)
            ON CONFLICT (id) DO UPDATE SET published = true
        """), ids)
    catalog_reset = "title = excluded.title"
    # The same demonstration can run from the #31 revision during an upgrade.
    if conn.scalar(text("""
        SELECT EXISTS (SELECT FROM information_schema.columns
                       WHERE table_schema = 'hub' AND table_name = 'catalog_cards' AND column_name = 'version')
    """)):
        catalog_reset += """, catalog_kind = NULL, starts_on = NULL, ends_on = NULL,
            source_url = NULL, published = false, version = card.version + 1
            WHERE card.title <> excluded.title OR card.catalog_kind IS NOT NULL OR card.starts_on IS NOT NULL
               OR card.ends_on IS NOT NULL OR card.source_url IS NOT NULL OR card.published"""
    conn.execute(text(f"""
        INSERT INTO hub.catalog_cards AS card (id, title) VALUES (:card, 'SYN-CARD')
        ON CONFLICT (id) DO UPDATE SET {catalog_reset}
    """), ids)
    conn.execute(text("""
        INSERT INTO hub.catalog_editors VALUES (:editor) ON CONFLICT DO NOTHING
    """), ids)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("action", choices=["reset", "transfer", "grant-archive", "unpublish"])
    args = parser.parse_args()
    if not read_config(args.config).local_login:
        parser.error("Требуется режим local-synthetic")
    engine = create_engine(database_url("fttc_migrator"), hide_parameters=True)
    try:
        with engine.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                parser.error("Для демонстрации требуется отдельная БД fttc_test")
            if args.action == "reset":
                seed_profiles(conn)
            ids = dict(conn.execute(text("""
                SELECT replace(subject, '-', '_'), id FROM hub.profiles
                WHERE provider = 'local-synthetic' AND subject IN
                    ('teacher-a', 'teacher-b', 'supervisor-a', 'supervisor-b', 'editor')
            """)).all())
            ids.update(plan=PLAN, archive=ARCHIVE, current=CURRENT, project=PROJECT, card=CARD)
            if args.action == "reset":
                reset(conn, ids)
                return
            if not conn.scalar(text("SELECT EXISTS (SELECT FROM hub.meetings WHERE id = :archive)"), ids):
                parser.error("Сначала подготовьте данные командой reset")
            if args.action == "transfer":
                conn.execute(text("""
                    UPDATE hub.supervision SET supervisor_id = :supervisor_b
                    WHERE employee_id = :teacher_a
                """), ids)
            elif args.action == "grant-archive":
                conn.execute(text("""
                    INSERT INTO hub.meeting_comment_readers VALUES (:supervisor_b, :archive)
                    ON CONFLICT DO NOTHING
                """), ids)
            elif args.action == "unpublish":
                bump = ", version = version + 1" if has_board(conn) else ""
                conn.execute(text(f"UPDATE hub.projects SET published = false{bump} WHERE id = :project AND published"), ids)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
