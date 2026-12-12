"""Public profile fields a company fills in from the dashboard.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

COLUMNS = ("description", "city", "phone")


def upgrade() -> None:
    for name in COLUMNS:
        op.add_column("tenants", sa.Column(name, sa.Text(), nullable=True), schema="app")


def downgrade() -> None:
    for name in COLUMNS:
        op.drop_column("tenants", name, schema="app")
