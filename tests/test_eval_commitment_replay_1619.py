import json
import sqlite3

from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_replay as cr

START = 1_800_000_000.0            # 2027-01-15 17:00 KST
MIDNIGHT = 7 * 3600                # seconds from START to the next KST midnight
END = START + 7 * 86400
CHAT = ('telegram:g', 7)


def store(tmp_path, rows, runs, *, owner_msgs=(), events=(), notifications=(), name='copy.db'):
    """rows: (id, accepted_by, every_seconds, recurrence, state, window_terms, created_from);
    runs: (job_id, row_id, offset_seconds, delivery). Each run makes one engine call."""
    path = tmp_path / name
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE preparations (id TEXT, accepted_by TEXT, line_id TEXT, piece_of TEXT, every_seconds INT,
            recurrence TEXT, state TEXT, created_at REAL, window_terms TEXT, rule_start REAL, created_from TEXT);
        CREATE TABLE jobs (id TEXT, request_key TEXT, created REAL, status TEXT, delivery TEXT, owner_typed INT,
            channel TEXT, chat_id INT);
        CREATE TABLE tool_events (job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
        CREATE TABLE telegram_turns (job_id TEXT, created REAL);
        CREATE TABLE telegram_notifications (job_id TEXT, state TEXT);
        CREATE TABLE line_decisions (id TEXT, state TEXT);
    ''')
    for rid, accepted, every, recurrence, state, terms, source in rows:
        db.execute('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (rid, accepted, None, None, every, recurrence, state, START, terms, START, source))
    for job, rid, offset, delivery in runs:
        db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)',
                   (job, f'preparation:{rid}:{offset}', START + offset, 'succeeded', delivery, 0, *CHAT))
        db.execute("INSERT INTO tool_events VALUES (?,'subscription_engine','succeeded',?,?)",
                   (job, json.dumps({'usage': {'input_tokens': 10}}), START + offset))
    for i, offset in enumerate(owner_msgs):
        db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)',
                   (f'owner{i}', f'tg:{i}', START + offset, 'succeeded', 'sent', 1, *CHAT))
    db.executemany('INSERT INTO tool_events VALUES (?,?,?,?,?)', events)
    db.executemany('INSERT INTO telegram_notifications VALUES (?,?)', notifications)
    db.commit()
    return path


def loaded(path):
    data = cm.load(path, start=START, end=END)
    return data, cr.context(data)


WATCH = ('w', 'owner-request', 300, 'window', 'delivered', None, None)


def test_c1_backs_off_quiet_slots_doubling_to_the_ceiling_and_resets_on_news(tmp_path):
    runs = [(f'j{i}', 'w', i * 300, 'sent' if i == 6 else 'none') for i in range(10)]
    data, ctx = loaded(store(tmp_path, [WATCH], runs))
    # j0 quiet: skip 1 (j1). j2 quiet: skip 3 (j3-j5). j6 delivers: reset. j7 quiet: skip j8. j9 quiet.
    assert cr.c1_quiet_backoff(data['runs'], data, ctx, k=1, ceiling=4) == {'j1', 'j3', 'j4', 'j5', 'j8'}
    assert cr.c1_quiet_backoff(data['runs'], data, ctx, k=1, ceiling=2) == {'j1', 'j3', 'j5', 'j8'}
    # k=3: j2 ends the third quiet run (skip j3); j4 doubles (skip j5-j7, hiding j6's delivery); j8 resets.
    assert cr.c1_quiet_backoff(data['runs'], data, ctx, k=3, ceiling=4) == {'j3', 'j5', 'j6', 'j7'}
    _, late = cr.replay(data, ctx, [('C1', {'k': 3, 'ceiling': 4})], days=7)
    assert late['owner_row_deliveries_lost'] == 1      # j8 starts two cadences after j6
    metrics, guard = cr.replay(data, ctx, [('C1', {'k': 1, 'ceiling': 4})], days=7)
    assert metrics['unattended_runs'] == 5 and guard['skipped_runs'] == 5
    assert 'owner_row_deliveries_lost' not in guard and 'owner_row_deliveries_delayed' not in guard


def test_c1_never_skips_a_promised_report_slot(tmp_path):
    runs = [(f'j{i}', 'w', i * 300, 'none') for i in range(6)]
    terms = json.dumps({'report_seconds': 900})
    data, ctx = loaded(store(tmp_path, [('w', 'owner-request', 300, 'window', 'delivered', terms, None)], runs))
    assert ctx['promised'] == {'j3'}                    # the first run after the 900 s boundary
    skipped = cr.c1_quiet_backoff(data['runs'], data, ctx, k=1, ceiling=4)
    assert 'j3' not in skipped and {'j1', 'j4'} <= skipped


def test_a_recorded_promised_report_reason_marks_its_run(tmp_path):
    reason = ('j1', 'preparation', 'succeeded', json.dumps({'reason': 'promised-report-due'}), START + 300)
    data, ctx = loaded(store(tmp_path, [WATCH], [('j0', 'w', 0, 'none'), ('j1', 'w', 300, 'none')], events=[reason]))
    assert ctx['promised'] == {'j1'}


def test_a_skipped_effect_with_no_kept_run_within_one_cadence_is_lost(tmp_path):
    runs = [(f'j{i}', 'w', i * 300, 'none') for i in range(6)]
    effect = ('j3', 'api_dispatch', 'observed', json.dumps({'effect': 'order'}), START + 900)
    data, ctx = loaded(store(tmp_path, [WATCH], runs, events=[effect]))
    metrics, guard = cr.replay(data, ctx, [('C1', {'k': 1, 'ceiling': 4})], days=7)
    assert guard['effect_runs_lost'] == 1 and metrics['G_effect_runs'] == 0


def test_c2_pauses_only_unanswered_self_set_rows(tmp_path):
    rows = [('s', 'owner-work', 3600, 'window', 'cancelled', None, None),
            ('o', 'owner-request', 3600, 'window', 'cancelled', None, None),
            ('e', 'day-plan', 3600, 'window', 'cancelled', None, None)]
    runs = []
    for i in range(5):
        runs += [(f'e{i}', 'e', i * 3600 + 100, 'sent'), (f's{i}', 's', i * 3600 + 140, 'sent'),
                 (f'o{i}', 'o', i * 3600 + 150, 'sent')]
    # The owner writes 30 s after each of e's results, before s's results arrive.
    data, ctx = loaded(store(tmp_path, rows, runs, owner_msgs=[i * 3600 + 130 for i in range(5)]))
    skipped = cr.c2_unacknowledged_pause(data['runs'], data, ctx, n=2, window_hours=0.02)
    assert skipped == {'s2', 's3', 's4'}               # e engaged; o is owner-accepted and never pauses
    assert cr.c2_unacknowledged_pause(data['runs'], data, ctx, n=2, window_hours=2) == set()


def test_c2_counts_a_button_act_or_reaction_as_engagement(tmp_path):
    rows = [('s', 'owner-work', 3600, 'window', 'cancelled', None, None)]
    runs = [(f's{i}', 's', i * 3600, 'sent') for i in range(4)]
    path = store(tmp_path, rows, runs, notifications=[('s1', 'preparation_accepted'), ('s3', 'sent')],
                 events=[('s2', 'owner_reaction', 'observed', '{}', START)])
    data, ctx = loaded(path)
    assert cr.c2_unacknowledged_pause(data['runs'], data, ctx, n=2, window_hours=1) == set()
    assert ctx['acted'] == {'s1', 's2'}


def test_c3_a_same_schedule_owner_replacement_is_a_version_not_a_cancellation(tmp_path):
    rows = [('old', 'owner-request', 900, 'window', 'cancelled', None, None),
            ('new', 'owner-request', 900, 'window', 'cancelled', None, 'typed'),
            ('stop', 'owner-request', 900, 'window', 'cancelled', None, None),
            ('other', 'owner-request', 300, 'window', 'cancelled', None, 'typed')]
    lineage = [('new', 'preparation_lineage', 'replaced', json.dumps({'replaces': 'old'}), START + 15),
               ('other', 'preparation_lineage', 'replaced', json.dumps({'replaces': 'stop'}), START + 15)]
    path = store(tmp_path, rows, [('j1', 'old', 10, 'sent'), ('j2', 'new', 20, 'sent')], events=lineage)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO jobs VALUES ('typed','tg:x',?,'succeeded','sent',1,'telegram:g',7)", (START,))
    db.commit()
    data, ctx = loaded(path)
    assert cr.versions(data, ctx) == {'old': 'new'}     # a changed schedule stays a cancellation
    base = cm.summarize(data, days=7)
    metrics, guard = cr.replay(data, ctx, [('C3', {})], days=7)
    assert base['M3_recurring_ended'] == 4 and metrics['M3_recurring_ended'] == 3
    assert guard['versioned_rows'] == 1 and guard['affected_runs'] == 2
    assert base['M2_runs_per_owner_commitment_day'] == 1.0
    assert metrics['M2_runs_per_owner_commitment_day'] == 2.0  # one commitment that day, not two


def test_c3_needs_an_owner_instruction(tmp_path):
    rows = [('old', 'owner-work', 900, 'window', 'cancelled', None, None),
            ('new', 'owner-work', 900, 'window', 'cancelled', None, 'ai-run')]
    lineage = [('new', 'preparation_lineage', 'replaced', json.dumps({'replaces': 'old'}), START + 15)]
    data, ctx = loaded(store(tmp_path, rows, [], events=lineage))
    assert cr.versions(data, ctx) == {}


def test_c4_caps_a_commitments_daily_calls(tmp_path):
    rows = [('w', 'owner-request', 600, 'window', 'delivered', None, None)]
    runs = [('j0', 'w', 0, 'none'), ('j1', 'w', 600, 'sent'), ('j2', 'w', 86400, 'none')]
    data, ctx = loaded(store(tmp_path, rows, runs))
    assert cr.c4_call_cap(data['runs'], data, ctx, cap=1) == {'j1'}
    _, guard = cr.replay(data, ctx, [('C4', {'cap': 1})], days=7)
    assert guard['owner_row_deliveries_lost'] == 1     # the next kept run is a day later, past one cadence


def test_a_delayed_delivery_is_carried_by_the_next_kept_run(tmp_path):
    rows = [('w', 'owner-request', 900, 'window', 'delivered', None, None)]
    runs = [('j0', 'w', MIDNIGHT - 1200, 'none'), ('j1', 'w', MIDNIGHT - 300, 'sent'),
            ('j2', 'w', MIDNIGHT + 100, 'none')]
    data, ctx = loaded(store(tmp_path, rows, runs))
    metrics, guard = cr.replay(data, ctx, [('C4', {'cap': 1})], days=7)
    assert guard['owner_row_deliveries_delayed'] == 1 and 'owner_row_deliveries_lost' not in guard
    assert metrics['unattended_runs'] == 2 and metrics['G_owner_row_delivered_share'] == 0.5


def test_verdict_applies_the_pre_registered_rule():
    base = {m: 1.0 for m in cr.METRICS}
    better = {**base, 'M2_runs_per_owner_commitment_day': 0.7}
    guard = {'affected_runs': 25, 'owner_row_delivered_runs': 100, 'owner_row_deliveries_delayed': 10}
    assert cr.verdict(base, better, guard)['verdict'] == 'adopted'
    assert cr.verdict(base, better, {**guard, 'affected_runs': 19})['verdict'] == 'insufficient'
    assert cr.verdict(base, better, {**guard, 'owner_row_deliveries_lost': 3})['verdict'] == 'rejected'
    assert cr.verdict(base, better, {**guard, 'owner_row_deliveries_delayed': 11})['verdict'] == 'rejected'
    assert cr.verdict(base, better, {**guard, 'effect_runs_lost': 1})['verdict'] == 'rejected'
    assert cr.verdict(base, better, {**guard, 'report_promises_skipped': 1})['verdict'] == 'rejected'
    assert cr.verdict(base, {**better, 'M1_self_set_run_share': 1.06}, guard)['verdict'] == 'rejected'
    assert cr.verdict(base, better, {**guard, 'owner_rows_silenced': 1})['verdict'] == 'rejected'
    assert cr.verdict(base, {**base, 'M2_runs_per_owner_commitment_day': 0.81}, guard)['verdict'] == 'rejected'
