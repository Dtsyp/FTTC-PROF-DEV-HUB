"""Offline staff account administration using the database owner's connection."""
import argparse
import re
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from .config import read_config
from .database import database_url, require_staff_database
from .passwords import hasher


def password_hash():
    warnings.simplefilter("error", GetPassWarning)
    value = getpass("Пароль (15–256 символов): ")
    if not 15 <= len(value) <= 256 or not value.strip() or value != getpass("Повторите пароль: "):
        raise ValueError("Пароль не подходит или не совпадает")
    return hasher.hash(value)


def manage(conn, args, encoded=None):
    login = args.login.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.@+-]{0,127}", login):
        raise ValueError("Недопустимый логин")
    if args.action == "create":
        if not 1 <= len(args.name.strip()) <= 120:
            raise ValueError("Укажите имя сотрудника")
        profile = conn.scalar(text("""
            INSERT INTO hub.profiles (provider, subject, display_name, roles)
            VALUES ('staff', :subject, :name, :roles) RETURNING id
        """), {"subject": str(uuid4()), "name": args.name.strip(),
               "roles": sorted(set(args.role or ["teacher"]))})
        conn.execute(text("""
            INSERT INTO hub.credentials (profile_id, login, password_hash) VALUES (:id, :login, :encoded)
        """), {"id": profile, "login": login, "encoded": encoded})
        return profile
    profile = conn.scalar(text("""
        SELECT profile_id FROM hub.credentials WHERE login = :login FOR UPDATE
    """), {"login": login})
    if not profile:
        raise ValueError("Учётная запись не найдена")
    if args.action == "password":
        conn.execute(text("""
            UPDATE hub.credentials SET password_hash = :encoded, failures = 0, blocked_until = NULL
            WHERE profile_id = :id
        """), {"encoded": encoded, "id": profile})
    elif args.action == "link":
        oidc = read_config(args.config).oidc
        if not oidc or not args.subject.strip():
            raise ValueError("Для привязки нужны настройки OIDC и проверенный subject")
        linked = conn.execute(text("""
            UPDATE hub.credentials SET issuer = :issuer, subject = :subject
            WHERE profile_id = :id AND issuer IS NULL
        """), {"issuer": oidc.issuer, "subject": args.subject, "id": profile})
        if not linked.rowcount:
            raise ValueError("Сначала снимите предыдущую привязку")
    elif args.action == "unlink":
        conn.execute(text("UPDATE hub.credentials SET issuer = NULL, subject = NULL WHERE profile_id = :id"),
                     {"id": profile})
    else:
        conn.execute(text("UPDATE hub.profiles SET active = :active WHERE id = :id"),
                     {"id": profile, "active": args.action == "enable"})
    conn.execute(text("DELETE FROM hub.sessions WHERE profile_id = :id"), {"id": profile})
    return profile


def main():
    parser = argparse.ArgumentParser(description="Учётные записи сотрудников")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("create", "password", "link", "unlink", "disable", "enable"):
        command = actions.add_parser(name)
        command.add_argument("login")
        if name == "create":
            command.add_argument("--name", required=True)
            command.add_argument("--role", action="append", choices=["teacher", "supervisor", "admin"])
        if name == "link":
            command.add_argument("--config", type=Path, default=Path("production.toml"))
            command.add_argument("--subject", required=True)
    args = parser.parse_args()
    engine = create_engine(database_url("fttc_migrator"), hide_parameters=True)
    try:
        encoded = password_hash() if args.action in ("create", "password") else None
        with engine.begin() as conn:
            require_staff_database(conn)
            profile = manage(conn, args, encoded)
        print(f"Готово. ID профиля {profile}")
    except GetPassWarning:
        parser.error("Запустите команду в интерактивном терминале со скрытым вводом")
    except ValueError as error:
        parser.error(str(error))
    except IntegrityError:
        parser.error("Проверьте уникальность логина и привязки ITMO ID")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
