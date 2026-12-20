"""One-time initialization of the dedicated fttc_demo database."""
from sqlalchemy import create_engine, text

from .database import demo_database_url
from .meeting_fixtures import prepare
from .seed import seed_profiles


def initialize(conn):
    # Serializes the first CREATE and the marker check, including overlapping manual retries.
    conn.execute(text("SELECT pg_advisory_xact_lock(950095)"))
    if conn.execute(text("SELECT current_user, current_database()")).one() != ("fttc_migrator", "fttc_demo"):
        raise ValueError("Expected fttc_migrator in fttc_demo")
    conn.execute(text("CREATE TABLE IF NOT EXISTS public.demo_seed (example text PRIMARY KEY)"))
    inserted = conn.scalar(text("""
        INSERT INTO public.demo_seed VALUES ('meeting-50')
        ON CONFLICT DO NOTHING RETURNING example
    """))
    if inserted:
        seed_profiles(conn)
        ids = dict(conn.execute(text("""
            SELECT replace(subject, '-', '_'), id FROM hub.profiles WHERE provider = 'local-synthetic'
        """)).all())
        prepare(conn, ids)
    return bool(inserted)


if __name__ == "__main__":
    engine = create_engine(demo_database_url("fttc_migrator"), hide_parameters=True)
    with engine.begin() as connection:
        created = initialize(connection)
    print("Demo initialized" if created else "Already initialized")
