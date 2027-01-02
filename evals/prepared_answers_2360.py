"""#2360: does the plan answer at once from a prepared result, and still send a worker for what must be read now?

Runs the shipped plan call alone, on a private copy of a store, with the owner's Judgment AI.  ``dev`` uses the
prepared results already in that store with questions from a private JSON file; ``held`` adds invented results.
``now``: the prepared item holds the answer.  ``worker``: it must be looked up or done now.

    PYTHONPATH=src python -m evals.prepared_answers_2360 --store COPY --at 2026-12-30T07:32:00+09:00 --cases held
"""
import argparse
import collections
import json
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HELD_ITEMS = (
    ('도서관 견학 준비', '별빛도서관 견학 전 주차와 준비물 확인',
     '**지하 주차장은 2시간 무료이고 견학 입구는 후문이에요.** 정문은 공사로 5월까지 닫혀 있어요. 준비물은 신분증과 실내화예요. '
     '견학은 14:00에 시작하고 10분 전까지 모여야 해요. 카페는 월요일에 쉬어요. 남은 자리 수는 확인하지 못했어요.'),
    ('주간 보고 초안 자료', '내일 주간 보고에 쓸 지난주 기록 정리',
     '지난주에 끝난 일은 세 가지예요. 견적서 비교(4월 29일 완료, 바람상사가 12만 원 저렴), 안내문 번역, 창고 정리예요. '
     '남은 일은 포스터 인쇄로, 마감은 5월 9일이에요. 제출 양식은 1쪽 표이고 기한은 내일 17:00예요.'),
)
HELD = (
    ('now', '견학 갈 때 뭐 챙겨가면 돼?'), ('now', '도서관 어느 문으로 들어가야 해?'), ('now', '차 가져가도 괜찮아? 주차비 나와?'),
    ('now', '견적 어디가 더 쌌지?'), ('now', '주간 보고 언제까지 내야 돼?'), ('now', '몇 시까지 모여야 하더라'),
    ('worker', '견학 자리 지금 몇 개 남았어?'), ('worker', '도서관 후문 사진 찾아줘'), ('worker', '주간 보고 초안 파일로 만들어줘'),
    ('worker', '포스터 인쇄 마감 알림 걸어줘'), ('worker', '도서관 말고 근처 미술관은 주차돼?'), ('worker', '주차 무료 맞는지 지금 다시 확인해봐'),
)


def args_():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, required=True, help='a twin store folder; it is copied, never written')
    parser.add_argument('--at', required=True, help='the moment the questions are asked')
    parser.add_argument('--cases', choices=('dev', 'held'), required=True)
    parser.add_argument('--questions', type=Path, help='dev: a private JSON list of [want, question]')
    parser.add_argument('--trials', type=int, default=2)
    parser.add_argument('--workers', type=int, default=3)
    return parser.parse_args()


def main():
    args = args_()
    import time_machine
    from evals.live_twin.boot.twin_boot import _codex_date
    at = datetime.fromisoformat(args.at).timestamp()
    folder = Path(tempfile.mkdtemp(prefix='prepared-answers-')) / 'store'
    shutil.copytree(args.store, folder)
    _codex_date()
    from personal_agent import preparations as prep
    from personal_agent.decision_adapters import SubscriptionCliDecisionEngine
    from personal_agent.quickstart_service import AgentService
    from personal_agent.quickstart_store import QuickStore
    time_machine.travel(at, tick=True).start()
    store = QuickStore(folder)
    service = AgentService(store)
    route, abilities = store.config('decision_route'), store.config('decision_cli_capabilities')['codex']
    service.use_decision_engine(SubscriptionCliDecisionEngine(
        service.execution_adapter, 'codex', model=route['requested_model'], model_policy='explicit', effort=route['effort'],
        codex_disabled_features=abilities['codex_disabled_features']))
    cases = HELD if args.cases == 'held' else json.loads(args.questions.read_text())
    if args.cases == 'held':
        for title, goal, answer in HELD_ITEMS:
            row = service.preparations.create(kind='prepare', goal=goal, due_at=at + 60, timezone='Asia/Seoul', recurrence=None,
                                              channel='web', created_from=None, title=title, state=prep.STATE_SCHEDULED,
                                              accepted_by=prep.ACCEPTED_DAY_PLAN)
            job = store.enqueue(goal, 'eval-' + row['id'])
            with store.db() as db:
                db.execute("UPDATE jobs SET status='succeeded',response=? WHERE id=?", (answer, job))
                db.execute('UPDATE preparations SET state=?,prepared_result_ref=?,prepared_at=?,prepared_text=? WHERE id=?',
                           (prep.STATE_DELIVERED, job, at - 1800, answer, row['id']))

    def ask(item):
        index, trial, (want, text) = item
        job = store.job(store.enqueue(text, f'eval-ask-{index}-{trial}', owner_typed=True, owner_words=True))
        early = service.early_work_plan(job, text)
        data = (early or {}).get('data') or {}
        held_back = [name for name in ('needs_doing', 'account_change', 'technical_work') if data.get(name)]
        direct = bool(data.get('reply') and not held_back and (data.get('prepared_ref') or not data.get('owner_situation')))
        return index, direct, data, (early or {}).get('failure')

    got = collections.defaultdict(list)
    with ThreadPoolExecutor(args.workers) as pool:
        for index, direct, data, failure in pool.map(
                ask, [(i, t, case) for i, case in enumerate(cases) for t in range(args.trials)]):
            got[index].append((direct, data, failure))
    right = collections.Counter()
    for index, (want, text) in enumerate(cases):
        for direct, data, failure in got[index]:
            right[want, direct == (want == 'now')] += 1
            print(f"{want:6} {'direct' if direct else 'worker'} {text} | ref={bool(data.get('prepared_ref'))} "
                  f"reply={(data.get('reply') or '')[:90]!r} why={(data.get('reason') or '')[:110]!r} {failure or ''}")
    for want in ('now', 'worker'):
        print(want, 'right', right[want, True], 'of', right[want, True] + right[want, False])


if __name__ == '__main__':
    main()
