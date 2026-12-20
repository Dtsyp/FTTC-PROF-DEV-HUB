"""Prepare local fixture identities using the database owner's connection."""
import argparse
from pathlib import Path

from sqlalchemy import create_engine, text

from .config import read_config
from .database import database_url

PROFILES = (
    ("teacher-a", "Преподаватель А · SYN-PROFILE-A", ["teacher"]),
    ("teacher-b", "Преподаватель Б · SYN-PROFILE-B", ["teacher"]),
    ("supervisor-a", "Руководитель А · SYN-PROFILE-SUP-A", ["supervisor", "teacher"]),
    ("supervisor-b", "Руководитель Б · SYN-PROFILE-SUP-B", ["supervisor"]),
    ("admin", "Администратор · SYN-ADMIN", ["admin"]),
    ("editor", "Редактор · SYN-EDITOR", ["teacher"]),
)


def seed_profiles(connection):
    for subject, name, roles in PROFILES:
        connection.execute(text("""
            INSERT INTO hub.profiles (provider, subject, display_name, roles)
            VALUES ('local-synthetic', :subject, :name, :roles)
            ON CONFLICT (provider, subject) DO NOTHING
        """), {"subject": subject, "name": name, "roles": roles})

    # The fixture is also used when preparing data before upgrading to 0018.
    if connection.scalar(text("SELECT to_regclass('taxonomy.editors') IS NULL")):
        return
    connection.execute(text("""
        INSERT INTO taxonomy.editors (profile_id)
        SELECT id FROM hub.profiles WHERE provider = 'local-synthetic' AND subject = 'admin'
        ON CONFLICT DO NOTHING
    """))


def main() -> None:
    parser = argparse.ArgumentParser(description="Подготовка синтетических пользователей")
    parser.add_argument("config", type=Path)
    parser.add_argument("--grant-catalog-editor", action="store_true",
                        help="Выдать тестовому редактору право управления каталогами")
    parser.add_argument("--sample-catalogs", action="store_true",
                        help="Добавить два опубликованных синтетических примера для планирования в fttc_test")
    args = parser.parse_args()
    if not read_config(args.config).local_login:
        parser.error("Подготовка разрешена только в режиме local-synthetic")
    engine = create_engine(database_url("fttc_migrator"), hide_parameters=True)
    try:
        with engine.begin() as connection:
            if args.sample_catalogs and connection.scalar(text("SELECT current_database()")) != "fttc_test":
                parser.error("Примеры каталогов предназначены для отдельной БД fttc_test")
            seed_profiles(connection)
            if args.sample_catalogs:
                connection.execute(text("""
                    INSERT INTO hub.catalog_cards
                        (id, title, catalog_kind, source_url, starts_on, published)
                    VALUES ('00000046-0000-4000-8000-000000000001', 'Лаборатория языковых практик',
                            'internal', 'https://example.invalid/itmo/lab', NULL, true),
                           ('00000046-0000-4000-8000-000000000002', 'Форум преподавателей языков',
                            'external', 'https://example.invalid/forum', '2025-10-10', true)
                    ON CONFLICT (id) DO NOTHING
                """))
            if args.grant_catalog_editor:
                connection.execute(text("""
                    INSERT INTO hub.catalog_editors (profile_id)
                    SELECT id FROM hub.profiles WHERE provider = 'local-synthetic' AND subject = 'editor'
                    ON CONFLICT DO NOTHING
                """))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
