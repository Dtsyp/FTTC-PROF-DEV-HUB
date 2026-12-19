"""Prepare two labelled examples without overwriting edits or personal plans."""
import argparse
from pathlib import Path

from sqlalchemy import create_engine, text

from .config import read_config
from .database import database_url
from .seed import seed_profiles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    if not read_config(args.config).local_login:
        parser.error("Требуется режим local-synthetic")
    engine = create_engine(database_url("fttc_migrator"), hide_parameters=True)
    try:
        with engine.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != "fttc_test":
                parser.error("Для примера нужна отдельная БД fttc_test")
            seed_profiles(conn)
            editor = conn.scalar(text("""
                SELECT id FROM hub.profiles WHERE provider='local-synthetic' AND subject='editor'
            """))
            conn.execute(text("INSERT INTO hub.catalog_editors VALUES (:id) ON CONFLICT DO NOTHING"), {"id": editor})
            conn.execute(text("""
                WITH created AS (
                    INSERT INTO hub.plans (owner_id, start_year, goal)
                    SELECT id, 2026, 'Практика дебатов' FROM hub.profiles
                    WHERE provider='local-synthetic' AND subject='teacher-a'
                    ON CONFLICT DO NOTHING RETURNING id
                )
                INSERT INTO hub.plan_tracks SELECT id, 'extra_1' FROM created
            """))
            for number, title, catalog, kind, days in (
                (1, "Клуб дебатов на английском языке", "internal", "Проект", 18),
                (2, "Мастерская устной аргументации", "external", "Вебинар", 8),
            ):
                conn.execute(text("""
                    WITH created AS (
                        INSERT INTO hub.catalog_cards (id, title, catalog_kind, starts_on, source_url, published)
                        VALUES (:id, :title, :catalog, current_date + :days, :url, true)
                        ON CONFLICT DO NOTHING RETURNING *
                    ), labeled AS (
                        INSERT INTO hub.catalog_revisions
                            (card_id, version, action, actor_id, edited_by, state, title,
                             catalog_kind, starts_on, source_url, card_type, tracks)
                        SELECT id, version, 'publish', :editor, :editor, 'published', title,
                               catalog_kind, starts_on, source_url, :kind, '{learning}' FROM created
                        RETURNING card_id, version, starts_on
                    )
                    INSERT INTO hub.registration_deadlines SELECT card_id, version, starts_on - 3 FROM labeled
                """), {"id": f"00000049-0000-4000-8000-{number:012}", "editor": editor, "title": title,
                       "catalog": catalog, "kind": kind, "days": days, "url": f"https://example.invalid/{catalog}"})
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
