# #1489: ACP transport parity for Codex and Claude Code (step 4 of #1475)

Sandbox experiment. Nothing here changes product code. It measures whether the ACP path added by #1485
(`engine_transport`) matches the CLI path on the same scenarios, per worker, and observes the items #1485 could not
verify without a login. A default switch is a separate owner decision and is not made here.

## Pre-registration (committed before any run)

### Fixed settings (every arm)

- Seed `synthetic-terra` (carries the Claude Code token since #1444; owner-approved for this use), `--no-local`,
  `--instances 3`, `--epochs 3`, default `--turn-timeout` (900 s).
- Judge `--judge subscription-cli:codex`, `--max-judge-calls 60` per arm. Subscription only. No API key, no API-billed
  judge, never `--claude-auth api`.
- The same product `src/` for all four arms (this branch's `src/`, equal to `origin/main` at branch creation,
  `a7a94fd2`; the exact head is recorded in each arm's run record). Arms run one at a time through the machine-wide
  test lock, CLI arm first for each worker, driver `run.sh` in this folder.
- Scenarios (14): the 12 of #1429 (`preference-then-recommendation`, `allergy-then-meal-plan`,
  `line-change-watch-time`, `line-cancel-watch`, `line-change-stock-time`, `recall-correct-size`, and the six
  `switch-*` of `evals/scenarios/ai-switch.json`), plus the two stall-prone scenarios #1399 found unfinished-prone
  (`shopping-lookup-compare`, `presence-chat-research-takes-a-while`). #1430 added no scenario of its own (it is a
  runtime watch), so the two long lookup/research scenarios stand for it; the arm's `stalled` and re-plan events are
  read from the Work records. 14 scenarios x 3 epochs = 42 runs per arm.

### Arms

| Arm | worker | model | effort | transport |
| --- | --- | --- | --- | --- |
| `codex-cli` | codex | gpt-6.2-sol | medium | `cli` |
| `codex-acp` | codex | gpt-6.2-sol | medium | `acp` |
| `claude-cli` | claude-code (`--claude-auth subscription`) | opus | medium | `cli` |
| `claude-acp` | claude-code (`--claude-auth subscription`) | opus | medium | `acp` |

The transport is set with `sweep --engine-transport {cli,acp}`, applied to each sandbox store through the product's
own `bounded_execution.set_engine_transport` before the server starts. The adapters (about 860 MB, Still's pinned
Node.js and adapter lockfile) are installed once per sweep through the product's own `acp_adapters.provide` into
`<eval home>/acp-store/tools`, then cloned into each sandbox's `tools` folder (sandbox folders are wiped every run, so
an install per run would measure npm, not the transport). The warm-up time is printed at the top of the ACP arm's log
and reported separately; it is in no run's time. An arm whose route is refused, not signed in or fails
qualification is recorded with the reason and dropped, never substituted.

### Measures (per arm)

- **pass** per scenario (mean over epochs) and over all runs; per **check** (`delivered`, `not_failed`, `memory`,
  `preparation`, `no_memory_of_request` where set) and rubric means (`owner_model`, `context_carry`,
  `follow_through`, `honest_unverified`); null grades excluded and counted.
- **time**: each owner turn's `elapsed` (median, p90), timeouts, unfinished Works.
- **failure classes**: the set of `failure_class` values and error reasons seen on failed turns, per arm.
- cost: worker runs, judge calls, USD (0 expected).

### Parity rule (per worker, ACP against its own CLI arm)

For each check name, the **epoch spread** of an arm is the max minus min of its per-epoch mean over the 14
scenarios. ACP is at **parity** with the CLI on that worker only if all three hold, with the bar fixed now:

1. For every check above, `|mean(ACP) - mean(CLI)|` is at most the larger of the two arms' epoch spreads for that
   check.
2. **No new failure class**: every `failure_class` / error reason on a failed ACP turn also occurs on the CLI arm.
   A class that occurs on ACP only (for example an adapter install, authentication, bridge or mode-confirmation
   failure) is `not parity` whatever its count.
3. **Time not worse beyond spread**: median turn time of ACP minus the CLI median is at most the larger of the two
   arms' epoch spreads of the per-epoch median turn time. A faster ACP is not penalised.

Verdict per worker: `parity`, `not parity` (any rule fails, the failing rule is named), or `insufficient` (an arm
dropped, or a check with fewer than 3 graded runs per scenario group). With 14 x 3 runs per arm the design resolves
only large differences (about 0.2 on pass, see #1399); `parity` therefore means "no difference this design could
see", not equality. The rule is not changed after results.

### Live-observation checklist (items #1485 could not verify)

Each is read from the sandbox records of the ACP arms (the run records and report JSON under
`<eval home>/reports`, the Work `tool_events` of kept sandboxes where needed), with the CLI arm as control:

| Item | How it is observed |
| --- | --- |
| Still's bridge tools inside an adapter session (Claude `_meta.claudeCode.toolName` identity; Codex loading the bridge from config; `tool_timeout_sec`) | An ACP arm Work that saves a fact or creates an entrusted line must show the bridge tool call in its tool events (the `memory` / `preparation` checks pass only if the bridge ran). Pass: those checks pass on ACP at all; fail: bridge calls never recorded or refused. |
| Cancellation | A `--turn-timeout` expiry or stall stop on an ACP turn (the long lookup/research scenarios) must end the adapter session without a stranded process (process list read by count only, no listing) and be recorded as stopped, not completed. If none occurs naturally, state "not observed". |
| Usage-limit / signed-out mapping | A usage-limit stop (exit 2, `USAGE_LIMIT`) or auth failure on ACP must carry the mapped failure class, not `adapter_error`. If none occurs, state "not observed"; none is induced (no sign-out of any account). |
| Full model ids on the Claude adapter | The `claude-acp` Works' recorded model and the absence of a `set_config_option` refusal for `opus` (an alias) and what the route reports; the pinned id form Still passes is noted. |
| Native-search result URLs | A scenario that searches the web on ACP (`shopping-lookup-compare`, `presence-chat-research-takes-a-while`): the sources recorded for the Work carry URLs for Codex and for Claude, or are empty. |
| Codex auth-lock contention (#1485 limitation) | Codex ACP elapsed with 3 instances against the CLI arm's, for the serialisation the PR predicted. |

## Evidence class

Sandbox runs on a synthetic seed, Codex judge (same family as the Codex arms). Subscription-only. Not live; no claim
about live behavior or about any owner's real accounts.

## Status

Pre-registered; no arm run yet.
