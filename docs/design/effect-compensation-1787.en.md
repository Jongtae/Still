# Effect compensation: sagas mapped onto Still's effect records and owner roots (#1787)

Status: design for issue [#1787](https://github.com/Jongtae/Still/issues/1787). Design only: no `src/` change, no
`delivery-plan.yaml` change, no goal activation. The implementation issue this note asks for changes
consequential-action approval semantics, so it needs the escalated (Codex) review of its exact final head
(Development Constitution, *Escalated review*).

All file:line references were checked on `origin/main` at `7808e5d1`; later `main` commits up to this PR changed no cited source file.

## Problem

An effect can happen and then lose its reason. A booking is made for "Tokyo, 3 days" and the destination changes
to Osaka; a limit order is placed and the signal behind it is withdrawn. #1785 makes the owner's AI learn that a
premise changed. It deliberately does not touch effects already observed. This note defines what Still records and
enforces when the owner's AI then decides to change or cancel such an effect.

Today nothing covers it:

- No code issues, records or links a cancel, refund, void or reversal of an external effect. The only cancels in
  `src/` are internal (`cancel_preparation`, `quickstart_service.py:2201`; `cancel_outbound` releases a reservation
  before send, `api_requests.py:1703`, `:1736`).
- `owner_roots.EFFECT_KINDS` (`owner_roots.py:25`) has no change or cancel kind, and no root field speaks of a change
  or cancel scope. A cancel sent through the browser or an API slot today is judged as one more `browser` or
  `api_request` effect, with no link to what it reverses.
- The owner-control contract already states the boundary: "Already completed remote effects cannot be cancelled
  retroactively", and an outbound request, a provider acknowledgement and independent verification are different
  evidence classes (`docs/owner-control-contract.en.md:43`). A cancel during an external call must "mark unresolved
  outcome, reconcile; do not auto-retry a possible side effect" (`:81`).

## Today's effect states

These are the records the design builds on.

**API dispatch** (`tool_events`, `tool='api_dispatch'`, `job_id` = request-chain root Work):

- Claim before send: `_effect_guard` (`api_requests.py:1169`) runs `effect_mutation_refusal` and inserts a
  `dispatching` row (`:1230-1231`) whose evidence names the slot, method, effect, host, `input_digest`, revision,
  `work_id`, `call_ref` and `request_ref` (`:1225-1229`), before the transport is called.
- Never handed to the transport: the row is deleted (`_release_effect`, `:1233-1241`).
- Settled: `_settle_effect` (`:1243-1255`) moves only a row still `dispatching` to `observed` (ordinary response) or
  `rejected` (`REFUSED_STATUSES`, `:828`). A 202 or a subject mismatch keeps the row `dispatching` with
  `state='outcome-unknown'` (`:1874-1876`).
- Unknown: a lost response holds the claim; writes are single-attempt. Recovery does not sweep `api_dispatch`; a left
  `dispatching` row stays a pending claim (recovery matrix R2 and U3, `docs/recovery-matrix.en.md:98`, `:128`).
- Reconciliation: only a Work-issued status read settles it. `_reconcile_dispatch` (`:1276-1357`) needs fresh,
  complete provenance, matches the `request_ref` or the stored request digest, and writes `observed` with a
  `resolution` (`applied` / `not-applied`).
- Idempotency: `_effect_identities` (`:1110-1137`) digests slot, method, URL and body under the request-chain root and
  sends it as the `Idempotency-Key`; `_attempt_key` (`:1093-1108`) adds an attempt suffix only after a not-applied
  receipt with a read digest (#1203).
- Replay and unknown holds: `effect_mutation_refusal` (`agent_runtime.py:3281`) returns `effect_unknown` for an
  unsettled or unknown target and `effect_replayed` for a second send of the same input or logical action, unless the
  earlier receipt was reconciled not-applied (`:3313-3322`).

**Payment gate** (`payment_authority.py:107-182`, forwarded from `quickstart_service.py:5572-5574`):

- Finds the owner root the action is checked against (`_payment_root`, `:77-105`): a standing row's root; for a
  stopped row `root_ended` (#1752, `:95-98`); for other preparations the first covering standing delegation; an
  owner-typed Work keeps the owner's own standing (returns None).
- Refuses outside the root's effect kind, capability or amount (`owner_roots.refusal`, `owner_roots.py:174-190`,
  failing closed when the amount cannot be shown).
- Rechecks the ticket's revision, digest, scope and root at dispatch (`:140-143`); refuses a same-root duplicate within
  15 minutes (`owner_roots.duplicate`, `:342`; `payment_authority.py:165-168`), and holds a browser step while any
  effect target is unknown (`:170-173`).
- Writes a `payment_autonomy` receipt with `status='authorized'`, `effect='none'` (`:178-180`). It records
  authorization, never success.

**Owner roots** (`owner_roots.py`): `command` or `standing` (`:21`); scope columns `effects`, `capabilities`,
`amount_limit`, `ends_at`, `revoked_at`, `replaces` (`:31-34`); a root stands while not revoked and not past its end
(`stands`, `:168-171`); narrowing only shrinks scope and revokes the old root (`narrower_scope`, `narrow_standing`,
`:294-316`).

**Work status** (`work_status.py`): `effect_state_of` (`:121-123`) orders `unknown` > `withheld` > `applied` >
`none`; `derive_status` (`:139`) never returns `succeeded` unless that floor is `none` or `applied`.

**Rehearsal**: a line in rehearsal (`entrusted_lines.py:143-146`) refuses external changes before any approval
(`EFFECT_REHEARSAL`, `agent_runtime.py:3254-3275`; `api_requests.py:1207-1209`). A rehearsed step never reaches the
payment gate and writes no receipt.

**Closest internal undo**: `retract_memory` (`quickstart_store.py:2182`) is bound to the row id and the content digest
the owner saw, restores the superseded predecessor and records the retraction in the same transaction. It undoes
owner state Still owns; it is the pattern for *linking*, not for external effects.

## Existing Solutions Review

Outside first.

| Candidate | What it says | Fit |
|---|---|---|
| Garcia-Molina & Salem, *Sagas*, SIGMOD 1987 | A saga is T1..Tn with compensating C1..Cn-1. A compensation "undoes, from a semantic point of view, any of the actions performed by Ti, but does not necessarily return the database to the state that existed when the execution of Ti began". It is a transaction of its own. Each step may store the parameters its compensation will need. Other transactions may have seen the partial effect, and "no effort is made to notify or abort" them. Backward recovery runs compensations from the log; forward recovery retries missing steps from a save-point. A compensation that cannot complete leaves the system stuck (§6). | Adopt the semantics: compensation is semantic, a separate effect with its own record, its parameters come from the original's record, and its own failure is a reported state. Do **not** adopt the execution model: the paper's saga execution coordinator runs predefined C programs automatically. In Still the owner's AI chooses the compensation at run time (C16), and nothing runs one automatically (C17 case 2). |
| Temporal saga pattern ([compensating actions](https://temporal.io/blog/compensating-actions-part-of-a-complete-breakfast-with-sagas)) | Undo is not rollback. Register the compensation *before* the activity, because a crash after acting would otherwise leave no compensation. Compensations must handle "may or may not have executed" (`…IfPresent`). Failed compensations are logged and the rest continue. | Adopt "record before acting": Still already writes the `dispatching` claim with `request_ref` before send, which is exactly what a later compensation needs to identify its target. Do **not** adopt "compensate if present" for an unknown original in the first slice (see *Unknown*). Temporal itself is a workflow engine with predefined compensation code; adopting it would move orchestration out of the owner's AI and into code, which C16 rules out. |
| AWS Step Functions saga orchestration ([prescriptive guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/saga-orchestration.html)) | An orchestrator runs compensating transactions in reverse. "Saga participants need to be idempotent". Sagas lack isolation; concurrent sagas can act on stale data. | Adopt idempotent compensations and the acknowledgement that a compensation acts on state others may have changed. The orchestrator role is the owner's AI; Still is the log and the authority check. |
| Payment refund and void ([Stripe refunds](https://docs.stripe.com/refunds), [idempotent requests](https://docs.stripe.com/api/idempotent_requests)) | Before capture a payment is cancelled; after it succeeds it can only be refunded. A refund is a separate object linked to the charge, with its own status (`pending`, `succeeded`, `failed`, `canceled`); several partial refunds are allowed but never more than the original; a refund can fail; fees of the original are not returned. Idempotency keys make a retried create safe, and a reused key with different parameters is an error. | Adopt the record shape: a compensation is a new effect with its own receipt and status, linked to the original, which is never edited; cumulative compensation never exceeds the original where the amount is checkable; a compensation can itself fail. |

Internal candidates:

- `api_dispatch` claims, settlement, reconciliation and idempotency keys follow the external idempotency practice
  (RFC 9110 retry-what-is-known-not-applied, #1203; `Idempotency-Key` header). Reused as they are for the
  compensation's own dispatch.
- `owner_roots` follows delegation-chain attenuation (RFC 8693 `act`, UCAN; see
  `docs/design/owner-root-delegation-1704.en.md`). Reused for coverage; the link adds no authority (below).
- `payment_authority._authorize_payment_autonomy` is the one consequential-action gate. Reused; compensation passes
  through it like any effect.
- `retract_memory`'s digest-bound undo is the internal precedent for binding an undo to the exact record the owner or
  AI saw. Its *link* discipline is reused; its restore-predecessor semantics do not apply to external effects.
- The recovery matrix rows R2 and U3 already define unknown dispatches. No new recovery mechanism is needed.

**Decision for the implementation: Adapt.** Saga compensation semantics and the refund record shape are adopted
behind Still's existing records: one link field on the new effect's receipt and one coverage rule in the existing
gate. No saga engine, step registry or predefined compensation code is added. The coverage rule is a case added to
the payment gate, which C15 counts as Build; it is stated below as root attenuation (the compensation is checked
against the original's root and can never exceed it), not as a new exception.

Rejected: a workflow engine (Temporal, Step Functions) because it would hold predefined compensation logic per
action, which is task scripting under C16 and moves Work state out of Still (C1); a provider-specific cancel
adapter for the same reason; automatic backward recovery because it is an irreversible external effect without the
owner's approval or standing autonomy (C17 case 2).

## Effect lifecycle mapped onto today's records

| Saga / issue state | Still record today | Change proposed |
|---|---|---|
| planned | No record; the AI's plan, or a `preparations` row for scheduled work | none |
| authorized | `payment_autonomy` receipt `authorized` (`payment_authority.py:178-180`), or a consumed browser step approval, or an owner approval answer | none |
| refused (before send) | `not_run` from the gate (`payment_autonomy.outside_root`, `…changed`, `…root_duplicate`, `effect_unknown`, `effect_replayed`, `effect_rehearsal`) | new refusal codes for compensation (below) |
| dispatched | `api_dispatch` `dispatching`; a browser step call `running` | none |
| confirmed | `api_dispatch` `observed` (resolution absent or `applied`); a browser step with effect `changed` | none |
| failed | `api_dispatch` `rejected`; `observed` with resolution `not-applied`; a released claim (row deleted) | none |
| unknown | `dispatching` with no settlement or `state='outcome-unknown'` (R2, U3) | none |
| withheld | a withdrawn wait's `withheld` receipt (W1) | none |
| compensating | — | a **new** effect's claim (`dispatching`) whose evidence carries `compensates` |
| compensated | — | a projection: the original is confirmed and a linked compensation is confirmed. Never a status written on the original |
| compensation failed / unknown | — | the compensation's own `rejected` / `not-applied` / unknown record; the original stays confirmed |
| not compensable | — | no effect record. The AI reports it in its reply; if the provider refused the cancel, that refusal is the compensation's own `rejected` receipt |

`work_status.effect_state_of` keeps its four values. A compensation is an applied effect like any other; an
unknown compensation makes the Work's effect state `unknown`, as any unknown effect does. "Compensated" exists only
as a derived view over links, shown in the Work's effect history and the information-use record.

## The design

### 1. A compensation is a new effect, linked, never an edit

- The owner's AI performs a change or cancel through the same tools as any effect (API slot, browser step, connector
  call). It declares the effect it compensates by passing `compensates=<receipt id>` on the call. The receipt id is the
  original's `api_dispatch` row id, or, for a browser step, its `payment_autonomy` receipt id or step call record.
- Still writes the compensation's own claim, receipt, idempotency key and payment-gate receipt, each with evidence
  `compensates: <id>`, `compensation_of_root: <root id>`, `link: verified | declared` and an optional `reason_ref` (for example the #1785
  decision record that was invalidated). The original row is never updated, deleted or re-labelled. Its existing
  settlement and reconciliation (`dispatching → observed`) are unchanged: they settle a fact, they do not edit it.
- **The link is bound to the original, or it is only declared.** The AI's `compensates` argument is a claim, not a
  fact. Still marks the link `verified` only when the compensation's own request carries an identifier the original's
  record holds: the original's `request_ref`, or a reference the provider returned in the original's observed
  response (order id, booking reference), found byte for byte in the compensation's URL, body or browser target. This
  is a generic comparison of recorded values and names no site or provider (C16). Otherwise the link is `declared`.
  A `declared` link is shown as "a cancel was sent that the AI linked to this", never as "compensated"; "compensated"
  also follows from a later status read that reconciles the original itself as cancelled. This keeps the owner-facing
  record equal to what ran: a cancel of booking B linked to booking A never shows A as reversed.
- **Every claim records its root.** Slice 1 adds the root the gate checked (`root` id, or `owner-typed:<work id>`, or
  `approval:<receipt id>` for a per-action approval) to the `api_dispatch` claim and to the browser step's call
  record, not only to the `payment_autonomy` receipt (`payment_authority.py:158-163`), which exists only with
  autonomy on. "Placed under the same root" (§2 rule 1) reads that field and nothing else. An original with no root
  recorded (rows from before the change, an owner-typed order, a per-action approval) is never "under the same
  root": its compensation needs rule 3 or rule 4.
- A change is a cancel plus a new effect when the provider models it that way; when the provider has a single
  modify call, it is one compensation effect. Either way the part that adds exposure (a larger quantity, a higher
  price, a new item, a new recipient) is judged as a fresh effect under the normal rules, not as compensation
  (see §2, *contraction*).
- Following Sagas §3 and Temporal's "record before acting", the original's record already keeps what a later
  compensation needs: `request_ref`, host, slot, operation and input digest. The owner-control contract already
  requires a proposed consequential action to show its cancellation conditions before execution
  (`owner-control-contract.en.md:49`). No compensation code is registered in advance.

### 2. Authority: when an existing owner root covers a compensation

A compensation is itself an external effect, and many are irreversible (a cancelled booking is lost; a cancel can
cost a fee). It is therefore C17 case 2 and passes through `_authorize_payment_autonomy` like any effect. The
question is only which root it is checked against.

Rule (attenuation, no new authority):

1. **The acting run's own root.** A run that acts under a root (a standing row, a line's run, a scheduled follow-up)
   may compensate an effect **placed under that same root** while the root stands (`stands`), and the compensation is
   inside the root's effect kind, capability and amount (`owner_roots.refusal`). The link does not widen anything:
   the same `refusal()` runs as for an order. This is the bounded autonomy the owner asked for: a line entrusted with
   trading may cancel its own unfilled order when its signal is withdrawn, without asking again, exactly as it may
   place one.
2. **Contraction.** The compensation must be a contraction of the original: same effect kind, same capability (host
   or account), and, where both amounts are checkable, its amount plus earlier compensations of the same original
   never exceeds the original's amount (Stripe's cumulative refund rule). A call that declares `compensates` and fails
   this is refused (`compensation_not_contraction`); the link is never dropped silently. The AI may send it again
   without the link, and it is then judged as an order under the normal rules. An unlinked call is not a
   compensation and is not counted toward any compensation bound.
3. **The owner's typed command.** An owner-typed Work ("cancel that booking") is the owner's own command and acts
   with the owner's own standing (`_payment_root` returns None for it today). Whether those words cover the cancel is
   judged over the owner's words, as for any command; outside text never widens it.
4. **Still-started work** (look back, daily plan, a #1785 premise note handled by work with no root) has no command
   behind it. It may compensate only under a standing delegation that covers the action (C17, #1703), the same as for
   an order. It may never borrow the original's root. Otherwise it proposes the compensation to the owner as an offer;
   accepting the offer is an owner root (`acceptance_root`).
5. **Ended, revoked or stopped root.** A root that no longer stands covers nothing, including a compensation of its
   own effects. A stopped row's run acts under no root (`root_ended`, #1752). The owner's stop message is typed, so
   "stop and cancel what it ordered" is a command (rule 3); a bare stop is not a cancel (recovery matrix X5 cancels the Work only;
   "already completed remote effects cannot be cancelled retroactively", `owner-control-contract.en.md:43`).
6. **Cross-root.** A run under root A cannot link a compensation to an effect placed under root B. It may still send
   the call unlinked when root A covers it as an order (today's `refusal(A, …)`), or the owner commands it (rule 3).
   This adds no restriction beyond today's gate; it only keeps the link truthful.
7. **Payment autonomy.** Every rule above follows the owner's autonomy setting. With autonomy off, a compensation
   needs per-action approval, as the original did. With autonomy on, a covered compensation goes without asking.
   This is not "always re-ask": a compensation is asked for exactly when the effect it compensates would have been.

**Does a root need an explicit change/cancel field?** Not for the first slice. The root's effect kind, capability,
amount and end already bound what a compensation may do, and the link ties it to effects the root placed. An owner
who wants to forbid cancellation ("hold until Friday whatever happens") says so in the command; the command's words
already bound what it covers. A field (`compensation: none | own-effects`) is listed as an open question, to add only
if live use shows owners setting delegations that should place but never cancel.

### 3. Idempotency, restart and unknown receipts

- **Compensation sent twice.** Within one request chain, the compensation's idempotency key comes from
  `_effect_identities` like any dispatch, so a retried identical cancel carries the same `Idempotency-Key`, and
  `effect_mutation_refusal` refuses a replay (`effect_replayed`). The key is rooted at the request chain
  (`api_requests.py:1117-1135`), so two separate runs get different keys; across runs only the link check holds. The
  gate therefore looks the original up by receipt id across all Works and refuses a second compensation of the same original while an earlier one
  is `dispatching`, unknown or confirmed applied, unless the earlier one was reconciled not-applied, or the amounts are
  checkable and the cumulative bound still holds (partial compensation). New refusal code: `compensation_exists`.
- **Original still unknown.** A compensation may not target an original whose receipt is unknown. The existing hold
  (`effect_unknown`) refuses writes only within the Work's own lineage (`external_effect_events(store, work_id)`,
  `agent_runtime.py:3299`), so the compensation check reads the linked original's own row, whichever Work wrote it.
  The AI first reconciles the original with a status read
  (`_reconcile_dispatch`); if it was not applied, there is nothing to compensate; if applied, it may compensate.
  New refusal code when the link names an unsettled original: `compensation_target_unknown`. This chooses
  reconciliation over Temporal's "compensate if present". Cost: a cancel waits for one status read; where the provider
  has no status read, the AI cannot cancel through the link and tells the owner (open question 2).
- **Compensation unknown.** It is held exactly as any unknown effect (R2, U3); it is never retried automatically
  (`owner-control-contract.en.md:81`). The original stays confirmed; the Work's effect state is `unknown`.
- **Compensation rejected or not applied.** Recorded on the compensation's own receipt. The original stays confirmed.
  The AI may try again only through the #1203 not-applied path (new attempt key), or reports it. This is Sagas §6's
  stuck compensation; Still's answer is to report the remaining live effect to the owner, never to mark it
  compensated.
- **Restart.** A compensation claim is an `api_dispatch` row like any other; recovery handles it under R2/U3 with no
  new row in the recovery matrix. Rows already compensated are recognised by the link, so a resumed run cannot
  compensate the same original again (`compensation_exists`).
- **Unlinked cancels.** A cancel sent without `compensates` from another Work is an ordinary effect: Still cannot know
  it is a cancel, so no compensation guard applies to it, and the unknown hold of an original in a different lineage
  does not stop it. This is a stated limit, not a guarantee; the worker brief (slice 3) asks the AI to link every
  change or cancel, and the receipts keep both calls visible.
- **Duplicate guard.** `owner_roots.duplicate` keys on the exact action. A cancel and the order it cancels have
  different action keys, so the guard does not block a compensation, and a compensation does not clear the guard
  for a re-order of the same action within 15 minutes.
- **Rehearsal.** A rehearsed line placed nothing, so it has nothing to compensate; a compensation in a rehearsal line
  is refused as `effect_rehearsal` like any effect.

### 4. C16: who does the work

The owner's AI decides whether to compensate, how, and through which tool. It reads the provider's own cancel or
refund path the same way it reads its order path, optionally with a skill the AI chooses to load. Still code never
knows how to cancel on any site or provider, never chooses to compensate, never schedules a compensation, and never
maps an original's operation to a "cancel operation". Still records the link, checks the authority and keeps the
receipt. This change removes a blocker (the AI's cancel today is an unlinked new order, judged without regard to what
it reverses, and the owner cannot see that an effect was reversed); it scripts no task.

### 5. Relation to the decision lifecycle (#1785)

Decision states and effect states are separate vocabularies, and neither changes the other:

- A decision may be **stale** (needs review: a premise changed), **invalidated** (the premise no longer holds) or
  **superseded** (a newer decision replaces it). These are #1785's words; this note does not redefine them.
- An effect is confirmed, unknown, failed, withheld, or has a linked compensation. "Compensated" is never applied to
  a decision, and "superseded" is never applied to an effect.
- A stale, invalidated or superseded decision never edits, cancels or re-labels an effect, and never dispatches a
  compensation by itself. It reaches the owner's AI as a note on its next run (#1785). The AI may then propose or
  perform a compensation under §2; its receipt may carry `reason_ref` naming the decision record.
- A memory change is not owner authority. A premise changed by outside text never becomes a reason a compensation
  is covered (C17 case 3); only the root and the owner's words cover it.

## Authority / threat model

Data: the compensation's request and label, the original's receipt evidence (host, slot, `request_ref`, digests).
Grants and authority: owner roots, payment autonomy setting, per-action approval. External effects: a cancel, refund,
void or modify at a provider. Secrets: credentials in the call stay mediated by the slot; the label passes the
existing credential check (`payment_authority.py:150-157`).

| Abuse / failure path | Guard | C17 case | Cost |
|---|---|---|---|
| The AI labels a new, larger order as a compensation to borrow coverage | The link adds no authority: the same `refusal()` runs; a non-contraction is refused (`compensation_not_contraction`) | 2 | the AI resends unlinked; none for real compensations |
| The AI links a cancel of item B to effect A | A link is `verified` only when the call carries A's recorded reference; otherwise `declared`, never shown as compensated | owner-facing record = what ran (C6) | a declared link reads less certain |
| An unlinked cancel from another Work hits an original still unknown | Not held (stated limit); the brief asks for links; receipts show both calls | — | residual risk named |
| Still-started work cancels an order from an owner command | No borrowed root; only a covering standing delegation or an owner-accepted offer | 2 | the owner answers one offer |
| A page or mail says "your order failed, cancel and re-order here" | Outside text is never a command or a premise that covers anything | 3 | none |
| Compensation after the owner stopped or revoked the root | `stands` and `root_ended` refuse it | 2 | the owner types "cancel" when they want it |
| Compensation linked to another root's effect | Link refused; the call can go unlinked only under today's `refusal()` | 2 (no new restriction) | none beyond today |
| Double compensation (retry, restart, two runs) | Idempotency key within a chain; `compensation_exists` and the cumulative bound across Works (linked calls only) | C8 | none |
| Compensation of an unknown original | `compensation_target_unknown`; reconcile first | 2 | one status read; no cancel where no status read exists |
| Unknown compensation retried automatically | Held as unknown (R2/U3), never auto-retried | 2 | the owner sees an unknown result |
| A compensation marked as reversing the original when it failed | "Compensated" is only derived from a confirmed linked compensation | (truthfulness, C6) | none |
| Autonomy off but a compensation goes unasked | The gate's autonomy check runs first, as for any effect | 2 | one approval per compensation, as for the order |
| Credential in the compensation label or `reason_ref` | Existing `redact_credentials` check; `reason_ref` is an id, not text | 1 | none |

The refusals this note adds are `compensation_target_unknown` (C17 case 2: a cancel that may act on nothing or on
the wrong state; cost: one status read, and no linked cancel where the provider has no status read) and
`compensation_not_contraction` (case 2: the link must not carry a larger effect; cost: the AI resends unlinked).
`compensation_exists` is C8 duplicate prevention, not a C17 restriction. The cross-root rule adds nothing beyond
today's gate. Nothing here masks, withholds or
re-asks for owner data.

## Negative tests the implementation must carry

Unit tests with fake clock, temp store and injected transports:

1. A compensation is a new `api_dispatch` row with `compensates`; the original row's status and detail are
   byte-identical before and after, in success, rejection and unknown cases.
2. A run under root A compensates its own observed effect while A stands and covers the kind: authorized without a
   new approval when autonomy is on; asks for approval when autonomy is off.
3. Same call after A is revoked, narrowed below the kind, past its end, or after the row is stopped: refused, no
   dispatch row written.
4. A run under root A names an effect placed under root B: the link is refused; the same call unlinked passes only
   when `refusal(A, …)` covers it. An original with no recorded root is never treated as under the same root.
5. A "compensation" with a larger amount than the original, another capability or another effect kind:
   `compensation_not_contraction`, no row written; resent without the link it is judged as an order.
6. Still-started work with no covering standing delegation: refused; with one: authorized against that delegation's
   root, never the original's.
7. The original is `dispatching` or `outcome-unknown`: `compensation_target_unknown`, no row written; after a
   reconcile to `applied`: allowed; after `not-applied`: refused as nothing to compensate.
8. A second compensation while the first is dispatching, unknown or applied: `compensation_exists`. After the first is
   reconciled not-applied: allowed with a new attempt key. Partial compensations stop at the original's amount.
9. Restart between the compensation's claim and its settlement: the row is held as unknown, never re-sent; the
   resumed run cannot compensate again.
10. A #1785 premise change (stale, invalidated, superseded) writes no effect row, no compensation and no change to any
    receipt; only the next brief changes.
11. Outside text (page content, a mail, a peer message) asking to cancel cannot supply `compensates` coverage or a root.
12. A rehearsal line's compensation is refused as `effect_rehearsal`.
13. The derived view shows "compensated" only when a `verified` linked compensation is confirmed applied, or a status
    read reconciles the original as cancelled; a rejected, unknown or `declared`-only compensation leaves the original
    shown as in effect. A cancel whose request carries item B's reference but links to A stays `declared` and A is not
    shown as compensated.
14. Mutation check (load-bearing authority): removing the `stands` check or the same-root link check from the
    compensation path makes tests 3 and 4 fail.
15. The original is unknown in Work X's lineage and the linked compensation runs in Work Y: refused
    (`compensation_target_unknown`), proving the check reads the original's row, not Y's lineage.
16. Two compensations of one original from two different Works: the second is `compensation_exists` (different
    idempotency keys do not bypass it).

## Implementation slices (for the later issue)

1. Link and root fields and derived view: `root` on every claim, `compensates`, `compensation_of_root`, `link`,
   `reason_ref`; the verified/declared comparison; the effect-history projection; tests 1, 10, 13.
2. Coverage rule in the payment gate (rules 1-7) and refusal codes; tests 2-8, 11, 12, 14-16.
3. Tool surface: the optional `compensates` argument on effect tools (inside the tool-description length limit) and
   one sentence in the worker brief that a change or cancel names the effect it reverses. Model-facing; a small
   budgeted live sample only if the text change alters behavior.

Escalated (Codex) review: required for slice 2 (consequential-action approval semantics). Slices 1 and 3 ride with it
or are reviewed normally if they change no authority.

## Open questions for the owner

1. Should a root carry an explicit `compensation: none | own-effects` field, or is the command's own wording enough
   (the default here)?
2. For a provider with no status read, should a compensation be allowed against an unknown original as a
   "cancel if present" by the recorded request reference (Temporal's pattern), accepting a cancel that may target
   nothing? The default here is no: reconcile first.
3. With payment autonomy off, should an exposure-reducing compensation that moves no money (cancelling an unfilled
   order, voiding before capture) still ask per action? The default here is yes, because a cancel is irreversible
   (C17 case 2); changing it is a constitution-level decision.

## Owner decisions (2026-12-10)

The owner answered the three open questions in [#1793](https://github.com/Jongtae/Still/issues/1793), which
implements this note:

1. **No compensation field on roots.** A root carries no `compensation: none | own-effects` field. The command's
   own words decide what a root covers, as for any action.
2. **Reconcile an unknown original first.** There is no "cancel if present" against an unknown original. A link to an
   original whose outcome is unknown is refused (`compensation_target_unknown`) until a status read settles it.
3. **Per-action approval for a cancel that moves no money.** With payment autonomy off, a compensation that moves no
   money (an unfilled order, a void before capture) still needs per-action owner approval, as an irreversible
   external effect (C17 case 2). This is unchanged from today: on a connection marked as moving money, every
   change, a cancel included, is a payment and is asked per action while autonomy is off; a compensation on any
   other connection is asked exactly when its original was (§2 rule 7).

Implementation notes for the first slice (#1793):

- The link is implemented for `api_request` calls, which hold `api_dispatch` claims. Every API claim records
  `root` (an owner root id, `owner-typed:<Work>`, `approval:<keyed step digest>`, or none) and its checkable
  `amount`. A `code_run` claim records a root only when the payment gate named one. A browser step or connector
  call that compensates is sent unlinked, as today.
- Refusals use five codes. Besides the three named above (`compensation_target_unknown`, `compensation_not_contraction`,
  `compensation_exists`), an original that was refused, reconciled not applied, or read back as not in effect is
  `compensation_target_not_applied` (design §3: "if it was not applied, there is nothing to compensate"). A run whose own
  root does not stand, does not cover the call, or is not the root the original was placed under (rules 1, 5 and 6) is
  `compensation_outside_root`, with the reason (`root_ended`, an `owner_roots.refusal` code, or `other_root`).
- A link needs the original to have been sent through the same connection registration (slot revision and
  registration id, as reconciliation requires); a slot saved again never reverses the old registration's change.
- A `verified` link means the compensation's own request carries the original's `request_ref` (the
  Idempotency-Key Still sent with it, for example as a client order reference). Values the provider returned are
  not used: without naming fields, a returned order id cannot be told apart from shared metadata (a date, a venue
  code, an echoed label), so they never verify a link. A cancel by the provider's order id alone is `declared`.
- "Compensated" needs a confirmed effect, not an HTTP answer. Either a linked compensation was sent and answered and
  a status read of the original, with a snapshot no older than that compensation's dispatch, reads it back as not
  in effect, or a `verified` compensation is confirmed applied by a status read (all of the original's amount,
  where amounts are checkable). A compensation that was only answered is shown as `compensation-sent`. An original that a status read
  finds never took effect, with no compensation sent, keeps that outcome and is not shown as compensated.
- A per-action approval of a linked call is bound to that link: the same request with another link, or with none,
  needs its own approval.
- A compensation that a later status read reads back as not in effect counts as failed: the original shows as in
  effect, and a new linked compensation may be sent.
- A Work that may link a compensation to another Work's unknown claim (the owner's typed Work, or a run under the
  root the claim was placed under) may also settle that claim with a status read, or record a later read-back once
  it was sent, under the same reference, slot and host checks as for its own claims. A receipt already reconciled
  as applied may still take a read-back; its resolution and replay hold stay as they are.
- Condition-check runs record no root on a non-payment claim and cannot link a compensation yet (refused, so
  they fail closed); they may still send the cancel unlinked.
- The derived state (`api_requests.compensation_view`) is shown in the Work's information-use record. It is
  never written on the original.
