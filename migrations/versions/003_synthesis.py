"""Store validated Gemini output separately from the public research."""

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.create_table(
        "syntheses",
        sa.Column("analysis_id", sa.String, sa.ForeignKey("analyses.id"), primary_key=True),
        sa.Column("attempt", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("started", sa.Integer, nullable=False),
        sa.Column("finished", sa.Integer),
        sa.Column("error", sa.String),
        sa.Column("result", sa.String),
    )


def downgrade():
    op.drop_table("syntheses")
