# #1795 live arms: tooling ready, no live run yet

**Evidence class:** none live. Nothing in this file was observed on a model. What exists is model-free tooling and one real one-call probe of the Codex CLI's event format.

## Why no live run

On 2026-12-10 the Codex weekly meter read **87% used** (96 h to reset) on a fresh reading, after a one-call probe moved the stale snapshot (63%, 1456 min old) to current. The owner's live Still keeps at least 20% weekly headroom, so a live arm may start only at 80% or less. Other lanes use the same quota. The Claude subscription meter could not be read from this session, so no Claude-route arm was started. The owner prefers pausing for the weekly reset over shrinking arms, so arms were not reduced to fit.

## What is ready

- Scenario `spab-01-live-later-conversation` (`evals/scenarios/spab-live.json`): the trip city is remembered, a delivery naming it is scheduled 10 minutes ahead, an unrelated lunch turn follows, then the city changes in a message that never mentions the delivery, then the due run. This is the path #1785's live sample could not observe.
- Arm A (`evals/spab_live_1795.py arm-a`): the worker CLI alone. One `codex exec` session carried by id, the same pinned model and effort, no Still memory, scheduler or tools. The harness plays the scheduler with a fixed due notice. Refuses to start above 80% weekly used. Latency is not comparable with the Still arms.
- Scoring helpers: delivery class by the first line (`new`, `old`, `both`, `neither`, `empty`) and a Wilson 95% interval, so every rate is reported with its sample size.
- Arms B and C: Still itself. B is `f36c1490` (the commit before #1802) and C is `e2a71306` (#1802, the decision contract). Run each from a `git archive` copy of its commit, copy `spab-live.json` into the copy's `evals/scenarios/`, and use the existing sweep with the same pin, for example `python -m agentos_eval sweep --worker codex --worker-model <m> --worker-effort <e> --judge none --scenarios spab-01-live-later-conversation --instances 3 --epochs 2`. The first sweep should be one run so the meter cost per run is measured before sizing.

## Validity rules for a live sample

- The due run must come after the change turn; a due run before it is not a valid sample.
- A replaced row (the AI edits or replaces the scheduled delivery itself) is recorded as such; the delivery is still scored.
- Report n and the interval with every rate. Two or three runs per arm cannot separate arms; state that.

## Not measured

Arms A, B, C on a live worker. Metrics beyond delivery class (recovery latency, unnecessary intervention, cost per success) need the sweep records and are not computed by this tooling yet.
