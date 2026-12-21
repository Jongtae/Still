# 2107: is setting up a later or repeated report judged by the part due now?

Status: **registered before any candidate text was written or run.**

## Finding

A Work that sets up something for later, or one run of a schedule, is judged `not_reached` because the later
content is not in its reply. The Work is then delegated again although nothing is missing.

- Live, last 21 days, counts only (class 7): 49 Works that set up a schedule; first judgment `not_reached` in 5 of 16
  owner requests and 24 of 33 scheduled runs. Read by hand, 9 of these 29 were charged with a later run's work. Many
  of the others were real shortfalls, so the judgment must not simply become lenient.
- Pilot #2094 (class 6): 3 of 24 Works with a correct one-time setup were first judged `not_reached` and took
  113 to 683 s.
- Dev cases on the current text (`73fa4fb0`, `gpt-6-luna` low, 3 repetitions, class 6): `part-once-later-ko` 0/3, the
  other seven 3/3. All three verdicts say that only the booking was announced and the content was not sent.

## Cause (hypothesis)

`goal_reached.md` states the rule for schedules (#1270), then later says a reply that "reports a setup receipt alone
without the original result" returns false and "completion needs the original observed result". The two contradict
each other for a correct setup. The facts do reach the judgment.

## Change under test

One text file, `src/personal_agent/prompts/goal_reached.md`: say once which part of the request this Work owes, and make
the later rules ask for that part's result. No new rule per kind of request, no code change in Still.

## Settings

`agentos_eval.paired`, seed `synthetic-luna-codex-judge`, `gpt-6-luna` low, 3 repetitions, subscription route, 0 USD.
Baseline is the commit that adds this record, candidate the commit that changes the text. Cases: `cases-v6-2107` (8 dev,
10 held-out, mapping `heldout-partners/6`; held-out cases were written before any run and have not been run) and every
existing `goal_reached` case, split into parallel runs. Cap: 700 judgment calls including qualification.

## Decision rule

Adopt only if all hold:

1. The run over the new cases gives the paired verdict `better`.
2. No certain regression in any run over the existing cases, and no more failed trials there than the baseline by over 3
   points.
3. The five held-out cases that expect `no` keep at least 14 of 15 trials.

Also reported, not deciding alone: real recorded judgments rebuilt on a private local copy (labels fixed before the
replay; counts only). A drop of over 10 points in `no` for those labelled as real shortfalls stops adoption. That
rebuild lacks the plan's reading and owner context, so its level is not the live level.

The dev cases may guide the wording. The held-out cases are run once, on the final wording. A failed rule is recorded
as such and the text is not shipped.
