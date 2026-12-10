"""Turn a firm's own documents (.md / .txt / .pdf) into knowledge-base `Doc`s.

  python -m frontdesk.rag.files DIR --tenant ID [--project NAME] [--embedder gemini|local|hash] [--apply]

Dry run by default: parses, reports, and writes nothing. Text is never rewritten, only
whitespace-cleaned. Image-only PDF pages are reported, not guessed at (no OCR).

Optional front matter in .md/.txt:
    ---
    title: Zen Park brochure
    project: Zen Park
    lang: en
    ---
"""

import argparse
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from frontdesk.engine import guards
from frontdesk.rag.corpus import Doc, Section, slugify
from frontdesk.tools.knowledge import mask_money

SUFFIXES = {".md", ".txt", ".pdf"}
MIN_PAGE_CHARS = 20
GROUP_CHARS = 900  # plain-text paragraphs are grouped into sections of about this size
_DEVA = re.compile(r"[ऀ-ॿ]")
_CTRL = re.compile(r"[^\S\n]+")


@dataclass
class FileResult:
    path: Path
    doc: Doc | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    prices_masked_at_search: int = 0


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if c == "\n" or c == "\t" or unicodedata.category(c)[0] != "C")
    lines = [_CTRL.sub(" ", ln).strip() for ln in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text
    meta = {}
    for ln in text[4:end].splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            meta[k.strip().lower()] = v.strip()
    return meta, text[end + 4 :].lstrip("\n")


def _unique(base: str, seen: set[str]) -> str:
    sid, n = base or "section", 2
    while sid in seen:
        sid, n = f"{base}-{n}", n + 1
    seen.add(sid)
    return sid


def sections_from_markdown(text: str) -> tuple[list[tuple[str, str]], str | None]:
    """(heading, body) pairs split on #-headings; also the first H1, if any."""
    out: list[tuple[str, list[str]]] = [("Overview", [])]
    h1 = None
    for ln in text.split("\n"):
        m = re.match(r"^(#{1,4})\s+(.*\S)\s*$", ln)
        if m:
            if m.group(1) == "#" and h1 is None:
                h1 = m.group(2)
            out.append((m.group(2), []))
        else:
            out[-1][1].append(ln)
    return [(h, "\n".join(b).strip()) for h, b in out if "\n".join(b).strip()], h1


def sections_from_plain(text: str) -> list[tuple[str, str]]:
    groups, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = " ".join(para.split())
        if not para:
            continue
        if cur and len(cur) + len(para) > GROUP_CHARS:
            groups.append(cur)
            cur = para
        else:
            cur = f"{cur} {para}".strip()
    if cur:
        groups.append(cur)
    return [(f"Part {i}", g) for i, g in enumerate(groups, 1)]


def read_pdf(path: Path, res: FileResult) -> list[tuple[str, str]]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            res.errors.append("PDF is encrypted; remove the password and retry")
            return []
        pages = [(i, p.extract_text() or "") for i, p in enumerate(reader.pages, 1)]
    except Exception as e:
        res.errors.append(f"cannot read PDF ({type(e).__name__})")
        return []
    out = []
    for i, raw in pages:
        text = " ".join(clean(raw).split())
        if len(text) < MIN_PAGE_CHARS:
            res.warnings.append(
                f"page {i} has no extractable text (scanned image? OCR is not supported)"
            )
            continue
        out.append((f"Page {i}", text))
    return out


def load_file(path: Path, root: Path, project: str | None = None) -> FileResult:
    res = FileResult(path)
    meta: dict[str, str] = {}
    h1 = None
    if path.suffix.lower() == ".pdf":
        secs = read_pdf(path, res)
    else:
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            res.errors.append("not valid UTF-8 text")
            return res
        meta, body = split_front_matter(raw.replace("\r\n", "\n"))
        body = clean(body)
        if path.suffix.lower() == ".md":
            secs, h1 = sections_from_markdown(body)
        else:
            secs = sections_from_plain(body)
    if res.errors:
        return res
    if not secs:
        res.errors.append("no readable text found")
        return res

    seen: set[str] = set()
    sections = []
    for heading, body in secs:
        if any(f.startswith("injection_suspected") for f in guards.pre_check(body).flags):
            res.warnings.append(
                f"section {heading!r} contains instruction-like text; it is withheld at search time"
            )
        res.prices_masked_at_search += mask_money(body)[1]
        sections.append(Section(_unique(slugify(heading), seen), heading, body))

    rel = path.relative_to(root).with_suffix("")
    sample = " ".join(b for _, b in secs)[:2000]
    deva = len(_DEVA.findall(sample)) / max(1, len(sample))
    lang = meta.get("lang") or ("hi" if deva > 0.3 else "en")
    title = meta.get("title") or h1 or path.stem.replace("_", " ").replace("-", " ").title()
    res.doc = Doc(
        slug=slugify(str(rel)),
        title=title,
        lang=lang,
        sections=tuple(sections),
        project_name=meta.get("project") or project,
    )
    return res


def load_dir(root: Path, project: str | None = None) -> list[FileResult]:
    files = sorted(p for p in root.rglob("*") if p.suffix.lower() in SUFFIXES and p.is_file())
    results = [load_file(p, root, project) for p in files]
    slugs: dict[str, Path] = {}
    for r in results:
        if r.doc is None:
            continue
        if r.doc.slug in slugs:
            r.errors.append(
                f"slug {r.doc.slug!r} collides with {slugs[r.doc.slug].name}; rename a file"
            )
            r.doc = None
        else:
            slugs[r.doc.slug] = r.path
    return results


def format_report(results: list[FileResult]) -> str:
    lines = []
    for r in results:
        if r.doc is None:
            lines.append(f"  ERROR   {r.path.name}: {'; '.join(r.errors)}")
            continue
        chars = sum(len(s.text) for s in r.doc.sections)
        lines.append(
            f"  ok      {r.path.name}: {len(r.doc.sections)} sections, {chars} chars, lang={r.doc.lang}"
            f", project={r.doc.project_name or '-'}"
            + (
                f", {r.prices_masked_at_search} price(s) will be masked in answers"
                if r.prices_masked_at_search
                else ""
            )
        )
        lines += [f"  WARNING {r.path.name}: {w}" for w in r.warnings]
    ok = sum(r.doc is not None for r in results)
    lines.insert(0, f"files: {len(results)}   readable: {ok}   failed: {len(results) - ok}")
    return "\n".join(lines)


def main() -> int:
    from sqlalchemy.orm import Session

    from frontdesk.config import get_settings
    from frontdesk.db.models import Tenant
    from frontdesk.db.session import make_engine
    from frontdesk.rag.embeddings import build_embedder
    from frontdesk.rag.ingest import ingest

    ap = argparse.ArgumentParser(description="Index a firm's documents into the knowledge base")
    ap.add_argument("directory", type=Path)
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--project", help="project name applied to files without front matter")
    ap.add_argument("--embedder", choices=["gemini", "local", "hash"], default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--target", choices=["main", "test"], default="main")
    a = ap.parse_args()

    results = load_dir(a.directory, a.project)
    print(format_report(results))
    docs = [r.doc for r in results if r.doc is not None]
    if not docs:
        print("\nNothing to index.")
        return 1
    if not a.apply:
        print("\nDry run: nothing was written. Re-run with --apply to index.")
        return 0

    cfg = get_settings()
    emb = build_embedder(a.embedder or cfg.embedding_provider, cfg)
    url = cfg.sqlalchemy_test_url if a.target == "test" else cfg.sqlalchemy_url
    with Session(make_engine(url)) as db, db.begin():
        if db.get(Tenant, a.tenant) is None:
            print(f"Unknown tenant {a.tenant!r}.", file=sys.stderr)
            return 2
        stats = ingest(db, emb, a.tenant, docs, datetime.now(UTC))
    print(f"\nindexed with {emb.name}: {stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
