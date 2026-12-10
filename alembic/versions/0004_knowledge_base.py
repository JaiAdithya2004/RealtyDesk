"""Knowledge base for RAG: documents, chunks (pgvector + full-text).

pgvector is installed in schema `extensions` (the Supabase convention) and every
reference is schema-qualified.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = ["kb_documents", "kb_chunks"]


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS extensions")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions")

    op.create_table(
        "kb_documents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("project_name", sa.Text(), nullable=True),
        sa.Column("lang", sa.Text(), server_default="en", nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["app.tenants.tenant_id"], name=op.f("fk_kb_documents_tenant_id_tenants")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_documents")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_kb_documents_tenant_id_id")),
        sa.UniqueConstraint("tenant_id", "slug", name=op.f("uq_kb_documents_tenant_id_slug")),
        schema="app",
    )
    op.create_table(
        "kb_chunks",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("section_id", sa.Text(), nullable=False),
        sa.Column("part", sa.Integer(), server_default="0", nullable=False),
        sa.Column("heading", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column(
            "tsv",
            TSVECTOR(),
            sa.Computed("to_tsvector('simple', coalesce(heading, '') || ' ' || text)", persisted=True),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["app.kb_documents.tenant_id", "app.kb_documents.id"],
            name=op.f("fk_kb_chunks_tenant_id_document_id_kb_documents"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_chunks")),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "section_id",
            "part",
            name=op.f("uq_kb_chunks_tenant_id_document_id_section_id_part"),
        ),
        schema="app",
    )
    # pgvector column added with raw SQL (no generic SQLAlchemy type for it).
    op.execute("ALTER TABLE app.kb_chunks ADD COLUMN embedding extensions.vector(384)")
    op.execute("CREATE INDEX ix_kb_chunks_tsv ON app.kb_chunks USING gin (tsv)")
    op.execute(
        "CREATE INDEX ix_kb_chunks_embedding ON app.kb_chunks "
        "USING hnsw (embedding extensions.vector_cosine_ops)"
    )

    for t in TABLES:
        op.execute(f"ALTER TABLE app.{t} ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        DECLARE r text;
        BEGIN
          FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
              EXECUTE format('REVOKE ALL ON TABLE app.kb_documents, app.kb_chunks FROM %I', r);
            END IF;
          END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("kb_chunks", schema="app")
    op.drop_table("kb_documents", schema="app")
