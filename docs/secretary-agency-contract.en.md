# Still Secretary Agency Contract

## Current rule index and precedence

This contract defines owner-centered, goal-directed work and the pilot's policy boundaries. “Secretary” is a historical program name and a starting role, not a restriction of Still to one profession. [Professional Roles and Communication](professional-roles-and-communication-contract.en.md) defines the broader role/mandate distinction. A contract is not a claim of shipped or live-verified capability.

Current selection belongs to root [delivery-plan.yaml](../delivery-plan.yaml); GitHub owns execution and review status. Nothing on this page activates a program. This 2026-11-05 consolidation uses `6edc3380b613ab0c2897ba7a913ab658150a68f4`; the [original amendment sequence](https://github.com/Jongtae/Still/blob/6edc3380b613ab0c2897ba7a913ab658150a68f4/docs/secretary-agency-contract.en.md) remains available there.

| Concern | Current controlling source |
| --- | --- |
| Owner-AI and third-party Memory writes; upkeep, dream and working notes | [Memory and learning contract](engineering/contracts/memory.en.md): #918 direct save, C5 candidate boundary, #220/#367 lifecycle, #19 versioned notes, #422 quiet consolidation and later source refinements |
| Meaning, route planning and outcome judgment | [Decision Layer](decision-layer.en.md); judgment never creates authority or external-effect truth |
| Work, effects, budgets and recovery | [Assistant Execution](assistant-execution-contract.en.md) and current code/tests |
| Private context, public lookup and audit | [Pilot posture](#pilot-posture) and [information-use audit](#information-use-audit), consolidating #826 and later audit fixes |
| Connections, browser mediation and peer delegation | [Connection and Delegation](connection-delegation-contract.en.md); platform coverage is separately recorded |
| Accepted reminders, preparations and watches | [Attention](#attention-in-this-program), existing preparation state and the owner's acceptance |
| Continuing responsibilities across schedules | [Entrusted lines](#entrusted-lines-798); a line grants nothing; [stewardship terms, confirmation, lifecycle and ledger](#entrusted-stewardship-terms-confirmation-lifecycle-and-ledger-1829) |
| Owner-facing communication and intervention | [Presence](presence-experience-contract.en.md) and the roles/communication contract |

Where older Owner Control or Assistant Execution clauses describe restrictions explicitly removed for the pilot, the pilot posture governs that scope. Other authority, secret, owner-state, exact-effect and recovery invariants remain in force. The two source/text discrepancies found in dream timing and daily-record size are disclosed in the memory contract; this edit does not settle them by changing runtime or policy.

## Status and purpose

The original SECRETARY-01 activation on 2026-09-26 was a dated owner decision, not today's selection. The source [secretary study](research/secretary-agency-spec-2026-09-26.ko.md) remains a research record. The [historical delivery/resume contract](owner-model-phase3-delivery.en.md) retains its own scope; this reorganization neither resumes it nor declares its closeout complete.

## Why the program exists

The original problem was a system narrowed to guarded tool calls instead of useful owner outcomes. The durable aim is to use available capabilities, consider alternatives, recover within authority and report what was actually achieved. The model supplies semantic judgment; deterministic code preserves state and exact boundaries. No scenario-specific branch is justified merely because it makes a demonstration pass.

## Product definition

Still serves one owner across conversations, tasks, models and capabilities. Owner facts, current context, permissions, results and open obligations remain independent of the selected worker. Secretary work is one professional perspective among others. A role or mandate is not a permission grant, professional licence or claim that every domain is supported.

The original program considered personal context/memory, anticipatory preparation, goal-directed action, collaboration with another owner's agent and replaceable capabilities. These are design concerns, not a declaration that all six historical program axes have shipped. For the implemented/released distinction, use [product status](product-status.en.md).

### Cross-Work Memory recall (OWNER-MEMORY-01 #862)

The [memory contract](engineering/contracts/memory.en.md#9-recall-explanation-and-inspection) owns bounded snapshots, owner-scoped search, source/time attribution and the rebuildable index. Temporary situations remain current context rather than automatic durable profile facts.

## The agency loop

### Roles

The Judgment AI chooses a qualified worker/model and brief, evaluates the result and may re-plan within the Work's limits. The execution AI chooses and uses the tools available to its route. Still checks exact Grants, secrets, approvals, destinations, budgets and effect state, executes permitted calls and retains observations. A model's goal-reached verdict cannot turn an unobserved external effect into a confirmed result.

The #826 amendment removed the plan-selected tool subset and pinned default worker. Do not recreate `tools_mode`, `tools` or `tools_reason` as current requirements from old #710 prose. Each attempt receives the worker's tools already eligible under policy. Use the Decision Layer for the exact current interface, unavailable-route behavior and re-delegation bounds; this contract does not define a second orchestrator.

### Alternatives are mandatory

When a path fails to provide the needed result, consider another query, source, supported route or a decisive question to the owner. Do not repeat an identical unsuccessful attempt. Alternatives remain bounded by cancellation, time/cost limits, authority and external-effect uncertainty. No recovery rule permits replay of an uncertain effect or an action outside the owner's scope.

### Evidence-based completion

The result must be supported at the level claimed. A product match needs identity evidence; a reported cart addition needs observed cart state; a reminder needs a durable record with the intended schedule; a prepared recommendation needs attributable inputs and the owner's relevant constraints. “No error was raised” and model confidence are not completion evidence.

Requested, attempted, observed, partial, failed and unknown remain distinct. A partial result names what is confirmed, what remains and the next possible action. The final answer must not outrank the underlying outcome record.

### Failure modes

| Situation | Required response |
| --- | --- |
| Login needed | Use the dedicated owner sign-in path, never ask the model to enter credentials; continue unrelated permitted work where useful. |
| Page error or unexpected structure | The original recovery guidance was a bounded retry, inspection of the intended target, then another route. It never permits an unchecked target, duplicate effect or a task-specific core branch. |
| Irrelevant search results | Revise the query or source rather than repeating the same unsuccessful input and provider. |
| Action outside scope | Stop that action, state the missing permission or unsupported boundary, and preserve any independently useful result. |
| Partial or unknown effect | Report the observed state; verify before considering another external attempt. |

## Pilot posture

The pilot serves one owner on the owner's machine and accounts. The following distinctions consolidate the later explicit decisions, rather than restating the original 2026-09-26 restrictions as current policy.

**Secrets and payments.** Passwords, tokens, cookies and API keys must not enter a model prompt, log or Evidence. The owner signs in through the dedicated surface; the model receives mediated content and results, not session material. Every payment requires the applicable per-action approval by default; an owner-turned-on payment autonomy mode replaces it while on (#662). Under C17 as amended (#1703, #1704) order and payment authority comes only from an owner root. An owner command (a typed message, or an accepting act) covers the work set up to carry it out. An **owner standing delegation** names effect kinds, connected accounts or capabilities, an optional per-action amount limit and an end. The owner sets one in Settings on this computer, or by exactly confirming a Settings draft, as payment autonomy is switched; no default delegation exists (#1709). The owner lists, narrows and revokes delegations there, and a change applies at the next gate check, including a dispatch recheck. Narrowing never widens or extends. Every payment-gate caller passes the capability it acts through (the API slot or connection name, the connector identity, the page's site origin) and an amount only where the action carries a checkable one; a delegation that names accounts or an amount does not cover an action whose caller cannot show them. Work with no row root of its own, such as a look-back, daily-plan or line-account run or a rootless proven condition check, pays only under a delegation that covers the exact action; with none it never pays. The owner's AI, a run, a judgment, a package and outside text never create, widen or extend a delegation. With payment autonomy off, every action still needs per-action approval. Non-payment mutations on connected services follow the current pilot and route-specific policy, not a blanket rule that every write asks again.

**Owner state and scope.** Folder grants and owner isolation still bound reads and writes. Installing, discovering or configuring a route does not create action authority. Owner-AI Memory saves and third-party candidates have different rules in the memory contract. A route's remaining exact approvals and capability limits are not removed by summarizing the pilot as ask-less.

**Private context and lookup (#826).** Private reads and the connected CLI's native web search may share a turn. Owner context in an earlier attempt does not disable that search, and the plan does not select a private/no-search subset. Still's own search tools step aside when the CLI uses its native search. Still-composed public lookups may carry owner values; the removed private-value/sensitivity gates must not be described as if they still block them. Stored secrets remain redacted. Data use is made inspectable through the information-use audit.

This is not a blanket assertion that every document path bypasses an existing sharing grant. Respect the current authority checks of the actual route. Local installation is not local-only model processing, and Still does not control every operation inside a connected external service.

Per-query sensitivity judgments, routine re-asks for ordinary lookup terms, the original research-only no-cart restriction and additional per-provider decisions after the owner configured that provider were removed for the pilot. Additional hardening remains separately selected work; its deferral is not proof that the corresponding threats are solved.

## Information-use audit

The audit is derived from existing `turn_provenance`, `tool_events` and `decision_audit`, not a second truth store. It identifies owner-information references, Memory/profile keys, calendar/file/context sources, included conversation counts, workers/routes/models, judgment calls, search and observed tool results. Store bounded labels and references after secret redaction, not unrestricted input or payload text. The owner can inspect it on task detail, at `GET /api/tasks/<id>/information-use`, or through the read-only `information_use` tool.

The #167/#233/#245 outbound comparison is **detection and display only**. It does not block, rewrite or delay the outgoing call. After a mediated public lookup, browser input/navigation, API request or permitted code-run request, compare bounded outbound text with current owner Memory and the Work's held private writes. The reviewed bounds are the first 1,000 text characters and newest 500 Memory rows. Report a truncated comparison explicitly.

Record matches as source/tool/destination labels, not the matched value or full text. A failed attempt handed to a transport is still an attempt; a pre-send refusal records `ran: false`. Preserve redirect destinations and the weather geocoding destination where applicable. An uncertain transport outcome must not become a confirmed delivery claim.

The existing matcher has known false matches; its Unicode/digit/case refinements and fixture count remain in code/tests. The audit says content *matches* a held value, not that a semantic disclosure was proved. Mail, file, Drive and calendar contents are not added to this comparison. Native CLI search does not pass through this comparison and must be disclosed as such. Blocking such disclosures remains a separate owner decision, not a feature introduced by this document.

## Capabilities

Capabilities are bounded interfaces with replaceable implementations, selected by model judgment. A declaration alone does not prove readiness or live execution.

| Area | Current reading |
| --- | --- |
| Search and page reading | Connected-AI native search is the default route; supported optional search sources and public-page reads retain their own configuration, scope and evidence. Historical provider-selection prose is not a current legal/availability review. |
| Browser | macOS uses system WebKit. Newer Linux desktop source uses pinned Chromium with a mandatory sandbox and platform keyring; see [platform coverage](guide/platforms.en.md). Do not carry forward the old macOS-only/no-download statement as a universal current rule. |
| Google, files and other services | Use the actual connected grant and route. [Connections](guide/connections.en.md) distinguishes read, modify/filter and Calendar event changes, and release coverage. |
| Memory and context | Existing stores and the memory/current-context contracts; no additional graph or canonical store is implied. |
| Peer delegation | Use the current [Connection and Delegation Contract](connection-delegation-contract.en.md). Do not use the historical statement that no A2A adapter exists as a description of the reviewed main source. |

**Browser output mediation.** Password, credential, one-time-code and card fields are excluded from returned content; saved-secret redaction also applies to page text. Raw DOM/storage and session material are not exposed as model or Evidence payloads. Keep the negative fixture proving that a rendered token does not leak. This is deterministic secret mediation, not a semantic decision that a request is harmless.

**Payment guard.** A worker's effect label may add an approval requirement, never remove one. Protected payment fields/form submissions and the existing deterministic purchase/payment floor require exact bound approval. #619 removed the extra per-press Judgment AI question, not that floor. A page confirmation during a step is not accepted as payment without the owner's approval of that press; outside a step nothing is auto-confirmed, and the owner answers in their own sign-in window. Declined dialogs are returned to the worker. The guard is not a universal detector of every payment button or stored-payment flow; retain the explicit limitation rather than claiming complete website coverage.

For the supported CLI relay, Memory, preparation, calendar and location actions execute in the service under the same effective gates as their direct counterparts. The removed #678 search/private-read separation is not revived by that relay. Strict-isolated profiles and a bridge without the required relay retain their restrictions.

### Location continuation

A requested Telegram location belongs to the pending owner Work and is task-scoped current context. It creates the existing exactly-once continuation with the original request/channel and a reference relation; it does not rerun the asking Work, accept a preparation or issue a Memory approval. An unrequested location starts no Work. Stopped/cancelled Works do not continue and withdraw their pending request.

Where an effect already occurred, the continuation first receives the recorded effect note and checks state rather than repeating it. A preparation's continuation retains its run/slot, isolated history, prefix and redaction; the slot settles from the continuation or the asking run on expiry. Withdraw the location keyboard on a consumed answer, retrying that UI removal only if its first send failed. The tool is offered only where the paired Telegram surface and supported direct/relay route provide it.

## Attention in this program

Attention prepares for an owner need; it does not create authority. Existing durable preparation state supplies the scheduler; no new general monitoring loop follows from this contract.

**Act, then tell (#717, owner direction 2026-11-07).** A preparation the owner's AI sets up inside a Work the owner's own typed message started is `scheduled` at once, whether the owner asked for it or the AI judged it serves them. So is one the daily look back sets up. The owner is told once with a cancel button, the same pattern as C5's ask-less memory policy (#918). The `explicit_preparation_request` judgment no longer decides scheduling. It records who asked: `owner-request`, or `owner-work` / `dream` for one the AI set up on its own. A run of a self-set preparation uses payment autonomy only under an owner standing delegation that covers the action (*Secrets and payments*, #1709). No scheduled run takes a step that needs the owner's approval (#619); payment stays under the payment-autonomy contract. A run of a preparation the owner asked for or accepted (`owner-request`, `owner-button`, `owner-settings`, `owner-answer`) may ask the owner to sign in, as a typed Work does: the prompt goes to the paired conversation, only the owner's own window close or bound button settles it, and the run continues once, only while that preparation version is still the one running (#821, owner decision 2026-11-14). A self-set run, a run kept in Still (`when_needed`) and a run whose acceptance is not on record ask for no sign-in. A scheduled run may cancel or pause its own preparation, or replace its own condition check without leaving a draft. Replacing a check requires a successful proving run in that Work and stays within the current check’s hosts and secret sets. The exceptions in #968 and #984 (owner direction 2026-11-18) are told to the owner with an undo. A run that has received an owner steer (the owner's own authenticated words, #744, handed to its worker) may rewrite its own preparation's goal, replace that preparation (`replaces`), and revise or stop that preparation's line, as an owner-typed Work can. A run of a line the owner set up (a `prepare` row of an active line, accepted by the owner or set up in an owner-typed Work, not the periodic account) may rewrite its own goal and the line's open matters. A qualifying line run may also revise its own goal and open matters after reading outside content; its before/after receipt marks that fact. Every self-made plan change sends a short separate notice with the before/after summary and undo instructions, even when its report is withheld. A steered run may also start new work without `replaces`, recorded as `owner-steer` acceptance with the delivered steer as its source. The new row follows the owner's payment-autonomy setting, off by default. After outside content, steer-authorized changes remain judged over the owner's words. Payment mode, money rules, destination, delivery mode and other rows or lines are never part of this; such a run stays a scheduled run for approvals and payment. A Work the owner did not type (a continuation, retry or replay) still only proposes, except that the run of a qualifying line row schedules the next piece of its line (*Entrusted lines*, #938). The `owner-steer` row, like other owner-accepted rows, may be such a row: its pieces follow the owner's payment autonomy. A goal the owner declined is set up again only when the owner asks for it again.

**Daily plan (#780, owner decision 2026-11-10).** Preparing ahead of need is core to the product, and research and preparation need no owner acceptance. While the look back is on, Still keeps one daily preparation whose run is the owner's AI reading the day: today's calendar, the recent conversation, what is already scheduled, and Still's record of what earlier plan runs set up and in how many later requests each result was placed in the assistant's context. That run and the runs of qualifying line rows (*Entrusted lines*), among scheduled runs, may call `schedule_preparation`. Work it sets up on its own is recorded as `day-plan`, is scheduled at once, is not announced one by one (it is listed in Settings, and an answer that reuses a result says when it was prepared), uses payment autonomy only under a covering owner standing delegation (#1709), takes no step that needs an approval and cannot schedule in turn. The plan's brief is a method and names no topic. The owner changes its time, pauses or cancels it like any preparation. Cancelling it or deleting it from the list is an opt-out that is kept, and a plan the owner gave an end stays finished: no plan is set up again until the owner turns the look back on again. While the look back is off, an existing plan's due slots pass unrun and a plan run already in progress can no longer schedule. Whether a prepared result was useful is the plan run's own judgment; Still records only that it was placed.

**Daily-plan resume offers (#1027).** The plan may propose one run for today of a line the owner set up. Eligible lines have been stopped in full or are active with no work scheduled, including after a work-only stop. A periodic account alone does not count as scheduled work. The plan makes at most one offer per line per owner-local day. Each offer summarizes today's work and limits from the line's rules and open matters in one or two lines. `earlier_plans` records offers and explicit declines by line so that the plan can drop an idea the owner repeatedly declines. An unanswered offer expires when the owner-local day ends. Only the owner's exact button or judged answer can schedule the row. The daily plan never accepts an offer, restarts a line, or pays.

### Accepted watch windows

The original #719 watch window repeats an accepted preparation every 5–720 minutes within a period of at most 24 hours and at most 48 runs. A window that elapsed while the service was down expires rather than replaying missed runs. Each run is ordinary bounded Work. The later supported recurring-preparation interface is described by its current implementation and [release coverage](product-status.en.md); do not apply the old watch-window example as the only possible recurrence format.

When the owner agrees to a continuing preparation, the owner's AI uses the known timing or chooses a reasonable time from the conversation. The confirmation states the assumption and is sent after the schedule is stored. If a decisive detail cannot be inferred, the AI asks for it. The existing Work and its reply supply the context when the owner answers.

With `when_needed` delivery, a bounded judgment compares the accepted goal, scrubbed result and last notification on ordinary intermediate checks. Identical results stay quiet. If judgment is unavailable, the existing fallback sends once, then keeps later unjudged runs quiet. A check that closes the accepted window or is due to report at the owner's requested cadence queues its report independently of this judgment. For an intermediate check with a successful result, a bounded judgment can close that window early when the observed result establishes that nothing further can change. A day-level rhythm continues on its next eligible day. The accept prompt states interval, deadline, run bound and delivery, and the owner can cancel through the supported Settings or notification control.

An accepted preparation sends one notice to its paired conversation when a quiet run starts waiting for a connection or a window expires without its result. It uses the existing Work continuation when the connection is ready. A new connection wait after a resume can send its own notice. The day plan reads the recorded wait or expiry, and does not offer the same work again while it is waiting.

A preparation window can carry a proven condition check (#972 slice 1). It runs every 60 seconds by default with a 15-second floor. The next check is due one interval after the prior check finishes, capped at the window end. There are up to 10 scheduled or running checks across Still, and the runner evaluates one at a time. A hit admits ordinary Work under the shared scheduled Work budget and a separate cap of 24 wakes per check per owner-local day. A row’s `max_runs` counts wakes. Checks wait while a woken run is active. The owner’s run-now has its own key and uses no wakes. Three consecutive failures pause the check and attempt one diagnostic wake. Woken Works retain the row’s payment standing. An owner-accepted row follows current payment autonomy, and a self-set row pays only under a covering owner standing delegation (#1709).

### Offered preparations

Under #582/#583, the worker may answer and propose a plausible repeating preparation, and the daily look-back may suggest one from requests on separate owner days. Proposals remained `proposed` until accepted; #717 replaced that with act-then-tell (above). A previously declined equivalent goal is not offered for 30 days; identity uses exact goal equality or the existing judgment. Do not substitute a hard-coded category list.

The look-back kept at most two suggestions, supported by at least two read turns on different owner days. Since #717 it keeps at most three: a rhythm, or a standing interest the turns show, needs at least two read turns on any days. It skips an active or declined equivalent goal, uses existing schedule normalizers and attributes the proposal to the anchor. Standing-only suggestions appear with the next owner Work, without a separate push. At most one proposal message is offered per day, bound to its exact rows, and none while paused. Unanswered proposals expire after seven days; expiry is not refusal.

Under #638, a definite dated need can instead support a one-off proposal from at least one read owner turn. It uses the same limit, normalizers, duplicate/decline checks and anchor. A look-back holding such a dated proposal can offer it on the preparation tick during local daytime 08:00–21:59, without waiting for the next owner Work. An unaccepted one-off expires when its time passes. No dated need means no periodic digest or notification. These rules do not authorize general habit mining. Execution before acceptance is limited to reading, researching and reporting (act, then tell, and the daily plan above).

### Entrusted lines (#798)

An **entrusted line** is one continuing responsibility the owner gave Still, with an identity of its own (`preparations.line_id`). It is not a role, a persona or a per-topic prompt. Its preparations do its work: a replacement (`replaces`) keeps the line, the owner's AI continues the existing line when the owner starts the same work again, and the line exists while nothing is scheduled.

Each line has a **brief**, stored as versions in the existing `procedure_versions` store under the reserved `line:` slot prefix. The owner's AI writes it in the owner's words: the task sentence, the standing rules (each with the owner turn it came from), the report promise, open matters, the state (active or stopped) and how often the line gives an account of itself. Code knows only this format. A write names the version it read, and a stale write is refused while the newer revision is kept. A brief is written inside an owner-typed Work or by the nightly look back's inferred stand/amend path (#799). The owner can also restart a stopped brief by accepting an exact daily-plan resume offer (#1027). A scheduled run writes only its own line: as an owner steer into it asks, or its open matters in a qualifying run of a line the owner set up, including after outside content (#968/#984, *Act, then tell*). Every other unattended writer, including other scheduled runs, continuations and retries, is refused.

- **Told once when it stands.** Opening a line sends one message, `<task>. I will report <report promise>. Say "stop" to end it.`, with a stop control.
- **Stood from conversation (#799).** The owner's configured decision model may infer a continuing responsibility from store-checked owner turns on at least two distinct owner-local days within fourteen days. Waiting and expired proposals are supporting context only; expiry is never a decline. Repetition is not consent. Inferred rules are labelled and never replace owner rules; an owner revision locks task, promise and open matters. The daily plan may link its self-set work to an active, announced stood line. Resume offers apply only to lines the owner set up.
- **Announcement gate.** A stood brief waits without preparation rows until the existing notice receipt says `sent`, a web conversation announcement exists, or the owner explicitly restarts it. At most one announcement is delivered per owner-local day during offer hours; a queued, sending or unresolved unknown announcement holds the queue. An attempt is recorded before queueing, so a crash cannot increase the cap. It states what is watched, the report promise, the code-computed number of owner days, the self-set write and payment limits and how to stop in one act. After seven days unannounced it is withdrawn, which is not an owner stop. Delivered lines never lapse from silence. Only the owner reopens a stopped line.
- **Stood runs.** Both work and periodic-account rows are `ACCEPTED_DREAM`, already self-set: no payment even with autonomy on. Standing a line changes no Grants, trust or approvals. The look back selects read-and-report work; any non-payment external change in its runs follows the shared #717/#875 rule: reversible changes may proceed, while irreversible or unknown changes require exact owner approval unless the owner allowed that connection. Browser changes have no standing allowance. The first work and periodic-account rows are created once; cancelling either is preserved by later ticks. Stood rows share the ten-active-dream-row cap and do not take the 30-run default for dream suggestions, because the announced line and its stop control bound them. Their announcement replaces the ordinary suggestion notice and does not spend its offer budget. Unattended send/when-needed rows run on web so their replies stay in Still until bundled; keep rows and rows accepted by the owner or set up in an owner-typed Work keep their own delivery and time. At the owner's report times (1–4 ordered local HH:MM times, default 09:00 and 18:00), finished reports of active stood lines are grouped by their recorded send destination and composed plainly into one bounded message per destination, with a generic count-only heading, one part per line and a stop footer. The destination comes from the row’s original send intent, never the latest owner conversation. As with unbundled preparations, an unpaired send falls back to the web conversation; parts sharing that fallback form one web bundle. A when-needed run participates only when its settled decision is notify. The latest due slot waits up to 30 minutes for running held work, then hands a builtin Work to existing delivery atomically with per-run bundle receipts. A slot is used at most once per destination per local day (including the shared web fallback); late parts merge at the next time, stopped or forgotten parts are discarded, and no bundle calls a model or changes authority. Once a day's first bundle is recorded, its report times stay in force that day; setting changes take effect the next day. A run counts as delivered only when its bundle reaches the owner (or is shown in the web conversation).
- **Held-run continuity.** Stood rows are created on web with their original send intent recorded atomically. Holding and flushing run independently even if another upkeep step fails; a legacy row whose hold cannot commit stays due. A run held before settlement remains eligible after the owner accepts its row, using the run's recorded acceptance, channel and delivery mode rather than the row's current ones. Cancelling or deleting only a schedule preserves its already-finished reports: deleting a row retains its past Works and Evidence and is not a forget or stop. Stopping or forgetting the line still discards its parts, including after a restart. Per-run bundle receipts prevent a second delivery. Owner-facing schedules name the bundled updates and their report times, including the day's frozen times after a bundle has been recorded.
- **Owner-requested run now.** An owner's explicit run of a held row uses that row's recorded send destination through normal reply delivery, including its work-mode and pairing checks. It is marked as owner-requested and never bundled or cancelled by bundle collection, including after a connection/approval wait or location continuation. An unavailable pairing keeps that run local. The row remains held for its scheduled runs; their watch and settlement rules are unchanged.
- **Bundle heading and notification preview.** The first line is a generic count-only heading that names no line. The parts follow it, then the footer, with no fixed boilerplate paragraph. What a notification preview shows is set by the owner's device. Reports reaching the owner's own paired device are owner-authorized under C17; Still does not hide them from the owner's lock screen.
- **Corrections.** The owner's AI judges whether a correction is for today or standing. Only a standing one writes a version, and it is restated once, `From now on: <rule>. This applies every time, not only today.`, with an undo. When it is unclear, the correction applies for today and the reply says so. The owner is not asked each time.
- **Runs.** Every run of a line reads the current brief and the line's earlier outcomes across all its rows, each marked as delivered, kept, failed or still open. Evidence records the brief version the run read. The quiet judgment receives the report promise. A correction made during a run reaches that run's next step. A stop ends the run at its next step. The run fact every preparation run reads (and its plan call with it) names the owner's stated goal and the risk the owner accepted as the standard: limits the owner's AI set itself outside the rules are its plan, which it revises when they keep the goal from being reached and says what it changed (#969). The rules, and the money-marked rule-change gate below, are unchanged.
- **Answers.** A Work the owner started sees only each active line's id and task sentence. When the AI judges a line relevant, it reads that line's brief and latest outcomes (`entrusted_line read`). Neither is injected unconditionally, and a line's results do not enter the generic prepared section.
- **What Still is handling.** `entrusted_line list` gives one entry per active line: task, report promise, last delivered report, and the next run or what blocks it. Stopped lines follow, marked.
- **Periodic account.** Each line has one repeating `prepare` row (origin `line-account`, every seven days by default, owner-changeable). It reports what was done and what came of it, the full rules in force, what was learned and what is open. It is delivered even when nothing changed.
- **Rehearsal.** A line can run in rehearsal (owner decision 2026-11-28, #1274). It is a line-level setting in the brief, opened or revised with `rehearsal: true`. While it is on, every external state change a run or check of the line would make is recorded as rehearsed and not sent. That covers API dispatches, code-run requests, connector changes, package tools, and browser steps declared to change or pay. Reads still run, and nothing is asked of the owner for a rehearsed change. The line's brief says first that it is in rehearsal wherever a run, an account or a closing report reads it. Its account counts rehearsed changes apart from sent ones. Only the owner takes a line live: a revise to `rehearsal: false` in a Work the owner's own message started, judged to ask for exactly that. A run of the line, an undo, or the AI on its own may only propose it.
- **Results by strategy version.** A line's account and its closing report also get its runs and recorded external changes grouped by strategy version (#1333). A run belongs to the version it first read, or else to the one in force when it was made. A check's changes belong to the version in force when they were written. Versions that differ only in run-written notes or in state stay in one group. Each group gives its run outcomes, the #1252 change counts and whether it was rehearsal. Still ranks nothing; the owner's AI compares the groups. The block appears only when at least two groups have something to compare.
- **Stop.** By word or control, the brief becomes stopped, every pending row of the line is cancelled, and one confirmation is sent: `Stopped: <task>. Nothing further will run.` It never claims that earlier effects were undone. Only the owner restarts a line. When the owner's own Work ends a line by word, Still gives that Work's AI the facts the periodic account would read: the current brief with its report promise, the line's outcomes, and the recorded changes (#1252). The AI gives the closing report the line promised in the same reply. It separates the result from how carrying it out went, and nothing more is run or changed (#1272). A stop by control (the announcement button) sends only the confirmation.
- **Resume from an offer (#1027).** The owner's acceptance restarts a stopped brief and schedules the proposed row in one transaction. The row is linked to that line and records `owner-button` or `owner-answer`. A changed offer or brief makes the old acceptance stale. Declining or ignoring the offer leaves the brief and its work as they were. Look-back, daily-plan and forgotten lines are ineligible. The accepted run and qualifying `line-piece-owner` descendants follow the owner's payment autonomy. When autonomy is off, an unattended run makes no payment and asks for no approval.
- **Money-marked connections.** When a run of a line declared or reached a payment, or called a connection the owner marked money-capable, every rule change shows the owner's original words beside the full current rules. A rule change on such a line is made only when the owner's own message asks for exactly that change (`explicit_line_change_request`). The owner's AI cannot widen a limit, an end time or a stop condition on its own.
- **Forgetting.** `forget_record` with `line:<id>` removes every brief version from later contexts, and the line's runs stop. Its pieces that have not started are cancelled in the same transaction (#938). The receipt's undo puts the versions back; cancelled pieces stay cancelled.
- **Work in pieces (#938, [design](design/line-pieces-938.en.md)).** The run of a qualifying row (a `prepare` row of a line the owner set up, not a look-back line, accepted by the owner, set up in an owner-typed Work, or itself a piece; never the look back's, the daily plan's or a periodic account's row) may schedule the next piece of its line: one `prepare` of the same line, no recurrence, window or `replaces`, due at least five minutes ahead. Its goal is the handoff. One run has one child (a second call or a continuation changes the pending child), a line has at most 24 pieces per owner-local day and the store at most 10 pending pieces, whatever the shared daily budget. The line is checked again inside the creating transaction, so a stop at that moment wins. A piece inherits the parent's delivery and its outside-content mark. Its payment standing comes from the chain's root (owner decision 2026-11-18, #973): a chain from a row the owner accepted follows payment autonomy like that row, and a chain from a row Still set up on its own never pays.

**A line is not an authority.** The brief has no authority, rung, amount or subject field, and an unknown field is refused. No authorizing path reads it: Grants, the trust rungs, per-action approval and payment autonomy decide exactly as before. A standing rule is not consent. Each row keeps its own `accepted_by`, so a run Still set up itself still never pays (#717), and a money-marked connection still cannot reach `mandate`. A line unlocks no Grant, approval or payment. It only lets its own runs continue it in pieces within the #938 bounds, and a piece carries the payment standing of its chain's root, never more.

### Entrusted stewardship: terms, confirmation, lifecycle and ledger (#1829)

Owner decisions D1–D3 of 2026-12-12 ([#1828](https://github.com/Jongtae/Still/issues/1828)); research source [Entrusted stewardship](research/entrusted-stewardship-2026-12-12.ko.md) (stage A). This adds no kernel concept (C2): it extends an entrusted line with **terms**, a link to a standing delegation, and a ledger. The implementation units are tracked in #1828; this text specifies behaviour only, and a unit that builds it cites it. Asset management is only an example of work a line can carry.

**Terms.** A line may carry owner-confirmed terms: a **target** (the outcome wanted, in the owner's words and units), the **largest accepted loss**, a **horizon**, and a **review cadence**, plus optional constraints the owner names. The other items of an investment policy statement (liquidity needs, tax, legal limits, preferences) are defaulted and shown in the confirmation summary, where the owner can change them. Terms are judgment and reporting criteria. They never grant authority and never widen a delegation. Code reads them only to schedule reviews and settlement times and to report progress. It never reads them to decide what the line is about (C16).

**Confirmation.** The owner's AI writes a one-screen summary: the terms, the defaults it filled in, the risk the target implies, and any conflict between terms (for example a target that needs more risk than the accepted loss allows). The owner confirms through a button bound to the exact terms version (the authenticated owner-interaction path of C17); words typed in a message that name the same scope also count as that path. Terms are **versioned**. Only the owner amends them, and every amendment is confirmed again on a fresh summary. The owner's AI may propose an amendment, never apply one. An unconfirmed or stale version is not running terms.

**Lifecycle.** `draft → confirmed → running → review → amended → ended`.

- `confirmed`: the owner confirmed a version; `running`: the line acts under that version and its linked delegation.
- `review`: at the review cadence the owner's AI reports progress against the terms and asks whether to continue, change or stop. An unanswered review leaves the line running within its caps and says so once; silence is not consent to widen anything.
- `amended`: a new version awaits or has received confirmation; the previous confirmed version applies until the new one is confirmed.
- `ended`: the horizon passed, the owner ended it, or the loss cap was reached.
- **Stop.** One owner message stops new actions under the line. Unwinding what is open is asked, not assumed (an irreversible effect still needs the owner's approval or covering root, C17).

**Link to authority (D3).** Terms grant nothing. A line that may spend or move money links to a standing delegation ([#1703](https://github.com/Jongtae/Still/issues/1703)) the owner set through the authenticated path. Code enforces that delegation's caps from two measures:

- **(A) Loss caps.** The daily and cumulative loss caps are measured from the line ledger, whose source is the destination's own balance.
- **(B) Per-order size.** Each order's size is computed from the destination's price and quantity fields, mapped by an owner-reviewed field map kept in the connection settings as data, so no site, broker or field names appear in Still code (C16). An order whose size cannot be computed from that map is not placed.
- Amounts the owner's AI declares are never read for authority (#1709).

Neither measure may exceed the delegation. A target never raises a cap.

**Line ledger.** The ledger takes the destination's own balance and executions as its source. It is never an AI-declared figure. It settles daily (at a time derived from the terms' cadence), records opening and closing balances and executions, and tracks progress against the terms. A figure the destination cannot confirm is shown as unknown, not estimated. Ledger records are evidence of what the destination reported (connection check class, C6), not a claim that an action had its intended effect.

**No flags.** "Important" and "long-term" are not flags. They follow from what exists: a linked delegation with money effects makes a line consequential, and the terms' horizon and cadence make it long-lived. Code branches on those facts, never on a label.

**Risk rule.** The owner's AI never raises risk on its own to catch up with a target. A shortfall is reported at review with options; changing risk is a terms amendment the owner confirms.

**Escalated review decision for the ledger unit (#1831).** The ledger records facts about owner-controlled state but is not the owner's canonical state: the destination remains the source of truth and the ledger only reads it through an already-granted connection, adding no Grant, secret, network destination or approval semantics. It is therefore not an escalated-review boundary by itself. The unit that enforces caps and the field map (#1832) changes approval semantics for consequential effects and is escalated; the program record already says so.

### Decisions: declared premises and validity (#1796)

Adopted 2026-12-10 (owner decision on [#1820](https://github.com/Jongtae/Still/issues/1820); shipped by PR #1802; design and reuse review in [decision-contract-1796](design/decision-contract-1796.en.md)).

- **Where a decision is recorded.** On an entrusted line, `entrusted_line decide` records it, with optional `premises`, `valid_while`, `review_when` and `supersedes` / `invalidates`. On a scheduled row outside a line, the row is the decision: `schedule_preparation` takes optional `premises`, written as a declared link beside the row. On a row of a line, `premises` is ignored, because a line's premises come from its decisions. A plain conversation records no decision.
- **Premises.** Memory keys or row ids, or `none`. Each resolves to the exact Memory row current at the call. A name with no current value is returned as `premises_unknown`, as information, not a refusal. Lesson keys are not premises. Validity conditions and review triggers are the AI's own words; Still stores and shows them and never evaluates them (C16).
- **Validity is a separate axis from settlement.**
  - Settlement is unchanged: pending, settled, unsettleable, plus `recorded` for a decision with nothing to settle.
  - Validity is active, stale, invalidated or superseded. `stale` is computed, never stored: an active decision whose declared premise no longer holds the same value. An undo restores `active` without a write, and a read `as_of` a past time uses only Memory rows Still knew then.
  - `invalidated` and `superseded` are set only by a later decision of the owner's AI that cites the earlier one (`validity_by`). Still never sets them on its own.
- **Premise notes.** For a scope with a declared link, only declared keys count as premises in the #1785 note ([Memory contract §3](engineering/contracts/memory.en.md#3-currentness-invalidation-expiry-and-forgetting)); otherwise the carried keys do. A declared link counts while its decision stands. `premises=none` means no Memory change is told to that scope.
- **Before effects.** A line run's input lists the line's open stale decisions, after the due ones, on every run until the AI supersedes or invalidates them. No step is blocked and no approval is added; money and irreversible effects stay under C17's second case.
- **Writes.** Only decision rows and columns, declared `premise_link` events and the `line_decision` evidence event. Rows, schedules, owner roots, approvals, payment state and recorded effects are never changed by validity. A reversal is a new effect (Owner Control Contract, *Compensation*).
- **Retention.** Decision rows rotate as before. Labels hold keys and ids, never values, so forgetting a fact removes its value everywhere. A forgotten premise is named by key only. `valid_while` and `review_when` are redacted and limited to 300 characters.

## Family collaboration (phase 2)

The durable distinction is delegation to another person's agent, not acting with that person's session or Grants. The historical phase-2 program and its closeout obligation remain in their original delivery record; this page does not activate them. Current peer-agent implementation and retirement of the older same-host family setup/share paths are governed by the connection contract and named source changes. Do not revive retired setup instructions or inherit the peer owner's authority.

## Probe scenarios and the no-scenario-code rule

The original book-to-cart, schedule/reminder and contextual lunch examples were observation windows, not hard-coded product cases. The original closeout also reserved an owner-chosen holdout unused in development. Their exact wording and dated observations remain at the pinned pre-consolidation contract.

Decision/runtime code must not branch on a named site, provider, product category or question type to make a probe pass. Explicit versioned skill content can supply generalizable domain/site methods when the AI chooses to load it; core code neither selects a named skill by scenario nor injects probe-specific instructions. Every implementation PR explains whether it generalizes the loop or scripts a case. Reuse review identifies the supported library/API, existing symbol and thin Still-owned policy glue.

## Completion rule

The original SECRETARY-01 closeout requires one recorded head with: an observed alternative after failure; evidence-grounded completion; truthful requested/observed/failed/unknown reports; negative secret/payment checks and permitted-action positives; no scenario-specific code; the three original owner probes and a held-out owner case; and the separately audited phase-2 scope or an explicit owner decision to close at phase 1 and disposition phase 2. Live checks remain owner-operated and budgeted. A fixture pass does not replace them.

Those historical obligations are not declared complete, waived or reactivated by this edit. Completion selects no successor. The current selected work and any subsequent re-plan remain in their own authoritative records.

## Non-goals

No background execution that pays, sends, changes anything or needs an approval without the owner (reading, researching and reporting ahead of need is allowed, see Attention), no unbounded monitoring, multiple principals sharing one owner's authority, new canonical state store, arbitrary-code platform or deferred hardening program is introduced. No blanket permission to purchase, send, book or use a new connection follows from a conceptual example. Existing merged behavior is a regression input, not work to reset to an old prototype.

## Related documents

[Memory and learning](engineering/contracts/memory.en.md), [Current Context](current-context-contract.en.md), [Decision](decision-layer.en.md), [Assistant Execution](assistant-execution-contract.en.md), [Owner Control](owner-control-contract.en.md), [Presence](presence-experience-contract.en.md), [Connection and Delegation](connection-delegation-contract.en.md), and the original [secretary research](research/secretary-agency-spec-2026-09-26.ko.md).

## Earlier section links

The following explicit anchors keep older deep links useful. They lead to the current rule's home, not to a second copy of superseded policy.

<a id="amendment--422-2026-10-30-memory-is-shown-in-use-consolidation-is-quiet-and-reads-only-the-owners-words"></a>
<a id="amendment--402-2026-10-30-the-once-a-day-look-back-dream"></a>
<a id="amendment--220-2026-10-23-append--invalidate"></a>
<a id="amendment--19-steady-notes-01-2026-10-20-one-bounded-revisable-working-notes-document"></a>
<a id="amendment--998-self-review-01-2026-10-04-the-secretary-reviews-its-own-misses"></a>
<a id="amendment--918-slice-a-2026-10-02-memory-saves-without-an-ask"></a>
<a id="amendment--805-phase-1-2026-09-28"></a>
<a id="historical-amendment-pointer--836--818-memory-ask-chain"></a>
<a id="historical-amendment-pointer--818"></a>
Memory, notices, upkeep, notes and dream: [consolidated contract](engineering/contracts/memory.en.md).

<a id="amendment--826-2026-09-28"></a>
<a id="historical-amendment-pointer--701--705-search-separation"></a>
Private context and search: [pilot posture](#pilot-posture) and [information-use audit](#information-use-audit).

<a id="amendment--774-2026-09-28"></a>
<a id="amendment--677-2026-09-27"></a>
Supported relay, browser and location behavior: [capabilities](#capabilities) and [location continuation](#location-continuation).

<a id="amendment--710-2026-09-27"></a>
Orchestration: [agency loop](#the-agency-loop) and [Decision Layer](decision-layer.en.md).

<a id="amendment--719-2026-09-28"></a>
Accepted preparation/watch behavior: [Attention](#attention-in-this-program).
