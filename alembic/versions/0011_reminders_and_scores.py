"""Visit reminders (when each was sent) and the reasons behind a lead's score.

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for col in ("first_reminder_sent_at", "second_reminder_sent_at"):
        op.add_column("visits", sa.Column(col, sa.DateTime(timezone=True)), schema="app")
    op.add_column(
        "leads",
        sa.Column("score_reasons", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        schema="app",
    )


def downgrade() -> None:
    op.drop_column("leads", "score_reasons", schema="app")
    for col in ("second_reminder_sent_at", "first_reminder_sent_at"):
        op.drop_column("visits", col, schema="app")
