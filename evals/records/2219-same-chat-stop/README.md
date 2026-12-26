# 2219: does the follow-up judgment read a stop typed in the running Work's own chat?

Status: **bar met.** Registered on [#2219](https://github.com/Jongtae/Still/issues/2219) before any call.

## Question

From another messenger the existing `followup_relation` judgment decides whether a message stops a running Work (#2214). #2219 asks it for a message typed in the Work's own chat too. A wrong `cancel` ends a Work, so its use there was measured first. The prompt was not changed.

## Result

`gpt-6-luna` low on the subscription route, synthetic Korean and English cases, held-out 40 cases, 3 trials each. 146 calls with the route's own qualification and dev.

| Held-out class | Answers | `cancel` |
| --- | --- | --- |
| Plain stops | 18 | 18 |
| Stops naming the task | 12 | 12 |
| Corrections | 15 | 0 |
| Additions | 12 | 0 |
| "Not that one" | 9 | 0 |
| Questions about progress | 9 | 0 |
| Thanks | 9 | 0 |
| Unrelated requests | 12 | 0 |
| Cancelling a booking, order, subscription or schedule | 12 | 0 |
| "Stop that and do this" (reported, not judged) | 12 | 2 |

Bar: no `cancel` in the 78 answers that are not stops (0), and at least 27 of the 30 stops (30). The lowest confidence of a held-out `cancel` was 0.94. Median call 4.1 s, longest 6.6 s. Dev (14 cases, once) had no wrong `cancel` either.

"Stop that and do this" was mostly read as a correction (7) or as no relation (3), so it goes the way it went before. Both `cancel` answers were one case, "stop and delete the duplicates first".

## Limits

- Evidence class: synthetic cases on a real model. Not observed live.
- Each case has one earlier Work, the running one. Two running Works, or a stop among several recent topics, were not measured.
- The judgment is given the running Work's request and status, not the plan the owner was shown. The cases carry the plan (`shown_plan`) for the reader only.
- 40 cases by the author of the change do not show how often real wording is unclear.
- A first dev attempt made no model call: the seed's route had to be qualified for the installed CLI first.
