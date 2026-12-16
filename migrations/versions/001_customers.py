"""Customer authentication and Google authorization."""

import sqlalchemy as sa
from alembic import op

revision = "001"
down_revision = None


def upgrade():
    op.create_table(
        "customers",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("label", sa.String, nullable=False, unique=True),
        sa.Column("key_digest", sa.String, nullable=False, unique=True),
    )
    op.create_table(
        "oauth_sessions",
        sa.Column("cookie_digest", sa.String, primary_key=True),
        sa.Column("customer_id", sa.Integer, sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("expires_at", sa.Integer, nullable=False),
        sa.Column("state_digest", sa.String, unique=True),
        sa.Column("protected_data", sa.LargeBinary),
    )
    op.create_table(
        "email_connections",
        sa.Column("customer_id", sa.Integer, sa.ForeignKey("customers.id"), primary_key=True),
        sa.Column("google_subject", sa.String, nullable=False, unique=True),
        sa.Column("email", sa.String, nullable=False, unique=True),
        sa.Column("encrypted_refresh", sa.LargeBinary, nullable=False),
    )


def downgrade():
    for name in ("email_connections", "oauth_sessions", "customers"):
        op.drop_table(name)
