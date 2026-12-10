# A changed fact reaches the work that was set up on it (#1785)

## Problem

A row or an entrusted line is often set up on a fact in Memory, for example a trip to Tokyo. When the fact later changes (superseded, corrected or ended), nothing tells that work. Its next run reads a brief that still names the old value. The new value appears only as an unmarked profile line. The model-free baseline (`evals/records/1785-premise-change`) shows this: 0 of 3 dependent runs were told.

## Existing Solutions Review

| Candidate | What it offers | Fit |
|---|---|---|
| Truth maintenance, Doyle's JTMS (1979) | A justification links each conclusion to the premises it rests on. Retracting a premise marks the dependent conclusions for review, and reinstating it reverses the mark. | **Adapted.** Its model is premise → dependent. A row is a "conclusion" and a carried Memory row is a premise. Labels are computed by comparison rather than propagated, because Still has one level of dependents. |
| Graphiti / Zep bitemporal edges (Apache-2.0, maintained) | Facts are invalidated, not deleted. Each fact has a valid time and a transaction time. | **Concept adopted, not the store.** Memory is already append + invalidate (`supersedes`, `state`, `invalidated_at`). Graphiti has no link from a fact to a scheduled job. Adopting it would add a graph store and an LLM extraction path in order to answer a question that two existing tables answer. Its two-time model is kept in the note: when Still learned the change, and when it happened in the world. That second time is unknown because Memory records no event time. |
| CC-D07, `current_context.py` (hypotheses derived from a withdrawn source) | Exact invalidation of the hypotheses derived from one source. | It follows the JTMS idea, but it applies to temporary context, not Memory or rows. The pattern is reused; the code is not. |
| `turn_provenance.owner_information.profile_keys` (`information_use.py`) | The Memory keys each Work's brief carried. | **Reused** as the justification source. Its store keeps only the newest 50 Works (`TURN_PROVENANCE_KEEP`). So the keys are resolved to exact Memory row ids when a row is created and kept as one `premise_link` tool event. |
| `preparation_of`, `line_works_sql`, `preparation_lineage` (`preparations.py`) | The Work → row → line lineage. | **Reused** to find the Works of a row or line. |
| `_save_memory` / `retract_memory` (`quickstart_store.py`) | Append, supersede, correct, end and undo. | **Unchanged.** Changes are pulled at run time, so an undo needs no cleanup. |

**Decision: Adapt.** The JTMS premise → dependent link is built over existing provenance, lineage and tool-event records. There is no new table, no graph store and no new dependency.

## Behavior

- **Link.** When a row is created, the Memory keys its setting-up Work carried are stored as `{key: memory id}`. The ids are those current at that moment. They are stored in a `premise_link` tool event that holds ids only, never values. Lesson keys (`lesson.`) are not premises, because they are the AI's own working method and every run gets them fresh.
- **Scope.** A row on a line shares the line's scope (`line:<id>`); any other row is its own scope (`row:<id>`).
- **Check.** Each run (`preparation_history`) reads the newest link per key in its scope. A key whose current row differs from the linked one is stale:
  - a different value: the note shows old → new;
  - no current value: it shows "no value holds now";
  - an equal content digest: not a change;
  - a deleted old row: never shown, and the link moves on.
  - a forgotten old row (forget keeps it with its content): the key is named and its value is shown as no longer kept, never the value itself (#1797).
- **Tell once.** The run writes its own link with the values it was told. The link counts only once that run has delivered a result, so a run that failed, was cancelled or never ended does not use up the note. After that the same change is not told again anywhere in the row or line, including rows of the line deleted since (#1697). An undo before the run is simply no change.
- **Note.** The note has a neutral lead: a fact this work was set up with has changed, so judge whether it matters. Still has changed nothing, and external actions already taken stay as they are. Then it gives up to 8 lines: key, old → new, when Still learned it, and "when it changed in the world: unknown". Known secrets are redacted from the whole value before it is clipped to 200 characters.
- **Writes.** The only writes are `premise_link` tool events. They are listed as Still's bookkeeping (`LOCAL_NON_TOOL_EVENTS`). A run's stale keys appear in the information-use audit under Memory. Rows, schedules, owner roots, approvals, payment state and effects are never written.

## Vocabulary

- **superseded / corrected / invalidated:** what happened to the Memory fact. These are the existing states.
- **stale:** what that means for a dependent row or line. Its premise may no longer hold, so it needs review. The owner's AI makes that review on the next run.

## C16 and authority

The owner's AI does the work on the row's or line's next run. This change removes a blocker: the AI was not told that its premise changed. It names no site, provider, category or task. The note carries owner data to the owner's own AI (C17). No Grant, approval, payment, secret or egress boundary changes, so the change is not escalated.

## Known limitations

- A premise is a fact the setting-up Work *carried*, not a fact it *relied on*. A Work that happened to carry a fact is told too (3 of 3 in the fixture, where every Work carries every fact). That cost is one note line, and the AI judges relevance. Precise premises, where the AI declares which facts a decision rests on, belong to the later Decision Contract issue.
- Rows created before this change have no link and are not told.
- A row that replaces another row outside a line (`replaces`) starts a new scope: it links only what its revising Work carried.
- Two runs of one line that start at the same moment can both be told the same change. Each check reads before the other writes. The cost is a repeated note line; no note is lost.
- The world time of a change is not recorded in Memory, so it is always shown as unknown.
- No live model sample was taken, so whether a real model drops the old premise is unobserved.
