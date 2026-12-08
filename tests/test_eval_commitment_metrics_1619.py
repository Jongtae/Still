import json
import sqlite3

from agentos_eval import commitment_metrics as cm

DAY = 86400
END = 1_800_000_000.0


def store(tmp_path):
    path = tmp_path / 'copy.db'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE preparations (id TEXT, accepted_by TEXT, line_id TEXT, piece_of TEXT, every_seconds INT,
                                   recurrence TEXT, state TEXT, created_at REAL);
        CREATE TABLE jobs (id TEXT, request_key TEXT, created REAL, status TEXT, delivery TEXT, owner_typed INT);
        CREATE TABLE tool_events (job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
        CREATE TABLE line_decisions (id TEXT, state TEXT);
    ''')
    t = END - DAY
    db.executemany('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?)', [
        ('own', 'owner-request', 'L1', None, 300, None, 'cancelled', t),
        ('piece', 'line-piece-owner', None, 'preparation:own:1', None, None, 'delivered', t),
        ('self', 'owner-work', None, None, 300, None, 'delivered', t),
    ])
    db.executemany('INSERT INTO jobs VALUES (?,?,?,?,?,?)', [
        ('j1', 'preparation:own:1', t, 'succeeded', 'sent', 0),
        ('j2', 'preparation:piece:2', t + 60, 'succeeded', 'none', 0),
        ('j3', 'preparation:self:3', t + 120, 'succeeded', 'none', 0),
        ('j4', 'preparation:self:4', t + 180, 'succeeded', 'none', 0),
        ('owner', 'tg:x', t, 'succeeded', 'sent', 1),
    ])
    usage = json.dumps({'usage': {'input_tokens': 100}})
    db.executemany('INSERT INTO tool_events VALUES (?,?,?,?,?)', [
        ('j1', 'subscription_engine', 'succeeded', usage, t),
        ('j2', 'subscription_engine', 'succeeded', usage, t),
        ('j2', 'orchestrator', 'planned', '{}', t),
        ('j3', 'api_dispatch', 'observed', json.dumps({'evidence': {'effect': 'payment'}}), t),
        ('j4', 'subscription_engine', 'succeeded', usage, t),
    ])
    db.execute("INSERT INTO line_decisions VALUES ('d1','pending')")
    db.commit()
    return path


def test_metrics_count_runs_by_who_set_them_and_what_reached_the_owner(tmp_path):
    m = cm.measure(store(tmp_path), end=END, days=2)
    assert m['unattended_runs'] == 4                      # the owner-typed Work is not a run
    assert m['M1_self_set_run_share'] == 0.75             # piece and self rows were not owner acts
    assert m['M1_runs_by_accepted_by'] == {'owner-work': 2, 'owner-request': 1, 'line-piece-owner': 1}
    assert m['M2_runs_per_owner_commitment_day'] == 4.0   # the piece joins its owner row's line group
    assert m['M3_recurring_ended'] == 2 and m['M3_cancelled_share'] == 0.5  # 'delivered' is ended, not active
    assert m['M4_quiet_run_share'] == 0.5                 # j2, j4: nothing sent, no effect
    assert m['M4_quiet_call_share'] == 0.75
    assert m['G_effect_runs'] == 1                        # a nested effect counts
    assert m['G_owner_row_delivered_share'] == 1.0
    assert m['M5_uncapped_call_share'] == 1.0 and m['M5_decisions_pending'] == '1/1'


def test_a_call_unit_cap_event_marks_its_run_capped(tmp_path):
    path = store(tmp_path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO tool_events VALUES ('j2', ?, 'admitted', '{}', ?)", (cm.CALL_CAP_TOOL, END - DAY))
    db.commit()
    assert cm.measure(path, end=END, days=2)['M5_uncapped_call_share'] == 0.5


def test_uncached_input_is_one_convention_across_engines():
    assert cm.uncached_input({'input_tokens': 1000, 'cached_input_tokens': 900}) == 100   # Codex CLI: includes cached
    assert cm.uncached_input({'input_tokens': 4, 'cache_read_input_tokens': 900}) == 4    # Claude Code / ACP: net of cache
    assert cm.uncached_input({'input_tokens': 5, 'cached_input_tokens': 9}) == 0
    assert cm.uncached_input({}) == 0
