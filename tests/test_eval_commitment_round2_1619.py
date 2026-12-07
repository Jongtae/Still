import json
import sqlite3

from agentos_eval import commitment_drivers as cd
from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_replay as cr
from agentos_eval import commitment_round2 as r2

START = 1_800_000_000.0
END = START + 7 * 86400
CHAT = ('telegram:g', 7)


def store(tmp_path, rows, runs, *, owner=(), events=(), notifications=()):
    """rows: (id, accepted_by, every_seconds, recurrence, state, created_from, line_id, updated_offset);
    runs: (job_id, row_id, offset, delivery); owner: (job_id, offset, message, related_job_id)."""
    path = tmp_path / 'copy.db'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE preparations (id TEXT, accepted_by TEXT, line_id TEXT, piece_of TEXT, every_seconds INT,
            recurrence TEXT, state TEXT, created_at REAL, updated_at REAL, window_terms TEXT, rule_start REAL,
            created_from TEXT, channel TEXT);
        CREATE TABLE jobs (id TEXT, request_key TEXT, created REAL, status TEXT, delivery TEXT, owner_typed INT,
            channel TEXT, chat_id INT, message TEXT, related_job_id TEXT, relation_kind TEXT);
        CREATE TABLE tool_events (job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
        CREATE TABLE telegram_turns (job_id TEXT, chat_id INT, reply_message_id INT, reply_to_message_id INT, created REAL);
        CREATE TABLE telegram_notifications (job_id TEXT, kind TEXT, state TEXT, fingerprint TEXT);
        CREATE TABLE line_decisions (id TEXT, state TEXT);
    ''')
    for rid, accepted, every, recurrence, state, source, line, updated in rows:
        db.execute('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (rid, accepted, line, None, every, recurrence, state, START + 1, START + updated, None, START,
                    source, 'telegram'))
    for job, rid, offset, delivery in runs:
        db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (job, f'preparation:{rid}:{offset}', START + offset, 'succeeded', delivery, 0, *CHAT, '', None, None))
        db.execute("INSERT INTO tool_events VALUES (?,'subscription_engine','succeeded','{}',?)", (job, START + offset))
    for job, offset, message, related in owner:
        db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (job, 'tg:' + job, START + offset, 'succeeded', 'sent', 1, *CHAT, message, related,
                    'reference' if related else None))
    db.executemany('INSERT INTO tool_events VALUES (?,?,?,?,?)', events)
    db.executemany('INSERT INTO telegram_notifications VALUES (?,?,?,?)', notifications)
    db.commit()
    return path


def loaded(path, notified=True):
    data = cm.load(path, start=START, end=END, count_notified=notified)
    return data, r2.context(data)


def test_stated_cadence_reads_a_number_and_a_unit_only():
    assert cd.stated_cadences('5분마다 확인해줘') == {300}
    assert cd.stated_cadences('every 15 minutes please') == {900}
    assert cd.stated_cadences('매시간 알려줘') == {3600}
    assert cd.stated_cadences('삼성전자 10주 사줘') == set()


def test_a_notified_when_needed_run_counts_as_delivered_only_under_the_correction(tmp_path):
    rows = [('w', 'owner-request', 300, 'window', 'scheduled', None, None, 1)]
    path = store(tmp_path, rows, [('j0', 'w', 0, 'none')], notifications=[('j0', 'preparation_notify', 'sent', '')])
    assert cm.load(path, start=START, end=END)['runs'][0]['delivered'] is False
    run = cm.load(path, start=START, end=END, count_notified=True)['runs'][0]
    assert run['delivered'] is True and run['notified'] is True


def test_r2a_never_backs_off_a_row_that_can_place_an_effect(tmp_path):
    rows = [('pay', 'owner-request', 300, 'window', 'scheduled', None, None, 1),
            ('ai', 'owner-work', 300, 'window', 'scheduled', None, None, 1)]
    runs = [(f'{rid}{i}', rid, i * 300 + (0 if rid == 'pay' else 1), 'none') for i in range(6) for rid in ('pay', 'ai')]
    data, ctx = loaded(store(tmp_path, rows, runs))
    skipped = r2.r2a_effect_safe_backoff(data['runs'], data, ctx, k=1, ceiling=4)
    assert skipped and all(j.startswith('ai') for j in skipped)


def test_r2b_slows_an_ai_chosen_cadence_only_while_its_results_go_unanswered(tmp_path):
    rows = [('ai', 'owner-work', 300, 'window', 'scheduled', 'w1', None, 1),
            ('said', 'owner-work', 300, 'window', 'scheduled', 'w2', None, 1)]
    runs = [(f'{rid}{i}', rid, i * 300 + (0 if rid == 'ai' else 1), 'sent') for i in range(8) for rid in ('ai', 'said')]
    owner = [('w1', -10, 'watch it', None), ('w2', -10, '5분마다 봐줘', None)]
    data, ctx = loaded(store(tmp_path, rows, runs, owner=owner))
    assert ctx['ai_cadence'] == {'ai'}                  # the owner stated the other row's cadence
    skipped = r2.r2b_cadence_floor(data['runs'], data, ctx, floor_seconds=900, unanswered=2)
    assert skipped == {'ai2', 'ai3', 'ai5', 'ai6'}
    # The owner's follow-up linked to ai1 resets the streak: the row keeps its own cadence longer.
    other = tmp_path / 'acted'
    other.mkdir()
    data, ctx = loaded(store(other, rows, runs, owner=owner + [('f', 320, 'why?', 'ai1')]))
    assert r2.r2b_cadence_floor(data['runs'], data, ctx, floor_seconds=900, unanswered=2) == {'ai4', 'ai5', 'ai7'}


def test_r2d_versions_any_owner_replacement_and_the_next_owner_work_in_the_same_line(tmp_path):
    rows = [('a', 'owner-request', 300, 'window', 'cancelled', None, 'L', 100),
            ('b', 'owner-request', 900, 'window', 'cancelled', 'w1', 'L', 200),   # lineage, other schedule
            ('c', 'owner-work', 300, 'window', 'cancelled', 'w2', 'L', 3000),    # 100 s after b ended
            ('d', 'owner-request', 300, 'window', 'cancelled', 'w3', 'M', 9000),  # other line
            ('e', 'owner-request', 300, 'window', 'cancelled', None, None, 50000)]  # owner stop, nothing follows
    db_rows = [r[:7] + (r[7],) for r in rows]
    path = store(tmp_path, db_rows, [], owner=[('w1', 0, '', None), ('w2', 0, '', None), ('w3', 0, '', None)],
                 events=[('b', 'preparation_lineage', 'replaced', json.dumps({'replaces': 'a'}), START + 100)])
    db = sqlite3.connect(path)
    db.execute('UPDATE preparations SET created_at=? WHERE id=?', (START + 300, 'c'))
    db.execute('UPDATE preparations SET created_at=? WHERE id=?', (START + 400, 'd'))
    db.commit()
    data, ctx = loaded(path)
    assert r2.r2d_broad_versions(data, ctx) == {'a': 'b', 'b': 'c'}
    metrics, guard = cr.replay(data, ctx, [('R2D', {})], days=7)
    assert metrics['M3_recurring_ended'] == 3 and guard['versioned_rows'] == 2


def test_a_lost_result_the_owner_acted_on_fails_the_round2_guard(tmp_path):
    rows = [('ai', 'owner-work', 300, 'window', 'scheduled', None, None, 1)]
    runs = [(f'j{i}', 'ai', i * 300, 'sent') for i in range(4)]
    data, ctx = loaded(store(tmp_path, rows, runs, owner=[('f', 650, 'ok', 'j2')]))
    metrics, guard = cr.replay(data, ctx, [('C4', {'cap': 2})], days=7)
    assert guard['acted_on_delivered_runs'] == 1 and guard['acted_on_deliveries_lost'] == 1
    check = cr.verdict(cm.summarize(data, days=7), metrics, {**guard, 'affected_runs': 25})
    assert check['guard_checks']['acted_on_deliveries_lost_le_2pct'] is False


def test_the_held_out_verdict_uses_the_frozen_parameters_under_both_delivery_definitions(tmp_path):
    rows = [('ai', 'owner-work', 300, 'window', 'scheduled', None, None, 1)]
    path = store(tmp_path, rows, [(f'j{i}', 'ai', i * 300, 'none') for i in range(6)])
    frozen = {'candidates': {'R2D': {'params': {}}, 'R2A': {'params': {'k': 1, 'ceiling': 4}},
                             'R2B': {'params': {'floor_seconds': 900, 'unanswered': 2}}}}
    out = r2.run_heldout(path, START, END, frozen)
    assert out['frozen_params']['R2A'] == {'k': 1, 'ceiling': 4}
    for label in ('corrected_delivery', 'round1_delivery'):
        r2a = out[label]['candidates']['R2A']
        assert r2a['guard']['skipped_runs'] == 4             # j1, then j3-j5 after the doubling
        assert r2a['check']['verdict'] == 'insufficient'     # fewer than 20 affected runs
        assert out[label]['combination_adopted'] == {'order': []}
