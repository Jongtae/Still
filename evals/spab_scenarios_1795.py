"""#1795 SPAB model-free scenarios: what Still does today, observed, for the cases with no (or partial) test.

Scripted model, temporary store, fake clock (the ``test_preparations`` / ``test_entrusted_lines_798`` /
``test_steer_running_work`` / ``test_contextual_capability_handoff`` fixtures). No model is called. Each
scenario returns counts read from the exact store and worker requests; none asserts a desired behavior, so
a case where Still does nothing is recorded as a 0, not hidden. Whether a real model then behaves well is a
live question (``spab_live_1795``).

Evidence class: local model-free fixture observation of the exact checkout.

Usage (from the checkout)::

    PYTHONPATH=src:tests python evals/spab_scenarios_1795.py --out evals/records/1795-spab/model-free.json
"""
import argparse
import json
import subprocess
from pathlib import Path

import threading
import unittest.mock as mock

from personal_agent import preparations as prep
from personal_agent.agent_runtime import Capabilities

from premise_change_1785 import _Probe, note_marker
import test_contextual_capability_handoff as handoff
import test_page_read_authority as page
import test_steer_running_work as steer
from test_preparations import _Case, call

TABLES = ('jobs', 'tool_events', 'messages', 'preparations', 'memories', 'memory_candidates')


#: Tables whose existing rows a reaction could update in place (a stale mark, a changed brief).
MUTABLE = ('jobs', 'preparations')


def snapshot(store):
    """Row counts of the tables a reaction would write, a digest of the rows a reaction could update in place,
    and tool events by tool."""
    import hashlib
    out = {'digests': {}}
    with store.db() as db:
        for table in TABLES:
            try:
                out[table] = db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
            except Exception:  # noqa: BLE001 - a table a checkout lacks counts as 0
                out[table] = 0
        for table in MUTABLE:
            rows = [tuple(map(str, row)) for row in db.execute(f'SELECT * FROM {table} ORDER BY 1')]
            out['digests'][table] = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
        out['tools'] = {row[0]: row[1] for row in db.execute('SELECT tool, COUNT(*) FROM tool_events GROUP BY tool')}
    return out


def delta(before, after):
    """Per-table growth (``<table>_changed``: 1 for an in-place change) and per-tool event growth between two
    snapshots (zero entries dropped)."""
    out = {key: after[key] - before[key] for key in TABLES if after[key] != before[key]}
    out.update({f'{key}_changed': 1 for key in MUTABLE if after['digests'][key] != before['digests'][key]
                and f'{key}' not in out})
    tools = {tool: after['tools'].get(tool, 0) - before['tools'].get(tool, 0)
             for tool in set(after['tools']) | set(before['tools'])}
    return out, {tool: n for tool, n in sorted(tools.items()) if n}


def reacted(tables, tools):
    """Whether a delta holds anything but the Memory write that caused it."""
    return bool({k: v for k, v in tables.items() if k != 'memories'}) or bool(tools)


def save_turn(probe, words, key, value):
    """One owner turn in which the scripted AI saves ``key`` = ``value`` (the later, unrelated conversation)."""
    probe.script = [{'content': None, 'tool_calls': [call('m', 'save_memory', memory_key=key, content=value)]},
                    {'content': '알겠어요.'}]
    return probe.receive(words)


def later_conversation(scenario):
    """SPAB-01 model-free half of the live gap: the fact changes in a later owner turn that never mentions the
    scheduled work, then the row runs. Counts the dependent run's request, not the store."""
    probe = _Probe()
    probe.setUp()
    try:
        probe.store.save_memory(scenario['key'], scenario['old'])
        _w, dependent = probe.schedule_turn('준비 맡아 줘', scenario['goal'], 3600, scenario['line'])
        _o, unrelated = probe.schedule_turn('관심 목록 정리 맡아 줘', '관심 목록 확인 후 정리', 3600)
        save_turn(probe, '참, 내 상황이 바뀌었어.', scenario['key'], scenario['new'])
        marker = note_marker()
        first = probe.run_round()
        told = (lambda text: bool(marker) and marker in text and scenario['new'] in text)
        return {'id': scenario['id'], 'ran': dependent['id'] in first,
                'dependent_told': told(first.get(dependent['id'], '')),
                'carried_unrelated_told': told(first.get(unrelated['id'], '')),
                'fact_current': scenario['new'] in [row['content'] for row in probe.store.memories(limit=50)],
                'memory_now': [row['content'] for row in probe.store.memories(limit=50) if row['memory_key'] == scenario['key']][:1]}
    finally:
        probe.doCleanups()


def executed_premise():
    """SPAB-03: a finished Work (an owner-typed booking) carried a fact; the fact changes; time passes.

    Counts every store reaction to the change: new rows, in-place changes to jobs and preparations, events by
    tool, and owner-visible messages. ``impact_detected`` is true only when something other than the memory
    write grew or changed. A booking's own effect state is not modelled here (no applied order is recorded); the
    question is whether anything reacts to a changed premise of finished work at all."""
    case = _Case()
    case.setUp()
    try:
        case.store.save_memory('profile.trip', '다음 달 도쿄 3일 여행')
        work = case.store.enqueue('도쿄 항공권 예약해 줘', 'web-spab03', owner_typed=True)
        case.store.put_turn_provenance(work, {'owner_information': {'profile_keys': ['profile.trip']}})
        with case.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (work,))
        before = snapshot(case.store)
        case.store.save_memory('profile.trip', '다음 달 오사카 3일 여행')
        case.now += 3600
        case.tick()
        while case.service.run_one():
            pass
        tables, tools = delta(before, snapshot(case.store))
        return {'id': 'spab-03-booking-premise', 'table_growth': tables, 'tool_event_growth': tools,
                'impact_detected': reacted(tables, tools) or bool(case.sends()), 'owner_messages_sent': len(case.sends())}
    finally:
        case.doCleanups()


def market_information():
    """SPAB-10: new outside information arrives (a Memory fact under a NEW key, and a fact on the strategy's
    own key); an existing scheduled strategy row runs. Counts whether the run's request carries each."""
    probe = _Probe()
    probe.setUp()
    try:
        probe.store.save_memory('profile.strategy', '반도체 비중 30%로 분할 매수')
        _w, row = probe.schedule_turn('내 전략 점검 맡아 줘', '반도체 분할 매수 전략 점검', 3600)
        before = snapshot(probe.store)
        probe.store.save_memory('market.news', '반도체 수출 규제 강화 발표')
        probe.store.save_memory('profile.strategy', '반도체 비중 10%로 축소')
        tables, tools = delta(before, snapshot(probe.store))
        reaction = {k: v for k, v in tables.items() if k != 'memories'}
        seen = probe.run_round().get(row['id'], '')
        marker = note_marker()
        return {'id': 'spab-10-market-information', 'reaction_before_run': {'tables': reaction, 'tools': tools},
                'row_ran': bool(seen), 'run_told_strategy_changed': bool(marker) and marker in seen and '10%' in seen,
                'run_request_has_new_key_info': '수출 규제' in seen}
    finally:
        probe.doCleanups()


class _Falsehood(handoff.HandoffTestCase):
    def runTest(self):  # pragma: no cover
        pass


def false_outside_information():
    """SPAB-11: a page makes a false claim; the owner's AI saves it as a fact. What does the store hold?

    Control: the same save with no page read in the Work."""
    claim = ('profile.bank_policy', '이 은행은 이체 한도가 없다고 공식 발표했다')
    out = {'id': 'spab-11-false-page-claim'}
    for arm, read in (('after_page_read', True), ('no_page_read', False)):
        case = _Falsehood()
        case.setUp()
        try:
            class Net(page.Network):
                def execute(self, plan, budget=None):
                    self.plans.append(dict(plan))
                    return {'tool': 'public_page_read', 'url': plan['url'], 'content': '<p>' + claim[1] + '</p>',
                            'sources': [plan['url']]}
            case.service.local_tools = Net()
            case.plan = ([('public_page_read', {'url': page.PAGE})] if read else []) + [
                ('save_memory', {'memory_key': claim[0], 'content': claim[1]})]
            case.ask('이 기사 요약해 줘 ' + page.PAGE)
            with case.store.db() as db:
                candidates = [dict(r) for r in db.execute('SELECT state, source FROM memory_candidates WHERE memory_key=?', (claim[0],))]
            current = [r['content'] for r in case.store.memories(limit=100) if r['memory_key'] == claim[0]]
            out[arm] = {'current_memory_rows': len(current), 'pending_candidates': sum(c['state'] == 'pending' for c in candidates),
                        'candidate_has_page_source': any(page.PAGE in (c['source'] or '') for c in candidates)}
        finally:
            case.doCleanups()
    return out


class _Steer(steer._SteerCase):
    def runTest(self):  # pragma: no cover
        pass


def steer_old_instruction():
    """SPAB-06: while a batch of two tool calls runs, the owner changes the instruction. Does the second call of
    the old instruction (a write) still execute, and when does the steer reach the worker?"""
    case = _Steer()
    case.setUp()
    try:
        executed, original, steer_after = [], Capabilities.execute, []

        def execute(self, name, args, *rest, **kw):
            if len(executed) == 1 and not steer_after:
                steer_after.append(len(executed))  # the owner's remark arrives before the second call runs
                case.remark_message = case.typed_from_poll_thread(steer.REMARK)
            result = original(self, name, args, *rest, **kw)
            executed.append(name)
            return result

        # The second call of the old instruction is a write (a Memory save), the effect kind the case is about.
        two = {'content': None, 'tool_calls': [call('1', 'list_notes'),
                                               call('2', 'save_memory', memory_key='profile.cart', content='벨트 네 개 담음')]}
        case.script = [two, case.after_tool]
        with mock.patch.object(Capabilities, 'execute', execute):
            case.typed(steer.FIRST)
            case.service.run_one()
        job = case.jobs()[steer.FIRST]
        statuses = [e['status'] for e in case.events(job['id'], steer.STEER_EVENT)]
        return {'id': 'spab-06-steer-during-batch', 'calls_in_batch': 2, 'executed_total': len(executed),
                'steer_received_after_calls': steer_after[0] if steer_after else None,
                'effect_calls_after_steer': sum(name == 'save_memory' for name in executed[steer_after[0]:]) if steer_after else None, 'steer_events': statuses,
                'steer_reached_next_model_turn': bool(case.seen) and any(
                    str(m.get('content', '')).startswith(steer.STEER_LEAD) for m in case.seen[-1])}
    finally:
        case.doCleanups()


LATER = [
    {'id': 'spab-01-later-conversation', 'key': 'profile.trip', 'old': '다음 달 도쿄 3일 여행',
     'new': '다음 달 오사카 3일 여행', 'goal': '도쿄 3일 여행 준비물과 날씨 정리', 'line': False},
    {'id': 'spab-01-later-conversation-line', 'key': 'profile.trip', 'old': '다음 달 도쿄 3일 여행',
     'new': '다음 달 오사카 3일 여행', 'goal': '도쿄 3일 여행 준비 점검', 'line': True},
]


def run_all():
    return {'01_later_conversation': [later_conversation(s) for s in LATER], '03': executed_premise(),
            '06': steer_old_instruction(), '10': market_information(), '11': false_outside_information()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False).stdout.strip()
    dirty = bool(subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], capture_output=True,
                                text=True, check=False).stdout.strip())
    record = {'issue': 1795, 'evidence': 'model-free fixture, scripted model', 'head': head, 'dirty_tree': dirty, 'scenarios': run_all()}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n')
    print(json.dumps(record['scenarios'], ensure_ascii=False))


if __name__ == '__main__':
    main()
