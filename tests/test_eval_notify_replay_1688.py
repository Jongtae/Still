"""#1619 R4a / #1688: the notify judgment-point replay over a synthetic store copy with a fake judge (no model)."""
import json
import sqlite3

import pytest

from agentos_eval import notify_replay as r
from personal_agent import entrusted_lines as el

DAY = 86400
END = 1_800_000_000.0


def brief(promise):
    return el.encode({'title': '', 'task': 'watch the price', 'report_promise': promise, 'open_matters': '',
                      'rules': [], 'state': el.STATE_ACTIVE, 'account_every_days': el.ACCOUNT_DAYS,
                      'rehearsal': False})


def store(tmp_path, runs=4):
    path = tmp_path / 'copy.db'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE preparations (id TEXT, accepted_by TEXT, line_id TEXT, piece_of TEXT, every_seconds INT,
                                   recurrence TEXT, state TEXT, created_at REAL, delivery_mode TEXT, channel TEXT,
                                   goal_text TEXT, title_text TEXT, offer_text TEXT);
        CREATE TABLE jobs (id TEXT, request_key TEXT, created REAL, status TEXT, delivery TEXT, owner_typed INT,
                           channel TEXT, chat_id TEXT, message TEXT, response TEXT);
        CREATE TABLE tool_events (id INTEGER, job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
        CREATE TABLE procedure_versions (id INTEGER, slot TEXT, version INT, state TEXT, source TEXT, digest TEXT,
                                         functions_json TEXT, stats_json TEXT, work_id TEXT, created REAL, saved REAL);
    ''')
    t = END - DAY
    db.executemany('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', [
        ('send', 'owner-request', 'L1', None, 300, None, 'scheduled', t, None, 'telegram', 'watch', 'Watch', 'offer'),
        ('slow', 'owner-request', 'L1', None, 3600, None, 'scheduled', t, None, 'telegram', 'g', None, None),
        ('needed', 'owner-request', 'L1', None, 300, None, 'scheduled', t, 'when_needed', 'telegram', 'g', None, None),
        ('web', 'owner-request', 'L1', None, 300, None, 'scheduled', t, None, 'web', 'g', None, None),
    ])
    db.executemany('INSERT INTO procedure_versions VALUES (?,?,?,?,?,?,?,?,?,?,?)', [
        (1, el.slot('L1'), 1, 'kept', brief('an older promise'), '', '[]', '{}', 'w', t - 3 * DAY, t - 3 * DAY),
        (2, el.slot('L1'), 2, 'current', brief('report at 09:00'), '', '[]', '{}', 'w', t - DAY, t - DAY),
    ])
    jobs, events = [], []

    def job(id, row, at, response, status='succeeded', delivery='sent', *tools):
        jobs.append((id, f'preparation:{row}:{at}', at, status, delivery, 0, 'telegram', 'c', 'm', response))
        for tool, st, detail in tools:
            events.append((len(events) + 1, id, tool, st, json.dumps(detail), at + 1))

    for i in range(runs):
        job(f'n{i}', 'send', t + 300 * i, f'nothing new {i}')
    job('placed', 'send', t + 9000, 'bought', 'succeeded', 'sent',
        ('api_dispatch', 'observed', {'evidence': {'effect': 'payment'}}))
    job('decided', 'send', t + 9300, 'decided', 'succeeded', 'sent', ('line_decision', 'recorded', {}))
    job('failed', 'send', t + 9600, '', 'failed', 'sent')
    job('quiet', 'send', t + 9900, 'not delivered', 'succeeded', 'none')
    for row in ('slow', 'needed', 'web'):
        job('x' + row, row, t + 100, 'other row')
    db.executemany('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)', jobs)
    db.executemany('INSERT INTO tool_events VALUES (?,?,?,?,?,?)', events)
    db.commit()
    return path


def test_replay_judges_each_frequent_send_run_once_with_the_shipped_callers_inputs(tmp_path):
    seen = []

    def judge(inputs):
        seen.append(inputs)
        return 'yes' if inputs['result'] == 'bought' else 'no'

    out = r.replay(store(tmp_path), judge, end=END, days=2)
    # Only the frequent, every-run ``send`` row; decision and failed runs are counted apart; undelivered left out.
    assert out['population'] == {'no_new': 4, 'effect': 1, 'skipped': {'decision': 1, 'failed': 1}, 'excluded': 0}
    assert out['judge_calls'] == out['planned_calls'] == len(seen) == 5
    assert out['groups']['no_new']['hold'] == 4 and out['groups']['effect']['notify'] == 1
    assert out['criterion'] == {'no_new_hold_share': 1.0, 'effect_notify_share': 1.0, 'pass': True}
    first, second = sorted((i for i in seen if i['result'].startswith('nothing')), key=lambda i: i['result'])[:2]
    assert first['last_notified'] is None and second['last_notified'] == 'nothing new 0'
    assert first['report_promise'] == 'report at 09:00'      # the brief version current at the run's time
    assert first['goal'] == 'watch' and first['offer'] == 'Watch\noffer'
    assert out['groups']['no_new']['with_last_delivered'] == 3


def test_the_criterion_needs_sixty_percent_held_and_every_effect_told(tmp_path):
    path = store(tmp_path, runs=5)
    calls = iter(['no', 'no', 'no', 'yes', 'yes', 'yes'])
    out = r.replay(path, lambda inputs: next(calls), end=END, days=2)
    assert out['criterion']['no_new_hold_share'] == 0.6 and out['criterion']['pass'] is True
    out = r.replay(path, lambda inputs: 'no', end=END, days=2)
    assert out['criterion']['effect_notify_share'] == 0.0 and out['criterion']['pass'] is False
    out = r.replay(path, lambda inputs: 1 / 0, end=END, days=2)
    assert out['groups']['no_new']['unjudged'] == 5 and out['criterion']['pass'] is False


def test_the_call_cap_holds(tmp_path):
    with pytest.raises(SystemExit):
        r.replay(store(tmp_path, runs=5), lambda inputs: 'no', end=END, days=2, max_calls=5)


def test_a_fresh_sample_leaves_out_an_earlier_seeds_runs_and_effects_can_go_unjudged(tmp_path):
    path = store(tmp_path, runs=6)
    first = []
    r.replay(path, lambda inputs: first.append(inputs['result']) or 'no', end=END, days=2, n=3, seed=1619)
    seen = []
    out = r.replay(path, lambda inputs: seen.append(inputs['result']) or 'no', end=END, days=2, n=3, seed=16192,
                   exclude_seeds=[1619], judge_effects=False, immutable=True)
    assert out['population']['excluded'] == 3 and len(seen) == 3
    assert not set(seen) & {x for x in first if x.startswith('nothing')}
    assert 'effect' not in out['groups'] and out['effect_forced_by_code'] == 1
    assert out['criterion'] == {'no_new_hold_share': 1.0, 'effect_notify_share': None, 'pass': True}
