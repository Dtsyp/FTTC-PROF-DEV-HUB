from alembic import context
from sqlalchemy import create_engine, pool

from app.database import database_url, demo_database_url

demo = context.get_x_argument(as_dictionary=True).get("mode") == "demo"
url = demo_database_url("fttc_migrator") if demo else database_url("fttc_migrator")

if context.is_offline_mode():
    context.configure(url=url, literal_binds=True, version_table_schema="public")
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, version_table_schema="public")
        with context.begin_transaction():
            context.run_migrations()
