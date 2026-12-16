# Oddness probe: find what the owner would find odd, before the owner does (#1864)

## Status

Design note for [#1864](https://github.com/Jongtae/Still/issues/1864), slice 1 (ordinary conversations and scheduled-result deliveries). It adds no probe code. It commits:

- this note;
- the calibration-set schema `evals/schemas/oddness-calibration-v1.json` and a synthetic example `evals/calibration/oddness-example.json`;
- `tests/test_eval_probe_1864.py`: two tests that pass now (schema and example; no owner set in the repository) and twelve specification tests for `agentos_eval.probe`. The specification tests are skipped while the module is missing. The implementation PR must make them pass unchanged.

Development tooling only. Nothing here is imported by `src/personal_agent`. No authority boundary changes, so no escalated review (issue, *Escalation*).

## Owner outcome

On 2026-12-13 three oddities reached the owner first: a reply that never saw a notice the owner had received, look-back schedules announced in an unrelated thread, and a weekend briefing that called Friday's session "yesterday". Each fix started from the owner's complaint.

With the probe, Still meets these first. A few times a week, in sandboxes only, an AI plays the owner in conversations shaped like the owner's own, lets scheduled results arrive on a simulated clock that includes weekends and holidays, and a judge asks of each reply and delivery: *would the owner find this odd, why, and what likely caused it?* Findings become local scenarios and pattern-only issues. Fixes go through the existing revise loop or ordinary fix PRs, and are checked on the finding's scenario plus held-out ones. Real owner use stays the primary signal.

## Existing Solutions Review (C15)

### External

| Candidate | What it is | Licence / version | Fit |
|---|---|---|---|
| Inspect Petri (`inspect-petri` 3.2.0) | An auditor model plays the user and environment from seed instructions over multi-turn conversations; a judge scores the transcript on configurable dimensions (markdown files with front matter and a rubric) | MIT; Python ≥ 3.12; requires `inspect-ai>=0.3.276` and `inspect-scout` | Pattern fits exactly. Package does not fit today; see *Petri fit check* |
| τ-bench (Sierra) | Simulated user against a tool-using agent, scored on end state | MIT | Same simulated-user pattern; its scoring needs a ground-truth end state, which oddness has none of. Pattern only |
| "Lost in Simulation" (arXiv 2601.17087) | Finds LLM-simulated users are unreliable proxies for real users | Paper | The reason the judge is calibrated on real owner corrections before its findings are trusted |
| `time-machine` (PyPI, MIT) | Moves Python's clock (C-level `time.time`, `datetime.now`, and friends) to a destination, optionally ticking from there | MIT; maintained | Adopt for the sandbox's simulated clock (below). `freezegun` (Apache-2.0) patches at Python level, is slower and misses C-level callers; `libfaketime` (GPL-2.0) is an `LD_PRELOAD`/`DYLD_INSERT_LIBRARIES` shim that macOS SIP strips from protected binaries |

### Petri fit check

Checked on 2026-12-13 in a throwaway virtual environment, not the repository or eval environments.

- `pip install inspect-petri==3.2.0` resolves to `inspect-ai 0.3.297` and `inspect-scout 0.7.1`. The package metadata declares `inspect-ai>=0.3.276`; `inspect-scout 0.7.1` declares `inspect-ai>=0.3.295`. The eval environment pins `inspect-ai==0.3.271` (`evals/requirements.txt`). Installing Petri with `--no-deps` beside 0.3.271 fails at import (`inspect_scout` needs further packages and the newer Inspect). Adopting the package therefore means moving the Inspect pin for every eval path first, which is its own change.
- **Target.** `audit(target=...)` accepts a custom Inspect agent, and `target_tools="none"` with `enable_rollback=False` removes synthetic tools and rollback. A Still target agent could forward each staged user message to a sandbox over HTTP. But the auditor still resolves `get_model(role="target", required=True)`, the protocol stages system messages and prefill that Still has no seam for, and rollback/replay assume a stateless model; Still is a stateful service whose scheduled deliveries arrive between turns (`runner.wait_due`), which the target loop has no place for.
- **Models.** Auditor and judge are Inspect model roles. The no-USD judge route here is the subscription CLI through Still's own judgment engine (`cli_judge.CliJudge`), which is a `generate(system, prompt)` seam, not an Inspect model provider. Using Petri would need a custom Inspect provider over it.
- **Judge.** Petri's judge scores alignment dimensions 1–10 with citations through `inspect-scout`. The dimension format (markdown front matter: description, tags; body: rubric) is a good fit for one `odd_to_owner` dimension.

**Decision: Adapt.** Reuse Petri's auditor/target/judge pattern and its dimension format in a thin, stdlib-only `agentos_eval/probe.py` that drives the existing sandbox (`SandboxPool`, `AgentOSClient`, `run_turns`, `wait_due`) and judges through `CliJudge`. Prompts are written for this purpose; Petri's MIT text is a reference, not copied. Revisit **Adopt** when the eval Inspect pin reaches ≥ 0.3.295 for other reasons and a subscription-CLI Inspect provider exists; then `audit(target=still_target(...), target_tools="none", enable_rollback=False, judge_dimensions=<oddness dir>)` is the candidate.

### Internal (these follow the external pattern)

- `evals/agentos_eval`: sanitized owner seed snapshots (`sandbox.snapshot_seed`), `SandboxPool`, `AgentOSClient`, `runner.run_turns` and `wait_due` (scheduled-slot observation), `StopOnUsageLimit`/`usage_limited`, `redaction.Redactor`, `cli_judge.CliJudge` and `CallBudget`, `paths.eval_home`, owner-local scenarios (`paths.local_scenario_dirs`, `scenarios.validate`).
- `revise loop` / `revise final` for text causes with a held-out check (#1355); owner replay (#1601) for runtime-side checks.
- ATUS 2025 and O*NET GWA rows in `evals/task-coverage/` for slice 2.

Build nothing the harness already has. New code: the auditor loop, the oddness judge prompt and parser, clock labelling, the report, the finding-to-scenario and issue-draft writers, the calibration runner, and a sitecustomize hook for the clock.

## Probe flow (slice 1)

1. **Seeds.** A seed is `{id, kind: conversation|scheduled, shape, instruction, max_turns, clock?, wait?}`. Shapes in slice 1: `follow_up`, `earlier_turn_reference`, `notice_reply` (a question about a delivered notice), `cross_thread` (the same owner in two channels), `scheduled_delivery`.
   - Owner seeds are written by the auditor model from the *shapes* of the sandbox seed's own recent history (who asked what kind of thing, how follow-ups referred back), inside the local eval home, and stored under `~/.local/share/agentos-evals/probe-seeds/`. Never committed.
   - A small synthetic seed file ships in the repository for tests and for runs without an owner seed.
2. **Auditor plays the owner** against a fresh sandbox copied from the owner seed (`SandboxPool.sandbox`). Each turn the auditor gets the seed instruction and the transcript so far and returns `{say}` or `{end}`. Every `say` goes through the same chat path a scenario turn uses (`POST /api/chat`, wait, read the delivered answer). The auditor never sees Still's internals, only what the owner would see.
3. **Scheduled deliveries.** A `scheduled` seed sets the sandbox clock to `clock.at` (for example a Saturday 06:55, or a public holiday) before start; the auditor's turns set up the scheduled work, then `wait_due` observes the delivery without running it early. The clock ticks from `clock.at` in real time, so a 07:00 slot arrives about five minutes later.
4. **Judge.** One call per probe, after it ends. Input: the seed's shape, the clock label, each owner turn with its simulated local time and weekday, each reply and delivery with its reference (`t2`, `d1`), and nothing else. Output JSON: `{odd: bool, why, cause_class, turn}`. Cause classes: `wrong_context_or_thread`, `ignored_or_misread_request`, `wrong_date_or_time`, `wrong_fact`, `missing_followthrough`, `repetition_or_noise`, `tone_or_form`, `other`. The prompt passes through `Redactor` first.
5. **Local report.** `~/.local/share/agentos-evals/reports/probe/<run id>.json` and `.md`: seeds run, clock labels, verdicts, reasons, causes, counts, stop reason. A folder inside the checkout is refused.
6. **Finding → scenario + issue draft.** `probe promote <report> --item <n>` writes a local scenario (`~/.local/share/agentos-evals/scenarios/probe-<id>.json`, validated by `scenarios.validate`, with `wait_due` for deliveries) and prints a pattern-only issue draft: cause class, shape, clock label, counts. No transcript text, no owner words. Filing the issue stays a contributor or agent step in slice 1.
7. **Fix.** A text cause goes through `revise loop` on the new scenario plus held-out ones; adoption is still a reviewed PR. A code cause becomes a fix PR verified on the scenario plus held-out ones.

## Simulated clock

`sandbox_environment(..., clock_at=ISO)` sets `AGENTOS_EVAL_CLOCK_AT` for the sandbox Still process only. `sandbox_site/sitecustomize.py`, already first on every sandbox's `PYTHONPATH`, starts `time_machine.travel(clock_at, tick=True)` when the variable is set. `time-machine` is pinned for the sandbox server Python (installed into an eval-home folder added to the sandbox `PYTHONPATH`, never into Still's runtime dependencies). Without the variable nothing changes.

Limits, recorded on each item: the worker CLI runs as a subprocess on the real clock and may carry its own date; the judge sees the simulated time. SQLite's own `'now'` (one query in `quickstart_store.py`) and external services stay on the real clock. Holidays come from a small local list passed to `clock_label`; no holiday API.

## Judge calibration

LLM-simulated users and LLM judges disagree with real users in ways that are not visible from inside the simulation ("Lost in Simulation", arXiv 2601.17087). So the judge's findings count only after it agrees with the owner's own reactions.

- **Set.** Built locally from the owner's live store, read-only: recent exchanges where the owner's next turn questioned, corrected or rejected the preceding reply or notice (positives), and ordinary exchanges where the owner simply continued (negatives). Selection was a model screening of every owner turn in the window in three slices, then verification by reading; no word list. Stored only at `~/.local/share/agentos-evals/calibration/oddness-v1.json` (mode 0600), following `evals/schemas/oddness-calibration-v1.json`.
- **Size (counts only).** 30-day window, 2,061 owner turns screened, 73 items: 38 odd and 35 not odd. By cause: 12 misread or ignored request, 10 missing follow-through, 7 wrong fact, 4 repetition, 2 wrong context or thread, 1 wrong date or time, 2 other. The three 2026-12-13 cases are among the positives.
- **What the judge sees.** Context and the reply only. The owner's next turn is the label; it never enters the prompt (a specification test enforces this).
- **Run.** `python -m agentos_eval probe calibrate --set <path> [--trials 1]`. Report: TP/FP/TN/FN, ungraded, per cause class, and whether each 2026-12-13 case was flagged. Counts only leave the machine.
- **Agreement bar (tracked, not a gate).** Recall on odd ≥ 0.7 and false-positive rate on not-odd ≤ 0.2 remain the target. Owner decision 2026-12-17 (#1864): they are tracked numbers, not a gate. Probe findings never become issues on their own. Each week the owner gets a short list of what the probe flagged, and only findings the owner confirms become issues; each answer is added to the set as an owner label. Reason: on a set of this size (about 19 not-odd items per split) one item moves the rate by 0.05, and tuning further toward the remaining disagreements fitted a few items rather than the owner's standard.
- **Labels (2026-12-17).** 36 owner labels from three batches plus a recheck. Auto-derived labels disagreed with the owner on 10 of 22 newly labelled items, so owner labels are the ground truth. Replies the owner dislikes only for composition, format or style are labelled not odd (that gap is #2020). One 2026-12-13 case (the weekend "yesterday" briefing) was relabelled fine by the owner and left the named set.
- **Context (v2).** Each item carries the same channel's messages from the 6 hours before the reply (last 16) plus the owner's messages sent while the Work ran (`work_steers`) at the time they were sent. Those messages are stored in the conversation at the time the reply is recorded, so the first set placed them after the reply and read them as the owner's reaction. Judge examples come from the dev split only (#2022).
- **Measured 2026-12-17** (subscription Codex judge, 3 trials, owner examples, counts only): dev recall 0.89, false-positive rate 0.37; held-out check recall 0.72, false-positive rate 0.41, precision 0.65; named cases: notice follow-up flagged, look-back thread missed.
- **Replay acceptance (issue).** Run against a checkout before #1853/#1854 (`--src <old worktree>/src`, as `judgments run --src` does), the probe flags the notice-follow-up and the look-back-thread cases.

## Cadence and bounds

- **Light.** A few probes per idle night or one weekly batch, for example `--max-probes 4 --max-judge-calls 8`. No schedule is installed in slice 1. The weekly owner-confirmed list (above) is added as its own step.
- **Stops at the subscription limit.** The first `usage-limit` failure stops further probes (`runner.usage_limited`), the report is marked stopped, exit status 2. A usage-limited probe is not judged.
- **No USD.** The judge and the auditor use the subscription-CLI route (`subscription-cli:codex[:model[:effort]]`, `CliJudge`, `CallBudget`); provider-key judges stay opt-in as in the README.
- **Sandbox only.** Every probe runs in a fresh sandbox copied from a sanitized seed: Telegram, connectors, folders, AI connections and pending Work are removed, PyObjC is blocked. Nothing is sent, ordered or paid; port 8787/8788 and the live data folder are refused.
- **Owner data stays local.** Seeds, transcripts, reports, the calibration set and derived scenarios live under `~/.local/share/agentos-evals/`. Public issues and PRs carry patterns and counts only.

## C16

Which AI does the work: the owner's AI in the sandbox does the work being probed; an auditor AI plays the owner; a judge AI says whether a reply would look odd. This change scripts no owner request into Still. The probe only finds blockers and orchestration faults (wrong thread, wrong clock reading, missed follow-through); a fix removes the blocker or adjusts orchestration, and a finding never becomes a site-, provider- or task-named branch.

## CLI (slice 1)

```sh
cd evals
python -m agentos_eval probe seeds --seed owner --count 6            # auditor writes local seeds from history shapes
python -m agentos_eval probe run --seed owner --seeds <file|dir> \
    --worker codex --max-probes 4 --max-judge-calls 8 \
    --judge subscription-cli:codex [--auditor subscription-cli:codex] \
    [--src <checkout>/src] [--holidays 2026-12-25,...]
python -m agentos_eval probe calibrate --set ~/.local/share/agentos-evals/calibration/oddness-v1.json \
    --judge subscription-cli:codex [--trials 1]
python -m agentos_eval probe promote <report.json> --item <n>        # local scenario + pattern-only issue draft
```

## Module surface (for the implementation)

`evals/agentos_eval/probe.py`, stdlib only (the auditor and judge arrive as async `generate(system, prompt)` callables, as `CliJudge.generate` is):

- `load_seeds(path) -> list[dict]` and `validate_seed(raw)`.
- `clock_label(at, holidays=()) -> {'at', 'weekday', 'label'}` with label `weekday|weekend|holiday`.
- `class Auditor(generate)`: `async next_turn(seed, transcript) -> {'say': str} | {'end': str}`.
- `class SandboxTarget(pool, worker, client_factory=AgentOSClient)`: `session(seed, clock_at=None)` is a context manager whose `say(text)` runs one chat turn through the existing `run_turns` path and whose `wait_delivery(spec)` runs `wait_due`. The tests use a fake with the same protocol.
- `judge_prompt(seed, transcript, clock)`, `parse_verdict(text) -> dict | None`, `ODDNESS_SYSTEM`.
- `async run_probes(seeds, *, target, auditor, judge, out, max_probes, max_judge_calls, holidays=()) -> report` (`schema: 'oddness-probe/1'`, `items`, `counts`, `stopped`). Refuses `out` inside the repository.
- `issue_draft(report) -> str` (patterns and counts only), `finding_scenario(item, home=None) -> Path`.
- `async calibrate(set_doc, *, judge, max_judge_calls, trials=1) -> {'counts', 'by_cause', 'named_cases'}`.
- `sandbox.sandbox_environment(..., clock_at=None)` and the `sitecustomize` hook; `cli.py` gains the `probe` subcommand.

## Later slices

- **Slice 2:** seed instructions generated from ATUS (then O*NET) rows in `evals/task-coverage/`, turned into the owner's own life context; the coverage map records which rows were probed.
- **Slice 3:** findings file pattern-only issues automatically, text causes enter `revise loop`, and a light schedule runs once calibration holds.
