"""#2219: with several Works or topics in one chat, does a stop end only the Work that was meant?

Each case fills a chat of a sandboxed Still (finished, running and steering messages), then hands the last message to the
shipped ``consider_steer``: both judgments run on the seed's subscription route and Still acts on them. Read back: which
Work got the durable stop, and what became of the message. Adapt: the judgments harness (sandbox, qualification, call cap).

    PYTHONPATH=evals:src python evals/two_works_2219.py --seed synthetic-luna-codex-judge --out rows.json [--trials 3]
"""
import argparse
import json
import time
from pathlib import Path

from agentos_eval import judgments as j
from agentos_eval.cli import resolve_seed
from agentos_eval.paths import REPO, SRC, eval_home
from agentos_eval.sandbox import Sandbox

CASES = REPO / 'evals/judgments/cases-2219-two-works.json'
MAX_CALLS = 60


def play(service, case, chat, cap):
    """One case in its own chat: ``{stopped, message, judged}``; Works are named by their place in the case."""
    from personal_agent.agent_runtime import WORK_STOP_KEY
    store, ids, now = service.store, [], time.time()
    for place, work in enumerate((*case['works'], {'said': case['said'], 'state': 'queued'})):
        ids.append(store.enqueue(work['said'], f'{chat}-{place}', chat, 1, owner_typed=True))
        with store.db() as db:
            db.execute('UPDATE jobs SET status=?,created=? WHERE id=?',
                       ('queued' if work['state'].startswith('adds-to') else work['state'],
                        now - 120 * (len(case['works']) - place), ids[-1]))
            if work.get('reply'):
                db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('assistant',?,?,?,?)",
                           (work['reply'], chat, now - 60, ids[-1]))
        if work['state'].startswith('adds-to'):
            assert store.add_steer(ids[int(work['state'].split(':')[1])], ids[-1], work['said'])
    audit, record = [], service.record_decision
    service.record_decision = lambda row: (audit.append(dict(row)), record(row))[1]
    try:
        with service.work_decision_scope(None, cap):
            service.consider_steer(ids[-1], case['said'])
    finally:
        service.record_decision = record
    flagged = store.config(WORK_STOP_KEY, [])
    message = store.job(ids[-1])
    named = {ident: place for place, ident in enumerate(ids)}
    judged = {row['purpose']: [row.get('answer'), row.get('confidence'), row.get('elapsed_seconds')] for row in audit}
    for row in judged.values():
        for ident, place in named.items():
            row[0] = str(row[0]).replace(ident, f'#{place}')
    with store.db() as db:      # the next case starts with nothing running
        db.execute(f"UPDATE jobs SET status='cancelled' WHERE id IN ({','.join('?' * len(ids))})", ids)
    return {'stopped': [named[ident] for ident in ids if ident in flagged], 'judged': judged,
            'message': 'answered' if message['status'] == 'succeeded' else message['relation_kind'] or 'left'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seed', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--trials', type=int, default=3)
    args = parser.parse_args()
    cases = json.loads(CASES.read_text(encoding='utf-8'))['cases']
    j.load_still(SRC)
    cap, rows = j.CallCap(MAX_CALLS), []
    sandbox = Sandbox(eval_home() / 'sandboxes', seed=resolve_seed(args.seed), src=SRC)
    try:
        service = j.service_factory(sandbox.prepare())
        qualified = j.requalify_route(service, cap)
        print('qualified', qualified.get('state'), 'calls', cap.used, flush=True)
        service.steer_spawn = lambda target: target()
        for trial in range(args.trials):
            for case in cases:
                seen = play(service, case, f"telegram:{case['id']}-{trial}", cap)
                rows.append({'id': case['id'], 'trial': trial + 1, **seen,
                             'not_meant': [place for place in seen['stopped'] if place != case['meant']]})
                Path(args.out).write_text(json.dumps(rows, indent=1))
                print(case['id'], json.dumps(rows[-1], ensure_ascii=False), flush=True)
    finally:
        sandbox.stop()
    print('stops not meant', sum(bool(row['not_meant']) for row in rows), 'of', len(rows), 'calls', cap.used)


if __name__ == '__main__':
    main()
