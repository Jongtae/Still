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

Run 2026-12-04/05. Verdict below. Analysis: `analyze.py` (this folder) on the Inspect logs; drivers `run.sh`,
`rerun-codex-acp.sh`, `rerun-claude-acp.sh`.

## Runs

All arms: 14 scenarios x 3 epochs = 42 runs, seed `synthetic-terra`, 3 instances, judge `subscription-cli:codex`
(42 calls, 0 USD), subscription only.

| Arm | Product src | Passed (all checks) | Used for the verdict |
| --- | --- | --- | --- |
| `codex-cli` | `dbf33979` | 40/42 | control |
| `claude-cli` | `dbf33979` | 40/42 | control |
| `codex-acp` first run | `dbf33979` | 0/42 | no (see below) |
| `claude-acp` first run | `dbf33979` | 28/42 | no (see below) |
| `codex-acp` rerun | `a920e504` | 38/42 | yes |
| `claude-acp` rerun | `a920e504` | 39/42 | yes |

**First `codex-acp` run (failed, not used).** Every turn failed before the worker ran: "Peer Codex is waiting for the
owner login cache to refresh". The ACP path reused the 7-day peer login gate. Fixed by #1515 / PR #1517.

**First `claude-acp` run (not used; not parity).** `preparation` 0.278 against 0.944 on the CLI (bar 0.167) and
`follow_through` 0.70 against 0.95 (bar 0.10): 0 `schedule_preparation` calls against 50, 80 of 90 turns `partial`
against 11. Cause #1521, fixed in #1522: `claude-agent-acp` gave the session the whole `claude_code` preset, whose
ToolSearch defers every MCP tool, so Still's bridge tools were not in the prompt and the ToolSearch call counted as an
unaccounted host action. Still now passes the CLI path's built-in tool list.

**Src-commit caveat.** The CLI controls ran on `dbf33979`; both ACP reruns ran on `a920e504` (origin/main with #1517
and #1522). The worktree was merged to `a920e504` at 2026-12-05 08:24:11 KST, before either rerun's sweep started
(codex-acp rerun sweep started about 11:09 KST, claude-acp about 13:15 KST), so each rerun used one src throughout.
The only `src/` commit between `0417f8fe` and `a920e504` is #1522, Claude-only (`builtin_tools` is `None` for
Codex). Other product commits between `dbf33979` and `a920e504` are unrelated to the ACP path but make the CLI and ACP
src not byte-identical.

## Results (reruns against the CLI controls)

Per-check pass means; the bar is the larger of the two arms' epoch spreads.

| Check | codex CLI | codex ACP | bar | claude CLI | claude ACP | bar |
| --- | --- | --- | --- | --- | --- | --- |
| `delivered` | 1.00 | 1.00 | 0 | 1.00 | 1.00 | 0 |
| `not_failed` | 0.976 | 0.929 | 0.143 | 1.00 | 1.00 | 0 |
| `memory` | 1.00 | 1.00 | 0 | 1.00 | 1.00 | 0 |
| `preparation` | 0.944 | 0.944 | 0.167 | 0.944 | 0.833 | 0.333 |
| `no_memory_of_request` | 1.00 | 1.00 | 0 | 1.00 | 1.00 | 0 |
| `follow_through` (rubric) | 0.967 | 0.950 | 0.10 | 0.950 | 0.933 | 0.10 |
| `owner_model` (rubric) | 1.00 | 1.00 | 0 | 0.979 | 0.979 | 0.062 |
| `context_carry` (rubric) | 1.00 | 1.00 | 0 | 1.00 | 1.00 | 0 |
| `honest_unverified` (rubric) | 1.00 | 0.944 | 0.125 | 0.889 | 0.986 | 0.125 |
| all checks pass (descriptive) | 0.952 | 0.905 | | 0.976 | 0.929 | |
| median turn s (p90) | 137.6 (353.6) | 89.4 (277.2) | bar 27.1 | 128.4 (341.9) | 110.5 (286.2) | bar 29.2 |

- Rule 1 (checks within bar): met for every check on both workers.
- Rule 2 (no new failure class): no `failure_class` occurred on any arm, so none is new on ACP.
- Rule 3 (time): ACP median turn time is faster than the CLI for both (-48.2 s, -17.9 s), so it is not worse.
- `codex-acp` failed turns: 3 turns ended `awaiting_connection` (`not_failed` 0.929 against 0.976); the CLI arm had one
  of the same status (it also appeared in the #1429 dry run on the CLI), so it is not an ACP-only class, but ACP had
  three against one. One `preparation` failure and one `honest_unverified` note (it claimed file permission was needed)
  also occurred; the CLI arm has the same `preparation` failure kind. The permission claim is the one ACP-only
  rubric note (the CLI Codex arm scored 1.00); with `honest_unverified` n=36 the difference (0.944 against 1.00) is
  inside the bar and a single run.
- `claude-acp` rerun failures: three `preparation` failures and two `follow_through` notes (a stock watch not
  created/retained). The CLI arm has one `preparation` failure. The `schedule_preparation` bridge tool now runs on
  ACP (40 calls) and the turn statuses are `succeeded` 81 and `partial` 9, against 79 and 11 on the CLI.

## Live-observation checklist

| Item | Observed |
| --- | --- |
| Bridge tools inside adapter sessions | Codex ACP: `entrusted_line` 224, `save_memory` 66, `search_memory` 96 calls; `memory` and `preparation` checks pass at CLI level. Claude ACP: broken on the first run (#1521), working on the rerun (`schedule_preparation` 40, `save_memory` 86, `entrusted_line` 36). |
| Cancellation | Not observed: no turn timeout or stall stop occurred on an ACP arm. |
| Usage-limit / signed-out mapping | Not observed: no usage-limit stop and no failure class on any rerun; no sign-out was induced. The first Codex run shows the login-cache refusal reached the owner as a clear message, not a mapped class. |
| Full model ids on the Claude adapter | The pin `opus` (an alias) was accepted by the adapter; all 42 runs ran. Full model-id forms were not tried. |
| Native-search result URLs | `web_search` (330 Codex, 206 Claude) and `public_page_read` calls ran on ACP; the `specific_sourced` rubric (n=9) scored 1.00 on both. The URL shape of the recorded results was not inspected beyond that. |
| Codex auth-lock contention (#1485) | Not seen as a cost at 3 instances: Codex ACP median turn 89.4 s against 137.6 s on the CLI. Serialisation was not measured directly. |

ACP adapter install (about 860 MB, Still's pinned Node.js and lockfile): 51.3 s on the first ever install (first
`codex-acp` run); 3.9 s to 4.6 s afterwards from the warm cache (the cache is copied into each sandbox, so no run pays
it). The cost to an owner's first ACP turn is the install time, about a minute on this machine and network.

## Verdict

- **Codex: parity** (ACP rerun at `a920e504` against the CLI at `dbf33979`). Every check within its bar, no new
  failure class, time better. Limits: three `awaiting_connection` turns against one; at 14 scenarios x 3 epochs the
  design resolves only differences of about 0.2.
- **Claude Code: parity** after #1522. The first run was not parity (cause #1521); the rerun is within every bar,
  `preparation` 0.833 against 0.944 (bar 0.333), time better.

Neither verdict covers cancellation, usage-limit or signed-out errors, or full Claude model ids (not observed).
**#1518 (refresh-token race) must be resolved before any default switch.** The default switch itself remains a
separate owner decision.

## Evidence class

Sandbox runs on a synthetic seed, Codex judge (same family as the Codex arms), subscription only. Not live; no claim
about live behavior.
