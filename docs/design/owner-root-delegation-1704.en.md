# Owner roots: one command, delegated authority, reconcile (#1704)

Status: design for issue [#1704](https://github.com/Jongtae/Still/issues/1704). It implements the C17 amendment
[#1703](https://github.com/Jongtae/Still/issues/1703) (merged in #1706): order and payment authority comes only from an owner root,
which is either an owner command or an owner standing delegation. Derived work acts with its root's authority,
never more and never past the root's end. Still-initiated work pays only under a standing delegation that covers
the action. With payment autonomy off, every action still needs per-action approval. Outside text never creates,
widens or selects a root.

This note does not activate a goal and does not change `delivery-plan.yaml`.

## Problem

Authority is stored on each row (`preparations.accepted_by`) and judged once, when the row is created. Every new
way of creating work has needed another standing case:

| Case | What it added |
|---|---|
| #973 | a line piece inherits from the chain's owner-accepted row (`ACCEPTED_LINE_PIECE_OWNER`) |
| #1027 | an accepted resume offer, and its follow-up, are owner-accepted |
| #1262 | one shared rule (`row_standing_refusal`) |
| #1416 | an owner-typed replacement keeps the replaced row's standing if it fits inside its end |
| #1479 | "keep the line going today" gives an owner-request row ending at the owner's day end |
| #1480 | tell the run why it cannot pay (`run_not_entrusted`) |
| #1568 | work set up in the owner's conversation for a line inherits a current owner-accepted row (`ACCEPTED_LINE_INHERIT`) |
| #1678 | a schedule that carries out the commanded action stands until today ends, **unless it outlives today** |

The 2026-12-08 failure fell through all of them. An owner-typed Work commanded orders, and they were placed under
payment autonomy. The same Work set up a recurring 5-minute follow-up row for the line. The request judgment
said the owner had not asked for that row, so it was stored as `owner-work`. #1678 skipped it because the schedule
outlived today. #1568 found no current owner-accepted row on the line. The row's runs were told
`payment_autonomy.run_not_entrusted`, and a stop-loss that fired twice sent no sell.

## Reuse review

- **Delegation chain** (RFC 8693 `act` chain; UCAN, Biscuit): every delegated authority points to a root the
  principal issued. Each step can only narrow it (attenuation), and revoking the root revokes everything under it.
  The principle is adopted. The token formats are not, because nothing crosses a trust boundary inside one local
  process.
- **Ownership** (Kubernetes `ownerReferences`, controller reconcile): each dependent names exactly one owner. A
  controller converges to the desired state instead of creating parallel objects. This is adopted for reconcile
  and display in slices 3 and 4.
- **Internal.** The issue names `line_mandates` as the root to Adapt. That table no longer exists: #1243 removed
  it when it shrank the continuous-line layer onto row standing (`git log -S line_mandates`). Line briefs
  (`entrusted_lines.py`) say *"a brief grants nothing"*, and no authorizing path reads them, so they cannot be the
  root either. `accepted_by` stays as provenance (who set the row up; it drives notices, sign-in and the cancel
  button). It stops being the authority.
- **Decision: Adapt.** A new `owner_roots` table holds each root. A `preparations.root_id` column points every
  derived row at one root, in the Kubernetes owner-reference shape. The payment gate reads the chain. No new
  dependency.

## Root record (`owner_roots`)

| Column | Meaning |
|---|---|
| `id` | root id |
| `kind` | `command` (an owner command) or `standing` (an owner standing delegation) |
| `via` | the owner path that created it: `owner-typed`, `owner-acceptance` or `owner-settings` |
| `source_work` | the owner Work the command came from (typed message or accepting act) |
| `source_row` | for an acceptance: the row the owner accepted. Cancelling that row, or deleting it while it runs, revokes the root; the owner's undo of the cancellation restores it. A replacement moves it to the new row. |
| `effects` | JSON list of effect kinds, or NULL for every kind the payment gate covers |
| `capabilities` | JSON list of connected accounts or capabilities, or NULL for any |
| `amount_limit` | optional owner amount limit |
| `ends_at` | end, or NULL |
| `revoked_at`, `revoked_reason` | revocation |
| `created_at`, `note` | creation time, and the owner's own label for a standing delegation |

An effect kind is the gate's action name (`api_request`, `connector_call`, `code_run`, `self_set_write`,
`line_action`), with every `browser_*` step counted as `browser`. It is generic over actions and never names a
site, provider or task (C16).

### Who creates a root

Only owner paths create roots. A run, a package or the worker has no tool that writes this table, and no
argument of `schedule_preparation` is read as a root.

- **Acceptance.** `Preparations.create` and `Preparations.accept` create one when a row is scheduled with an
  `accepted_by` in `OWNER_ACCEPTED` (owner request, button, answer, Settings, steer). `ends_at` is the row's
  `standing_end`.
  - Accepting a Still offer, such as a look-back suggestion, is an owner root covering what the offer described
    (C17). Before, rows with a Still-set origin got no standing even when the owner accepted them.
  - Only Still's own machinery rows (`ROOTLESS_ORIGINS`: the daily plan and the line account) never get one.
    They attach under their line's root in slice 4.
  - Migration stays conservative: an accepted look-back row stored before this change gets no root.
- **Typed command.** A schedule the owner's AI sets up in an owner-typed Work gets one when the existing
  `commanded-action-run` judgment says that the owner's own words commanded the action the schedule carries out
  (C17 case 3: the judgment reads the owner's words, never outside text). There is one per Work. Its `ends_at`
  is the end the owner's words asked for (#1727, below). C17 says that a command asking for scheduled, recurring
  or conditional work (a watch or a stop condition on a position) stands as long as that work stands: such a
  root has no end. The owner stops it by cancelling the row or stopping the line, and slice 4 adds a stop for
  the root itself.
- **Standing delegation.** Created only from Settings on this computer: the local endpoint, as payment autonomy is
  set (#662). Slice 2 adds creation from the owner's exact confirmation of a Settings draft. There is no default
  delegation.

## Derived rows

Every new row has `root_id` set to exactly one root, or NULL ("no owner root"). Rows are assigned as follows:

| Row | `root_id` | Row narrowing (`standing_end`) |
|---|---|---|
| owner-accepted (any `OWNER_ACCEPTED`) | its own acceptance root | as before |
| commanded schedule in an owner-typed Work (#1678, now with any schedule shape) | the Work's command root | none (the schedule's own bounds) |
| replacement in an owner-typed Work (#1234/#1259/#1416) | the replaced row's root, if it has one | the replaced row's end (`replaced_standing_end`) |
| owner-work row for a line (#1568) | the root of a current standing row of the line | that row's end |
| line piece (#938/#973) | the parent's root | the parent's `standing_end` |
| resume follow-up (#1027) | the accepted resume row's root | today's end |
| look-back offer the owner accepted | its own acceptance root | as before |
| look-back row scheduled on its own, day-plan, line account and planner rows, and anything else | NULL | – |

A row may outlive its authority: its schedule keeps running, and its payment authority ends. #1416, #1568 and
#1479 refused any standing to a schedule that outlived the cap. Now the schedule gets the cap, and the authority
is never longer than the cap. A commanded schedule (#1678) has no cap beyond its own schedule, as the amended
C17 says. This is what fixes the observed failure.

`accepted_by` keeps its provenance meaning. A piece of a root-bearing parent is labelled
`ACCEPTED_LINE_PIECE_OWNER`, and one of a root-less parent `ACCEPTED_LINE_PIECE`. New rows are no longer labelled
`ACCEPTED_LINE_INHERIT`. That value is kept only so stored rows still read.

## Payment gate

`row_standing_refusal(row)` becomes:

1. A missing row, a Still-set origin, or no `root_id`: there is no row root, so the refusal is
   `payment_autonomy.changed`.
2. The root is revoked or past its `ends_at`, or the row is past its own `standing_end`:
   `payment_autonomy.standing_required`.
3. Otherwise the row stands under its root.

Everything that used `accepted_by in PAYMENT_STANDING` as "may act for the owner" now uses this rule or
`has_owner_root(row)` (condition-check approvals, back-off, and the replacement judgment).

`_authorize_payment_autonomy(job, binding, …)` then checks at every authorization, including the dispatch
recheck:

- **Under the row root.** Payment autonomy is on, and the binding's effect kind and capability fall inside the
  root's scope.
- **Otherwise, under a standing delegation.** This applies to a run with no row root, a Still-initiated run, or a
  row whose root ended. The first standing delegation that stands and covers the action is used: its effect kind,
  its capability, and an amount limit only if the caller gave a checkable amount. A limit the gate cannot check
  covers nothing, so the check fails closed. Replays (#1601) never use one.
- The authorization evidence, and so the receipt, names `root` and `root_kind`.
- **C8 duplicate guard.** A second row under the same root authorizing the same exact action within
  `ROOT_DUPLICATE_SECONDS` is refused. The key is the action plus the page, target and argument digests, without
  the Work. Repeated runs of one row are unaffected.

`self_set_run` and every non-payment use of the row rule are unchanged: a standing delegation only ever widens
the payment gate, and only for actions inside its scope. With payment autonomy off, nothing changes: per-action
approval.

## Revocation

- When an accepted row is cancelled, or deleted while it still runs, `Preparations.cancel` and `delete` revoke
  the acceptance root sourced at it. Deleting a finished row's record does not: derived work keeps the root it
  kept when the row finished. A run cancelling its own row (self-change) does not revoke either, because the
  owner can undo that change and the undo must bring the row back with its authority. The cancelled row itself
  cannot run.
- The owner's undo of a cancellation (`restore`) brings back the root that the cancellation revoked, with its
  end unchanged. A root revoked for any other reason stays revoked.
- A replacement in the same transaction moves the source to the new row instead (`cancel(..., successor=)`).
- A standing delegation is revoked from Settings on this computer.
- Revocation is read at the next action check, and rows and Evidence are kept.

## Migration (once per store)

Roots are assigned from provenance, and migration never grants authority:

- An active or cancelled owner-accepted row whose origin is not Still-set gets an acceptance root with
  `ends_at = standing_end`. A cancelled row's root is created revoked, and the owner's undo of the cancellation
  restores it.
- A `line-piece-owner` row follows `piece_of` up to its owner-accepted chain top and takes that row's root. The
  root is created for that row even if the row is finished, and created revoked if the row was cancelled. A
  deleted ancestor is followed through the lineage `delete` keeps. A deleted top gives one root to its
  surviving pieces. A deletion from before lineage was kept cannot be followed.
- A `line-inherit` row takes the root of its `accepted_from` row's chain only if that row is still active.
- Every other row gets NULL.

The migration test checks that every row standing after migration also stood before it.

## Slices

1. **Root chain and gate (this PR).** The `owner_roots` table, `root_id`, root assignment, the gate, revocation,
   migration, standing-delegation records with the local Settings endpoint, the receipt naming the root, and the
   duplicate guard. It removes the #1416, #1568 and #1678 standing branches, `PAYMENT_STANDING`,
   `standing_fits`, `commanded_standing_end` and the `ACCEPTED_LINE_INHERIT`/`piece_standing` authority role. It
   also covers the regression and the negative matrix. The `run_not_entrusted` and `run_self_set` texts stay as
   they are: they now describe a row with no owner root. Slice 2 adds the standing delegation to them.
2. **Standing delegations in Settings.** A Settings page and orchestrator draft (exact owner confirmation),
   listing, revoke and narrow, amounts checked where the action carries one, and capability names passed from
   every gate caller.
3. **Reconcile.** A new Work about an existing command revises that command's rows instead of adding parallel ones.
   The key is root plus line, as in Kubernetes controller reconcile. It includes the test that repeated Works about
   one command do not grow parallel active rows.
4. **Display.** Line account, planner and resume rows are shown and managed under their root, so a single-row
   recurring command does not appear as two items. The information-use record names the root. The owner gets a
   stop for the root itself.

Each slice is its own PR. Slices 2, 3 and 4 start in parallel from `origin/main` after slice 1 merges, each in its
own session and branch (`feat/1704-<slice-slug>`), and none is stacked on another. Each updates the contract
documents and README text that describe the behaviour it changes.

### File ownership for the parallel slices

Each slice owns the files below. A shared file is split by region. Where two slices touch the same file, the
**first** slice merges first and the other merges `origin/main` in before its final head.

| File or area | Slice 2 (standing delegations) | Slice 3 (reconcile) | Slice 4 (display) | Order |
|---|---|---|---|---|
| `src/personal_agent/owner_roots.py` | owns the scope fields, `set_standing`/`revoke_standing`/narrowing, and capability and amount matching | no change | adds only a new `revoke_command(db, now, root_id)` at the end of the file | 2 → 4 |
| `src/personal_agent/quickstart_service.py` | owns the payment gate (`_authorize_payment_autonomy`, `_payment_root`), `standing_delegations`/`set_standing_delegation`, `row_payment_standing`, and the capability/amount arguments at the connector and api-request call sites | no change | owns `preparations_status` (around line 2139) and a new root-stop method next to it | 2 → 4 |
| `src/personal_agent/condition_checks.py` | owns `CheckApprovals` passing capability and amount, and standing-delegation approvals for check rows | no change | no change | – |
| `src/personal_agent/api_requests.py`, `browser_signin.py` (gate callers) | owns passing capability and amount | no change | no change | – |
| `src/personal_agent/settings_orchestrator.py` | owns a new `standing_delegations` category: draft and exact confirmation | no change | owns the preparation row label (around line 651, `row_payment_standing` text) | 2 → 4 |
| `src/personal_agent/quickstart.py` | owns the `/api/standing-delegations` GET and POST | no change | owns a new `/api/owner-roots/stop` route | 2 → 4 |
| `src/personal_agent/preparations_service.py` | no change | owns `preparation_scheduler` (`schedule`), `schedule_piece` and `ensure_line_account` call sites | owns `preparations_status`, the proposal and notice listing, and `answer_preparation_proposal` text | 3 → 4 |
| `src/personal_agent/preparations.py` | no change | owns `Preparations.create` (dedupe by root plus line) and `migrate_roots` changes | owns only new read helpers (rows grouped by root), added after `get` | 3 → 4 |
| `src/personal_agent/agent_runtime.py` (`schedule_preparation` tool description) | no change | owns it (the `revise` semantics) | no change | – |
| `src/personal_agent/information_use.py` | no change | no change | owns it (naming the root) | – |
| `src/personal_agent/web/app.js`, `index.html`, `style.css` | owns a new Settings section for standing delegations, placed after the payment-autonomy section | no change | owns the scheduled-work list (grouping under the root, root stop) | 2 → 4 |
| `src/personal_agent/messages.json` | adds keys under `owner_roots.standing_*` and changes `payment_autonomy.run_*` | adds keys under `preparations.reconcile_*` | adds keys under `owner_roots.display_*` / `preparations.root_*` | any order; each adds its own block, and the later one merges main in |
| `README.md` and `docs/i18n/README.*.md` | owns the payment-autonomy paragraph | no change | owns the scheduled-work paragraph | 2 → 4 |
| `docs/owner-control-contract.en.md`, `docs/secretary-agency-contract.en.md` | owns the payment and approval sections | owns the duplicate-work section, if any | no change | – |
| this design note | adds only its own "Slice 2 result" section | adds only its own "Slice 3 result" section | adds only its own "Slice 4 result" section | any order |
| tests | `tests/test_standing_delegations_1704.py` | `tests/test_reconcile_1704.py` | `tests/test_root_display_1704.py` | – |

Slice 3 must not change the gate or `owner_roots.py`. Slice 2 must not change scheduling. Slice 4 reads roots and
adds only the command-root stop; it does not change how roots are assigned. A lane that finds it needs a file
owned by another lane says so to the parent session instead of editing it.

## Slice 3 result (#1710)

Reconcile is keyed by the owner root plus the line, as a Kubernetes controller reconciles the dependents of one
owner object. It runs in `Preparations.create`, inside the transaction that would add the row.

- **A later Work revises.** In a later owner-typed Work, when a schedule for a line points at a root that already
  has an active row on that line with the same schedule shape, the new row takes that row's place. The same shape
  means the same kind and recurrence rule, the same cadence for a window, and the same hosts for a check. Work of
  another shape, such as a one-off follow-up next to a 5-minute watch, stands beside it. A scheduled run's own
  follow-ups do not reconcile. The old row is cancelled with the new one as its successor, which moves an acceptance source the same way
  an explicit `replaces` does. A `preparation_lineage` record keeps the link. The tool result names the old row
  under `revised`, and it is left out of `still_active`.
- **The revision is the same work.** It keeps the target's `accepted_by` and `accepted_from`, as an explicit
  replacement does (#1416), and never a later standing end than the target's.
- **Several candidates are not guessed.** When more than one active row of that root, line and shape could be
  meant (a stop-loss and a take-profit watch, say), the schedule is refused with `reconcile_ambiguous`, which lists
  the candidates. The worker names the one it changes with `replaces`, or passes `replaces: none` to add new
  work alongside.
- **One Work may set up several rows.** Rows set up by the same Work stand side by side, as before. An explicit
  `replaces` keeps its own path.
- **A dependent never replaces the owner's accepted row.** The row an acceptance root is sourced at is the command
  itself, not derived work, so it is never a reconcile target. Under a command root every row is derived work and
  may be revised.
- **Different commands and lines are not merged.** A new owner command gets its own root (one per Work), so its
  rows stand next to the earlier command's rows.
- **Pieces.** A run that schedules its line's next piece while a piece left by an earlier run of the same row is
  still waiting revises that piece in place. A sibling row's chain under the same root is never touched. The piece then carries the new run's provenance and cutoff. A
  recurring row therefore keeps at most one pending piece per root and line, and a revision does not use up the
  day's piece allowance.
- **One periodic account per line.** A partial unique index allows at most one active `line-account` row per
  line. Once per store, the migration first collapses existing duplicates: it keeps the earliest active account,
  gives it the highest totals any of them reported, and cancels the others (`last_outcome = reconciled`, no owner
  notice). The owner's undo
  of a cancelled account is refused (`reconcile_account_exists`) while another account of the line is active.
- **No double effect.** Revising cancels every future run of the old row in the same transaction that adds the
  new one. A run of the old row that is already in progress finishes as its own Work, and slice 1's duplicate
  guard refuses the same action again under the same root.

- **Migration follows replacements.** At runtime a replacement moves the acceptance to the row that took its
  place. `migrate_roots` now does the same: a cancelled row whose `preparation_lineage` records lead, through any
  number of replacements, to an active owner-accepted row shares that row's root, so the pieces of a replaced chain top keep standing. This
  was a finding of the slice-1 review. A store that already ran the slice-1 migration is repaired once
  (`preparations_replaced_tops_1710`). The active pieces under a root that migration revoked as
  `migrated-cancelled` move to the root of the active owner-accepted row that replaced their top.

The `schedule_preparation` tool description states the revise semantics.

### Slice 1's known limit

Reconcile closes it in part. A later Work about the same command no longer adds a second unbounded row, so the
command has one row the owner can stop, and cancelling that row ends its authority. How long a one-off command's
single recurring row runs is still the schedule the owner's AI set up. Slice 4's per-root stop is the owner's
control for that. Rows that already ran in parallel before this change are not merged by migration, except
duplicate periodic accounts. Slice 4 shows them under their root.

Evidence class: model-free unit tests (`tests/test_reconcile_1704.py`) with the real store, service, scheduler,
payment gate and migration. No live store was changed.

## Intentional differences from earlier tests

- #1678: a commanded schedule stands under the command root for as long as its own schedule runs. It is no
  longer capped at the owner's day end, and one that outlives today or starts on a later day keeps the
  authority instead of getting none.
- #1416 and #1568: a replacement or inherited row whose schedule outlives the cap keeps authority until the cap,
  instead of none.
- #1568: an inherited row follows the line row's **root**. Cancelling the owner-accepted row revokes its root, as
  before. When that row finishes on its own, the inherited row keeps authority until its cap.
- #1479 and #1218: a piece or replacement of "keep it going today" work may be scheduled past today. Its authority
  still ends at today's end. `create(..., standing_end=...)` no longer refuses a schedule that outlives the
  standing (`standing_window`). A retry that changes the standing or root of a row it already scheduled is still
  refused.
- #1568 review P2 is kept: choosing the line row's root skips a row whose authority ends before the new work's first run.
- #1416 is kept the same way: a replacement first due after the replaced row's end gets no root and stays the
  owner's AI's own (`owner-work`).

## Known limits of slice 1

- How long a command's work runs was the schedule the owner's AI set up: a one-off command carried out by an
  unbounded recurring row kept authority until the owner stopped the row or line. Slice 3 (reconcile) and slice 4
  (a per-root stop) narrowed this; #1727 closes it (below).
- Account and amount scope is checked only where the gate caller passes them. No slice-1 caller passes
  either, so slice 1 refuses a delegation that names accounts or an amount when it is set
  (`standing_scope_unchecked`). It is not listed as standing while it can cover no action. Slice 2 passes them
  and lifts the refusal.
- Check rows set up by Still's own work have no root, so a condition check cannot act under a standing delegation
  until slice 2.

## Slice 2 result (#1709)

**Setting a delegation.** A standing delegation names:

- effect kinds;
- optionally, capabilities (connected account or capability names);
- optionally, a per-action amount limit;
- an end.

The owner creates one in one of two ways:

- **Settings on this computer.** The local `/api/standing-delegations` endpoint, refused through a tunnel. Its
  GET is the Settings read model: the delegations that stand now, the effect kinds, and the capability names
  of the owner's connections.
- **Exact confirmation of a Settings draft.** This is the `standing_delegations` category of the settings
  orchestrator (`add`, `narrow`, `revoke`). It works as payment autonomy does (#662). An `add` or `narrow`
  drafted in a Work must come from a Work the owner's own typed message started, and the owner-request judgment
  must find that message asked for exactly this change. The judgment is asked over the draft's own preview. The
  owner then confirms the draft's digest. The draft is
  bound to the delegation state the owner saw (`standing_revision`), so a delegation added, narrowed, revoked or
  expired since then makes it stale. A `revoke` only removes authority, so it is a direct-request setting, like
  turning payment autonomy off.

No other code path writes a delegation. A static test checks that the only caller of the writers is the
service setter.

**Narrowing and revoking.**

- Narrowing revokes the old root (`owner-narrowed`) and inserts the narrower scope as a new root in the same
  transaction.
- Effects and capabilities may only become a subset, the amount limit only lower, and the end only earlier and
  still in the future. Anything else is `standing_widen`.
- A ticket issued under the old root fails its dispatch recheck, because the ticket names its root.
- The new root records the one it replaces (`replaces`). The C8 duplicate guard treats that chain as one root,
  so an order still in flight under the old scope keeps holding the guard after narrowing.
- Revoking applies at the next gate check in the same way.

**What each gate caller passes.** The same capability and amount are passed at authorization, at dispatch and
at the recheck, and the ticket records them (`scope`), so a dispatch with a different scope is refused.

| Caller | Capability | Amount |
|---|---|---|
| `api_requests.py` | the API slot name | top-level numeric `amount` of the JSON body sent |
| `code_run.py` (also condition checks) | the set name when exactly one set owns the host, else none | the same, from the request body |
| `CheckApprovals` | the planned call's `connection` when the check has a plan | as `code_run` passes it |
| connector call | `connector:<engine>\|<kind>\|<identity>` | top-level numeric `amount` of the call input |
| browser steps | the page's site origin (scheme and host) | none |

Amounts come only from what is actually sent (`owner_roots.action_amount`). An amount the AI declares, in a
check plan, a label or a note, is never read. A delegation with an amount limit therefore covers no browser
step and no request without a top-level `amount`. A delegation that names capabilities covers no action whose
caller passes none. Both fail closed in `owner_roots.refusal`.

**Still-initiated runs and checks.**

- A look-back, daily-plan or line-account run, and any run with no row root, reaches the gate.
- `scheduled_payment_refusal` reports `standing_required` only when no standing delegation covers the action.
- A rootless proven condition check now gets `CheckApprovals`. This resolves Codex's answered finding on #1717 at
  `condition_checks.py:880`. Its requests act only under a delegation that covers the effect kind (`code_run`),
  the set name and any amount limit.
- A rootless check's non-payment mutation still needs a row root.
- The wake cap lets a rootless check keep running only while some delegation could cover a code run on one of the
  check's own sets. The amount is checked when a request is sent.
- With payment autonomy off, nothing changes: every action needs per-action approval, and an unattended run
  cannot ask for it.

**Known limits.**

- **Amount meaning.** The amount limit is compared with the action's own top-level `amount` field. If the sent
  values carry any other number, such as a price or a quantity (as a number or a numeric string, at any depth),
  the amount counts as uncheckable and an amount-limited delegation does not cover the action. This is because
  `amount` may then be a quantity. The rule fails closed and names no fields. An API that carries money
  elsewhere is not covered either. The Settings help text says which field is read.
- **Capability names.** Capability names are the names Settings lists. A delegated web origin also covers its
  subdomains under the same scheme (`owner_roots.capability_covers`), as a stored site's sign-in does. It never
  covers a parent domain or another scheme. A delegation naming a capability that is
  later renamed or removed covers nothing.
- **Browser amounts.** Browser steps carry no amount, so an amount-limited delegation never covers them.

**Slice-1 review follow-ups (in this PR).**

- **C8 duplicate guard.** It now refuses only while the earlier authorization's Work is still queued or running:
  two parallel rows placing one action. A later round under the same root that repeats the same action is
  allowed, such as the next line piece buying the same one share after the earlier piece's Work ended. One
  Work's own replay is still held by its exact-step receipts. A Work that ended any other way (failed,
  interrupted, unknown effect, cancelled) may have sent the order, so it keeps blocking the window. A condition check has no Work row and records no end,
  so its authorization counts for the whole 15-minute window, as in slice 1.
- **Condition-check state changes.** These now need the row's root to stand (`row_root`), not only a
  `root_id`. The same rule applies to the wake cap.
- **Settings notice.** Setting or revoking a delegation is announced under its own label, not as a
  payment-autonomy change.

## Slice 4 result

Issue [#1711](https://github.com/Jongtae/Still/issues/1711). Display and the owner's stop; root assignment and
the payment gate are unchanged.

- **Grouping.** `Preparations.display_roots` gives the root each listed row is shown under: its own `root_id`, or,
  for a row with none but a line (the line account, a daily-plan or resume row for the line, a root-less piece),
  the root of the line's active work. When two or more roots have active work on the line, such a row serves all
  of them and is listed on its own. When none does, it is listed under the newest root the line had. The Kubernetes
  `ownerReferences` shape: a dependent names one owner, and the list is drawn from it. The grouping only places
  a row in the list. It gives a root-less row no authority: the gate still reads the row's own `root_id`.
- **Scheduled-work list.** `preparations_status` adds each row's display `root_id` and a `roots` list (name,
  kind, whether it stands, whether the owner can stop it, its rows). Settings draws one group per root with its
  rows beneath it. A row with no root is drawn on its own, as before. So one recurring command with its periodic
  account is one group, not two look-alike items.
- **Root stop.** `POST /api/owner-roots/stop` calls `stop_owner_root`. In one transaction it revokes the command
  root first (`owner_roots.revoke_command`, reason `owner-stopped`), then cancels the active rows shown under it.
  A running Work of those rows is stopped at its next step, as stopping a line does, so it cannot go on paying under
  a standing delegation once its command is stopped. Rows and Evidence are kept: the rows are cancelled, not
  deleted, and no event is removed. The next action under
  the root is refused at the gate. A root-less row of a line that another standing root still has active work on
  (the line's account, for example) is left running. `Preparations.restore` restores only roots revoked as `row-cancelled` or
  `migrated-cancelled`, so the owner's undo of one cancelled row brings the schedule back without the stopped
  root's authority. A standing delegation is not stopped here; it is revoked in Settings (slice 2). Stopping
  narrows authority only, so the route takes the same owner session as the other scheduled-work operations.
- **A command ends with its rows** (slice-1 review). Before, an owner-typed command root was never revoked: when
  the owner cancelled the commanded row, work derived from it (a line piece) kept the command's authority, unlike
  work under a cancelled owner-accepted row. Now, when the last active row that carries the command is cancelled or
  deleted (while it still runs), `owner_roots.revoke_cancelled_command` ends the root (`command-rows-cancelled`). A
  row carries the command when it is labelled as the owner's (`OWNER_ACCEPTED`) and is not derived work. Derived
  work is a line piece, a resume follow-up, or work the owner's AI added for the line (#1568, `owner-work`). An
  owner's replacement keeps the replaced row's label, so one made in a later Work still carries the command. Cancelling a derived row leaves the command standing. The owner's undo of that cancellation brings the root back
  (`restore_cancelled_command`); a root the owner stopped stays stopped. A replacement passes the root to its
  successor as before.
- **Naming the root.** The row label in conversation Settings names the root a row is listed under. The
  information-use record of a scheduled run names the root the run acts under (the gate's `has_owner_root`), not
  the group it is listed in, so a line account's run says it has none. It also lists the roots the run's orders and payments were actually authorized under, read from its
  authorization receipts. A run with no root of its own may pay under a standing delegation, and the record says
  so. The name is an accepted row's own title, an
  excerpt of the owner's typed command, or a standing delegation's note.

Evidence class: model-free unit tests (`tests/test_root_display_1704.py`) with the real store, service, payment
gate and information-use view. No live run is claimed.

## Command end (#1727)

The `commanded-action-run` judgment is one structured answer (Adapt: the same judgment, its output extended;
no new judgment, no rule). Besides whether the owner commanded the action, it answers how long the owner's own
words ask for it, read only from the owner's message (the conversation only resolves references; the AI's
proposal, its schedule and its brief never lengthen it):

| Answer | The action's end |
| --- | --- |
| `until_stopped`: recurring, ongoing or conditional work with no end | none (until the owner stops it) |
| `owner_end` with a readable local date-time | that time, at most `MAX_AHEAD_SECONDS` ahead; a past time gives no authority |
| `not_stated`, an unreadable or missing end, or an engine that can answer only the bare action | the end of the owner's day the work starts in |

The action's end is its row's own `standing_end`. One message may command several actions with different ends
that share the Work's command root, so the root's `ends_at` is the latest of them (none when any has none): a
shorter action never cuts a longer one's authority (Codex P2 on #1734), and derived rows inherit the row's end
as before (`replaced_standing_end`, line pieces, #1568 inheritance).

The last row is the conservative reading: a one-time command with no stated end carries order and payment
authority only through the owner's day the work starts in, whatever schedule the owner's AI set. After that the
row still runs, as the owner's AI's own work without the command's authority (`payment_autonomy.standing_required`).
Roots recorded before #1727 have no end and keep it. The deterministic reading is `Preparations.commanded_end`; the
judgment is given the owner's local clock (`owner_clock`) so a stated end can be written as a date-time.

Not bounded separately: the cadence inside the end (the C8 duplicate guard still holds a repeated identical order),
and "until the work is done" for a one-time action that has completed before its end.

Evidence class: model-free unit tests (`tests/test_command_end_1727.py`). No real-model sample was run.
