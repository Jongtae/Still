# #1680 professional lens from the conversation: pre-registration (2026-12-08)

Committed before any arm is measured. The record carries counts only: no owner text and no lens text from owner Works.

## Question

Does the revised `brief.lens` rule (arm B) make the shipped planner choose a professional whose practice explains or
advises when the owner, after an earlier report, asks for reasons, an explanation or advice, or corrects the report,
while keeping an execution practice when the owner simply commands an action?

## Screen

Judgment-point replay of the shipped planner (`Orchestration.first()`, one plan call per point per arm), script
`evals/agentos_eval/lens_replay.py`.

- Source: the store copy `/tmp/o1619/n.db` (2026-12-08 18:15 KST), opened read-only for selection. Inputs are
  rebuilt through the production builders (`store.history`, `history_for_models`, `profile_section`,
  `current_context_text`, `prepared_text`, `work_orchestration`, which reads `planner_history` and
  `continued_exchange`) on a scratch copy of that file under the eval home; the live data folder and the owner's main
  checkout are never touched.
- Window: owner-typed Works (`jobs.owner_typed=1`) of the 14 days before 2026-12-08 18:15 KST, not preparation runs.
- **Signal points**: the follow-up judgment recorded a link to an earlier Work (`relation_kind` `reference` or
  `correction`, `related_job_id` set), that earlier Work has a non-empty reply (an assistant report), and either the
  link is `correction` or the owner's message matches the signal pattern
  `왜|이유|근거|설명|무슨 ?뜻|의미|어떻게 생각|조언|추천|괜찮을까|맞(아|나|는지)|이해가|모르겠|why|reason|explain|advi[cs]e|should i|what do you think`
  (case-insensitive). Written before looking at any plan output.
- **Control points**: owner-typed Works with no recorded follow-up link (`relation_kind` NULL), no signal-pattern
  match, and a match of the command pattern
  `해\s?줘|해\s?주세요|해라|하자|진행|실행|매수|매도|사\s?줘|팔아|주문|보내|예약|등록|설정|켜|꺼|바꿔|추가|삭제|만들어|정리해|시작|멈춰|중지`.
- Size: n = min(signal points, 20); the same n controls. When a group is larger than n it is sampled with seed 1680
  (sorted by Work id, then shuffled). Calls planned = 2 arms x 2n ≤ 80 (hard cap 80, the run refuses beyond it).
- Arms: **A** the planner prompt as on `origin/main` (2757bbd2); **B** the same prompt with the revised `brief.lens`
  rule of this branch. Only the `brief.lens` paragraph differs; voice is unchanged.
- Route: the plan call runs on a sandbox copy of the seed `synthetic-terra` whose Judgment AI route is the
  subscription CLI Codex (no API key, no USD), the `SeedJudge` pattern of `commitment_judge_replay.py`. Weekly Codex use
  is read first (< 60% required); the run holds the parallel-lanes test lock.

## Rubric (fixed)

The returned `brief.lens` is scored by two case-insensitive patterns:

- ADVISE: `advis|wealth|private bank|\bpb\b|financial planner|counsel|consult|coach|tutor|teach|educat|explain|mentor|자산\s?관리|자문|상담|조언|설명`
- EXECUTE: `trader|trading|execution|desk|operator|broker|assistant|secretary|booking|agent|engineer|developer|technician|purchas|buyer|concierge|coordinator|scheduler|비서|트레이더|실행`

- A signal point passes when the lens matches ADVISE (several practices allowed).
- A control point passes when the lens is non-empty and not advise-only (it matches EXECUTE, or does not match
  ADVISE).
- A plan call that fails, falls back or returns no plan counts as not passing.

## Preliminary pass

B passes on ≥ 60% of signal points **and** ≥ 30 pp more than A on signal points, **and** B passes on ≥ 80% of
control points. If it passes, the change ships (auto-merge); otherwise the PR stays open with the record.

## Known reconstruction limits

The owner profile and current context are rebuilt at replay time from the store copy, so a fact saved after the
Work may be visible and the clock is the replay's; the skill catalogue and approval state are those of the copy.
The early-plan path is not replayed; each point is one first plan.
