"""Sale outcomes: did a lead buy, walk away, or is still deciding. Set by staff.

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL means "not known yet", which is different from "lost": it is never a training answer.
    op.add_column("leads", sa.Column("outcome", sa.Text(), nullable=True), schema="app")
    op.add_column("leads", sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True), schema="app")
    op.add_column("leads", sa.Column("outcome_by", sa.Text(), nullable=True), schema="app")
    op.add_column("leads", sa.Column("outcome_note", sa.Text(), nullable=True), schema="app")
    # What the assistant thinks it saw in the chat, waiting for staff to accept or dismiss.
    op.add_column("leads", sa.Column("outcome_suggestion", JSONB, nullable=True), schema="app")
    op.add_column(
        "leads", sa.Column("outcome_checked_at", sa.DateTime(timezone=True), nullable=True), schema="app"
    )
    op.create_check_constraint(
        op.f("ck_leads_outcome_valid"),
        "leads",
        "outcome IS NULL OR outcome IN ('deciding', 'bought', 'lost')",
        schema="app",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_leads_outcome_valid"), "leads", schema="app")
    for col in (
        "outcome_checked_at",
        "outcome_suggestion",
        "outcome_note",
        "outcome_by",
        "outcome_at",
        "outcome",
    ):
        op.drop_column("leads", col, schema="app")
