"""Tune how the keyword and meaning legs are fused, without tuning on the test set.

    python -m frontdesk.rag.tune --embedder gemini

The settings are chosen on the dev queries (eval/rag_dev.jsonl) only. The validation queries
(eval/rag_golden.jsonl) are scored once at the end for the chosen setting and the current
default, with a paired bootstrap on the per-query difference. The validation queries were seen
while the system was built, so they are not a held-out set. Runs against the throwaway
test database. Writes eval/rag_tuning_report.md.
"""

import argparse
import json
import random
from pathlib import Path

from frontdesk.config import get_settings
from frontdesk.rag.embeddings import build_embedder
from frontdesk.rag.evaluate import GOLDEN, ROOT, TENANT, K, metrics, prepare
from frontdesk.rag.retrieve import RRF_K, search

DEV = ROOT / "eval" / "rag_dev.jsonl"
REPORT = ROOT / "eval" / "rag_tuning_report.md"
KEYWORD_WEIGHTS = (0.1, 0.25, 0.5, 0.75, 1.0)
RRF_KS = (10, 60)
DEFAULT = ("hybrid", 1.0, RRF_K)  # what the app does today


def load(path: Path) -> list[dict]:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [c for c in rows if c["rel"]]


def configs() -> list[tuple[str, float, int]]:
    out: list[tuple[str, float, int]] = [("dense", 1.0, RRF_K), ("fts", 1.0, RRF_K)]
    out += [("hybrid", w, k) for k in RRF_KS for w in KEYWORD_WEIGHTS]
    return out


def label(cfg: tuple[str, float, int]) -> str:
    mode, w, k = cfg
    return mode if mode != "hybrid" else f"hybrid keyword weight {w}, rrf k {k}"


def per_query(db, emb, cases: list[dict], cfg: tuple[str, float, int]) -> list[dict]:
    mode, w, k = cfg
    out = []
    for c in cases:
        res = search(db, TENANT, c["q"], embedder=emb, mode=mode, k=K, weights={"fts": w}, rrf_k=k)
        out.append(metrics([h.key for h in res.hits], set(c["rel"])))
    return out


def mean(rows: list[dict], key: str) -> float:
    return sum(r[key] for r in rows) / len(rows)


def bootstrap(a: list[float], b: list[float], n: int = 5000) -> tuple[float, float, float]:
    """Mean of (a - b) and a 95% percentile interval, resampling queries."""
    rng = random.Random(0)
    diffs = [x - y for x, y in zip(a, b, strict=True)]
    means = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(n))
    return sum(diffs) / len(diffs), means[int(0.025 * n)], means[int(0.975 * n)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", choices=["local", "gemini", "hash"], default="gemini")
    a = ap.parse_args()
    emb = build_embedder(a.embedder, get_settings())
    db, n_chunks = prepare(emb)
    dev, test = load(DEV), load(GOLDEN)

    dev_rows = {cfg: per_query(db, emb, dev, cfg) for cfg in configs()}
    # choose on dev: best nDCG, then MRR, then the setting closest to the current default
    best = max(
        dev_rows,
        key=lambda c: (
            round(mean(dev_rows[c], "ndcg"), 4),
            round(mean(dev_rows[c], "mrr"), 4),
            -abs(c[1] - 1.0) - (0 if c[2] == RRF_K else 0.01),
        ),
    )

    L = [
        "# Fusion tuning (chosen on dev queries, checked on validation queries)",
        "",
        f"Embedder: `{emb.name}` · chunks indexed: {n_chunks} · k={K} · "
        f"dev queries: {len(dev)} (`eval/rag_dev.jsonl`) · validation queries: {len(test)} "
        "(`eval/rag_golden.jsonl`).",
        "",
        "Both sets were written by the project author. The dev set was written after the "
        "validation set and is deliberately messier (typos, short phrases, mixed Hinglish). "
        "The validation set is not used while choosing, but its queries were seen while the "
        "system was built, so it is not a held-out set. Neither set uses real buyer messages.",
        "",
        "## Dev results (the setting is chosen here)",
        "",
        "| Setting | Recall@4 | MRR | nDCG@4 |",
        "|---|---|---|---|",
    ]
    for cfg, rows in dev_rows.items():
        mark = " **(chosen)**" if cfg == best else ""
        L.append(
            f"| {label(cfg)}{mark} | {mean(rows, 'recall'):.2f} | {mean(rows, 'mrr'):.2f} "
            f"| {mean(rows, 'ndcg'):.2f} |"
        )

    dense_cfg = ("dense", 1.0, RRF_K)
    L += [
        "",
        "Dev queries, the three settings that matter (3 decimals):",
        "",
        "| Setting | Recall@4 | MRR | nDCG@4 |",
        "|---|---|---|---|",
    ]
    for name, cfg in (
        ("dense only", dense_cfg),
        (f"equal weights ({label(DEFAULT)})", DEFAULT),
        (f"chosen ({label(best)})", best),
    ):
        rows = dev_rows[cfg]
        L.append(
            f"| {name} | {mean(rows, 'recall'):.3f} | {mean(rows, 'mrr'):.3f} | {mean(rows, 'ndcg'):.3f} |"
        )
    L += ["", "Paired bootstrap on the dev queries (per-query nDCG):", ""]
    for name, cfg in (("dense only", dense_cfg), ("equal weights", DEFAULT)):
        d, lo, hi = bootstrap(
            [r["ndcg"] for r in dev_rows[best]], [r["ndcg"] for r in dev_rows[cfg]]
        )
        L.append(f"- chosen minus {name}: {d:+.3f} (95% interval {lo:+.3f} to {hi:+.3f})")
    chosen_t = per_query(db, emb, test, best)
    default_t = per_query(db, emb, test, DEFAULT)
    dense_t = per_query(db, emb, test, ("dense", 1.0, RRF_K))
    L += [
        "",
        "## Validation results (scored once)",
        "",
        "| Setting | Recall@4 | MRR | nDCG@4 |",
        "|---|---|---|---|",
    ]
    for name, rows in (
        (f"chosen: {label(best)}", chosen_t),
        (f"current default: {label(DEFAULT)}", default_t),
        ("dense only", dense_t),
    ):
        L.append(
            f"| {name} | {mean(rows, 'recall'):.2f} | {mean(rows, 'mrr'):.2f} "
            f"| {mean(rows, 'ndcg'):.2f} |"
        )
    L += [
        "",
        "Paired bootstrap on per-query nDCG (5000 resamples of the validation queries; this measures sampling noise on queries already seen, not generalisation):",
        "",
    ]
    for name, other in (("current default", default_t), ("dense only", dense_t)):
        d, lo, hi = bootstrap([r["ndcg"] for r in chosen_t], [r["ndcg"] for r in other])
        L.append(f"- chosen minus {name}: {d:+.3f} (95% interval {lo:+.3f} to {hi:+.3f})")
    text = "\n".join(L) + "\n"
    REPORT.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
