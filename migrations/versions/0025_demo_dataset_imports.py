"""Track successful synthetic fixture imports for idempotent reruns."""
from alembic import op

revision = "0025_demo_dataset_imports"
down_revision = "0024_annual_choices"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE hub.demo_dataset_imports (
            dataset text PRIMARY KEY CHECK (length(dataset) BETWEEN 1 AND 100),
            imported_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)


def downgrade():
    op.execute("DROP TABLE hub.demo_dataset_imports")
