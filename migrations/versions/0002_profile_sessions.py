"""Profiles linked to a provider identity and revocable browser sessions."""

from alembic import op

revision = "0002_sessions"
down_revision = "0001_hub"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE hub.profiles (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            provider text NOT NULL,
            subject text NOT NULL,
            display_name text NOT NULL,
            roles text[] NOT NULL,
            active boolean NOT NULL DEFAULT true,
            UNIQUE (provider, subject)
        )
    """)
    op.execute("""
        CREATE TABLE hub.sessions (
            token_hash bytea PRIMARY KEY,
            profile_id uuid NOT NULL REFERENCES hub.profiles(id) ON DELETE CASCADE,
            expires_at timestamptz NOT NULL
        )
    """)
    op.execute("GRANT SELECT ON hub.profiles TO fttc_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON hub.sessions TO fttc_app")


def downgrade() -> None:
    op.drop_table("sessions", schema="hub")
    op.drop_table("profiles", schema="hub")
