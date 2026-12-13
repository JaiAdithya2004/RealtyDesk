# Retrieval evaluation

Embedder: `gemini:gemini-embedding-2:384` · chunks indexed: 104 · k=4

| Method | Recall@4 | MRR | nDCG@4 |
|---|---|---|---|
| keyword (FTS) | 0.83 | 0.75 | 0.74 |
| dense | 0.99 | 0.97 | 0.97 |
| hybrid (RRF) | 0.93 | 0.92 | 0.88 |

MRR by language:

| Method | en | hi-deva | hinglish |
|---|---|---|---|
| keyword (FTS) | 0.74 (n=20) | 0.00 (n=2) | 0.86 (n=16) |
| dense | 0.94 (n=20) | 1.00 (n=2) | 1.00 (n=16) |
| hybrid (RRF) | 0.87 (n=20) | 1.00 (n=2) | 0.97 (n=16) |

- Out-of-scope questions correctly answered 'not found': **14/14**
- In-scope questions wrongly answered 'not found': **0/38**

Queries with no relevant chunk in the top 4: keyword (FTS): q14, q20, q37, q38; hybrid (RRF): q14
