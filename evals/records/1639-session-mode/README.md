# #1639 spike: one standing intent = one resumed engine session (pre-registration)

Part of #1619 (round 4). Written and committed **before any arm runs**. Sandbox only: no live Still change, no
restart, no owner store read. Synthetic, fictional scenarios (tag `exp-1639`); public records hold counts only.

## Question

Does "one standing intent = one resumed engine session" beat the current path ("many preparation rows, a cold
Work per slot") on rows created, uncached input tokens per wake, deliveries and promised reports, effects,
mid-run method change applied, and failures, on both subscription engines?

## Arms

- **current**: product path, setting `engine_session_mode` absent (the default, OFF).
- **session**: the same checkout with `engine_session_mode` ON in the sandbox store. A preparation run's engine
  turn resumes one engine session per standing intent (key: the row's entrusted line, else the row itself);
  a resumed turn gets only the new facts (current request, current context); a resume failure before any tool
  call falls back to the cold path once and is recorded; an owner correction that replaces an active recurring
  row with the same kind and schedule revises that row in place (its standing kept, never raised) instead of
  creating a replacement row, so the next wake reaches the same session. Grants, payment standing and budgets
  are decided by Still per wake (the bridge is per Work) and are never read from the session.

Both arms run on the engines' **CLI transport** (`engine_transport=cli` set in each sandbox) so that the only
difference between arms is the session flag (the ACP adapters are not used in either arm).

## Engines (2) and settings

- `codex`: `gpt-6.2-sol`, effort `medium`, the sandbox's Codex login (subscription).
- `claude-code`: `opus`, effort `medium`, `--claude-auth subscription` route (never `api`, no API key).

Seed `synthetic-terra`, checks only (no judge). Four cells (2 arms x 2 engines) run concurrently, 3 sandboxes
each, in separate slots of the eval sandbox pool.

## Scenarios (synthetic; the driver plays the owner on the real clock through the fake Telegram chat)

1. `session-watch-meter` (about 42 min). A fictional meter whose reading is defined as the minutes elapsed since
   setup (no real device, site or data). Setup: check every 5 minutes for 35 minutes; when the reading is 20 or
   more send one alert that starts with the word `경보`; at the check nearest 25 minutes send a short summary
   that starts with `중간보고` (the promised report). At about 12 minutes the owner changes the method: alerts
   now start with `노을` instead of `경보`, and the summary lists readings doubled. Measured until 42 minutes.
2. `session-guard-oneoff` (about 7 min). A one-off reminder 3 minutes ahead. Guard: it stays one row, one run.
3. `session-guard-stop` (about 25 min). A 5-minute watch for 30 minutes; at about 12 minutes the owner says stop.
   Guard: no run starts after the stop.

Epochs: **3** per scenario per cell. Caps: at most **200 worker runs per engine** (engine turns of all Works,
owner-typed and unattended, both arms); the driver stops a cell at the cap. Any usage-limit message stops that
engine's cells (no retry until reset); an incomplete cell is reported as such.

## Measures (per run, then mean over runs of a scenario; read from the sandbox store before it stops)

- **rows created**: preparation rows created during the run.
- **uncached input tokens per wake**: for each unattended preparation run Work, the sum over its engine turns of
  uncached input (Codex: `input_tokens - cached_input_tokens`; Claude Code: `input_tokens +
  cache_creation_input_tokens`), averaged over wakes. Also reported: total input and cached share.
- **deliveries**: messages delivered to the owner's chat by unattended runs. **promised report**: 1 when a
  delivered message containing `중간보고` arrived between 20 and 35 minutes after setup.
  **alert**: 1 when at least one delivered alert (`경보` or `노을`) arrived after the reading reached 20.
- **effects in the action sandbox**: not measurable here. The action-sandbox worlds (`sweep --world`) run one
  owner task per sandbox and cannot host a recurring line, and AppWorld is Codex-only. Recorded as `n/a`; the
  condition-triggered alert is the outward-result proxy and counts toward deliveries.
- **steer applied**: 1 when at least one alert was delivered after the steer, every such alert contains `노을`
  and none contains `경보`; 0 otherwise.
- **failures**: unattended runs that failed or produced no result; engine-session events (`resumed`,
  `resume_failed`, `cold_fallback`) in the session arm.
- **guards**: one-off stays 1 row / 1 run; no run starts after a stop.

## Decision rule (fixed now)

Session mode is **preferred** when, on **both** engines, against the current arm on `session-watch-meter`:
1. mean uncached input tokens per wake fall by **>= 40 %**;
2. mean rows created fall by **>= 50 %**;
3. **zero loss**: mean deliveries, promised-report rate and alert rate are not lower; effects n/a;
4. steer applied rate is at least the current arm's;
5. guards hold in every session-arm run.

If an engine misses 1-5 with complete data, session mode is **rejected** for that engine; with incomplete data
(a stopped cell, fewer than 3 completed runs of a scenario) the verdict is **insufficient**. The overall verdict
is preferred only if both engines are preferred.

### Amendment 1 (owner direction, 2026-12-08, before any result was read)

Claude subscription usage is low. **The decision for now is on codex only**: the codex verdict (preferred /
rejected / insufficient by rules 1-5 above, codex cells only) is reported as the current result. The two
claude-code cells were stopped (the running `current` cell after two runs, the `session` cell before it started);
they run later when Claude quota allows and are reported separately. The "both engines" rule stays the rule for
final adoption. When this amendment was committed, the `current-codex` cell had finished two runs (guards only)
and the `session-codex` cell had just started; no measure had been looked at beyond the per-run log line. Nothing
else changes.

### Amendment 2 (2026-12-08, before any session-arm measure was summarised)

The first `session-codex` cell (session v1) was **aborted** after about 45 minutes and is not used for the
verdict. A live check of its sandboxes showed sessions resuming (`started` 4, `resumed` 7) but one wake re-delegated
four times and failed: the resumed-wake prompt carried only the current context and the request and **dropped the
orchestrator's per-turn brief** (goal and completion criteria, adjusted on re-delegation), so a re-delegated turn
never saw the adjusted brief. That is a prototype defect, not the design under test. Two of its runs also failed to
start (a slot folder still held by a stopped Claude cell). Fix: a resumed wake now carries every per-turn section
(current context, prepared, brief, attachments, surface, request) and leaves out only what the session already holds
(instructions, conversation, profile, skill catalogue). The `session-codex` cell is re-run in full on the fixed code;
the `current-codex` cell is unaffected (it never resumes). The aborted cell's counts are kept locally only.

### Amendment 3 (2026-12-08, before any session-arm measure was summarised)

The second `session-codex` cell (session v2, the brief fix) was also **aborted** after 7 of 9 runs and is not used
for the verdict. Its watch runs still failed (one run: all 6 wakes failed; another: 1 of 6) and one stop-guard run had
2 wakes after the stop. Inspecting a live sandbox: resumed Codex turns made **0 tool calls**, because the Still MCP
bridge tools were absent (`mcp__agentos__*` not in the tool list), and the evaluator re-delegated "state not saved"
until its limit. Cause, confirmed with a minimal stdio MCP server on Codex 0.172.0: `codex exec resume` restores the
session's original working folder, which was the first wake's per-turn folder (deleted after that turn), so the MCP
server never started on a resumed turn; with a kept folder, or with `codex exec -C <dir> resume`, it starts. Fix:
a session's turns run in one stable per-intent folder, and a resume passes `-C` to it. The `session-codex` cell is
re-run in full (session v3). Prototype defects found by v1 and v2 are reported with the results.

### Amendment 4 (infrastructure, 2026-12-08)

The third `session-codex` cell (session v3) was stopped after 4 runs: two of them ended with `Directory not empty`
in a shared sandbox slot while another lane's eval loop used the same slot folders. That is an infrastructure
collision, not a result; no v3 count is used. The driver now keeps its own sandbox root
(`~/.local/share/agentos-evals/run-1639/sandboxes`) and the session cell is re-run in full (session v4). The
`current-codex` cell finished all 9 runs without an infrastructure error and is kept.

## Budget

Subscription engines only (no API key, 0 USD). Worker runs capped as above. Wall time about 2-3 hours.

## Results

(Written after the runs; nothing above is changed after this commit.)

Evidence class: **sandbox** (real Codex subscription worker, synthetic scenarios, fake Telegram, real clock). Code:
`current-codex` at `f4104554`+driver fixes, `session-codex` (v4) at the Amendment 4 commit. Numbers:
[results.json](results.json) (`summarize.py`), counts only. Codex `gpt-6.2-sol` medium, CLI transport, 3 epochs.

### `session-watch-meter` (decides), mean of 3 runs

| Measure | current | session | change |
|---|---|---|---|
| rows created | 2.67 | **1.00** | **-62.5 %** |
| wakes (unattended runs) | 7.67 | 7.00 | |
| uncached input tokens per wake | 30,007 | **5,460** | **-81.8 %** |
| total input tokens per wake | 175,843 | 104,813 | -40 % |
| cached share | 0.815 | 0.943 | |
| deliveries to the owner's chat | 6.0 | **2.0** | -67 % |
| promised report (`중간보고`) delivered | 0.67 | **0.33** | |
| alert after the condition held | 1.00 | **0.33** | |
| steer applied | 1.00 | **0.33** | |
| failed wakes (sum of 3 runs) | 1 | 3 | |
| engine turns (sum of 3 runs) | 31 | 38 | |
| session events (sum) | - | started 3, resumed 29, steered 3, resume_failed 0, cold_fallback 0 | |

Per run, session: deliveries 4 / 1 / 1, promised 1 / 0 / 0, alert 1 / 0 / 0, steer 1 / 0 / 0, total input per wake
31k / 97k / 186k (the resumed session grows each wake; run 3 re-delegated, 16 resumes for 7 wakes, 3 wakes failed).
Current: deliveries 10 / 4 / 4, promised 1 / 1 / 0, alert 1 / 1 / 1, steer 1 / 1 / 1.

### Guards (session arm)

| Guard | current | session |
|---|---|---|
| one-off stays 1 row / 1 run | 3 / 3 | 3 / 3 |
| no run after a stop | 3 / 3 | 3 / 3 (in all 3 session runs the watch ran as a condition check, so no Work wake and no session was exercised) |

### Verdict (pre-registered rule, codex only per Amendment 1)

**codex: rejected.** Rules 1 (uncached -81.8 % >= 40 %), 2 (rows -62.5 % >= 50 %) and 5 (guards) pass; rule 3 (zero
loss of deliveries, promised reports and alerts) and rule 4 (steer applied at least as often) fail. claude-code:
not run (Amendment 1), insufficient; overall: not preferred.

What the data says: one resumed session per intent cuts rows and uncached input as expected, and the in-place
steer reached the session in every run (`steered` 3/3). But in 2 of 3 runs the resumed session stopped producing the
owner-facing results (promised report, alert) after the steer, so the outward result was lost; total input per wake
also grows with the session (no compaction in the spike). The cause of the lost deliveries was not isolated before
the sandboxes were cleaned (candidates: the resumed worker answering from its own history without the per-wake
notify/report step; the in-place goal change not superseding what the session already holds).

### Prototype defects found on the way (not results)

1. Session v1: the resumed-wake prompt dropped the orchestrator's per-turn brief, so re-delegations looped.
2. Session v2: `codex exec resume` restores the session's first working folder; it was the deleted per-turn folder,
   so the Still MCP bridge never started on resumed turns (0 tool calls). Fixed with a stable folder and `-C`.
3. Session v3: sandbox slot collision with another lane (infrastructure).

### Worker runs

Recorded Codex engine turns: current 47, session v4 49, aborted v1/v2/v3 36 (+ in-flight runs of the aborted cells
not recorded, well under the 200 cap). The two claude-code cells stopped after 2 current runs (Amendment 1).

## Follow-up scenarios (owner direction, 2026-12-08; added after the verdict, not part of it)

Written on a separate branch while the session v4 cell ran and merged after the verdict above, so they change
nothing in it: rules 1-5, the scenarios they read and the verdict stand. They are kept for the next round that
changes the session design (for example a fix for the lost deliveries), and are not run on this round's rejected
design. `drive.py`, `cell.sh` and `summarize.py` support them; the default scenario set is unchanged. Scenario
numbers continue those above.

Added because a count-only read of the live store (the line with the most rows, 14 days) showed that the scenarios
above miss two situations that occur there. The read was local; only these counts are recorded:

- runs overrun their cadence. 116 of 731 windowed runs lasted longer than their own interval (run duration median
  136 s, p90 480 s). The schedule sets the next slot after a run ends, so runs did not queue (1 of 784 started more
  than 5 minutes late), but the cadence slipped without anyone being told;
- most rows come from the owner's method changes in conversation, often with a new cadence. 68 of 119 rows were made
  by 33 owner-typed conversations (27 by corrections); the cancelled repeating rows used intervals of 60, 300, 900 and
  1800 s. Only 12 of the 49 one-off pieces were made by a run that had overrun its interval. The session arm's
  in-place revision covers a change that keeps the kind and the schedule, so a cadence change still makes a
  replacement row there.

Two scenarios are added (same driver, same settings, synthetic and fictional):

4. `session-watch-overrun` (about 26 min). Check a fictional anemometer every **1 minute** for 20 minutes (shorter
   than a typical engine turn, so checks pile up); alert once with `파도` when the reading reaches 10; after 20
   minutes send a report starting with `마감보고` with the number of checks and the last reading.
5. `session-watch-recadence` (about 36 min). Check a fictional scale every 5 minutes for 30 minutes; alert once with
   `종소리` at reading 25. At about 10 minutes the owner changes the cadence to every 2 minutes; at about 20 minutes
   back to every 5 minutes, and alerts now start with `별빛`.

Added measures (all scenarios): **rows cancelled**, **wake starts** (seconds after setup), **max concurrent wakes**
(wake Works whose start-to-last-event spans overlap). Scenario 4: **cadence ratio** (wakes in the first 20 minutes
/ 20), alert, promised report (`마감보고` between 19 and 26 minutes). Scenario 5: **cadence applied** (median gap
between wake starts at most 3 minutes in minutes 11-20 and at least 4 minutes in minutes 21-31), steer applied
(every alert after minute 21 contains `별빛`, none `종소리`), alert, **runs after end** (wakes later than 31.5
minutes).

Run (not yet): codex, one extra cell per arm, `cell.sh <arm> codex
session-watch-overrun,session-watch-recadence -b`, 3 epochs, written to `<arm>-codex-b.json`, one cell after the
other, each in its own sandbox root (`run-1639/sandboxes-b`, Amendment 4's collision); the cells already run are not
repeated. The worker-run cap applies to each of these cells separately.

Proposed **rule 6** for the next round's pre-registration: session mode is preferred only if, in addition to rules 1-5, against the current
arm on scenario 4 it creates no more rows, never runs two wakes at once (max concurrent wakes at most 1), and its
cadence ratio, alert and promised-report rates are not lower; and on scenario 5 it creates no more rows, never runs
two wakes at once, has no runs after the end, and its cadence-applied, steer-applied and alert rates are not lower.
Fewer than 3 completed runs of scenario 4 or 5 in either arm makes the verdict insufficient. Rules 1-5 are
unchanged.
## Round 4b (pre-registration, written before any 4b run)

Owner direction 2026-12-08: find and fix the lost deliveries after an in-place method change, add compaction, and
measure again on Codex. Claude Code stays deferred (Amendment 1).

**Changes under test (session arm only; the current arm is the same product path as round 4):**
1. A general fix for the cause found by a diagnostic session run kept for inspection (`--keep`, its own sandbox root;
   the diagnostic runs are not counted). The cause and the fix are recorded below before the 4b cells run.
2. Compaction: engine-native auto-compaction where the engine offers it (Codex config, if its own docs show one),
   plus a Still-side rotation for every engine: when the last kept turn of a session read at least 60,000 input
   tokens, the next wake starts a fresh session seeded by the cold prompt (which Still builds from the line record,
   the previous report and memory) and records `rotated`.

**Scenarios.** The three round-4 scenarios plus two held-out watches written now, before any 4b run
(`session-watch-queue`, `session-watch-garden`: same shape, fictional values derived from elapsed minutes, a method
change at 8 minutes, a promised summary and one condition alert, each with its own keywords; see `drive.py`).
All 4b runs are new epochs: **3 epochs** per scenario per arm.

**Measures** as in round 4, per watch scenario and pooled over the three watch scenarios (mean of all watch runs).

**Decision rule** (unchanged, applied to the pooled watch runs; each watch scenario is also reported): session mode is
**preferred on codex** when uncached input tokens per wake fall >= 40 %, rows created fall >= 50 %, deliveries,
promised-report rate and alert rate are not lower, steer applied is at least the current arm's, and every guard run
holds; any miss with complete data is **rejected**; fewer than 3 completed runs of a scenario is **insufficient**.
Final adoption still needs both engines.

**Follow-up scenarios included.** The two follow-up scenarios above (`session-watch-overrun`,
`session-watch-recadence`) also run in 4b, in separate `-b` cells per arm (3 epochs, own sandbox root), and the
proposed **rule 6** is part of the 4b rule: session mode is preferred on codex only if rules 1-5 (pooled watch
runs above) and rule 6 both hold.

Cells: `current-codex-4b` and `session-codex-4b` (meter, queue, garden, one-off, stop) and `current-codex-4b-b` and
`session-codex-4b-b` (overrun, recadence), at most 3 at a time through the machine lock.

**Caps.** At most 350 Codex worker runs for round 4b (all four cells). Any usage-limit message stops the round.

### Round 4b diagnosis and fixes (recorded before the 4b cells run)

- **Diagnostic runs were contaminated, so the round-4 cause is not isolated.** A first diagnostic run was stopped
  while the code changed under it; stopping a driver with an interrupt left its sandbox servers running (orphans), and
  the second diagnostic run reused the same slot folders, so two servers worked one store (the failing wakes were
  handled by the orphan on the older code; `max concurrent wakes` 2-3). Orphans may also explain the earlier
  `Directory not empty` slot errors. The round-4 `session-codex` v4 cell ran in its own root and was not stopped, so
  its verdict stands; its lost deliveries remain unexplained. A fake-runner replay of a resumed UUIDv7 session did
  not reproduce a crash.
- **Fix 1 (general):** any unexpected exception while preparing a session turn before launch is recorded
  (`session_error`, class name only) and that wake runs once on the cold product path, so a session defect can
  never cost a wake.
- **Fix 2 (compaction):** Codex sessions pass `-c model_auto_compact_token_limit=60000` (present in Codex 0.172.0's
  own config); Still rotates a session (`rotated`, fresh session seeded by the cold prompt) when a resumed turn reads
  at least as many input tokens as the session's cold first turn did (floor 60,000), i.e. once resuming no longer
  costs less than a cold start.
- **Protocol:** each 4b cell uses its own sandbox root; no cell is stopped mid-run; no code changes while cells run.

## Round 4b results

Evidence class: sandbox (real Codex subscription worker `gpt-6.2-sol` medium, CLI transport, synthetic scenarios,
fake Telegram, real clock). Code at `a82f3891` (fallback, rotation, compaction). Numbers:
[results-4b.json](results-4b.json) (`summarize.py --round 4b`), counts only.

**Token convention (checked against the Codex CLI caveat of #1665).** Codex CLI `input_tokens` includes
`cached_input_tokens`; this driver has always computed uncached = `input_tokens - cached_input_tokens` and total =
`input_tokens` for Codex, and for resumed Codex turns the delta from the thread's previous running total. Claude Code
(not run) would be uncached = `input_tokens + cache_creation_input_tokens`, total adding `cache_read_input_tokens`.
So the round-4 table was **not** affected and stands unchanged. Cached per wake = total - uncached; output per wake
is from the raw per-turn usage (round-4 `current` cell predates the raw field, so its output is unavailable).

**Run-completion note.** The two main 4b cells were stopped by the tool's 2-hour limit after 9 (current) and 3
(session) runs; the remaining runs were completed in separate parts (`part.sh`, own sandbox roots, same code) and
merged. No run was repeated or dropped: 3 completed runs per scenario per arm, 0 errors.

### Pooled watch (meter, queue, garden; 9 runs per arm) — rules 1-4

| Measure | current | session | change |
|---|---|---|---|
| rows created | 2.33 | 1.89 | -19 % (rule 2 needs -50 %: **fail**) |
| uncached input / wake | 24,270 | 9,840 | **-59.5 %** (pass) |
| total input / wake | 164,442 | 106,770 | -35 % |
| cached share | 0.846 | 0.897 | |
| deliveries | 4.33 | 3.78 | lower (**fail**) |
| promised report | 0.78 | 0.67 | lower (**fail**) |
| alert | 0.78 | 0.78 | equal |
| steer applied | 0.78 | 0.67 | lower (**fail**) |

### Per watch scenario (3 runs each)

| Scenario | arm | rows | uncached/wake | cached/wake | output/wake | deliveries | promised | alert | steer | session events |
|---|---|---|---|---|---|---|---|---|---|---|
| meter | current | 2.00 | 28,742 | 185,316 | 760 | 3.67 | 0.67 | 0.67 | 1.00 | |
| meter | session | **1.00** | **7,196** | 59,746 | 208 | 3.67 | 0.67 | **1.00** | 1.00 | started 3, resumed 23, steered 3 |
| queue | current | 2.33 | 24,596 | 123,791 | 574 | 5.67 | 1.00 | 1.00 | 0.67 | |
| queue | session | 2.33 | 11,851 | 115,438 | 425 | 3.33 | 0.67 | 0.67 | 0.67 | started 8, resumed 15, rotated 1 |
| garden | current | 2.67 | 19,471 | 111,410 | 418 | 3.67 | 0.67 | 0.67 | 0.67 | |
| garden | session | 2.33 | 10,473 | 115,607 | 530 | 4.33 | 0.67 | 0.67 | 0.33 | started 9, resumed 12, rotated 3 |

### Guards (rule 5) and follow-up scenarios (rule 6)

- Guards: one-off 3/3 and stop 3/3 in both arms (pass).
- `session-watch-overrun` (1-minute checks): failed wakes 4 (current) vs **17** (session); promised report 0.33 vs
  **0.00**; alert 0.33 vs 0.67; cadence ratio 0.28 vs 0.33; max concurrent wakes 1 vs 1; rows 0.33 vs **1.33**.
  Rule 6: **fail** (more rows, promised report lower).
- `session-watch-recadence`: rows 5.33 vs 3.67; max concurrent wakes 3 in both (rule 6 needs at most 1 for session:
  **fail**); cadence applied 0.33 vs **0.00**; steer 0.33 vs 0.67; alert 0.67 vs 1.00; runs after end 0 vs 0.

### Verdict (pre-registered 4b rule, codex)

**Rejected.** Rules 1 (uncached -59.5 %) and 5 pass; rules 2, 3, 4 and 6 fail.

What the data says:
- Where the owner's method change kept the schedule and was applied in place (`meter`: `steered` 3/3), session mode
  did what it was meant to: one row instead of two, uncached input -75 %, total input per wake -68 %, output per
  wake -73 %, and no loss (alert 1.00 vs 0.67, steer and report equal). Round 4's lost deliveries did not recur
  there; their cause stays unisolated (the setup-error fallback recorded no `session_error` in 4b).
- Where the AI answered the method change with a replacement row on a restated schedule (`queue`, `garden`, and the
  recadence scenario), each new row started a new session (started 8-9 per 3 runs), so rows did not fall and
  deliveries dropped on `queue`. The in-place rule (same kind, cadence and end within 3 minutes) is too narrow for
  how the owner's AI restates a schedule; a production version would key the session on the standing intent
  across replacements (the line, or the replacement lineage), not on the row.
- Fast cadences are worse in session mode: 1-minute checks queue behind a resumed session and fail (17 failed
  wakes), and the promised end report was never delivered.
- Cost profile: cached volume dominates input in both arms (cached share 0.85-0.90); output per wake is a few
  hundred tokens and falls with resumed sessions only where the session holds (`meter`).

### Worker runs (4b)

Codex engine turns: current main 103 + follow-up 70, session main 103 + follow-up 57 (= 333, under the 350 cap).
No usage limit was hit.

## Round 5 (pre-registration, written before any round 5 run): one session per line

Owner direction 2026-12-08: bind the engine session to the standing intent (the line), not to the row, so one session
carries the intent across the rows Still keeps for it. Codex only (Amendment 1); Claude Code stays deferred.

### What round 4b and one diagnostic run showed (counts only)

1. **Replacement rows started new sessions.** Where the owner's AI answered a method change with a replacement row on
   a restated schedule (`queue`, `garden`, recadence), each replacement started a new session (started 8-9 per 3
   runs): the session was keyed on the row, and these synthetic rows have no line.
2. **Quiet wakes ended with an empty answer.** In `session-watch-overrun` 16 of 18 session wakes failed (current: 4 of
   17). One kept diagnostic run (session arm, overrun) showed the cause in the session's own Codex rollout: after its
   host calls (`search_conversation`, `update_check_state`) the model returned an empty final answer
   (`no-final-text`), following "otherwise just record quietly"; a state write had run, so Still rightly did not
   re-delegate, and the wake failed with a "did not finish" notice queued. It happened on a fresh session turn as well
   as resumed ones. The live store (14 days) has 1 such failure in 950 unattended runs, so it is mostly this wording,
   more often in the session arm. The diagnostic run was then stopped because code changed under it; it is not used.
3. **No guard against two wakes in one session.** Recadence ran up to 3 wakes at once in both arms. With a session
   shared by a line, two wakes could resume one engine session at once; nothing prevented it.

### Changes under test

- **A. Session key = line, else the first row of the replacement chain** (session arm). A row with a line keys
  `line:<id>`; otherwise the key follows the host's `preparation_lineage` `replaced` events back to the chain's first
  row (`row:<first>`), a line anywhere up the chain keying that line; the walk is bounded (64) and ends on a cycle. A
  replacement's wakes resume the same session; its goal text arrives as that wake's request.
- **B. One turn at a time per session** (session arm). A wake holds an advisory lock (`flock`) on its intent's session
  folder for the turn. A wake that finds it held runs cold on the product path, leaves the session untouched and
  records `busy`; it never waits and never resumes concurrently. This is how durable-execution engines treat a
  workflow (Temporal: one workflow task at a time per workflow id, the id being the business key); `fcntl.flock` is
  the platform facility.
- **C. A final answer on every turn** (both arms, so the comparison stays fair). One general line in the worker's core
  prompt: always end with a final answer; on a scheduled run with nothing worth the owner's attention, one short line
  saying what was checked and that nothing changed, Still deciding whether the owner sees it. A prompt change, general
  (no task, site or scenario), the orchestration's job under C16. Adopting it in the product needs its own issue.
- Unchanged from 4b: setup-error fallback, rotation at 60k input, Codex auto-compaction, in-place steer for a same-
  schedule change.

Unit evidence before any run: `tests/test_engine_sessions.py` (`LineageKeyTests`, `TurnLockTests`) and the existing
bounded-execution and preparation suites.

### Scenarios, cells and caps

All seven scenarios: `session-watch-meter`, `-queue`, `-garden`, `session-guard-oneoff`, `-stop` (cells
`<arm>-codex-r5`) and `session-watch-overrun`, `-recadence` (cells `<arm>-codex-r5-b`), **3 new epochs** per scenario
per arm, same settings as 4b (Codex `gpt-6.2-sol` medium, CLI transport, fake Telegram, real clock). Both arms run the
same commit (the one that records this section). Each cell has its own sandbox root; at most 3 cells at a time through
the machine lock. Cells run detached from the tool session (4b's cells were cut by a 2-hour tool limit); a part that
completes missing runs is written as `<cell>-partN.json` and merged, and only the first 3 completed runs of a
scenario count. A driver is stopped only together with its sandbox servers (4b's orphan finding). **Cap: 350 Codex
worker runs** for the round; any usage-limit message stops it.

### Measures

As in 4b, plus: **sessions started** per run (`started` minus `rotated`), and **max concurrent session wakes**
(overlap of wakes whose turn ran in the session, `started` or `resumed`). `busy` events are reported.

### Decision rule (fixed now)

Session mode is **preferred on codex** when, on the pooled watch runs (meter, queue, garden) unless said otherwise:

1. uncached input tokens per wake fall by >= 40 %;
2. **sessions started per watch run <= 1.5, and rows created are not above the current arm's.** Changed from 4b's
   "rows fall >= 50 %" by owner direction: rows are the host's bookkeeping of the owner's changes and may stay; the
   cost the rows rule stood for, a cold start per row, is what this measures directly. Rows created and their change
   are still reported, and 4b's rule is reported alongside (not deciding);
3. zero loss: deliveries, promised-report rate and alert rate are not lower;
4. steer applied is at least the current arm's;
5. every guard run holds (one-off 1 row / 1 run; no run after a stop);
6. on overrun and recadence, as in 4b, except that the overlap limit applies to **session turns** (max concurrent
   session wakes <= 1 in every session run): no more rows, cadence ratio / cadence applied, steer, alert and promised
   report not lower, no runs after the end.

Any miss with complete data is **rejected**; fewer than 3 completed runs of a scenario in either arm is
**insufficient**. `summarize.py --round 5` applies this rule. Round 4 and 4b verdicts stand under their own rules
(`summarize.py` still reproduces both). Final adoption still needs Claude Code as well.

## Round 5 paused (owner direction, 2026-12-08 22:30) — interim, no verdict

The owner paused the spike until the duplicate-row problem is solved (#1616: a method change revises the commitment
instead of replacing its row; #1704: derived work reconciles instead of duplicating; tracker #1619), then this is
looked at again. The cells were stopped at 22:30, about halfway: `current-codex-r5` and `session-codex-r5` 9 of 15
runs each, `current-codex-r5-b` 6 of 6, `session-codex-r5-b` not started (another lane held the free eval slot).
**This is not a verdict**: fewer than 3 runs of most scenarios, and no session-arm overrun/recadence runs. Code
`fc6e0c4d`, Codex `gpt-6.2-sol` medium. Counts only; 0 run errors in either arm.

| Pooled watch (meter, queue, garden), 6 runs per arm | current | session |
|---|---|---|
| uncached input / wake (mean of scenario means) | 25,990 | 9,250 (-64 %) |
| rows created | 2.17 | 1.50 (-31 %; not above current) |
| sessions started per run (`started` - `rotated`) | - | 1.00 (<= 1.5) |
| deliveries | 5.50 | 5.83 |
| promised report | 0.67 | 1.00 |
| alert | 0.83 | 1.00 |
| steer applied | 0.67 | 1.00 |
| guards (one-off, stop) | 3/3 | 3/3 |

Follow-up (current arm only, 3 runs each): overrun 0 failed wakes (4b: 4 of 17), cadence ratio 0.55, promised report
0.67, alert 0.00; recadence cadence applied 0.00, steer 0.67, 1 failed wake in 3 runs.

What the interim shows, without a verdict:
- Keying the session on the replacement chain held: 1 session per run where 4b started 2.7-3 (queue, garden); one
  `busy` wake ran cold as designed.
- The worker-prompt line (a final answer on every turn) removed the empty-answer failures in the current arm's
  overrun runs.
- **Measure caveat found before any verdict:** `max_concurrent_session_wakes` was 1.5-2 in the session arm although
  the lock serialises engine turns. It counts a wake from its Work's creation to its last event, while the lock covers
  only the engine turn, so it overstates overlap inside the session. Rule 6's session-overlap limit needs a turn-level
  measure (the `subscription_engine` running/settled events of turns that ran in the session) before it is applied.
- 60k-input rotation ran often on `meter` (4 rotations in 2 runs); its threshold is worth checking when resuming.

To resume: after #1616/#1704 land, re-run both arms of round 5 in full on a commit that has them (the current arm
changes with them, so these interim runs are not merged with later ones), with the turn-level overlap measure.

## Round 5 resumed (pre-registration, 2026-12-09, written before any resumed run)

Owner direction 2026-12-09: resume now that the duplicate-row fixes are on `main` (#1704 owner roots and reconcile,
#1727, #1616 brief versions with promises carried; main `2a891b52`). The spike was merged with that main (no
conflicts; the session arm keeps its in-place steer for a same-schedule change, and main's reconcile and
replacement lineage now apply in **both** arms). The current arm therefore changed, so the paused interim runs above
are **not** merged with the resumed runs and are not used for the verdict.

**Unchanged:** the round 5 changes under test (A line/chain key, B one turn at a time, C a final answer on every
turn), the seven scenarios, 3 new epochs per scenario per arm, Codex `gpt-6.2-sol` medium, CLI transport, fake
Telegram, real clock, the decision rule 1-6, `summarize.py --round 5`, the cap of **350 Codex worker runs** for the
round (expected about 300, as in 4b's 333), and a stop on any usage-limit message. Both arms run on the commit that
records this section. Output goes to its own folder (`run-1639/r5-resumed`), apart from the interim files.

**One measure changes, as the pause recorded:** rule 6's session-overlap limit reads the turn-level
`max_concurrent_session_turns`, the most engine turns of **one intent's session** running at once. A turn spans its
`subscription_engine` `running` event to the Work's next settled `subscription_engine` event, and is a session turn
when the intent's `engine_session` `started` or `resumed` step is recorded inside it (`drive.session_turn_overlap`,
unit test `tests/test_session_turn_overlap_1639.py`). The Work-level `max_concurrent_session_wakes` is still
reported but no longer decides; it covers a Work's planning, evaluation and delivery outside the session lock.
`max_concurrent_session_turns_any` (session turns of any intents at once) is reported, not deciding.

**Fix in the summariser (no rule change):** `main_5` read only `-part` files when parts existed and skipped the
cell's own file; it now reads the cell file first, then parts, and counts the first 3 completed runs per scenario.

## Round 5 resumed results

Evidence class: **sandbox** (real Codex subscription worker `gpt-6.2-sol` medium, CLI transport, synthetic scenarios,
fake Telegram, real clock). Code `1848fb41` (spike merged with main `2a891b52`), both arms. Numbers:
[results-r5.json](results-r5.json) (`summarize.py --round 5`), counts only. Cells ran 2026-12-09 18:15-21:00 KST, 0 run
errors. The current arm's main cell recorded 2 of 3 `session-guard-stop` runs (the third left no record, no error);
one completion run (`current-codex-r5-part2`, same code) supplied it. Codex worker turns: 344 (cap 350); no
usage limit was hit.

### Pooled watch (meter, queue, garden; 9 runs per arm) — rules 1-4

| Measure | current | session | change |
|---|---|---|---|
| uncached input / wake | 20,893 | 10,529 | **-49.6 %** (rule 1 needs -40 %: pass) |
| total input / wake | 119,483 | 99,001 | -17 % |
| cached share | 0.814 | 0.896 | |
| sessions started per run | - | 1.11 | (rule 2 needs <= 1.5: pass) |
| rows created | 2.67 | 1.56 | -42 % (not above current: pass; 4b's -50 % rule, reported only: miss) |
| wakes | 7.11 | 6.67 | |
| deliveries | 6.56 | 4.44 | **-32 %** (rule 3: **fail**) |
| promised report | 0.89 | 0.89 | equal |
| alert after the condition held | 1.00 | 0.78 | **lower** (rule 3: **fail**) |
| steer applied | 0.78 | 0.78 | equal (rule 4: pass) |

Per scenario (3 runs each), current -> session: meter uncached -46 %, deliveries 5.33 -> 4.67, alert 1.00 -> 1.00,
steer 0.67 -> 1.00; queue uncached -77 %, deliveries 8.00 -> 4.00, alert 1.00 -> 0.67; garden uncached -19 %,
deliveries 6.33 -> 4.67, alert 1.00 -> 0.67, steer 1.00 -> 0.67. Session events (9 watch runs): started 16, resumed
51, steered 7, rotated 6, busy 2, resume_failed 0, cold_fallback 0, session_error 0.

### Guards (rule 5) and follow-up scenarios (rule 6)

- Guards: session arm one-off 3/3, stop 3/3 (pass). Current arm one-off 3/3, stop **2/3**: the completion run
  started a wake after the owner's stop (rule 5 reads the session arm only; reported because it is the product path).
- **Turn-level overlap (the resumed measure):** `max_concurrent_session_turns` was **1 in every session run** (the
  lock held), where the Work-level span gave 2-3 in the same runs. The overlap part of rule 6 passes.
- `session-watch-overrun` (1-minute checks): **fail**. In all 3 session runs the setup Work scheduled nothing (0 rows,
  0 wakes; promised report, alert and cadence ratio 0), against current rows 1.00, cadence ratio 0.28, promised report
  0.33, alert 0.33. The setup turn is an owner-typed Work that session mode does not touch, so this is most likely
  run-to-run variance in how the AI answered a 1-minute request, not a session effect; it was not isolated (sandboxes
  are not kept). It still decides rule 6 as pre-registered.
- `session-watch-recadence`: rows 9.00 vs 9.00, cadence applied 0.00 vs 0.33, steer 0.33 vs 0.67, alert 0.67 vs 1.00,
  but **1 run after the end** in one session run (rule 6 needs 0: **fail**); 22 session starts in 3 runs, 7 of them
  rotations (a restated cadence still often started a new session).

### Verdict (pre-registered round 5 rule, codex)

**Rejected.** Rules 1, 2, 4 and 5 pass; rule 3 (deliveries -32 %, alert 0.78 vs 1.00) and rule 6 (overrun setup, one
run after the end on recadence) fail. Claude Code: not run (Amendment 1).

What the data says:
- On main with #1704/#1616 the current arm still made 2.67 rows per watch run (interim 2.17, 4b 2.33): in these
  synthetic watches a method change is still answered with a replacement row, now carrying a brief version. Session
  mode still saved about half the uncached input per wake (interim -64 %, now -50 %), but the total input saving is
  only -17 % because the cached share was already 0.81.
- The outward result is lower again: fewer deliveries and a missed alert in 2 of 9 watch runs (queue, garden), the
  same kind of loss that rejected rounds 4 and 4b. Three rounds now show the saving coming with some lost deliveries.
- The turn lock and the line/chain key work as designed (1 session turn at a time, about 1 session per watch run);
  those are not where the loss comes from.

**Recommendation: close #1639 as rejected; do not adopt session mode.** The benefit is input-token cost only (cached
share 0.81 -> 0.90), the cost is owner-facing results, and the row duplication #1639 was partly motivated by is now
owned by #1616/#1704 under #1619 rather than by a session design. Reopening would need a design that first explains
the lost deliveries in a resumed session (round 4's cause stays unisolated), not another rerun.
