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


def revise(c, line, key, **overrides):
    overrides.setdefault('goal', 'Check the order book, then the held position; sell on the stop-loss rule')
    return follow(c, owner(c, 'Keep watching it, but check the order book first', key), line, **overrides)


def test_a_revision_keeps_the_earlier_brief_and_says_so(case):
    c = case
    line, first = commanded_line(c)
    result, second = revise(c, line, 'revise')
    assert result['revised']['preparation_id'] == first['id']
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
    _result, second = revise(c, line, 'revise')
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


def test_a_version_bump_and_its_undo_never_change_root_standing_or_payment(case):
    c = case
    line, first = commanded_line(c)
    before = authority(c, first)
    _result, second = revise(c, line, 'revise')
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
    assert result['revised']['preparation_id'] == promised['id']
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
    assert result['replaced']['preparation_id'] == promised['id'] and result['replaced']['brief_version'] >= 2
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
    _result, second = revise(c, line, 'revise')
    stored = versions_of(c, second['id'])
    assert stored[0]['slot'] == cb.slot(first['id']) and json.loads(stored[0]['source'])['goal_text'] == first['goal_text']


def test_the_owners_restore_preview_and_receipt_name_the_row_that_stops(case):
    c = case
    line, first = commanded_line(c)
    _result, second = revise(c, line, 'revise')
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
