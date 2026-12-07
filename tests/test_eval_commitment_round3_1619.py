import json
import sqlite3

from agentos_eval import commitment_replay as cr
from agentos_eval import commitment_round2 as r2
from agentos_eval import commitment_round3 as r3
from test_eval_commitment_round2_1619 import END, START, loaded, store



def test_lifetime_stops_an_unanswered_ai_set_row_after_its_days_and_spares_acted_on_and_effect_rows(tmp_path):
    rows = [('ai', 'owner-work', 21600, 'window', 'scheduled', None, None, 1),
            ('acted', 'owner-work', 21600, 'window', 'scheduled', None, None, 1),
            ('fx', 'owner-work', 21600, 'window', 'scheduled', None, None, 1),
            ('own', 'owner-request', 21600, 'window', 'scheduled', None, None, 1)]
    runs = [(f'{rid}{i}', rid, i * 21600 + n, 'sent') for i in range(12) for n, rid in enumerate(('ai', 'acted', 'fx', 'own'))]
    effect = ('fx0', 'browser', 'succeeded', json.dumps({'effect': 'order'}), START + 2)
    data, ctx = loaded(store(tmp_path, rows, runs, owner=[('f', 3600, 'ok', 'acted0')], events=[effect]))
    skipped = r3.r3l_lifetime(data['runs'], data, ctx, days=1)
    # created at START+1; runs 0-4 fall inside the first day, 5-11 come after it.
    assert skipped == {f'ai{i}' for i in range(5, 12)}
    assert len(r3.r3l_lifetime(data['runs'], data, ctx, days=2)) == 3


def test_lifetime_keeps_a_promised_report_slot(tmp_path):
    rows = [('ai', 'owner-work', 21600, 'window', 'scheduled', None, None, 1)]
    runs = [(f'ai{i}', 'ai', i * 21600, 'none') for i in range(8)]
    reason = ('ai6', 'preparation', 'succeeded', json.dumps({'reason': 'promised-report-due'}), START + 6 * 21600)
    data, ctx = loaded(store(tmp_path, rows, runs, events=[reason]))
    assert r3.r3l_lifetime(data['runs'], data, ctx, days=1) == {'ai5', 'ai7'}


def test_floor_without_engagement_slows_only_ai_chosen_cadences(tmp_path):
    rows = [('ai', 'owner-work', 300, 'window', 'scheduled', 'w1', None, 1),
            ('said', 'owner-work', 300, 'window', 'scheduled', 'w2', None, 1)]
    runs = [(f'{rid}{i}', rid, i * 300 + (0 if rid == 'ai' else 1), 'sent') for i in range(8) for rid in ('ai', 'said')]
    owner = [('w1', -10, 'watch it', None), ('w2', -10, '5분마다 봐줘', None), ('f', 320, 'why?', 'ai1')]
    data, ctx = loaded(store(tmp_path, rows, runs, owner=owner))
    # An owner act does not restore the cadence here (unlike R2B).
    assert r3.r3f_floor(data['runs'], data, ctx, floor_seconds=900) == {'ai1', 'ai2', 'ai4', 'ai5', 'ai7'}


def test_off_hours_skips_slots_outside_the_learned_span_and_leaves_round_the_clock_rows(tmp_path):
    # START is 17:00 KST. 'day' delivers only at 17:00 and 18:00 on its first day; 'all' delivers every hour.
    rows = [('day', 'owner-request', 3600, 'window', 'scheduled', None, None, 1),
            ('all', 'owner-request', 3600, 'window', 'scheduled', None, None, 1)]
    runs = [(f'day{i}', 'day', i * 3600, 'sent' if i in (0, 1) else 'none') for i in range(72)]
    runs += [(f'all{i}', 'all', i * 3600 + 1, 'sent') for i in range(72)]
    data, ctx = loaded(store(tmp_path, rows, runs))
    skipped = r3.r3h_off_hours(data['runs'], data, ctx, learn_days=1, margin=0)
    kept_after_learning = {f'day{i}' for i in range(24, 72)} - skipped
    assert kept_after_learning == {'day24', 'day25', 'day48', 'day49'}
    assert not any(j.startswith('all') for j in skipped)
    assert len(r3.r3h_off_hours(data['runs'], data, ctx, learn_days=1, margin=1)) == 48 - 8


def test_widened_versions_match_the_same_channel_across_lines_within_the_window(tmp_path):
    rows = [('a', 'owner-request', 300, 'window', 'cancelled', None, 'L', 100),
            ('b', 'owner-request', 900, 'window', 'cancelled', 'w1', 'M', 5000)]
    path = store(tmp_path, rows, [], owner=[('w1', 0, '', None)])
    db = sqlite3.connect(path)
    db.execute('UPDATE preparations SET created_at=? WHERE id=?', (START + 100 + 45 * 60, 'b'))  # 45 min later
    db.commit()
    data, ctx = loaded(path)
    assert r2.r2d_broad_versions(data, ctx) == {}                                   # R2D: other line
    assert r2.r2d_broad_versions(data, ctx, window=1800, line_or_channel=True) == {}  # outside 30 min
    assert r2.r2d_broad_versions(data, ctx, window=3600, line_or_channel=True) == {'a': 'b'}
    metrics, guard = cr.replay(data, ctx, r3.policies_for(['M3-W60']), days=7)
    assert guard['versioned_rows'] == 1 and metrics['M3_recurring_ended'] == 1


def test_policies_run_versioner_then_r2a_then_skips_and_shortlist_needs_zero_extra_losses():
    assert r3.policies_for(['M4-N1m0', 'M3-W30']) == [
        ('R3V', {'window': 1800, 'line_or_channel': True}), r3.R2A, ('R3H', {'learn_days': 1, 'margin': 0})]
    base = {m: 1.0 for m in cr.METRICS}
    better = {**base, 'M4_quiet_call_share': 0.6}
    ok = r3.compare(base, {}, better, {}, r3.TARGETS['M4'])
    assert ok['shortlisted'] and ok['target_gain'] == 0.4
    assert not r3.compare(base, {}, better, {'acted_on_deliveries_lost': 1}, r3.TARGETS['M4'])['shortlisted']
    assert not r3.compare(base, {}, {**better, 'M1_self_set_run_share': 1.06}, {}, r3.TARGETS['M4'])['shortlisted']
    assert not r3.compare(base, {}, {**base, 'M4_quiet_call_share': 0.75}, {}, r3.TARGETS['M4'])['shortlisted']


def test_portfolio_runs_every_variant_against_r2a_alone(tmp_path):
    rows = [('ai', 'owner-work', 300, 'window', 'scheduled', None, None, 1)]
    path = store(tmp_path, rows, [(f'j{i}', 'ai', i * 300, 'none') for i in range(6)])
    out = r3.run_portfolio(str(path), START, END, processes=1)
    assert set(out['variants']) == set(r3.VARIANTS)
    assert out['R2A_alone']['guard']['skipped_runs'] == 4
    assert all('additional_losses_vs_R2A' in v for v in out['variants'].values())
    assert out['period']['days'] == 7
