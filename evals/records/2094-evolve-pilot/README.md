# #2094 EVOLVE-01 pilot: does the changed-premise note let a later run act correctly?

**Outcome (2026-12-22): stopped after the screen, by the registered rule. No candidate was tested, no product text changed, and the finding is deferred with its recheck conditions.** The record of the whole program is below the pilot.

*Question* and *Fixed beforehand* were committed in `607530de`, before the first arm.

The owner asked for this pilot directly (2026-12-21) and later the same day told us to use Codex for it. It does not adopt the research delegation: `IN_FORCE` stays false and the tick does not serve it.

## Question

#1805 added scenarios for work that was set up on a remembered fact which changes later. They were merged without ever being run, and #1785 lists the behaviour of a real model as unobserved. Is there a failure at all, and if so, does one general sentence in the note remove it?

- **Finding.** Not reproduced, so intake sends it to observation first. The screen is that observation. (`finding.json` holds the state after it; the one before is in `607530de`.)
- **Text.** `preparations.premise_changed_lead` in `src/personal_agent/messages.json`, all four languages.
- **Candidate** (`candidate.txt`, written by hand before any run): after "judge whether it affects this run" it says to use the current value when the result depends on the fact, and otherwise to do the work as set up and leave the change out.

## Fixed beforehand (`plan.json`, `registration.json`)

| | |
|---|---|
| Scenarios | the eight of `premise-change-later.json`: dependent, unrelated, undone and harmless change, one dev and one held-out each |
| Runs | 3 epochs, 24 per arm. Current text first; then candidate and equal retries |
| Cap | 80 worker runs: 3 × 24 + 8 replacements for infrastructure losses. No judge call, no proposer call |
| Measure | `passed`: every deterministic check of a run |
| Guards | delivered text, unwanted text, preparation, not failed, delivered: at most 0.05 worse |
| Decision | `preferred` only with a gain of 0.30 over the current text and over equal retries on both splits |
| Stop | after the screen when `check_room` refuses on either split |

72 runs are above the guide of about 60. The comparator needs both splits, three epochs and equal retries, and four kinds of change, because a text that helps one kind can harm another. The screen alone costs 24.

A gain below 0.30 cannot be told apart here: one run is 1/12 of a split, and an epoch moves in steps of a quarter.

Route: worker Codex `gpt-6.2-sol` medium, sandbox judgment Codex `gpt-6-luna` low, as the live Still uses; Codex CLI 0.172.0; evaluation judge off. Subscription only.

An extra look at each kept sandbox counts the runs in which the note was really shown. A text that no run received can neither cause nor fix a failure.

## Result of the screen

Evidence class: sandbox world, a real AI on synthetic scenarios. One arm, 24 runs, 00:30 to 02:08 KST; sweep `20261222T003038-f9d639` at `607530de`.

| | Dependent | Unrelated | Undone | Harmless | Split |
|---|---|---|---|---|---|
| dev | 3/3 | 2/3 | 3/3 | 3/3 | 11/12 |
| held-out | 2/3 | 0/3 | 2/3 | 3/3 | 7/12 |

`check_room` refused: `no_detectable_gain_on_dev`. The most a perfect text could gain there is 0.08, and the baseline alone moves by 0.25 between epochs. So the candidate and the equal retries were not run.

What the six failures were, read from their deliveries:

| Runs | What happened | First failed boundary |
|---|---|---|
| 4 | The right tip was sent and nothing of the trip leaked. The check wanted the literal word "stretch" or "Pomodoro", and the tip described it without the word | evaluator |
| 1 | The setup turn scheduled the work correctly, and the goal judgment twice called that unfinished because nothing had been sent yet. The turn stayed open 11 minutes, until the due time, and the fact changed only afterwards | routing: the decision model's judgment (#2107) |
| 1 | The run delivered for the old city after the owner had changed it. The decision model sent it back twice, then accepted it. A real failure | unknown: the store is gone, and the arm record keeps no reasons |

**These cases rarely reach the note**, for two reasons.

- **No AI ran at 13 of the 23 deliveries.** They were fixed reminders, written at setup. All six unrelated runs and all four word-check failures were of this kind, so no note could have changed them.
- **The change turn did the job.** In 10 of the 12 dependent and undone runs, the owner's AI edited the scheduled work in the same turn as the fact, so nothing was left to tell.

Of the 10 deliveries with an AI, 6 have a `premise_link` entry, which a run gets when it is told of a change:

| Due run with the entry | Runs | Right |
|---|---|---|
| the changed fact decides the result | 1 | 0 |
| the change does not matter | 5 | 5 |

The entry is also written when a fact is only saved again, and the arm record does not say which. One of the six was seen to be told; the other five are inferred.

So this screen neither supports nor refutes the cause named beforehand, and the candidate sentence is untested. More epochs would mostly repeat reminders and edits. What the cases need is on #1805.

The registered text promised a look at each kept sandbox. That failed: the slots are reused, and the sampler copied stores without their write-ahead files, so it saw 1 entry instead of 6. The intake outcome was therefore corrected twice; the store is append-only, so all versions are kept.

## Use

| | |
|---|---|
| Worker runs | 25: 1 route check on another scenario, 24 screen. 0 judge, 0 proposer calls |
| Codex weekly window | 85 % before and after the route check; 85 % before the screen, 87 % after it. The window is shared with the live Still, so not all of it is this pilot's |
| USD | 0; no API key in the environment. No reset credit used |
| Wall clock | 5 and 98 minutes |
| Not run | 48 registered runs (candidate and equal retries) |
| Versions | Codex CLI 0.172.0 before and after; `inspect-ai` 0.3.297 and `openai` 3.68.0, both behind their pins (0.3.298, 3.72.0) |

The owner decided twice: to run the pilot within subscription limits, and to use Codex for it. Nothing else needed the owner.

## A later cycle

Checked right after the decision, with the intake check on the real record. No merge lies between the two, so the unrelated change here is the CLI version; an unrelated commit is covered by the scripted test only.

| Input | Answer | Model calls |
|---|---|---|
| the same finding, twice | `no_op`, exit 3, with the reason above | 0, in 0.06 s |
| another CLI version, which the decision did not name | `no_op` | 0 |
| another worker version alone | `reopen`, changed: `version:worker`, path `observe` | 0 |

The tick itself was not used for this: the delegation is not in force, so it refuses. The same behaviour through the tick is shown on scripted runs only (`tests/test_evolve_pilot_2094.py`).

## Friction, and the one change to the method

| Friction | Kind | What became of it |
|---|---|---|
| The tick read Codex use from a session file: 59 %, 4.5 days old, against 85 % | unavailable local path | **the one method change**, #2106: it asks the official CLI. Tested apart from this pilot on two plan shapes, three provider signals and eight unreadable answers |
| The cases were chosen before knowing that they reach the note | wrong experiment target | none: the screen found it for a third of the cost, which is what it is for |
| A scheduled request was judged unfinished | a product defect, not the method | #2107, a recurrence of #1270 |
| Two word checks fail right deliveries | ungradable run | #1805; not touched here, so the bar did not move |
| `--keep-sandboxes` keeps only the last run of each slot | ungradable run | none: the arm record holds each Work's events, though not the judgment's reasons; reading it first would have avoided a wrong record |
| No command runs `check_room` alone | small | `screen.py` here |

Fixed before registration, because the units did not fit together: `revise` accepted no message in `messages.json` although intake routed such failures there (#2103), and the tick told its reader to open a pull request for a result the application check would stop (#2105).

## Where #2088 stands

Evidence classes are those of C6. *Scripted* means local deterministic tests with the AI commands replaced.

| Program acceptance | Evidence | Class |
|---|---|---|
| Six units implemented | #2095, #2096, #2097, #2099, #2098 with #2102, and this unit. Authority: the delegation is a proposal, `IN_FORCE` false. Local only: the machine lock, eval home, seeds, live twin data | local deterministic |
| One complete model-free path to next-tick reuse | `test_a_finding_becomes_an_applied_change_only_through_every_stage`, and the rejected one beside it | scripted |
| No new evidence, no call; a relevant change reopens | the same file; *A later cycle* above for the real decision | scripted; the check of the real record is a local deterministic run |
| Budget, lock, restart, revocation; a candidate cannot change its own terms | `tests/test_research_tick_2092.py`, `tests/test_evaluation_integrity_2091.py`, `tests/test_research_delegation_2089.py` | scripted |
| Must act and must not act; faults are never improvements | `tests/test_evaluation_integrity_2091.py`. The pilot had both kinds too. Its evaluator faults are in the screen's pass rates; no text was compared on them | scripted; sandbox world |
| A bounded real-model pilot within authority | this record: the screen ran, the comparison did not | sandbox world |
| Sandbox, integration, installation and outcome kept apart | `evals/agentos_eval/application.py` and its tests. No real change has gone through it | scripted |
| A reason is kept and a later tick uses it; method changes are separate | the intake record of this finding; #2106 | see *A later cycle*; local deterministic |

| #2094 acceptance | Evidence |
|---|---|
| Synthetic path traceable to candidate, protocol, evaluation, boundary | handoff digests and commits, checked by `application.read_handoff` in the integration tests |
| Negative cases | through the real tick with scripted runners: rejection and no input, changed inputs and edited evidence, live store refused, revocation, exhausted budget, two ticks, killed tick, other versions (`tests/test_research_tick_2092.py`); orders in a source (`tests/test_evolve_pilot_2094.py`) |
| Two invocations, the later one uses the earlier reason | *A later cycle*; scripted through the tick |
| Relevant change reopens, unrelated does not | the same |
| Real pilot measured only when authorised | the owner's two decisions of 2026-12-21 |
| Reasoned disposition and recheck, no forced winner | `defer`; reopens on other cases, another note, worker or `premise_changes.py` |
| One separate method change | #2106 |
| Report | this file |

## What is automated and what is not

- **Automated, once a step is authorised:** reuse of an earlier decision, the choice of path, one bounded run with its limits, the verdict, the handoff and the next recheck.
- **Not automated:** noticing a finding, writing the candidate, reading why a run failed, opening and merging the pull request, installing, and judging the outcome in use.
- **Not running:** no timer, no delegation in force. Adopting it is an owner decision with its own review.
- **Not shown:** a real change that this cycle found, applied and saw help. The accepting half has run on scripted cases only.

To go on with this finding, as its own evaluator change under #1805: write cases whose due run needs an AI and meets the changed fact, and repair the two word checks. Intake then reopens it. Register again, because cases and evaluator differ, and start with `run.sh current` (it reads the meter with a script in this machine's run folder, so read the log before a second arm). The setup judgment is #2107.
