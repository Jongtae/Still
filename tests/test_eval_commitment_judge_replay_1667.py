"""#1619 R1a / #1667: the judgment-point replay over a synthetic store copy with a fake judge (no model)."""
import json
import sqlite3

import pytest

from agentos_eval import commitment_judge_replay as r
from personal_agent import entrusted_lines as el
from personal_agent.messages import msg

DAY = 86400
END = 1_800_000_000.0
TASK = 'buy when the price falls under the owner limit'


def ev(id, job, tool, status, at, detail=None):
    return (id, job, tool, status, json.dumps(detail or {}), at)


def brief(task):
    return el.encode({'title': '', 'task': task, 'report_promise': 'daily', 'open_matters': '', 'rules': [],
                      'state': el.STATE_ACTIVE, 'account_every_days': el.ACCOUNT_DAYS, 'rehearsal': False})


def store(tmp_path, silent_runs=3):
    path = tmp_path / 'copy.db'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE preparations (id TEXT, accepted_by TEXT, line_id TEXT, piece_of TEXT, every_seconds INT,
                                   recurrence TEXT, state TEXT, created_at REAL, delivery_mode TEXT);
        CREATE TABLE jobs (id TEXT, request_key TEXT, created REAL, status TEXT, delivery TEXT, owner_typed INT,
                           channel TEXT, chat_id TEXT, message TEXT, response TEXT);
        CREATE TABLE tool_events (id INTEGER, job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
        CREATE TABLE procedure_versions (id INTEGER, slot TEXT, version INT, state TEXT, source TEXT, digest TEXT,
                                         functions_json TEXT, stats_json TEXT, work_id TEXT, created REAL, saved REAL);
    ''')
    t = END - DAY
    db.executemany('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?,?)', [
        ('own', 'owner-request', 'L1', None, 300, None, 'scheduled', t, 'when_needed'),
        ('check', 'line-piece', 'L1', None, 300, None, 'scheduled', t, 'always'),   # unable: not replayed
    ])
    # The brief's task changed before the runs: the version current at run time is read.
    db.executemany('INSERT INTO procedure_versions VALUES (?,?,?,?,?,?,?,?,?,?,?)', [
        (1, el.slot('L1'), 1, 'kept', brief('an older task'), '', '[]', '{}', 'w', t - 3 * DAY, t - 3 * DAY),
        (2, el.slot('L1'), 2, 'current', brief(TASK), '', '[]', '{}', 'w', t - DAY, t - DAY),
    ])
    jobs, events, n = [], [], 0

    def add(job, *rows):
        nonlocal n
        for row in rows:
            n += 1
            events.append(ev(n, job, *row))

    for i in range(silent_runs):
        job, at = f'silent{i}', t + 60 * i
        jobs.append((job, f'preparation:own:{i}', at, 'succeeded', 'none', 0, 'telegram', 'c', 'check the price', 'checked'))
        add(job, ('orchestrator', 'planned', at), ('code_run', 'succeeded', at + 1, {'evidence': {'rows': 3}}),
            ('orchestrator', 'evaluated', at + 2, {'outcome': 'reached'}))
    jobs.append(('placed', 'preparation:own:99', t + 3600, 'succeeded', 'sent', 0, 'telegram', 'c', 'check', 'bought'))
    add('placed', ('orchestrator', 'planned', t + 3600), ('payment_autonomy', 'authorized', t + 3601),
        ('api_dispatch', 'observed', t + 3602, {'evidence': {'effect': 'payment'}}),
        ('orchestrator', 'evaluated', t + 3603, {'outcome': 'reached'}))
    jobs.append(('unable', 'preparation:check:1', t + 7200, 'succeeded', 'none', 0, 'telegram', 'c', 'x', 'y'))
    add('unable', ('orchestrator', 'evaluated', t + 7201, {'outcome': 'reached'}))
    db.executemany('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)', jobs)
    db.executemany('INSERT INTO tool_events VALUES (?,?,?,?,?,?)', events)
    db.commit()
    return path


def test_replay_judges_each_run_once_per_arm_with_the_line_task_only_in_arm_b(tmp_path):
    seen = []
    fact = msg('lines.judged_task', task=TASK)

    def judge(inputs):
        seen.append(inputs)
        return 'no' if fact in inputs['request'] else 'yes'

    out = r.replay(store(tmp_path), judge, end=END, days=2)
    assert out['population'] == {'silent': 3, 'effect': 1}
    assert out['judge_calls'] == out['planned_calls'] == len(seen) == 8
    silent, effect = out['groups']['silent'], out['groups']['effect']
    assert silent['runs'] == 3 and silent['with_line_task'] == 3 and silent['recorded_reached'] == 3
    assert silent['A_reached'] == 3 and silent['B_not_reached'] == 3 and silent['A_agrees_with_recorded'] == 3
    assert effect['B_not_reached'] - effect['A_not_reached'] == 1
    assert out['criterion'] == {'silent_B_share': 1.0, 'silent_A_share': 0.0, 'silent_pp': 100.0,
                                'effect_added_not_reached': 1, 'pass': True}
    a, b = seen[0], seen[1]
    # Arm A: the job message and the fallback run fact; the last attempt's observations; the stored answer.
    assert a['request'].startswith('check the price\n\n' + msg('preparations.run_fact'))
    assert fact not in a['request'] and b['request'] == a['request'] + '\n' + fact
    assert 'code_run' in a['observations'] and a['answer'] == 'checked'
    assert a['reply_delivery'] == 'decided_after_judgment'
    assert 'older task' not in b['request']


def test_the_sample_is_seeded_and_bounded_per_row_and_the_call_cap_holds(tmp_path):
    runs = [{'job_id': f'j{i}', 'row_id': f'r{i % 3}'} for i in range(40)]
    first = r.sample(runs, n=30, per_row=8, seed=1)
    assert first == r.sample(list(reversed(runs)), n=30, per_row=8, seed=1)
    assert len(first) == 24 and max(sum(x['row_id'] == f'r{k}' for x in first) for k in range(3)) == 8
    with pytest.raises(SystemExit):
        r.replay(store(tmp_path, silent_runs=5), lambda inputs: 'yes', end=END, days=2, max_calls=11)


def test_the_criterion_fails_when_arm_b_also_flips_effect_runs(tmp_path):
    groups = {'silent': {'runs': 10, 'A_not_reached': 1, 'B_not_reached': 5},
              'effect': {'runs': 5, 'A_not_reached': 0, 'B_not_reached': 2}}
    assert r.criterion(groups)['pass'] is False
    groups['effect']['B_not_reached'] = 1
    assert r.criterion(groups)['pass'] is True
    groups['silent']['A_not_reached'] = 3     # 20 pp only
    assert r.criterion(groups)['pass'] is False
