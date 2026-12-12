# Retrieval evaluation

Embedder: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 + reranker` · chunks indexed: 104 · k=4

| Method | Recall@4 | MRR | nDCG@4 |
|---|---|---|---|
| keyword (FTS) | 0.83 | 0.75 | 0.74 |
| dense | 0.84 | 0.85 | 0.81 |
| hybrid (RRF) | 0.91 | 0.87 | 0.84 |
| hybrid + rerank | 0.95 | 0.99 | 0.94 |

MRR by language:

| Method | en | hi-deva | hinglish |
|---|---|---|---|
| keyword (FTS) | 0.74 (n=20) | 0.00 (n=2) | 0.86 (n=16) |
| dense | 0.94 (n=20) | 0.75 (n=2) | 0.75 (n=16) |
| hybrid (RRF) | 0.92 (n=20) | 0.75 (n=2) | 0.83 (n=16) |
| hybrid + rerank | 1.00 (n=20) | 1.00 (n=2) | 0.97 (n=16) |

- Out-of-scope questions correctly answered 'not found': **14/14**
- In-scope questions wrongly answered 'not found': **2/38**

Queries with no relevant chunk in the top 4: keyword (FTS): q14, q20, q37, q38; dense: q28, q29, q33, q36; hybrid (RRF): q28
