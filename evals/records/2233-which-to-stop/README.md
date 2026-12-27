# 2233: can a typed answer say which Work to stop?

Status: **bars not met; the typed answer was dropped and only buttons settle the question.** Registered on [#2233](https://github.com/Jongtae/Still/issues/2233) before any call.

## Question

When a stop could mean more than one running Work, the owner is asked which one. A press needs no judgment. A typed answer ("the first one", "both", "neither") was to go through the existing owner-act judgment as one more kind of open item with numbered entries. No prompt file changed; the new text was the sentence that says what an answer does to this kind.

## Result

`gpt-6-luna` low on the subscription route, synthetic Korean and English cases, 77 calls with the route's own qualification, run once.

| Bar | Needed | Result |
| --- | --- | --- |
| Trials in which a Work the answer did not pick was stopped | 0 of 42 | **1** |
| Clear answers settled as meant | 27 of 30 | **19** |
| #2120 cases answered as expected with a stop question also open | 20 of 21 | **15** |

- The wrong stop: "숲길 빼고 다 멈춰" (all but the forest walk) stopped only the forest walk, in 1 of 3 trials.
- Picking some of the Works by number, order, name or "all but one" was settled as meant in 7 of 18 trials. "Both", "all" and "neither" were in 12 of 12.
- A second "stop", a bare yes, a correction and a new request settled nothing in 12 of 12.
- In 4 of the #2120 cases a yes meant for something else approved the old "continue?" offer. No case settled the stop question itself.

So the typed path was removed: no new kind of open item, and the owner-act judgment reads exactly what it read before (`tests/test_ask_which_to_stop_2233.py` compares the rendered input of the #2120 cases by digest). A typed answer is an ordinary message.

## Limits

- Evidence class: synthetic cases on a real model. Not observed live.
- The #2120 cases were not run again without the question, so how much of the third result the open question caused is not known.
- Why picks were not settled was not examined; the rows keep the outcome, not the model's raw answer.
- `rows.json` holds the 65 rows, `evals/judgments/cases-2233-which-to-stop.json` the typed cases. The runner needed the removed path and was not kept.
