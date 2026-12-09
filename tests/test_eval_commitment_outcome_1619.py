import json
import sqlite3

from agentos_eval import commitment_outcome as co

DAY = 86400
END = 1_800_000_000.0


def ev(job, tool, status, at, **detail):
    return (job, tool, status, json.dumps(detail), at)


def store(tmp_path):
    path = tmp_path / 'copy.db'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE preparations (id TEXT, accepted_by TEXT, line_id TEXT, piece_of TEXT, every_seconds INT,
                                   recurrence TEXT, state TEXT, created_at REAL);
        CREATE TABLE jobs (id TEXT, request_key TEXT, created REAL, status TEXT, delivery TEXT, owner_typed INT);
        CREATE TABLE tool_events (job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
    ''')
    t = END - DAY
    db.executemany('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?)', [
        ('own', 'owner-request', 'L1', None, 300, None, 'scheduled', t),   # can act
        ('check', 'line-piece', 'L1', None, 300, None, 'scheduled', t),    # same line, no payment standing
        ('other', 'dream', 'L2', None, 300, None, 'scheduled', t),         # no commanded row: not counted
    ])
    db.executemany('INSERT INTO jobs VALUES (?,?,?,?,?,?)', [
        ('placed', 'preparation:own:1', t, 'succeeded', 'sent', 0),
        ('silent', 'preparation:own:2', t + 60, 'succeeded', 'none', 0),
        ('told', 'preparation:own:3', t + 120, 'succeeded', 'sent', 0),
        ('unable', 'preparation:check:1', t + 180, 'succeeded', 'sent', 0),
        ('dream', 'preparation:other:1', t + 240, 'succeeded', 'sent', 0),
    ])
    db.executemany('INSERT INTO tool_events VALUES (?,?,?,?,?)', [
        ev('placed', 'payment_autonomy', 'authorized', t),
        ev('placed', 'api_dispatch', 'observed', t + 1, evidence={'effect': 'payment'}),
        ev('placed', 'orchestrator', 'evaluated', t + 2, outcome='reached'),
        ev('silent', 'code_run', 'failed', t + 60, code='code_run_argument_invalid', retry='permanent'),
        ev('silent', 'public_page_read', 'failed', t + 61, code='transient_failure', retry='transient'),
        ev('silent', 'orchestrator', 'evaluated', t + 62, outcome='not_reached'),
        ev('silent', 'orchestrator', 'evaluated', t + 63, outcome='reached'),
        ev('told', 'orchestrator', 'evaluated', t + 120, outcome='reached'),
        ev('unable', 'browser_click', 'failed', t + 180, code='unattended_run', retry='permanent'),
        ev('dream', 'code_run', 'failed', t + 240, code='code_run_argument_invalid', retry='permanent'),
    ])
    db.commit()
    return path


def test_outcome_counts_effects_inaction_and_still_refusals_of_commanded_groups(tmp_path):
    m = co.outcome(store(tmp_path), end=END, days=2)
    assert m['commanded_groups'] == 1 and m['runs'] == 4      # the dream line has no row that may act
    assert m['O1_effects'] == 1 and m['O1_group_days_with_effect'] == '1/1'
    assert m['O2_reached_owner_runs'] == 3 and m['O2_notifications_per_effect'] == 3.0
    assert m['O3_unable_runs'] == 1 and m['O3_unable_run_share'] == 0.25
    assert m['O4_still_refusals'] == 2                         # Still's own codes, not the transient read
    assert m['O4_top_refusals'] == {'code_run:code_run_argument_invalid': 1, 'browser_click:unattended_run': 1}
    assert m['O5_able_runs'] == 3 and m['O5_able_no_attempt'] == 2
    assert m['O5_silent_inaction_judged_reached'] == 1         # 'told' delivered; only 'silent' is silent
    assert m['G_effect_without_authority_record'] == 0


def test_an_effect_without_an_authority_record_is_flagged(tmp_path):
    path = store(tmp_path)
    db = sqlite3.connect(path)
    db.execute("DELETE FROM tool_events WHERE job_id='placed' AND tool='payment_autonomy'")
    db.commit()
    assert co.outcome(path, end=END, days=2)['G_effect_without_authority_record'] == 1
