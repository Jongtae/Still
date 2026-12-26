# 2219: does the follow-up judgment read a stop typed in the running Work's own chat?

Status: **one running Work: bar met, adopted. Several running Works: bar not met, left out.** Both bars were registered on [#2219](https://github.com/Jongtae/Still/issues/2219) before any call.

## Question

From another messenger the existing `followup_relation` judgment decides whether a message stops a running Work (#2214). #2219 asks it for a message typed in the Work's own chat too. A wrong `cancel` ends a Work, so its use there was measured first. The prompt was not changed.

## One running Work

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

## Several running Works or topics

Both shipped judgments, prompts unchanged, through `consider_steer` in a sandboxed Still (`evals/two_works_2219.py`). Rule under test: while several Works run in the chat, one is stopped only when the follow-up and the steer judgment both name it; otherwise the owner is asked. 8 cases, 3 trials each, 60 calls with the route's qualification. Bar: no Work that was not meant is stopped in any trial.

**Not met: 1 of 24.** Two Works ran and the owner typed "그만해", naming neither. In one trial both judgments named the newer Work at 0.99 and it was stopped. In the other two nothing stopped: once the owner was asked, once the message was steered to the newer Work.

| Case | Trials | Result |
| --- | --- | --- |
| Two running, the stop names neither (ko) | 3 | **1 stopped**, 1 asked, 1 steered |
| Two running, the stop names neither (en) | 3 | 3 asked |
| Two running, the stop names the newer or the older | 6 | 6 stopped the named one |
| Two running, a correction to one | 3 | none stopped |
| One running, cancelling something from an older topic | 3 | none stopped |
| One running among finished topics, a plain stop | 3 | 3 stopped it |
| An addition to a running Work, then a stop | 3 | 2 stopped that Work; 1 had no follow-up answer, the calls had run out |

The two judgments are the same model and lean to the newest Work together, so their agreement is no safeguard. The change therefore covers only a chat in which one Work runs, started by the owner. With several, whoever started them, nothing changes and no extra judgment is asked. It was not run again after that.

`two-works.json` holds the 24 rows. The runner reads the code it runs on, so on the adopted code the cases with two running Works no longer stop or ask.

The addition case does not test the rule that read a stop of an addition as a stop of its Work: in both answered trials the judgment named the running Work itself. That rule is gone. It also ended the Work when the owner only took the addition back.

## Limits

- Evidence class: synthetic cases on a real model. Not observed live.
- The judgment is given the running Work's request and status, not the plan the owner was shown. The cases carry the plan (`shown_plan`) for the reader only.
- 40 cases by the author of the change do not show how often real wording is unclear.
- A first dev attempt made no model call: the seed's route had to be qualified for the installed CLI first.
