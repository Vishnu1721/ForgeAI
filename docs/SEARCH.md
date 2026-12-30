# Hybrid product search

`forgeai/search.py` ranks catalog products for each request line. RFQ processing, guided selling,
`GET /api/search/products`, the legacy `GET /api/catalog/search` and the MCP `search_catalog` tool all use it.

## Signals

| Signal | How | Notes |
|---|---|---|
| SKU | Exact identifier anywhere in the query (`SKU-001`, `sku 001`) | Score 1.0 |
| Exact name | Normalized query equals the product name after synonym replacement | Score 1.0 |
| Keyword | IDF-weighted F1 between query tokens and product name/category/description/spec tokens | Absolute 0–1 |
| Fuzzy | Max of whole-string and token-aligned `SequenceMatcher` similarity | Typos, plurals, word order |
| Semantic | Cosine similarity of 256-d embeddings. **PostgreSQL: pgvector `<=>` served by an HNSW index**; SQLite: in Python | Best effort |

Query normalization runs first. Industrial synonyms are applied (caustic soda → sodium hydroxide, SS → stainless, teflon →
PTFE, aluminium → aluminum...), unit/size spacing is unified (`4 mm2`, `DN 50`), and unknown words are spell-corrected
against the catalog vocabulary (cutoff 0.8; corrections are reported). Combined score =
0.45·keyword + 0.25·fuzzy + 0.30·semantic (0.6/0.4 without semantic).

## Safety rules (deterministic)

1. **Units must match.** Products sold in another unit are *rejected* with a reason. No unit conversion happens during matching.
2. **Stated specifications must match.** Concentration, cross-section, dimensions, thread, DN, ISO VG, grade, material
   and size are compared with the catalog's structured specs and name. A conflict rejects the product; an unconfirmed
   value blocks auto-selection.
3. **Every significant query term must appear in the product data.** "Hydraulic oil ISO 100" never matches
   "Compressor oil ISO 100".
4. **Unstated critical attributes are not assumed.** "Ethanol" vs `Ethanol 99%`, "Hex bolt M10" vs four finishes, and
   "Hydraulic oil ISO 46" vs bulk/drum all go to clarification with the candidates listed.
5. **Auto-selection** requires a verified top candidate with score ≥ 0.72 and a lead ≥ 0.08 over a verified runner-up,
   or score ≥ 0.58 with a lead ≥ 0.15.
6. **No automatic substitution.** When stock is short, `intelligence.alternatives` lists same-category, same-unit,
   in-stock products that satisfy every stated requirement, with their differences. They're flagged
   `requires_approval`, and the quote stays in clarification.

Every candidate carries per-signal scores, its semantic rank, a verification flag and human-readable explanations.
The quote stores them in `intelligence.matching`, and the UI shows them in **Product matching** on the quote and workspace
pages and in **Guided selling**.

## Embeddings

* Default embedder `local-hash/v1`: deterministic signed feature hashing of synonym-expanded words, bigrams and
  character trigrams. It's free, offline and reproducible, and captures synonyms and spelling variants. It is **not** a
  neural model, so it won't understand paraphrases outside its synonym list.
* `FORGE_EMBEDDINGS=openai` + `OPENAI_API_KEY` uses `text-embedding-3-small` at 256 dimensions. This path is implemented
  but **not exercised against the live API** in this repository.
* `product_embeddings` stores model, version and a content hash. Indexing is incremental (startup, or
  `python -m forgeai.tools.embeddings [--tenant demo --query "..." --unit kg]`), and switching models replaces the
  old vectors. If the index is empty or unavailable, search falls back to on-the-fly embedding or lexical signals.

## Measured behavior

`tests/test_hybrid_search.py` runs 14 positive variants (synonyms, typos, abbreviations, spacing, word order) and
15 negative cases (spec conflicts, missing sizes, unit mismatches, different product types, unknown SKUs) against the
full 319-product synthetic catalog. All pass. These cases were used while tuning the thresholds, so they are a
regression suite, **not** an unbiased accuracy estimate. Phase 14 adds a held-out evaluation dataset.
