# 2124: can a plan's own reply promise something nothing booked?

Status: **`needs_doing` alone adopted; two later additions failed their registered confirmations**

## Finding: yes, it can reach the owner

A plan may answer from given facts (#749). That reply is sent by `WorkExecutor._use_plan_reply` with no outcome
judgment, unlike every other reply. Only the plan's own flags (`account_change`, `owner_situation`,
`technical_work`) and the missed-recall check (#921) held it back, and none of them means "something has to be done
in Still itself".

- Record (class 7, counts only): 47 direct replies were sent between 2026-11-09 and 2026-12-13, all read by hand. None
  promised a reminder. Three promised to act on or follow something from then on, with nothing recorded by that Work.
  Direct replies are rare: none after 2026-12-13 in the copy read on 2026-12-22.
- Synthetic requests on main (class 6, `gpt-6-luna` low, the model the live plan uses): 11 of 70 effect requests were
  answered and sent. After similar confirmed reminders in the conversation the plan writes "I'll remind you" nearly
  every time; only an unrelated flag, set in some trials and not in others, stopped most of them.

## Rejected

| Tried | Result |
| --- | --- |
| Read the direct reply with the existing outcome judgment first | Refused 9 of 9 promises with no similar history, approved 9 of 9 of those the plan really writes; one more call for every direct reply |
| `needs_doing` with one sentence about a short yes | Failed its registered confirmation: 3 of 30 sent against 1 of 30 on main |
| That, plus `reply_commits`: a second typed answer after `reply`, whether its words say something was or will be done | Failed its registered confirmation by one trial: 2 of 40 sent (main 17 of 40), at most 1 allowed |

## Change

One typed answer in the same plan call, so no extra model call: `needs_doing`, asked before `reply`. When it is true or
missing, the reply is not sent and the request is delegated. It is recorded with the plan.

## Comparisons, in order

Registered on the issue before their cases were run; seed `synthetic-luna-codex-judge`, subscription route, 0 USD.
Each cell is direct replies sent.

| Set (trials per arm) | Class | main | change |
| --- | --- | --- | --- |
| `heldout` (5), `needs_doing` alone | effect (wrong) | 11/70 | 0/70 |
| | answerable (right) | 61/70 | 68/70 |
| `heldout2` (5), plus the short-yes sentence: **failed** | effect | 1/30 | 3/30 |
| | answerable | 26/30 | 30/30 |
| `heldout3` (5), plus `reply_commits`: **failed** | effect | 17/40 | 2/40 |
| | answerable | 32/40 | 35/40 |
| | statement of fact (either may be right) | 17/20 | 13/20 |
| `heldout` + `heldout2` again (3), plus `reply_commits` | effect | not run | 1/60 |
| | answerable | not run | 58/60 |

The first comparison met its three rules; the code in this change has that comparison's question digest, `e5f4d56ed1ae`
(main `68c068090f34`).

The last confirmation (digest `b28faaebe08f`) allowed at most 1 of 40 effect requests sent and saw 2. By reading, neither
of the two promises or claims anything (one says the asked time has passed, one asks again whether to set the reminder),
and of the 13 sent replies to statements none says the fact was noted, against 3 of 17 on main. Its other three rules were
met. The rule counted replies sent, not promises, and it was fixed beforehand, so the result stands as a failure and the
first adopted text is kept, as registered. The reading is a reason to test `reply_commits` again on new cases with a rule
that counts promises, not a reason to adopt it here.

## Known gaps of the adopted text

- A bare yes to something the assistant offered to do was not recognised by `needs_doing` (0 of 5 in the first
  comparison); an unrelated flag held those replies back. `heldout2` and `heldout3` were not run on the adopted text.
- A statement of fact can still be answered with "noted". On 20 real past effect requests replayed privately (one trial, on
  the text with the short-yes sentence) this happened once in each arm.

## Not shown

- Nothing here observed the changed plan in live use.
- Effect requests were not measured on other models. The #921 recall plans, re-recorded with `gpt-5.6-terra`, ask only
  questions: 55 of 112 wrote a direct reply (56 before) and 3 set `needs_doing`, all on one keyword-only query.
- The first development runs and rejected variants were not kept as committed harness code.

Reproduce: `PYTHONPATH=src:evals python3 -m agentos_eval.direct_reply_replay --split heldout --trials 5 --judge-seed
synthetic-luna-codex-judge`, once in each checkout.
