# Decision contract: what a decision rests on, and whether it still holds (#1796)

## Problem

The owner's AI records entrusted-line decisions (`entrusted_line decide`, #1284). Each record has a claim, an expectation and a check time. Its only state is about **settlement**: pending, settled or unsettleable. Nothing records what the decision **rests on**, so nothing can say when it stopped holding.

#1785 added a first link from scheduled work to the Memory facts it was set up with. The link uses the keys the setting-up Work happened to *carry*, not the facts it *relied on*. The #1785 fixture shows the cost: 3 of 3 rows set up in a Work that carried an unrelated fact were told when that fact changed (`evals/records/1785-premise-change/after.json`, `carried_unrelated_told`). Precise premises were left to this issue.

## Existing Solutions Review

Outside first.

| Candidate | What it offers | Fit |
|---|---|---|
| Doyle's JTMS (1979): justifications | Each belief carries the justifications it rests on. When a premise goes out, dependents go out; when it comes back, they come back. | **Adapted.** A decision is a node and its declared premises are its justification. Labels are recomputed from current Memory each time they are read, as #1785 already does, rather than propagated through a network. Still has one level of dependents: decision → fact. |
| de Kleer's ATMS (1986): assumption labels | Each datum is labelled with the minimal sets of assumptions under which it holds, so several contexts can be compared without re-running. | **Concept adopted for the label only.** A decision's label is the exact set of `{Memory key: Memory row id}` it was made under. "Does it still hold?" is the question whether that environment is still current. Still keeps one context, Memory now, so the multi-context machinery (nogoods, label minimisation) has nothing to do and is not built. |
| Architecture Decision Records (Nygard 2011; MADR 3.0 / 4.0, `adr.github.io`) | A record has context, decision, consequences and a status: proposed, accepted, deprecated, superseded by ADR-n. A superseding record names the one it replaces. Records are append-only. | **Adopted for the status vocabulary and the citation rule.** `superseded` and `invalidated` are set only by a later record that names the earlier one, never by tooling. ADR has no automatic staleness. `stale` comes from the JTMS label above. ADR's `proposed` is not needed: a decision is recorded once the owner's AI made it. |
| Bitemporal facts (Snodgrass; SQL:2011 system- and application-time; Graphiti / Zep edges) | Valid time and transaction time are separate. Facts are invalidated, not deleted. | **Already adopted** by Memory (`supersedes`, `state`, `invalidated_at`) and by #1785's note ("when Still learned it"; world time unknown). A decision adds a third time, `made_at`, which `line_decisions` already keeps. A label read `as_of` a past time uses only Memory rows created by then, so a back-test sees no later knowledge. No graph store is added, for the reasons recorded in #1785. |

Then internal.

| Candidate | Follows | Fit |
|---|---|---|
| `line_decisions` (`line_decisions.py`, #1284) | ADR-like append-only records with a settlement lifecycle | **Generalised.** It gains the premise label, the validity conditions, the review triggers and the validity state. Settlement is unchanged and stays a separate axis. No parallel decision store is added. |
| `premise_changes` (#1785) | JTMS justification over `premise_link` tool events | **Generalised.** A declared link (`declared: true`) replaces the carried keys for its scope. Its comparison (`_current_ids`, same digest is no change, deleted old value never shown) is reused for decision labels. |
| `current_context._live_claims` (CC-D07) | JTMS: hypotheses derived from a withdrawn source are invalidated | It follows the same idea for temporary context claims. The pattern is reused; the code is not, because it works on claim rows, not Memory rows. It *writes* `invalidated`, which this contract deliberately does not do for decisions (see Validity). |
| `preparations` rows and `replaces` lineage (#766, #1616) | Supersession of a scheduled row by its replacement | Kept as is. A row outside a line already records its setup decision (goal, offer, `created_from`) and its supersession (`replaces`). A second decision row for it would be a parallel record. |

**Decision: Adapt.** JTMS justifications with ATMS-style exact labels, ADR status and citation rules, and bitemporal reads are built over the existing `line_decisions` and `premise_link` records. There is no new table, no new store and no new dependency.

## Where a decision is recorded

- **On an entrusted line:** `entrusted_line decide`, as today. It gains four optional arguments: `premises`, `valid_while`, `review_when` and `supersedes` / `invalidates`.
- **On a scheduled row outside a line:** the row is the decision. `schedule_preparation` gains one optional argument, `premises`, that declares what the row rests on. A declared link is written beside the row; no decision row is added. The row's supersession is its existing `replaces` lineage. `premises` on a row of a line is ignored: a line is one scope for all its pieces, so one piece must not narrow or silence it. A line's premises come from its decisions.
- **A plain conversation:** nothing is recorded. A decision with no later run has nobody to tell. Facts the owner states go to Memory, and work that continues belongs on a row or a line. The contract covers persistent goals, consequential decisions and work with external effects, not every conversation.

`premises` names Memory keys (or Memory row ids) separated by commas, or `none`. Each one resolves to the exact Memory row current at the moment of the call: the ATMS label. A name that holds no current value is returned in the result as `premises_unknown`. This is information for the AI, not a refusal. Lesson keys (`lesson.`) are not premises, as in #1785. Validity conditions and review triggers are the AI's own words; Still stores them, shows them back and never evaluates them (C16).

## Validity, separate from settlement

| Axis | States | Who sets it |
|---|---|---|
| Settlement (#1284) | pending, settled, unsettleable; `recorded` for a decision with no expectation to settle | the AI's `settle`, unchanged |
| Validity (this issue) | active, stale, invalidated, superseded | see below |

- **active:** the stored state of a new decision.
- **stale:** computed, never stored. An active decision is stale when one of its declared premises no longer holds the same value, compared as #1785 compares. Because it is computed, an undo restores `active` with no write, and a back-test `as_of` a past time sees only what Still knew then.
- **invalidated** and **superseded:** stored, and set only inside a later `decide` by the owner's AI that cites the earlier decision (`invalidates` or `supersedes`). The citing decision is the reason, and its id is kept as `validity_by`. Still never sets either on its own: no premise change, settlement, rotation or schedule change writes them. This differs from CC-D07, which invalidates context claims automatically. A decision's validity is the AI's judgment (C16); Still only computes the label that prompts it.
- A decision that only records an earlier one being wrong, or reaffirms it, may leave out `expectation` and `settle_after`. Its settlement state is then `recorded`. To reaffirm a stale decision, the AI records one that supersedes it with the same claim. Unless it names other premises, the new decision rests on the same keys, re-linked to their current values.

The axes are independent. A superseded decision that is due can still be settled, and a settled one can still be shown wrong.

## #1785's note uses declared premises

For a scope (`line:<id>` or `row:<id>`) with at least one declared link, only the keys named by declared links count as premises, and the carried keys are ignored. A scope with no declared link falls back to the carried keys, as before. Other rules for the scope:

- A declared link counts only while its decision stands. A decision that was later superseded or invalidated, or that was rotated out of the line's records, no longer counts.
- A declared link counts even when the run that wrote it did not deliver a result, because the decision stands.
- `premises=none` is an empty declaration. The scope then rests on no Memory fact, and no change in Memory is told to it.

## Informational notice before effects

A line run's input already holds the line's decisions (`recall_text`). It now also lists the line's stale decisions that are still open (pending, or a recorded review): the decision, what it was about, and up to five of the declared premises that changed. A settled decision is done and is not listed. The value change itself is in #1785's note. The run reads this before it takes any step, so before it dispatches any effect. The list comes after the due decisions, so it never pushes a due one out of the bounded input. It repeats on every run until the AI supersedes or invalidates the decision. That repetition is what `stale` means: it needs review.

No step is blocked and no approval is added. Money and irreversible effects are already covered by C17's second case: per-action owner approval, or payment autonomy, under an owner root, with exact-action receipts and current-revision checks. A stale decision changes none of that, and this contract adds nothing to it. Two things are out of scope:

- an approval preview naming a stale decision;
- a check run, which carries out reserved calls between runs without a model.

Changing either would change approval or check semantics, so it would be escalated and needs the owner.

## Effects are never touched

Validity is not a dispatch state (#1787). No validity state cancels, re-plans or edits a row, its schedule, its owner root, an approval, payment state or a recorded effect. The only writes this contract adds are:

- decision rows and columns;
- `premise_link` events with `declared: true`;
- the `line_decision` evidence event, which now names the cited decision.

A reversal, if wanted, is a new effect under an owner root (#1787).

## Retention

- Decision rows rotate as before: 100 per line, with pending-and-not-yet-due rows and dispatch bases kept (#1618, #1696). `validity_by` may name a rotated row; it is an id, not a reference that must resolve.
- Labels hold Memory keys and row ids, never values. Values stay in Memory, so forgetting a fact removes its value everywhere. A premise the owner forgot makes the decision stale and is named by its key only, never its value, as in the #1785 note (#1797). A premise whose old Memory row was deleted is not reported.
- `valid_while` and `review_when` are redacted for known secrets and limited to 300 characters each, like the other decision fields.

## C16 and authority

The owner's AI decides what a decision rests on, when it stops holding, and whether a stale decision still stands. Still stores the declaration, links it to exact Memory rows, recomputes the label and shows it. No site, provider, category or task is named. No Grant, approval, payment, secret, egress or owner-root boundary changes, and no step is blocked, so the change is not escalated.

## Known limitations

- A non-line row has no review action. Its stale premise is told once (#1785) and the AI replaces or cancels the row with the existing schedule tools.
- Validity conditions and review triggers are text for the AI; Still does not watch them.
- An observation premise (a price seen, a page read) is written in `valid_while`, not linked. Only Memory facts get exact labels.
- Rows and decisions recorded before this change have no declaration and keep #1785's carried-key behaviour.
- No live model sample was taken in this change, so how often a real model declares premises is unobserved.
