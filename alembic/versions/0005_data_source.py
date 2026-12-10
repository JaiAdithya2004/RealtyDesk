"""Record where each project/unit row came from, so sample data is never mistaken for real.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

SOURCES = ("rera_public", "brochure", "partner_feed", "sample_illustrative")
_IN = ", ".join(f"'{s}'" for s in SOURCES)


def upgrade() -> None:
    for table in ("projects", "units"):
        op.add_column(
            table,
            sa.Column(
                "data_source", sa.Text(), server_default="sample_illustrative", nullable=False
            ),
            schema="app",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_data_source_valid"), table, f"data_source IN ({_IN})", schema="app"
        )


def downgrade() -> None:
    for table in ("projects", "units"):
        op.drop_constraint(op.f(f"ck_{table}_data_source_valid"), table, schema="app")
        op.drop_column(table, "data_source", schema="app")
