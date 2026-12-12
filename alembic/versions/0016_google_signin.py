"""Sign in with Google: remember which Google account a buyer is linked to.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("buyers", sa.Column("google_sub", sa.Text(), nullable=True), schema="app")
    op.create_unique_constraint(
        op.f("uq_buyers_google_sub"), "buyers", ["google_sub"], schema="app"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("uq_buyers_google_sub"), "buyers", schema="app", type_="unique")
    op.drop_column("buyers", "google_sub", schema="app")
