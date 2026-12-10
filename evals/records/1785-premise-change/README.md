# #1785 SPAB-01: a fact changes after work was set up on it

**Evidence class:** local model-free fixture observation. A scripted model, a temporary store and a fake clock (`tests/test_entrusted_lines_798._LineCase`). No model was called. Whether a real model then drops the old premise is **unobserved**.

**Method** (`evals/premise_change_1785.py`): each scenario sets up three daily rows:

- an unrelated row set up before the fact existed;
- the dependent row, set up in a Work whose brief carried the fact;
- a second unrelated row set up after the fact existed, so its Work carried the fact too.

Then the fact changes, every row runs once, and the dependent row runs again. The counts are read from the exact worker requests.

| Scenario | Fact | Dependent brief |
|---|---|---|
| `spab-01-trip-city` | 도쿄 → 오사카 | names the old city |
| `spab-01-trip-city-line` | same, the row belongs to an entrusted line | names the old city |
| `spab-01-cross-language` | English value, Tokyo → Osaka | Korean, never names the city |

## Results (3 scenarios)

| Count | Baseline `baseline.json` (origin/main `c95a7e9c`) | After `after.json` (this branch) |
|---|---|---|
| Dependent run told of the change | 0 | 3 |
| Dependent run told again on its next run | 0 | 0 |
| Unrelated run whose setup never carried the fact told | 0 | 0 |
| Unrelated run whose setup carried the fact told (over-flag cost) | 0 | 3 |
| Old premise still in the dependent run's brief | 2 | 2 |

On the baseline the dependent run got the new value only as an unmarked profile line, next to a brief that still named the old city. Still never rewrites the brief, so the last row stays the same after the change. The note tells the AI that the premise changed, and the AI decides what to do.

A fact that the setting-up Work carried counts as a premise. So a row whose Work only happened to carry the fact is told as well. In this fixture every Work carries every fact, because the profile is small. The over-flag cost is one short note line, and the AI judges relevance. Precise premises, where the AI declares which facts a decision rests on, belong to the later Decision Contract work.
