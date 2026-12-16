"""Owner-scoped research jobs and source evidence."""

import sqlalchemy as sa
from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.create_table(
        "analyses",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("run_id", sa.String, unique=True, nullable=False),
        sa.Column("customer_id", sa.Integer, sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("request_json", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("created", sa.Integer, nullable=False),
        sa.Column("deadline", sa.Integer, nullable=False),
        sa.Column("error", sa.String),
    )
    op.create_index("ix_analyses_customer_id", "analyses", ["customer_id"])
    op.create_table(
        "sources",
        sa.Column("analysis_id", sa.String, sa.ForeignKey("analyses.id"), primary_key=True),
        sa.Column("source_id", sa.String, primary_key=True),
        sa.Column("company", sa.String, nullable=False),
        sa.Column("purpose", sa.String, nullable=False),
        sa.Column("url", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("retrieved", sa.Integer),
        sa.Column("evidence", sa.String),
    )


def downgrade():
    op.drop_table("sources")
    op.drop_table("analyses")
