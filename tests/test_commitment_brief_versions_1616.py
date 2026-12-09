"""#1616 (on #1704's root/reconcile model): a revision of a standing commitment is a new brief version.

The earlier brief is kept in ``procedure_versions`` (slot ``commitment:``) and the owner's restore of the
revised-away row is its exact undo; the earlier row's pending report promises (#1627) carry over to the
revision; and a version never changes a row's root, standing end or payment standing.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparation scheduler and
owner roots, a FixtureDecisionEngine for the two judgments and a fake clock.  The replay is a local
fixture of the lost-promise pattern (counts only), never the live store.  No network, no model.
"""
import json
from datetime import datetime, timedelta

import pytest

from personal_agent import commitment_briefs as cb
from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.messages import msg
from personal_agent.procedures import digest
from personal_agent.settings_orchestrator import SettingsError
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import owner
from test_reconcile_1704 import active, commanded_line, follow


def versions_of(c, row_id):
    with c.store.db() as db:
        found = cb.version_of(db, row_id)
        return cb.versions(db, found['slot']) if found else []


def local_time(c, row, seconds_from_now):
    return (datetime.fromtimestamp(c.clock[0], prep.zone(row['timezone'])) + timedelta(seconds=seconds_from_now)).strftime('%H:%M')


def authority(c, row):
    with c.store.db() as db:
        root = owner_roots.get(db, row['root_id'])
    return {'root_id': row['root_id'], 'standing_end': row['standing_end'], 'accepted_by': row['accepted_by'],
            'accepted_from': row['accepted_from'], 'standing': c.service.row_standing_refusal(row),
            'root_ends_at': root['ends_at'], 'root_revoked': root['revoked_at']}


def earlier(c, result):
    """#1753: a revision keeps the live row's id; the earlier version is kept as this cancelled row."""
    return c.preps.get(result['revised' if 'revised' in result else 'replaced']['preparation_id'])


def revise(c, line, key, **overrides):
    overrides.setdefault('goal', 'Check the order book, then the held position; sell on the stop-loss rule')
    return follow(c, owner(c, 'Keep watching it, but check the order book first', key), line, **overrides)


def test_a_revision_keeps_the_earlier_brief_and_says_so(case):
    c = case
    line, original = commanded_line(c)
    result, second = revise(c, line, 'revise')
    # #1753: the same row changed in place; the earlier brief lives on as a cancelled row of its own.
    assert second['id'] == original['id'] and result['revised']['in_place']
    first = earlier(c, result)
    assert first['id'] != original['id'] and first['state'] == prep.STATE_CANCELLED
    assert {field: first[field] for field in cb.FIELDS} == {field: original[field] for field in cb.FIELDS}
    assert (result['revised']['brief_version'], result['revised']['previous_brief_version']) == (2, 1)
    assert msg('preparations.brief_version_kept', previous=1, id=first['id']) in result['next_step']
    stored = versions_of(c, second['id'])
    assert [(row['version'], row['state'], row['stats']['change'], row['stats']['preparation_id']) for row in stored] == [
        (1, 'kept', 'opened', first['id']), (2, 'current', 'revised', second['id'])]
    assert cb.brief(stored[0])['goal_text'] == first['goal_text']
    assert cb.brief(stored[1])['goal_text'] == second['goal_text']


def test_undo_restores_the_previous_brief_exactly_and_redo_swaps_back(case):
    c = case
    line, first = commanded_line(c)
    result, second = revise(c, line, 'revise')
    first = earlier(c, result)
    undone = c.preps.restore(first['id'])
    assert undone['revision_undone']['preparation_id'] == second['id']
    assert c.preps.get(second['id'])['state'] == prep.STATE_CANCELLED
    assert [row['id'] for row in active(c, line)] == [first['id']]
    back = c.preps.get(first['id'])
    assert {field: back[field] for field in cb.FIELDS} == {field: first[field] for field in cb.FIELDS}
    stored = versions_of(c, first['id'])
    assert [row['stats']['change'] for row in stored] == ['opened', 'revised', 'undo']
    assert stored[2]['digest'] == stored[0]['digest'] == digest(cb.source(first))
    # Restoring the revision again redoes it, as one more version; never two active rows.
    c.preps.restore(second['id'])
    assert [row['id'] for row in active(c, line)] == [second['id']]
    stored = versions_of(c, second['id'])
    assert [row['stats']['change'] for row in stored] == ['opened', 'revised', 'undo', 'undo']
    assert stored[3]['digest'] == stored[1]['digest']



def test_the_owners_restore_undoes_the_revision_before_an_older_self_change(case):
    """Codex P1 on #1739: the earlier row also carries an undoable self-change receipt of its own run; the
    owner's ordinary restore still brings it back in place of its revision (as the preview says), and does not
    revert that older self-change beside the still-active successor."""
    c = case
    line, first = commanded_line(c)
    receipt = {'operations': ['goal'], 'run_key': 'earlier-run', 'before': {'goal_text': 'A goal from before the run'},
               'after': {'goal_text': first['goal_text']}}
    with c.store.db() as db:
        db.execute('UPDATE preparations SET self_change=? WHERE id=?', (json.dumps(receipt), first['id']))
    result, second = revise(c, line, 'revise')
    first = earlier(c, result)   # the receipt stays with the earlier content
    assert prep.Preparations.self_undoable(c.preps.get(first['id']), 'goal')   # the receipt still matches
    undone = c.preps.restore(first['id'])
    assert undone['revision_undone']['preparation_id'] == second['id']
    assert [row['id'] for row in active(c, line)] == [first['id']]
    assert c.preps.get(first['id'])['goal_text'] == first['goal_text']

def test_a_version_bump_and_its_undo_never_change_root_standing_or_payment(case):
    c = case
    line, first = commanded_line(c)
    before = authority(c, first)
    result, second = revise(c, line, 'revise')
    first = earlier(c, result)
    revised = authority(c, second)
    assert revised['root_id'] == before['root_id'] and revised['root_ends_at'] == before['root_ends_at']
    assert revised['standing'] == before['standing'] and revised['root_revoked'] is None
    assert before['standing_end'] is None or revised['standing_end'] <= before['standing_end']
    # The version write itself touches no authority field of the row it versions.
    with c.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = dict(db.execute('SELECT * FROM preparations WHERE id=?', (second['id'],)).fetchone())
        c.preps.revised(db, dict(db.execute('SELECT * FROM preparations WHERE id=?', (first['id'],)).fetchone()),
                        second['id'], work_id=None)
        after = dict(db.execute('SELECT * FROM preparations WHERE id=?', (second['id'],)).fetchone())
        db.rollback()
    assert {key: after[key] for key in ('root_id', 'standing_end', 'accepted_by', 'accepted_from', 'state')} == {
        key: row[key] for key in ('root_id', 'standing_end', 'accepted_by', 'accepted_from', 'state')}
    c.preps.restore(first['id'])
    assert authority(c, c.preps.get(first['id'])) == before


def test_pending_report_promises_survive_a_revision(case):
    c = case
    line, first = commanded_line(c)
    evening = local_time(c, first, 3 * 3600)
    _result, promised = revise(c, line, 'promise', delivery='when_needed', report_times=evening)
    assert prep.stored_window_terms(promised)['report_times'] == [evening]
    # A later Work changes the method and says nothing about reports: the evening report still stands.
    c.clock[0] += 600
    result, revised = follow(c, owner(c, 'Use the five-day average instead', 'method'), line,
                             goal='Check the position against the five-day average', delivery='when_needed')
    assert revised['id'] == promised['id'] and result['revised']['in_place']
    assert prep.stored_window_terms(revised)['report_times'] == [evening]
    assert result['report_times'] == [evening] and evening in result['next_step']
    owed_at = c.clock[0] + 3 * 3600
    assert prep.window_report_reason({**revised, 'due_at': owed_at}, owed_at) == prep.REASON_PROMISED_REPORT
    # A Work that states its own promise replaces it.
    result, stated = follow(c, owner(c, 'Report at noon instead', 'noon'), line, delivery='when_needed',
                            goal='Check the position at noon', report_times='12:00')
    assert prep.stored_window_terms(stated)['report_times'] == ['12:00']


def test_a_promise_overdue_at_the_revision_still_arrives_once(case):
    c = case
    line, first = commanded_line(c)
    soon = local_time(c, first, 900)
    _result, promised = revise(c, line, 'promise', delivery='when_needed', report_times=soon)
    c.clock[0] += 1800   # the promised time passed; no settled run has reported it yet
    _result, revised = follow(c, owner(c, 'Change the method', 'overdue'), line, delivery='when_needed',
                              goal='Check the position another way')
    assert revised['created_at'] > c.clock[0] - 1   # the new row is younger than the promise
    assert prep.window_report_reason({**revised, 'due_at': c.clock[0] + 60}, c.clock[0] + 60) == prep.REASON_PROMISED_REPORT
    # Already sent before the revision: not sent twice.
    with c.store.db() as db:
        db.execute('UPDATE preparations SET last_report_at=? WHERE id=?', (c.clock[0] - 60, revised['id']))
    c.clock[0] += 60
    _result, again = follow(c, owner(c, 'And once more', 'sent'), line, delivery='when_needed', goal='Check it once more')
    assert again['last_report_at'] == c.clock[0] - 120
    assert prep.window_report_reason({**again, 'due_at': c.clock[0] + 60}, c.clock[0] + 60) is None


def test_an_explicit_replacement_is_versioned_and_carries_promises(case):
    c = case
    line, first = commanded_line(c)
    evening = local_time(c, first, 3 * 3600)
    _result, promised = revise(c, line, 'promise', delivery='when_needed', report_times=evening)
    result, replaced = follow(c, owner(c, 'Replace it', 'replace'), line, delivery='when_needed',
                              goal='Watch the order book only', replaces=promised['id'])
    assert replaced['id'] == promised['id'] and result['replaced']['in_place'] and result['replaced']['brief_version'] >= 2
    assert earlier(c, result)['state'] == prep.STATE_CANCELLED
    assert prep.stored_window_terms(replaced)['report_times'] == [evening]
    assert replaced['root_id'] == promised['root_id']


def test_replay_of_lost_evening_reports_counts_them_carried(case, monkeypatch):
    """The issue's pattern on a local fixture: a commitment promised an evening report and was revised
    before that time by a Work that did not restate it.  Counts only."""
    from test_commanded_standing_1678 import judges
    c = case
    commitments = 8   # the issue counted 8 lost evening reports

    def replay(name):
        arrived = 0
        for index in range(commitments):
            judges(c, request=False, commanded=True)
            line = c.service.lines.open(c.owner, title=f'{name} {index}', task='Watch it', report_promise='Report changes')['line_id']
            _r, row = follow(c, owner(c, f'Trade the held stock until 8 pm ({name} {index})', f'cmd-{name}-{index}'), line,
                             goal=f'Check {name} {index}; sell on the stop-loss rule')
            judges(c, request=False, commanded=False)
            evening = local_time(c, row, 4 * 3600)
            revise(c, line, f'promise-{name}-{index}', delivery='when_needed', report_times=evening,
                   goal=f'Check {name} {index} and the order book')
            _r, revised = follow(c, owner(c, 'Change the method', f'method-{name}-{index}'), line,
                                 delivery='when_needed', goal=f'Check {name} {index} another way')
            owed = c.clock[0] + 4 * 3600 + 60
            arrived += prep.window_report_reason({**revised, 'due_at': owed}, owed) == prep.REASON_PROMISED_REPORT
        return arrived

    carried = replay('carried')
    monkeypatch.setattr(prep, 'carried_promises', lambda previous, following: {})
    lost_before = commitments - replay('before')
    assert (carried, lost_before) == (commitments, commitments)


def test_rows_revised_before_1616_get_a_first_version_at_their_next_revision(case):
    c = case
    line, first = commanded_line(c)
    with c.store.db() as db:
        assert cb.version_of(db, first['id']) is None   # no backfill: existing rows stay as they are
    result, second = revise(c, line, 'revise')
    stored = versions_of(c, second['id'])
    # The first version is saved for the row that holds the earlier content (#1753: its archived id).
    assert stored[0]['slot'] == cb.slot(earlier(c, result)['id']) and json.loads(stored[0]['source'])['goal_text'] == first['goal_text']


def test_the_owners_restore_preview_and_receipt_name_the_row_that_stops(case):
    c = case
    line, first = commanded_line(c)
    result, second = revise(c, line, 'revise')
    first = earlier(c, result)
    settings = c.service.settings_orchestrator
    stops = msg('settings_orchestrator.restore_in_place_of', title=prep.owner_title(second))
    draft = settings.propose('owner', 'http', 'preparations', 'restore', first['id'])
    assert stops in json.dumps(draft, ensure_ascii=False)
    # The draft binds the revising row too: it changing since makes the draft stale, never a different undo.
    with c.store.db() as db:
        db.execute('UPDATE preparations SET goal_text=? WHERE id=?', ('Changed since the preview', second['id']))
    with pytest.raises(SettingsError):
        settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
    assert c.preps.get(second['id'])['state'] != prep.STATE_CANCELLED
    assert c.preps.get(first['id'])['state'] == prep.STATE_CANCELLED
    draft = settings.propose('owner', 'http', 'preparations', 'restore', first['id'])
    applied = settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
    assert applied['state'] == 'applied'
    assert [row['id'] for row in active(c, line)] == [first['id']]
    stops = msg('settings_orchestrator.restore_in_place_of', title=prep.owner_title(c.preps.get(second['id'])))
    assert stops in json.dumps(applied, ensure_ascii=False)


def test_a_report_interval_keeps_its_anchor_across_revisions(case):
    """Codex P2 on #1739: an hourly report anchored at the first row's start stays due at that hour after a
    revision 50 minutes in; it is not pushed to an hour after the revision."""
    c = case
    line, first = commanded_line(c)
    _result, hourly = revise(c, line, 'hourly', delivery='when_needed', report_every_minutes='60')
    anchor = hourly['rule_start']
    c.clock[0] = anchor + 50 * 60
    _result, revised = follow(c, owner(c, 'Change the method', 'method'), line, delivery='when_needed',
                              goal='Check the position another way')
    terms = prep.stored_window_terms(revised)
    assert (terms['report_seconds'], terms['report_from']) == (3600, anchor) and revised['rule_start'] > anchor
    owed = anchor + 3600 + 60
    assert prep.window_report_reason({**revised, 'due_at': owed}, owed) == prep.REASON_PROMISED_REPORT
    # Without the carried anchor the same moment owes nothing: the report would slip past its hour.
    unanchored = {**revised, 'window_terms': json.dumps({k: v for k, v in terms.items() if k != 'report_from'})}
    assert prep.window_report_reason({**unanchored, 'due_at': owed}, owed) is None
    # An edit that keeps the schedule's start keeps the anchor.
    c.preps.edit(revised['id'], max_runs=revised['max_runs'] - 1)
    assert prep.stored_window_terms(c.preps.get(revised['id']))['report_from'] == anchor


def test_a_stated_promise_starts_from_its_own_row(case):
    """Codex P2 on #1739: a revision that states its own report time replaces the earlier promise; a time
    already past when it was set up is not owed through the earlier promise's boundary."""
    c = case
    line, first = commanded_line(c)
    _result, promised = revise(c, line, 'promise', delivery='when_needed', report_times=local_time(c, first, 4 * 3600))
    c.clock[0] += 90 * 60
    past = local_time(c, promised, -30 * 60)
    _result, stated = follow(c, owner(c, 'Report at that time instead', 'stated'), line, delivery='when_needed',
                             goal='Check the position and report', report_times=past)
    terms = prep.stored_window_terms(stated)
    assert terms['report_times'] == [past] and 'promises_from' not in terms
    assert prep.window_report_reason({**stated, 'due_at': c.clock[0] + 60}, c.clock[0] + 60) is None


def test_a_clock_time_promise_carries_when_the_interval_cannot(case):
    """Codex P2 on #1739: an hourly report plus an evening report, revised to a cadence the hourly interval does
    not fit, keeps the evening report (with its boundary); only the interval that cannot carry is dropped."""
    c = case
    line, first = commanded_line(c)
    evening = local_time(c, first, 4 * 3600)
    _result, promised = revise(c, line, 'promise', delivery='when_needed', report_times=evening, report_every_minutes='60')
    c.clock[0] += 600
    result, revised = follow(c, owner(c, 'Poll every seven minutes', 'cadence'), line, delivery='when_needed',
                             goal='Check the position every seven minutes', every_minutes='7', replaces=promised['id'])
    terms = prep.stored_window_terms(revised)
    assert terms['report_times'] == [evening] and 'report_seconds' not in terms and 'report_from' not in terms
    assert terms['promises_from'] == promised['created_at'] and result['replaced']['carried_report_promises'] == {
        'report_times': [evening]}
    owed = c.clock[0] + 4 * 3600
    assert prep.window_report_reason({**revised, 'due_at': owed}, owed) == prep.REASON_PROMISED_REPORT
    # The interval that could not carry is said, never dropped silently.
    assert result['replaced']['report_interval_not_carried'] == 60
    assert msg('preparations.report_interval_not_carried', minutes=60) in result['next_step']


def _row(created, *, every=300, times=None, seconds=None, delivery=prep.DELIVERY_WHEN_NEEDED,
         recurrence=prep.RECURRENCE_WINDOW, last=None, **extra):
    terms = {**({'report_times': times} if times else {}), **({'report_seconds': seconds} if seconds else {}), **extra}
    return {'created_at': created, 'rule_start': created + 120, 'every_seconds': every, 'recurrence': recurrence,
            'delivery_mode': delivery, 'last_report_at': last, 'window_terms': json.dumps(terms, sort_keys=True) if terms else None}


EVENING, NOON = ['18:00'], ['12:00']
#: (case, earlier row, revising row, expected carried terms or None for "nothing changes")
CARRY_CASES = [
    ('times, silent', _row(100, times=EVENING), _row(200),
     {'report_times': EVENING, 'promises_from': 100}),
    ('interval, silent, same cadence', _row(100, seconds=3600), _row(200),
     {'report_seconds': 3600, 'report_from': 220}),
    ('interval, silent, cadence that fits', _row(100, seconds=3600), _row(200, every=600),
     {'report_seconds': 3600, 'report_from': 220}),
    ('interval, silent, cadence that does not fit', _row(100, seconds=3600), _row(200, every=420), None),
    ('both, silent, same cadence', _row(100, times=EVENING, seconds=3600), _row(200),
     {'report_times': EVENING, 'report_seconds': 3600, 'promises_from': 100, 'report_from': 220}),
    ('both, silent, cadence that does not fit', _row(100, times=EVENING, seconds=3600), _row(200, every=420),
     {'report_times': EVENING, 'promises_from': 100}),
    ('times, stated differently', _row(100, times=EVENING), _row(200, times=NOON), None),
    ('interval, stated differently', _row(100, seconds=3600), _row(200, seconds=1800), None),
    ('both, times stated the same, interval differently', _row(100, times=EVENING, seconds=3600),
     _row(200, times=EVENING, seconds=1800),
     {'report_times': EVENING, 'report_seconds': 1800, 'promises_from': 100}),
    ('both, interval stated the same, times differently', _row(100, times=EVENING, seconds=3600),
     _row(200, times=NOON, seconds=3600),
     {'report_times': NOON, 'report_seconds': 3600, 'report_from': 220}),
    ('undo: the earlier row back, same promises', _row(300, times=EVENING, seconds=3600, promises_from=100, report_from=220),
     _row(100, times=EVENING, seconds=3600),   # its own creation is already the boundary: no promises_from
     {'report_times': EVENING, 'report_seconds': 3600, 'report_from': 220}),
    ('an earlier anchor is kept through a chain', _row(300, seconds=3600, report_from=220), _row(400),
     {'report_seconds': 3600, 'report_from': 220}),
    ('no promise before', _row(100), _row(200), None),
    ('revision reports every run', _row(100, times=EVENING), _row(200, delivery=prep.DELIVERY_ALWAYS), None),
    ('revision is not a watch', _row(100, times=EVENING), _row(200, recurrence='daily'), None),
    ('earlier is not a watch', _row(100, times=EVENING, recurrence='daily'), _row(200), None),
]


@pytest.mark.parametrize('name,earlier,revising,expected', CARRY_CASES, ids=[case[0] for case in CARRY_CASES])
def test_carried_promises_every_combination(name, earlier, revising, expected):
    updates = prep.carried_promises(earlier, revising)
    if expected is None:
        assert 'window_terms' not in updates
    else:
        assert json.loads(updates.get('window_terms') or revising['window_terms']) == expected


@pytest.mark.parametrize('earlier_last,revising_last,expected', [(50, None, 50), (50, 80, None), (90, 80, 90), (None, None, None)])
def test_a_carried_promise_keeps_the_last_sent_report(earlier_last, revising_last, expected):
    updates = prep.carried_promises(_row(100, times=EVENING, last=earlier_last), _row(200, last=revising_last))
    assert updates.get('last_report_at') == expected
    # A replaced (differently stated) promise inherits no sent time either.
    assert 'last_report_at' not in prep.carried_promises(_row(100, times=EVENING, last=earlier_last),
                                                          _row(200, times=NOON, last=revising_last))


# --- #1746: restoring a version two or more revisions back -------------------------------------------------

def three_versions(c):
    """A → B → C on one line: each revision keeps the live id and archives the version before it (#1753)."""
    line, first = commanded_line(c)
    c.clock[0] += 600
    result, second = revise(c, line, 'second', goal='Check the order book first')
    first = earlier(c, result)
    c.clock[0] += 600
    result, third = revise(c, line, 'third', goal='Check the five-day average first')
    second = earlier(c, result)
    assert [row['id'] for row in active(c, line)] == [third['id']]
    assert c.preps.get(second['id'])['state'] == prep.STATE_CANCELLED
    return line, first, second, third


def test_restoring_any_earlier_version_swaps_the_live_tip(case):
    c = case
    line, first, second, third = three_versions(c)
    before = authority(c, first)
    undone = c.preps.restore(first['id'])
    assert undone['revision_undone']['preparation_id'] == third['id']
    assert [row['id'] for row in active(c, line)] == [first['id']]
    assert c.preps.get(third['id'])['state'] == prep.STATE_CANCELLED
    back = c.preps.get(first['id'])
    assert {field: back[field] for field in cb.FIELDS} == {field: first[field] for field in cb.FIELDS}
    # The restore grants nothing: the earlier row's root, standing end and payment standing are its own.
    assert authority(c, back) == before
    assert versions_of(c, first['id'])[-1]['digest'] == digest(cb.source(first))
    # Any version can come back the same way, and the commitment never has two live rows.
    for row in (third, second, first, third):
        c.preps.restore(row['id'])
        assert [item['id'] for item in active(c, line)] == [row['id']]


def test_a_multilevel_restore_keeps_the_latest_report_watermark(case):
    """The live tip already sent the promised report: the version brought back does not send it again."""
    c = case
    line, first = commanded_line(c)
    evening = local_time(c, first, 3 * 3600)
    _result, promised = revise(c, line, 'promise', delivery='when_needed', report_times=evening)
    c.clock[0] += 600
    result, middle = follow(c, owner(c, 'Use the five-day average', 'middle'), line, delivery='when_needed',
                            goal='Check the position against the five-day average')
    promised = earlier(c, result)
    c.clock[0] += 600
    _result, tip = follow(c, owner(c, 'Use the ten-day average', 'tip'), line, delivery='when_needed',
                          goal='Check the position against the ten-day average')
    assert prep.stored_window_terms(tip)['report_times'] == [evening]
    sent = c.clock[0] - 30
    with c.store.db() as db:
        db.execute('UPDATE preparations SET last_report_at=? WHERE id=?', (sent, tip['id']))
    undone = c.preps.restore(promised['id'])
    assert undone['revision_undone']['preparation_id'] == tip['id']
    assert [row['id'] for row in active(c, line)] == [promised['id']]
    back = c.preps.get(promised['id'])
    assert back['last_report_at'] == sent
    assert prep.stored_window_terms(back)['report_times'] == [evening]


def test_with_no_live_tip_a_restore_is_the_ordinary_one(case):
    """Undo and redo leave lineage cycles; with every row stopped, a restore brings back only the row asked for."""
    c = case
    line, first, second, third = three_versions(c)
    c.preps.restore(first['id'])
    c.preps.restore(third['id'])     # redo: the lineage now cycles between the rows
    c.preps.cancel(third['id'])
    assert active(c, line) == []
    restored = c.preps.restore(second['id'])
    assert 'revision_undone' not in restored
    assert [row['id'] for row in active(c, line)] == [second['id']]
    # Codex P2 on #1747: B came back outside the newest lineage edges (A ↔ C); restoring A still stops it.
    undone = c.preps.restore(first['id'])
    assert undone['revision_undone']['preparation_id'] == second['id']
    assert [row['id'] for row in active(c, line)] == [first['id']]


def test_the_restore_preview_names_the_live_tip_and_a_newer_revision_makes_it_stale(case):
    c = case
    line, first, _second, third = three_versions(c)
    settings = c.service.settings_orchestrator
    draft = settings.propose('owner', 'http', 'preparations', 'restore', first['id'])
    stops = msg('settings_orchestrator.restore_in_place_of', title=prep.owner_title(third))
    assert stops in json.dumps(draft, ensure_ascii=False)
    # A newer revision lands before the owner confirms: the draft was for stopping C, not D.
    c.clock[0] += 600
    _result, fourth = revise(c, line, 'fourth', goal='Check the ten-day average first')
    with pytest.raises(SettingsError):
        settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
    assert [row['id'] for row in active(c, line)] == [fourth['id']]
    draft = settings.propose('owner', 'http', 'preparations', 'restore', first['id'])
    assert msg('settings_orchestrator.restore_in_place_of', title=prep.owner_title(fourth)) in json.dumps(
        draft, ensure_ascii=False)
    assert settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])['state'] == 'applied'
    assert [row['id'] for row in active(c, line)] == [first['id']]


def test_a_restore_refuses_when_the_live_tip_changed_since_it_was_bound(case):
    """The successor the owner confirmed is checked inside the restore's own transaction."""
    c = case
    line, first, _second, third = three_versions(c)
    bound = {key: third[key] for key in ('id', 'updated_at')}
    c.clock[0] += 600
    _result, fourth = revise(c, line, 'fourth', goal='Check the ten-day average first')
    with pytest.raises(prep.PreparationRefusal):
        c.preps.restore(first['id'], expected_successor=bound)
    assert [row['id'] for row in active(c, line)] == [fourth['id']]
    with pytest.raises(prep.PreparationRefusal):
        c.preps.restore(first['id'], expected_successor=None)   # bound as "nothing stops", but D would
    c.preps.restore(first['id'], expected_successor={key: fourth[key] for key in ('id', 'updated_at')})
    assert [row['id'] for row in active(c, line)] == [first['id']]


def test_an_older_self_change_receipt_never_revives_a_revised_away_row(case):
    """A notice's receipt-bound undo of the earlier row's own run cannot bring it back beside its revision."""
    c = case
    line, first = commanded_line(c)
    receipt = {'operations': ['goal'], 'run_key': 'earlier-run', 'before': {'goal_text': 'A goal from before the run'},
               'after': {'goal_text': first['goal_text']}}
    with c.store.db() as db:
        db.execute('UPDATE preparations SET self_change=? WHERE id=?', (json.dumps(receipt), first['id']))
    c.clock[0] += 600
    result, second = revise(c, line, 'second', goal='Check the order book first')
    first = earlier(c, result)   # the receipt moved with the earlier content
    assert json.loads(first['self_change'])['run_key'] == 'earlier-run'
    c.clock[0] += 600
    _result, third = revise(c, line, 'third', goal='Check the five-day average first')
    with pytest.raises(prep.PreparationRefusal):
        c.preps.restore(first['id'], self_change_run_key='earlier-run')
    assert [row['id'] for row in active(c, line)] == [third['id']]
