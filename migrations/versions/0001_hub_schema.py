"""Create the application schema."""

from alembic import op

revision = "0001_hub"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA hub")
    op.execute("GRANT USAGE ON SCHEMA hub TO fttc_app")


def downgrade() -> None:
    op.execute("DROP SCHEMA hub")
