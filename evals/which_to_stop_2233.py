"""#2233: does a typed answer to "which one should I stop?" end the Work it picks, and leave other open items alone?

``typed``: each case runs its Works in a sandboxed Still, asks the question, then types the answer; the shipped owner-act
judgment reads it and Still settles it.  Read back: which Works got the durable stop.  ``beside``: the #2120 cases with a
stop question also open.  Adapt: the judgments harness (sandbox, qualification, call cap), as ``two_works_2219``.

    PYTHONPATH=evals:src python evals/which_to_stop_2233.py --seed synthetic-luna-codex-judge --out rows.json
"""
import argparse
import json
import time
from pathlib import Path

from agentos_eval import judgments as j
from agentos_eval.cli import resolve_seed
from agentos_eval.paths import REPO, SRC, eval_home
from agentos_eval.sandbox import Sandbox

TYPED = REPO / 'evals/judgments/cases-2233-which-to-stop.json'
BESIDE = REPO / 'evals/judgments/cases-v7-2120-act-exchange.json'
MAX_CALLS, TRIALS = 80, 3


def typed(service, case, cap):
    """The numbers of the Works the answer stopped, or ``none settled`` when the question stays open."""
    from personal_agent.agent_runtime import WORK_STOP_KEY
    store, key, works = service.store, f"{case['id']}-{time.time()}", []
    with store.db() as db:      # one conversation per case
        db.execute('DELETE FROM messages')
        db.execute("UPDATE jobs SET status='cancelled' WHERE status IN ('queued','running')")
    for number, request in enumerate(case['works']):
        works.append(store.enqueue(request, f'{key}-{number}', owner_typed=True))
        with store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (works[-1],))
    stop = store.job(store.enqueue('그만해' if case['lang'] == 'ko' else 'stop it', f'{key}-stop', owner_typed=True))
    assert service.stop_choices.ask(stop, service.stop_choices.candidates(stop))
    said = store.enqueue(case['said'], f'{key}-said', owner_typed=True)
    with service.work_decision_scope(None, cap):
        answer = service.stop_choices.read(said, case['said'])
    if not answer:
        return 'none settled'
    service.stop_choices.answer(said, answer)
    flagged = store.config(WORK_STOP_KEY, [])
    return [number for number, work in enumerate(works, 1) if work in flagged]


def beside(service, case, cap):
    from personal_agent import owner_acts as acts
    from personal_agent.messages import msg
    items = [{**item, 'answers': acts.ANSWERS[item['kind']]} for item in case['input']['items']]
    question = msg('stop_choice.ask', works='1. 이번 주말에 걸을 만한 숲길 세 곳 찾아줘\n2. 지난달 사진을 날짜별 폴더로 나눠줘')
    items.append({'id': f'item-{len(items) + 1}', 'kind': acts.KIND_STOP, 'shown_text': question, 'shown_at': '4 minutes ago',
                  'expires_at': 'in 6 minutes', 'answers': acts.ANSWERS[acts.KIND_STOP]})
    with service.work_decision_scope(None, cap):
        found = service.decision_judge.owner_act_answer(case['input']['act'], items, exchange=case['input'].get('exchange', ''))
    return {'item': found['item'], 'answer': found['answer']} if found else {'item': 'none', 'answer': 'unrelated'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seed', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    j.load_still(SRC)
    cap, rows = j.CallCap(MAX_CALLS), []
    sandbox = Sandbox(eval_home() / 'sandboxes', seed=resolve_seed(args.seed), src=SRC)

    def keep(part, case, trial, seen, expected):
        rows.append({'part': part, 'id': case['id'], 'trial': trial, 'seen': seen, 'expected': expected, 'refused': cap.refused})
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1))
        print(part, case['id'], 'ok ' if seen == expected else 'DIFF', seen, expected, flush=True)
    try:
        service = j.service_factory(sandbox.prepare())
        print('qualified', j.requalify_route(service, cap).get('state'), 'calls', cap.used, flush=True)
        for trial in range(1, TRIALS + 1):
            for case in json.loads(TYPED.read_text(encoding='utf-8'))['cases']:
                keep('typed', case, trial, typed(service, case, cap), case['stops'])
        for case in json.loads(BESIDE.read_text(encoding='utf-8'))['cases']:
            keep('beside', case, 1, beside(service, case, cap), case['expect'])
    finally:
        sandbox.stop()
    print('calls', cap.used, 'refused', cap.refused)


if __name__ == '__main__':
    main()
