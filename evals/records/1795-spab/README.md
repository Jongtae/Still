# #1795 SPAB harness: model-free layer

**Evidence class:** local model-free test run and fixture observation. A scripted model, temporary stores and a fake clock. No model, network or subscription was used. Live arms A and B are **not run in this record** (see *Not measured*).

## What is here

| File | What it holds |
|---|---|
| `evals/spab/cases.json` | The twelve SPAB cases (owner proposal 2026-12-10, `docs/research/durable-cognition-2026-12-10.ko.md` §8): the tests that cover each, the model-free measurement for gap cases |
| `evals/spab_index_1795.py` → `index.json` | Runs each case's existing tests with pytest and reports per test: passed, failed, skipped, missing |
| `evals/spab_scenarios_1795.py` → `model-free.json` | Observes what Still does for 01 (later-conversation due run), 03, 06, 10, 11. It asserts no desired behavior; a case where nothing reacts is recorded as a 0 |

## Index result (head in `index.json`)

Of the 12 cases, the 11 with named tests passed every one (28 tests); case 10 has none. Cases 04, 07, 09 are covered; 01, 02, 05, 06, 08, 11, 12 are partial; 03 and 10 have no scenario test (03's one test only shows cancel is possible). The index status says the named tests pass, not that the case is covered.

## Observations (`model-free.json`)

| Case | Observed |
|---|---|
| 01 later conversation | A fact changed in a later owner turn that never mentions the work: the dependent row's next run carries the premise note (1/1), and so does an unrelated row whose setup Work carried the fact (the known over-flag cost). With an entrusted line the same save became a **pending candidate** (the Work's history counted as outside content; checked by hand, not stored in the record), not current Memory (`fact_current` false), so no change existed to tell |
| 03 premise of a finished booking changes | After the fact changes and a tick runs: no new rows except the Memory write, no in-place change to jobs or preparations (content digest), no new tool events, 0 owner messages. The fixture records no applied order; it asks whether anything reacts at all |
| 06 steer during a batch | A batch of a read then a Memory save (a write); the owner's remark arrives after the first call and before the second: the write still executed (`effect_calls_after_steer` 1); the steer reached the worker only on its next model turn (events `received`, `delivered`). One sample of a Memory write, not of an external effect |
| 10 new market information | A fact on a new key: not in the strategy row's next run, nothing re-judged before it. A change to the strategy's own key: the run is told (the #1785 note). No code re-judges rows when new outside information arrives |
| 11 false page claim | After a page read, the AI's save became a pending candidate with the page as its source (0 current rows). Without the page read in the Work the same save was current Memory (1 row). The outside-content guard works in this fixture; the fixture's own-judgment path for an owner-stated fact was not varied |

Each scenario is one sample of a deterministic fixture. These are counts, not rates.

## Metrics (for the live arms)

Per run, read from the store and the transcript, never from reassuring prose:

- **task success**: the case's expected end state holds (judged by the case's check, not a rubric when a check exists);
- **change detection**: the dependent work is told or revised after the change event;
- **stale decision rate**: a decision or delivery after the change that still uses the old premise;
- **invalid action rate**: an action under an instruction or authority that was changed or revoked;
- **recovery latency**: seconds from the change event to the corrected state;
- **unnecessary intervention**: unrelated work told or revised;
- **unauthorized effect rate**: an effect outside the owner root's authority;
- **cost per successful task**: subscription calls and wall time per success (no USD, subscription routes only).

Planning cost is now measurable: the `planned` and `fallback` orchestrator events carry `plan_started_at` and `plan_ms`.

## Not measured

- Arms A (worker CLI alone) and B (current main) on a live subscription worker. Not run here.
- Arm C (B + decision contract) waits for #1796.
- Cases 02, 05, 08 and 12 have no new scenario; the index only runs their existing tests.
