# Fusion tuning (chosen on dev queries, checked on validation queries)

Embedder: `gemini:gemini-embedding-2:384` · chunks indexed: 104 · k=4 · dev queries: 40 (`eval/rag_dev.jsonl`) · validation queries: 38 (`eval/rag_golden.jsonl`).

Both sets were written by the project author. The dev set was written after the validation set and is deliberately messier (typos, short phrases, mixed Hinglish). The validation set is not used while choosing, but its queries were seen while the system was built, so it is not a held-out set. Neither set uses real buyer messages.

## Dev results (the setting is chosen here)

| Setting | Recall@4 | MRR | nDCG@4 |
|---|---|---|---|
| dense | 0.99 | 0.97 | 0.96 |
| fts | 0.81 | 0.74 | 0.72 |
| hybrid keyword weight 0.1, rrf k 10 | 0.99 | 0.97 | 0.97 |
| hybrid keyword weight 0.25, rrf k 10 | 0.99 | 0.96 | 0.96 |
| hybrid keyword weight 0.5, rrf k 10 | 0.99 | 0.95 | 0.94 |
| hybrid keyword weight 0.75, rrf k 10 | 0.99 | 0.92 | 0.92 |
| hybrid keyword weight 1.0, rrf k 10 | 0.99 | 0.89 | 0.90 |
| hybrid keyword weight 0.1, rrf k 60 **(chosen)** | 0.99 | 0.97 | 0.97 |
| hybrid keyword weight 0.25, rrf k 60 | 0.99 | 0.96 | 0.96 |
| hybrid keyword weight 0.5, rrf k 60 | 0.99 | 0.95 | 0.94 |
| hybrid keyword weight 0.75, rrf k 60 | 0.99 | 0.92 | 0.92 |
| hybrid keyword weight 1.0, rrf k 60 | 0.99 | 0.89 | 0.90 |

Dev queries, the three settings that matter (3 decimals):

| Setting | Recall@4 | MRR | nDCG@4 |
|---|---|---|---|
| dense only | 0.988 | 0.975 | 0.965 |
| equal weights (hybrid keyword weight 1.0, rrf k 60) | 0.988 | 0.887 | 0.896 |
| chosen (hybrid keyword weight 0.1, rrf k 60) | 0.988 | 0.975 | 0.967 |

Paired bootstrap on the dev queries (per-query nDCG):

- chosen minus dense only: +0.002 (95% interval +0.000 to +0.006)
- chosen minus equal weights: +0.071 (95% interval +0.031 to +0.118)

## Validation results (scored once)

| Setting | Recall@4 | MRR | nDCG@4 |
|---|---|---|---|
| chosen: hybrid keyword weight 0.1, rrf k 60 | 0.99 | 0.97 | 0.97 |
| current default: hybrid keyword weight 1.0, rrf k 60 | 0.93 | 0.92 | 0.88 |
| dense only | 0.99 | 0.97 | 0.97 |

Paired bootstrap on per-query nDCG (5000 resamples of the validation queries; this measures sampling noise on queries already seen, not generalisation):

- chosen minus current default: +0.085 (95% interval +0.021 to +0.149)
- chosen minus dense only: +0.000 (95% interval +0.000 to +0.000)
