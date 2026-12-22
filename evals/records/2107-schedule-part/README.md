# 2107: is setting up a later or repeated report judged by the part due now?

Status: **closed; a narrowed change is adopted** (see *Decision*). Both registrations and the failed steps are kept below.

## Finding

A Work that sets up something for later, or one run of a schedule, is judged `not_reached` because the later
content is not in its reply. The Work is then delegated again although nothing is missing.

- Live, last 21 days, counts only (class 7): 49 Works that set up a schedule; first judgment `not_reached` in 5 of 16
  owner requests and 24 of 33 scheduled runs. Read by hand, 9 of these 29 were charged with a later run's work. Many
  of the others were real shortfalls, so the judgment must not simply become lenient.
- Pilot #2094 (class 6): 3 of 24 Works with a correct one-time setup were first judged `not_reached` and took
  113 to 683 s.

## Cause: what the first registration got wrong

The first version of this record (commit `cca9ae9f`) blamed two contradicting sentences in `goal_reached.md`. Dev runs
rejected that. No held-out case had been run when this version replaced it.

| Checked on dev cases (and private real records, counts only) | Result |
| --- | --- |
| The part this Work owes, said once up front | the failing case 2/3, but a run that did nothing passed 3/3, and real shortfalls were missed more (`no` 26/36 to 20/36): rejected |
| Three narrower rewordings of the two sentences | 0/6 each: rejected |
| Any one paragraph of the 38 left out; a one-line prompt instead | 0/4 for 37 of 38 and for the one-line prompt: the text is not the cause |
| Short later request ("one stretch in 12 minutes") on the current text | 6/6: the schedule rule works |
| Later request with detailed content (three materials, two questions) | 0/6; with **what the schedule will do** in the schedule record 6/6 |
| A schedule whose content differs from the request, content shown | refused for the right reason |
| Content also shown for the run line itself | a run that did nothing passed: not adopted, a run's goal is already its request |

Still's schedule record gives the judgment ids, states and times and leaves out on purpose what the schedule does. The
judgment then cannot tell a right arrangement from an empty one, and reports the owner's content as missing. The first
failing dev case was itself unsound (its city was stated nowhere) and was replaced.

## Change under test

`work_schedule_fact` says what each schedule this Work set up will do (redacted, bounded, and marked when cut). The
prompt is unchanged.

Dev screen of this change (5 repetitions): 40/55 to 47/55. `part-once-detailed-en` 0/5 to 4/5, `part-wrong-content-ko` 0/5 to
5/5. `part-run-books-next-en` (a run that books only its next step) stays wrong, 1/5 and 0/5: not expected to be fixed.

## Settings

`agentos_eval.paired`, seed `synthetic-luna-codex-judge`, `gpt-6-luna` low, 3 repetitions, subscription route, 0 USD.
Baseline is the commit with this text, candidate the next commit, which changes Still. Cases: `cases-v6-2107` (11 dev,
12 held-out, mapping `heldout-partners/6`; a case holds the schedule's rows and each arm says them in its own shipped
words; held-out cases were written before any run and have not been run). Cap: 190 calls including
qualification.

## Decision rule

Adopt only if all hold:

1. The run over the new cases gives the paired verdict `better`.
2. The question sent for each existing `goal_reached` case is byte-identical in both arms (none has a schedule and the
   prompt is unchanged). Changed before any comparison ran: running them would only measure noise.
3. The six held-out cases that expect `no` keep at least 17 of 18 trials.

Also reported, not deciding alone: real recorded judgments rebuilt on a private local copy (labels fixed before the
replay; counts only). A drop of over 10 points in `no` for those labelled as real shortfalls stops adoption. That
rebuild lacks the plan's reading and owner context, so its level is not the live level.

The held-out cases are run once, on the final change. A failed rule is recorded as such and the change is not shipped.

## First comparison: inconclusive, not adopted

162 calls, 0 USD, `0111930b` against `6b1ede46`. Held-out pass rate 72.2% to 88.9%; two certain fixes
(`heldout-part-once-detailed-en` and `heldout-part-wrong-content-en`, 0/3 to 3/3), no certain regression, all 18 trials
that expect `no` right in the candidate (15 before). The paired verdict is `inconclusive`, because
`heldout-part-run-of-window-ko` went 3/3 to 2/3. Rule 1 fails, so this run adopts nothing.

That case holds only a run row, whose line the change does not touch: its question is the same text in both arms. It
measured the model's own variation and should not have been in the comparison. `heldout-part-once-detailed-ko` stayed 0/3.

## Confirmation: registered before its cases were run

One last run of the same change on 10 new held-out cases (`heldout-part-c-*`), each with a schedule the Work set up, 5
repetitions, at most 150 calls. Adopt only if the paired verdict is `better` and at least 19 of the 20 trials that
expect `no` are right. No further run follows for this change, whatever the result.

Result: `better`. 124 calls, 0 USD. Pass rate 74% to 90%; `speech-en` 0/5 to 5/5, `wrong-topic-ko` 2/5 to 5/5, nothing worse, the 20 trials
that expect `no` all right. `plants-en` stayed 0/5.

## Stopped by the check on real records, then narrowed

Real recorded judgments, rebuilt on the private copy (3 repetitions, counts only). For the 12 scheduled runs labelled as
real shortfalls, `no` fell from 29/36 (26/36 in an earlier baseline run) to 20/36. That is the registered stop, so `6b1ede46` is **not adopted** as
it was. The four records behind the fall are all runs that booked their own next run: told what comes next, the
judgment forgave what this run had not done.

The change was narrowed to Works that are not themselves a run. By digest of the schedule text (the prompt and the other
inputs are the same in all arms):

- every case with a run row has the same input as before the change, and so have all real scheduled runs;
- every case without one, including the 10 confirmation cases, has the same input as the confirmed change. Its result
  therefore holds for the narrowed change without another run.

Registered before it was run: on the real owner requests that set up a schedule (15 records, 5 repetitions), `no` for
those labelled as real shortfalls must not fall by more than 10 points, and the total of `no` for those recorded as
reached must not rise by more than 10 points. Otherwise the narrowed change is not adopted either.

Result: within both limits, the first exactly at its limit. Real shortfalls (2 records): `no` 8/10 to 7/10. Recorded as reached (10
records): `no` 41/50 to 38/50. This is weak evidence: few records, and the rebuild lacks the owner context and the
plan's reading, so most reached Works are judged `no` in both arms.

## Decision

The narrowed change is adopted. It helps a Work that sets something up for the owner. It does nothing for scheduled runs, which are the
larger group in the live counts above. Merge, installation and live effect are not part of this result.

After the comparisons, a Codex review of the pull request found that a long schedule record could push the judgment over its size
limit, so that it was refused unasked. The record now widens the limit by its own length. The text the judgment reads is unchanged,
so the results above still describe it.
