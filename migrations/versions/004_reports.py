"""Persist the same report for browser, export and subsequent delivery."""

import sqlalchemy as sa
from alembic import op

revision = "004"
down_revision = "003"


def upgrade():
    op.create_table(
        "reports",
        sa.Column(
            "analysis_id", sa.String, sa.ForeignKey("syntheses.analysis_id"), primary_key=True
        ),
        sa.Column("attempt", sa.String, nullable=False),
        sa.Column("created", sa.Integer, nullable=False),
        sa.Column("document", sa.String, nullable=False),
        sa.Column("html", sa.String, nullable=False),
    )


def downgrade():
    op.drop_table("reports")
