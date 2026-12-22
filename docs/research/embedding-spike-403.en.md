# Embedding retrieval spike (#403): conclusion and condition for reopening

Closed. The spike compared lexical, vector and hybrid recall over a synthetic R1 fixture (1,000 rows; 12 dev and 24 held-out cases). Evidence class: local deterministic, fixture only. It is retrieval evidence, not answer-quality evidence.

## Result

- Decision: no-go for an implementation change now. No embedding arm fixed a held-out case against the lexical `context + query` arm except one post-hoc, vector-only precision fix that cost cross-language recall. Embedding-specific gains appeared only on dev.
- Held-out paraphrase and cross-language similarity was about 0.78 and 0.75, below the dev-tuned 0.82 floor.
- Cost: a native runtime of about 121 MiB, a 235-470 MB model download, a native telemetry endpoint to disable, and 1.7-3 minutes to embed 1,000 rows on a contended Mac.
- The candidate is not rejected forever. Adopting a runtime needs an escalated supply-chain review.

## Condition for reopening

Both must hold:

1. A larger recall fixture with fresh held-out paraphrase and cross-language cases (`evals/recall/recall-pairs-v4.json` is the current source) where an embedding arm frozen on dev fixes at least one held-out case against both the baseline and the lexical context arm, with zero traps and no regression on the other conditions.
2. An uncontended measurement on the owner's Mac within the cost budget of the implementation contract.

The spike code, its raw results (about 240,000 lines) and its two test files were removed in #2140; they are in git history before that change. The bounded-snapshot measurement helper that `recall_report.py` uses now lives in `evals/agentos_eval/recall_snapshot.py`.
