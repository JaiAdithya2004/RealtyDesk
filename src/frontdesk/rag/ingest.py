"""Idempotent ingestion: re-running re-embeds only chunks whose text (or embedding
model) changed, and removes chunks that no longer exist."""

import hashlib
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from frontdesk.db.models import KbChunk, KbDocument
from frontdesk.rag.corpus import Doc
from frontdesk.rag.embeddings import Embedder

MAX_CHARS = 700


def split_text(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """Keep a section whole when it fits; otherwise split on sentence boundaries."""
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return [text]
    parts, cur = [], ""
    for sent in text.replace("? ", "?|").replace(". ", ".|").split("|"):
        if cur and len(cur) + len(sent) + 1 > max_chars:
            parts.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    return [*parts, cur] if cur else parts


def _hash(model: str, heading: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{heading}\n{text}".encode()).hexdigest()


def ingest(
    db: Session, embedder: Embedder, tenant_id: str, docs: list[Doc], now: datetime
) -> dict[str, int]:
    stats = {"documents": 0, "chunks": 0, "embedded": 0, "unchanged": 0, "removed": 0}
    wanted: dict[int, set[tuple[str, int]]] = {}
    todo: list[tuple[KbChunk, str]] = []

    for d in docs:
        doc = db.scalars(
            select(KbDocument).where(KbDocument.tenant_id == tenant_id, KbDocument.slug == d.slug)
        ).first()
        if doc is None:
            doc = KbDocument(tenant_id=tenant_id, slug=d.slug, title=d.title, lang=d.lang)
            db.add(doc)
        doc.title, doc.project_name, doc.lang, doc.updated_at = d.title, d.project_name, d.lang, now
        db.flush()
        stats["documents"] += 1
        wanted[doc.id] = set()
        existing = {
            (c.section_id, c.part): c
            for c in db.scalars(
                select(KbChunk).where(KbChunk.tenant_id == tenant_id, KbChunk.document_id == doc.id)
            )
        }
        for sec in d.sections:
            # The document title is part of the chunk, so "Aarav Skyline amenities" can match
            # a section whose own text never repeats the project name.
            heading = f"{d.title} - {sec.heading}"
            for part, piece in enumerate(split_text(sec.text)):
                wanted[doc.id].add((sec.id, part))
                h = _hash(embedder.name, heading, piece)
                chunk = existing.get((sec.id, part))
                stats["chunks"] += 1
                if chunk is not None and chunk.content_hash == h and chunk.embedding is not None:
                    stats["unchanged"] += 1
                    continue
                if chunk is None:
                    chunk = KbChunk(
                        tenant_id=tenant_id, document_id=doc.id, section_id=sec.id, part=part
                    )
                    db.add(chunk)
                chunk.heading, chunk.text, chunk.content_hash = heading, piece, h
                todo.append((chunk, f"{heading}. {piece}"))

    if todo:
        for (chunk, _), vec in zip(
            todo, embedder.embed_documents([t for _, t in todo]), strict=True
        ):
            chunk.embedding = vec
        stats["embedded"] = len(todo)
    db.flush()

    for doc_id, keep in wanted.items():
        for c in db.scalars(
            select(KbChunk).where(KbChunk.tenant_id == tenant_id, KbChunk.document_id == doc_id)
        ):
            if (c.section_id, c.part) not in keep:
                db.execute(delete(KbChunk).where(KbChunk.id == c.id))
                stats["removed"] += 1
    return stats
