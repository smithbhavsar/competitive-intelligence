"""Reserve one non-failed delivery per report, including across worker restarts."""

import sqlalchemy as sa
from alembic import op

revision = "005"
down_revision = "004"


def upgrade():
    op.create_table(
        "deliveries",
        sa.Column("analysis_id", sa.String, sa.ForeignKey("reports.analysis_id"), primary_key=True),
        sa.Column("key_digest", sa.String, primary_key=True),
        sa.Column("sender", sa.String, nullable=False),
        sa.Column("recipient", sa.String, nullable=False),
        sa.Column("subject", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("started", sa.Integer, nullable=False),
        sa.Column("finished", sa.Integer),
        sa.Column("gmail_id", sa.String),
        sa.Column("error", sa.String),
    )
    op.create_index(
        "one_delivery_per_report",
        "deliveries",
        ["analysis_id"],
        unique=True,
        sqlite_where=sa.text("status != 'failed'"),
    )


def downgrade():
    op.drop_table("deliveries")
