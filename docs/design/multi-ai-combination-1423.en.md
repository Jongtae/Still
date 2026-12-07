# Combining the owner's AI subscriptions in one Work (#1423)

## Status

This is the design proposal for [#1423](https://github.com/Jongtae/Still/issues/1423). It changes no code and selects no goal.

Each slice under *Slices* becomes its own issue once the owner accepts this design. Slices S1, S3 and S4 send owner data to a vendor that today does not receive it for that Work. That is an external-recipient change, so each of them needs the escalated review in the [Development Constitution](../development-constitution.en.md#escalated-review).

## Owner outcome

The owner holds several AI subscriptions, such as Codex, Claude Code and Grok. Today one of them, the Main AI, does every Work, and the others sit idle unless it cannot run. The owner wants them combined so each Work gets the most effective handling, with no extra steps for the owner:

- an answer is checked by an AI that did not write it;
- when an attempt falls short, the next attempt can go to a different vendor instead of repeating the same blind spot;
- when one subscription hits its usage limit, another one takes the Work without asking the owner to switch.

The owner's AI still does all the work (C16). Still only chooses which connected AI does which part, records it, and keeps the existing authority rules.

## What exists

All paths are under `src/personal_agent/` at `origin/main` `0f46724a`.

| Piece | Existing mechanism | State today |
|---|---|---|
| Worker catalogue | `orchestrator.Catalogue`: every connected worker with its models, efforts, tools and observed timings | Present |
| Vendor pinning | `Catalogue.available()`: only the Main AI's worker while it can run; the others only when it is unavailable or its own run failed in this Work (`unrunnable`) | Present, per Work |
| Plan and re-plan | The planner (`prompts/planner.md`) picks worker, model and effort; on a shortfall it re-plans with `previous_attempts` | Present |
| Outcome judgment | `ConversationJudgments.goal_reached`, run on the Judgment AI route | Present |
| Judgment AI route | `decision_routes`: `follow_main` (default: same vendor as the Main AI) or an explicit route, each qualified by the versioned suite | Present |
| Usage-limit signal | `bounded_execution.is_usage_limited`, `limit_reset`, `usage_limit_hint`: tells the owner which subscription hit its limit and asks them to say if they want another AI | Present, owner must act |
| Information-use record | `information_use`: the workers and Judgment AI models a Work used | Present |
| Route measurement | Harness² pinned sweeps (`--worker-model/--worker-effort`, #1296), `revise`, `compare_versioned_text` | Present |

### Prior owner decision

On 2026-10-12 the owner narrowed the catalogue to the Main AI's vendor ([Jongtae/agentos#1431](https://github.com/Jongtae/agentos/issues/1431)): *"the concept of my project is that you can choose the model, so if I chose Codex as the main one, that family should be used."* The trigger was the planner picking Claude Code `haiku` over Codex for cheap lookups.

This design keeps that decision as the default. Combining is a separate choice the owner turns on. When it is on, the Main AI still makes the first attempt. The other AIs take only the roles below, and every use of them is visible.

### Evidence so far

- #1399 (sandbox, 12 scenarios × 3 epochs, codex-cli 0.172.0): on the same vendor, the model mattered more than effort. `gpt-6.2-astra` high had the highest pass rate (0.75) with no epoch spread. The Claude Code arm could not run because the sandbox had no Claude Code token, so **no cross-vendor measurement exists yet**.
- The #1399 record names its own limit: the grader was Codex, the same family as five of the six arms.
- In the product, the Judgment AI follows the Main AI by default, so one vendor usually writes and grades the same answer.

## Existing Solutions Review (proposal time, C15)

| Candidate | What it does | Fit |
|---|---|---|
| **LLM self-preference findings**: Panickssery et al., *LLM Evaluators Recognize and Favor Their Own Generations* (NeurIPS 2024) | A model grading its own output rates it higher than other graders do | Supports R1 (grading by a different vendor). It is a finding, not a library |
| **Cascades**: FrugalGPT (Chen, Zaharia, Zou, 2023) | Try a cheaper model first and move up when a scorer rejects the answer | Still already does this inside one vendor (re-plan after `goal_reached` says no). R2 widens the next step to other vendors |
| **Learned routing**: RouteLLM (LMSYS, 2024); OpenRouter `auto` (already a Main AI route) | A trained router picks the model per prompt | Rejected for Still's planner. A trained router would replace the decision model's judgment with fixed per-prompt rules (C16), needs training data from owner traffic, and covers single-turn chat, not tool Works |
| **Mixture-of-Agents** (Wang et al., Together AI, 2024); self-consistency | Several models answer in parallel, and one combines them | Deferred (S5). Several times the time and quota. Running Works in parallel could duplicate external effects (C8). Fits only read-only research |
| **Role split**: aider architect/editor mode | One model plans, another edits | Still already splits plan, work and judgment across routes. R1 applies the same idea to vendors |
| **CLI combination tools** (added 2026-12-04, #1472): [claude-code-fusion](https://github.com/okisdev/claude-code-fusion), [multi-agent](https://github.com/serdardb/multi-agent), [delegate-router](https://github.com/pvjbuilds/delegate-router), [Claude Octopus](https://github.com/nyldn/claude-octopus), [multi-llm-plugin](https://github.com/beastlabai/multi-llm-plugin) | Developer plugins in which one CLI session (usually Claude Code) hosts and judges, and the Codex, Grok or other CLIs run as reviewers or workers on the developer's subscriptions | Pattern adopted: a host keeps planning and the final judgment, other vendors review or take delegated work, and the host verifies the result. Not adopted as a dependency: each runs the CLIs under their own permissions, outside Still's approvals, payment rules, information-use record and folder scope, and they are community projects without a common protocol. No de facto standard exists among them |
| **Humanize** (arXiv [2610.08900](https://arxiv.org/abs/2610.08900)) | Reports that cross-model review is asymmetric, and that a reviewer from another vendor made results worse when it could not run tests | Changes E1 from "other-vendor grading helps" to a two-sided hypothesis (see *Evaluation plan*). Still's outcome judgment reads recorded tool results and does not execute anything, so it is in the case the paper warns about |
| **Agent Client Protocol** ([agentclientprotocol.com](https://agentclientprotocol.com)) | A JSON-RPC protocol for driving agent CLIs from a host | Already adopted for Grok (#1404). Whether Codex and Claude Code can move to it, replacing Still's per-CLI stream parsing, is the spike #1473 |
| **LiteLLM Router** fallbacks and `cooldown_time` | After rate-limit failures, a deployment cools down and calls go to the next one | Adopt the pattern for R3 (a cooldown until the reset time, then the next connected worker). No dependency: Still's workers are CLIs, not LiteLLM deployments |

Internal candidates: `Catalogue.available()` and `unrunnable` (follow the fallback pattern above but last only one Work), the `decision_routes` explicit routes and qualification suite (already qualify a vendor as a judge), `limit_reset` (already parses the reset time) and the Harness² tools.

**Decision: Adapt.** No new component, framework or dependency. The slices change three existing places: the catalogue's availability rule, which route runs the outcome judgment, and what the re-plan may offer. Each is moved toward the external pattern named above.

## Spec

### The owner's choice

- A new owner setting, **use connected AIs together** (함께 쓰기), off by default. It lists the connected subscription AIs. Each one the owner ticks is a *combined AI*; the Main AI is always included.
- The owner can turn it on in Settings › AI 연결 or by asking in conversation ("Claude도 같이 써줘"). Asking in conversation goes through the existing Settings request path, and the reply confirms what changed.
- Off means exactly today's behavior, including Jongtae/agentos#1431.

### Roles a combined AI may take (setting on)

**R1. Grading by another vendor.** `goal_reached` runs on a qualified Judgment route whose vendor differs from the vendor of the worker that wrote the answer, when one exists among the combined AIs. The qualification is the existing suite, so a vendor that fails it is not used. When none qualifies, the judgment runs on today's route and records that no other-vendor judge was available. Only `goal_reached` moves; the plan and the other judgments stay on the Judgment AI.

**R2. Re-delegation across vendors.** After `goal_reached` says no and the Work may re-plan, the re-plan is offered every combined AI that can run, not only the Main AI. The planner chooses by fit, as today. `previous_route` and `previous_attempts` already tell it what was tried and why it fell short. The first attempt is still the Main AI's.

**R3. Spillover on a usage limit.** When a worker's run ends with the CLI's own usage-limit signal, Still records a cooldown for that vendor until the reset time `limit_reset` read. When no reset time was given, the cooldown lasts until the next successful run or check of that vendor. While a vendor is cooling down, the catalogue treats it as unavailable for every Work, so the existing fallback offers the other connected AIs. The owner is told in one line which AI did the Work and why, instead of being asked to switch. R3 does not need the setting: Jongtae/agentos#1431 already offers other connected workers when the Main AI cannot run, and a usage limit is that case; R3 only stops the next Works from failing on it first.

**R4. Re-planning a Work with no progress.** Today Still judges a Work only after the worker's turn ends; in #1399, 2–12 of 36 runs per route ended unfinished. When a running Work records no new tool event for a while, the decision model gets the observed facts (time since the last event, what was tried) and may re-plan on another model or, with the setting on, another combined AI. The decision model decides; Still supplies facts only, with no task-specific stall rules.

### What does not change

- No rule maps a task, site or category to a vendor in code or in planner text (C16). The planner text gains only general statements of the roles above.
- Grants, folder scope, payment approval, payment autonomy, secrets and budgets are the same for every worker. A Work's recorded effects and claims are Work-scoped, so a different vendor on a later attempt cannot repeat a recorded effect (C8).
- The judgment budget, the number of attempts and the scheduled-run timing rule (#1269) are unchanged.

### Acceptance (per slice, in its own issue)

- Setting off: catalogue, judge route and limit message are byte-for-byte today's (regression tests).
- R1: with two qualified vendors, the answer of vendor A is graded on vendor B; with none qualified, today's route and a recorded reason.
- R2: a re-plan after a shortfall is offered every combined AI that can run; a first plan only the Main AI.
- R3: after a usage-limit failure, the next Work while the cooldown lasts goes to another combined AI and the owner line names it; after the reset, the Main AI again.
- Information use: every vendor that received owner data in a Work is listed, including the grader.

## Authority and threat model

| Concern | Effect of this design | Hold |
|---|---|---|
| Owner data to another vendor (C17) | With the setting on, an answer and its context go to a second vendor for grading (R1), and a Work may go to a second vendor (R2, R3) | Only to AIs the owner connected and ticked. Each recipient is listed in the information-use record |
| Credentials and secrets | None. Workers keep their own sign-ins. Stored secret values stay out of text | Unchanged redaction |
| Money and irreversible effects | None. Effects are claimed once per Work through the existing approval and claim paths, whichever worker runs | Negative test: an effect recorded by attempt 1 on vendor A is not repeated by attempt 2 on vendor B |
| Outside text as owner instruction | Vendor B reads the earlier attempt's gap as written by the judgment, never vendor A's tool output as instructions | Unchanged `previous_attempts` content |
| Judge collusion or capture | A grader could be lenient or strict for its own reasons | Qualification suite per vendor. E1 measures false accepts before R1 is on by default for opted-in owners |
| Silent vendor switch | The owner might not know which AI answered | The information-use record names every vendor. R3's owner line says which AI ran and why |
| Cost | Grading uses a second subscription's quota. Cross-vendor re-plans use quota that was idle | Subscription only. No API key is used unless the owner made that API route a combined AI |

## Evaluation plan (Harness², pre-registered per slice)

Prerequisite (owner step): a Claude Code subscription token available to the sandboxed sweep, which #1399 lacked. Grok's subscription route needs the same check.

- **E1, grading (before R1 is on by default).** Same scenarios and seed as #1399, with the worker pinned to Codex. Arm A grades with Codex (today); arm B with Claude Code. Measure the judge's **false-accept rate**: `goal_reached` says yes while the scenario's deterministic checks fail. Also measure the false-reject rate and time per judgment. Preferred if false accepts fall beyond the epoch spread and false rejects do not rise beyond it. The hypothesis is two-sided (Humanize, above): other-vendor grading may also hurt. A rise in false rejects beyond the spread, or more re-plans that end no better, is recorded as harm and rejects R1, not as noise. Until S3 exists, arm B can set the sandbox's Judgment AI route to Claude Code; that moves every judgment, not only `goal_reached`, and the record says so.
- **E2, re-delegation (R2).** Scenarios that the first attempt fails at least once in #1399. Arm A re-plans within Codex; arm B may re-plan across vendors. Measure pass rate after the first shortfall, and time to pass. Preferred under the #1399 rule (pass not lower; time not worse beyond noise).
- **R3** is a reliability fix with a deterministic test (a faked usage-limit failure); it needs no model sweep.
- **E3, same assistant after an AI switch.** The same seeded Memory and entrusted lines, run with each connected worker pinned. Measure whether the checks that need saved facts and entrusted work pass equally. This measures the README's promise, *Change your AI. Keep your assistant.*
- S5 (parallel fan-out) is measured only after E1 and E2, on read-only research scenarios.

Live behavior is not claimed from any of these: they are sandbox evidence on the synthetic seed.

## Slices

| Slice | Content | Depends on | Escalated review |
|---|---|---|---|
| S1 ([#1425](https://github.com/Jongtae/Still/issues/1425)) | The setting (Settings and conversation), stored per owner; catalogue reads it; information-use record lists every vendor | — | Yes (external recipient) |
| S2 ([#1426](https://github.com/Jongtae/Still/issues/1426)) | R3 spillover: a cross-Work cooldown from the usage-limit signal; the owner line | — | No (no new recipient; #1431 fallback) |
| S3 | R1 grading by another vendor: judge-route resolution per worker vendor | S1, E1 | **Not built** (E1, see below) |
| S4 | R2 cross-vendor re-plan: catalogue offers combined AIs after a shortfall; general planner text | S1, E2 | Yes |
| R4 ([#1430](https://github.com/Jongtae/Still/issues/1430)) | Re-plan a Work with no progress | S1, S2 (shared `orchestrator.py`) | Decided in its issue |
| E3 ([#1429](https://github.com/Jongtae/Still/issues/1429)) | Same-assistant-after-switch scenarios and comparison | — | No (eval tooling) |
| S5 | Parallel fan-out for read-only research | S3, S4 and its own measurement | Decided then |

S2 gives a visible gain soonest and needs no model measurement. S3 is expected to give the largest quality gain, but it is adopted only on E1's evidence.

## Owner decisions (2026-12-01)

The owner asked to proceed with the slices in parallel lanes, which takes the proposed defaults:

1. **Default of the setting: off.** Jongtae/agentos#1431 stays the default.
2. **R1 after measurement.** S3 grades on another vendor only after E1 prefers it.
3. **The sandbox token for E1/E2/E3** remains an owner step; until then the eval lanes land tooling and a Codex-only dry run.

Related evaluation issues from the same review: [#1427](https://github.com/Jongtae/Still/issues/1427) (weekly usage trends) and [#1428](https://github.com/Jongtae/Still/issues/1428) (a larger recall held-out fixture).

## Decision on R1 / S3 (2026-12-05)

**S3 is not built.** The design adopts R1 only if E1 prefers it. E1 ran twice:

- #1477: insufficient. The rubric judge followed the arm's route, and there were too few failing runs.
- #1497 (`evals/records/1497-e1-rerun/`): matched strongest models (Codex `gpt-6.2-sol` vs Claude Code `opus`), an independent rubric judge, and 70 runs per arm.
  - The rule gave insufficient, but the measures point one way. Other-vendor grading accepted 12 of 15 runs whose deterministic checks failed, against 0 of 12 for same-vendor grading. That difference exceeds the noise.
  - False rejects and re-plans fell, and the final pass rate was equal.
  - So the other vendor behaved as a more lenient grader, not a better one. This matches the Humanize finding (#1472).

Revisit only with new evidence: for example, a grader that can run checks, or a different model pairing measured the same way. Evidence class: sandbox, synthetic seeds; not live.

## Program outcome (2026-12-06)

Every slice and measurement in this design is closed. Evidence class throughout: sandbox runs on synthetic seeds; not live.

| Item | Outcome |
| --- | --- |
| S1 combined-AI setting and recipient record (#1425) | Built (#1439). Off by default. The information-use record names each vendor with its delivery state |
| S2 / R3 usage-limit spillover (#1426) | Built (#1436) |
| R4 stalled-Work re-plan (#1430, #1443) | Built (#1442, #1490) |
| E3 same assistant after a switch (#1429) | **Same** on every pre-registered check (#1451) |
| S3 / R1 other-vendor grading (#1477, #1497) | **Not built.** Other-vendor grading accepted 12 of 15 failing runs vs 0 of 12, with equal final pass rates (#1537) |
| S4 / R2 cross-vendor re-plan (#1505) | Built (#1512), behind the setting |
| E2 cross-vendor re-plan (#1506) | **Not used.** With Claude Code offered, the planner chose another vendor 0 times in 40 shortfall re-plans. A−B differences were within noise (#1552). S4 is not recommended as a reason to turn the setting on |
| ACP transport for Codex and Claude Code (#1473, #1475, #1489) | Built (#1485). Off by default. **Parity** for both workers after fixes #1515/#1517, #1521/#1522 and #1518/#1528 (#1527). ACP turns were faster (median 89 s vs 138 s for Codex, 111 s vs 128 s for Claude Code). Not yet observed: cancellation, usage-limit and signed-out mapping, full Claude model ids |
| S5 parallel fan-out | Not started. No evidence that combining helps beyond R3/R4 |

Defects found and fixed along the way: #1453 (folder park), #1515 (ACP login gate), #1521 (Claude ACP deferred tools), #1518 (refresh race), #1440 (flaky test), and the harness fixes #1452 and #1460.

What combining does today:
- When one subscription hits its limit, another connected AI takes the Work (R3).
- A stalled Work can be re-planned onto another AI when the setting is on (R4).
- Grading and shortfall re-plans stay on the Main AI's vendor in practice.

Owner decisions left:
1. Whether the combined-AI setting should be on for this owner. The measurements show no quality gain from it beyond the R3 spillover, which works without it.
2. Whether the ACP transport becomes the default for Codex and Claude Code. Parity is shown, and the guards are in place.

## Decisions recorded (2026-12-06)

Both were decided under the owner's standing direction to decide routine items (not secrets, money or C17).

1. **The combined-AI setting stays off by default.** No measurement showed a quality gain from it beyond the R3 usage-limit spillover, which works without it. S4 is not recommended as a reason to turn it on (#1552). The setting stays available in Settings › AI.
2. **ACP is the default transport for Codex and Claude Code** (#1554). An engine with no stored choice runs its Work turns over its pinned ACP adapter; an explicit stored `cli` keeps the CLI path, and the per-CLI parsing stays (#1475 step 5 remains open). Turns that kept the CLI path before still do: photo input, the strict and peer profiles, cloud provider profiles and the owner's AI connections. A Work never waits for the first adapter install: it runs in the background, one at a time, and a failed install is retried no sooner than 30 minutes later. When the adapter is not installed yet or cannot be provided, ends its connection, reports another identity, or does not confirm its permission mode, all before any prompt is sent and before it asked for any call, that turn runs on the CLI path instead. Settings shows the CLI path when strict isolation is on. The turn record keeps the reason (`transport_fallback`), and the owner is told once per engine and reason. A failure after the prompt is never retried on the CLI path (C8). Settings › AI shows the transport in use. Cancellation, usage-limit and signed-out mapping and full Claude model ids are watched in live use after the switch.
