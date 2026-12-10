"""#1758: a Work's scheduling authority is settled in one batched judgment at its boundary, fail-closed until then.

After #1757 each scheduled row still blocked the worker's ``schedule_preparation`` call for one ~20 s judgment:
6 rows put ~140 s on the worker's critical path.  With ``defer`` (the Work executor) a row nothing needs at once
is saved in its unasked state (``owner-work``, no command root: no order or payment authority) and held by the
scheduler; at the Work's boundary (the outcome judgment's reads, the after-work hook, the tick's recovery sweep)
Still judges every held row of the Work in one structured call and upgrades each row atomically, through the
same decision function the inline save uses.

These tests hold: no judgment during the tool calls and one for N rows; a held row has no root, cannot pay and
is not run; settled authority equals inline authority for the same facts; a failed, misshapen or reordered
answer leaves every row unasked; a row changed or stopped before settlement is not upgraded; recovery settles
held rows once; the outcome judgment's ``recorded_changes`` reads the settled authority.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations, owner roots and
standing rule, FixtureDecisionEngine scripts and a fake clock.
"""
import itertools
import json
import re

import pytest

from personal_agent import conversation_handoff
from personal_agent import preparations as prep
from personal_agent.agent_runtime import WORK_DEADLINE_SECONDS
from personal_agent.decision import (BinaryDecision, DecisionConfidence, FixtureDecisionEngine, OUTCOME_DECIDED,
                                     OUTCOME_UNAVAILABLE, STRUCTURED_UNSUPPORTED, StructuredDecision,
                                     fixture_confidence)
from personal_agent.preparations_service import (DEFER_LEAD_SECONDS, SchedulingAuthority, scheduling_decision)
from personal_agent.conversation_handoff import JUDGMENT_NO, JUDGMENT_UNAVAILABLE, JUDGMENT_YES, Judgment
from test_continuous_line_1218 import at, open_line, owner
from test_one_scheduling_judgment_1757 import COMMAND, command_answer, make, together

ROWS = 'scheduling-authority-rows'
UNSUPPORTED = StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(engine=STRUCTURED_UNSUPPORTED,
                                                                                     sent=False))


@pytest.fixture
def cases(tmp_path):
    made = []

    def build(name):
        c = make(tmp_path / name)
        made.append(c)
        return c
    yield build
    for c in made:
        c.service.stop.set()
        c.service.shutdown_work_lanes()


def batch_engine(c, request=False, line_today=False, commanded=False, end='until_stopped', until='', broken=None):
    """The batched judgment (``scheduling-authority-rows``); every other authority purpose is recorded too."""
    calls = []

    def structured(context, _question, schema):
        calls.append(context.purpose)
        if context.purpose == ROWS:
            numbers = re.findall(r'^Row (\d+)$', context.facts['scheduled_rows'], re.M)
            calls[-1] = (ROWS, len(numbers))
            if broken == 'unavailable':
                return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(failure='timeout'))
            rows = [{'row': int(number), 'requested': request, 'line_today': line_today,
                     **command_answer(commanded, end, until)} for number in numbers]
            if broken == 'misshapen':
                rows = rows[:-1]
            if broken == 'reordered':
                rows = rows[::-1]
            if broken == 'typed':
                rows[0]['requested'] = 'yes'
            return StructuredDecision(OUTCOME_DECIDED, {'rows': rows}, fixture_confidence())
        if context.purpose == 'scheduling-authority':
            data = {}
            if 'requested' in schema['properties']:
                data['requested'] = request
            if 'line_today' in schema['properties']:
                data['line_today'] = line_today
            if 'commanded' in schema['properties']:
                data.update(command_answer(commanded, end, until))
            return StructuredDecision(OUTCOME_DECIDED, data, fixture_confidence())
        return UNSUPPORTED

    def judge(context, _proposition):
        calls.append(context.purpose)
        return None

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=structured))
    return calls


def per_question_engine(c, request, line_today, commanded):
    """An engine without structured answers: every question is asked alone (the pre-#1757 path)."""
    calls = []

    def judge(context, _proposition):
        calls.append(context.purpose)
        if context.purpose == 'explicit-preparation-request':
            text = context.facts['proposed_preparation']
            return BinaryDecision(OUTCOME_DECIDED, line_today if 'Continue the line' in text else request,
                                  fixture_confidence())
        if context.purpose == 'commanded-action-run':
            return BinaryDecision(OUTCOME_DECIDED, commanded, fixture_confidence())
        return None

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=lambda *_: UNSUPPORTED))
    return calls


def tool(c, job, defer=True):
    return c.service.preparation_scheduler(job, '', defer=defer)


def trade_args(c, step=0, **overrides):
    return {'kind': 'prepare', 'offer': f'Trade step {step}', 'line': 'none',
            'goal': f'Check the price and place the limit order the rules allow, step {step}',
            'due': at(c.clock[0] + 600 + step * 3600), 'every_minutes': '5',
            'until': at(c.clock[0] + 600 + step * 3600 + 1800), **overrides}


def line_args(c, line_id):
    today_end = c.preps.owner_day_end(c.clock[0])
    return {'kind': 'prepare', 'offer': 'Work on incoming reports', 'goal': 'Process the next report',
            'line': line_id, 'due': at(today_end + 8 * 3600), 'every_minutes': '30', 'until': at(today_end + 15 * 3600)}


def authority(c, row):
    row = c.preps.get(row.get('preparation_id') or row['id'])
    root = c.service.row_root(row)
    return (row['accepted_by'], row['standing_end'], root and (root['kind'], root['ends_at']),
            c.service.row_standing_refusal(row))


def held(c, work_id=None):
    with c.store.db() as db:
        return [item['preparation_id'] for item in db.execute(
            f'SELECT preparation_id FROM {prep.PENDING_TABLE}' + (' WHERE work_id=?' if work_id else ''),
            (work_id,) if work_id else ())]


def settle(c, job):
    """The outcome judgment's read of Still's record, which settles first (as ``judge_goal`` reads it)."""
    return c.service.work_recorded_changes(job)


def due_ids(c):
    return {row['id'] for row in c.preps.due(c.clock[0] + 10 * 24 * 3600, limit=200)}


# -- the one batched judgment, off the worker's calls ----------------------------------------------------------

def test_n_rows_make_no_judgment_during_the_calls_and_one_at_the_boundary(cases):
    c = cases('six')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'six')
    schedule = tool(c, job)
    results = [schedule(trade_args(c, step)) for step in range(6)]
    assert calls == []
    assert all(result['authority'] == 'pending' and 'payment' not in result for result in results)
    assert len(held(c, job['id'])) == 6
    settle(c, job)
    assert calls == [(ROWS, 6)]
    assert held(c) == []
    for result in results:
        row = c.preps.get(result['preparation_id'])
        assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
        assert c.service.row_standing_refusal(row) is None
    settle(c, job)
    assert calls == [(ROWS, 6)]  # idempotent: nothing held, nothing asked


def test_a_held_row_has_no_root_cannot_pay_and_is_not_run(cases):
    c = cases('held')
    batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'held')
    row = c.preps.get(tool(c, job)(trade_args(c))['preparation_id'])
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK and row['root_id'] is None
    assert c.service.row_root(row) is None
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'
    assert row['id'] not in due_ids(c)
    settle(c, job)
    assert row['id'] in due_ids(c)


def test_a_held_check_row_is_not_claimed(cases):
    c = cases('check')
    batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'check')
    row = c.preps.get(tool(c, job)(trade_args(c))['preparation_id'])
    with c.store.db() as db:
        db.execute("UPDATE preparations SET check_spec='{}',check_next_at=? WHERE id=?", (c.clock[0], row['id']))
        assert c.service.condition_checks._due(db, c.clock[0] + 1) is None
        db.execute(f'DELETE FROM {prep.PENDING_TABLE}')
        assert c.service.condition_checks._due(db, c.clock[0] + 1)['id'] == row['id']


def test_the_outcome_judgments_record_reads_the_settled_authority(cases):
    c = cases('record')
    batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'record')
    schedule = tool(c, job)
    for step in range(3):
        schedule(trade_args(c, step))
    record = json.loads(settle(c, job))
    assert record['rows_set_up']['with_owner_root'] == 3
    assert {row['accepted_by'] for row in record['rows_set_up']['rows']} == {prep.ACCEPTED_OWNER_REQUEST}


def test_the_work_schedule_fact_and_the_after_work_hook_settle_too(cases):
    c = cases('boundary')
    calls = batch_engine(c, commanded=True)
    first, second = owner(c, COMMAND, 'fact'), owner(c, COMMAND, 'finish')
    tool(c, first)(trade_args(c))
    tool(c, second)(trade_args(c, 1))
    c.service.work_schedule_fact(first)
    assert held(c) == held(c, second['id']) and calls == [(ROWS, 1)]
    c.service.queue_preparation_proposal(second)
    assert held(c) == [] and calls == [(ROWS, 1), (ROWS, 1)]


# -- settled authority equals inline authority -----------------------------------------------------------------

FACTS = list(itertools.product((True, False), repeat=3))


@pytest.mark.parametrize('request_, line_today, commanded', FACTS)
def test_a_line_row_settles_to_its_inline_authority(cases, request_, line_today, commanded):
    inline, deferred = cases('inline'), cases('deferred')
    together(inline, request_, line_today, commanded)
    expected = authority(inline, tool(inline, owner(inline, 'Turn Incoming reports back on', 'i'), defer=False)(
        line_args(inline, open_line(inline))))
    together(deferred, request_, line_today, commanded)
    job = owner(deferred, 'Turn Incoming reports back on', 'd')
    row = tool(deferred, job)(line_args(deferred, open_line(deferred)))
    # Narrowed after the Codex review of #1778: a line row is judged in its call, never held.
    assert row.get('authority') != 'pending' and held(deferred) == []
    assert authority(deferred, row) == expected


@pytest.mark.parametrize('request_, commanded, end, until', [
    (False, True, 'until_stopped', ''), (False, True, 'owner_end', '2026-10-14T20:00'),
    (False, True, 'not_stated', ''), (True, True, 'until_stopped', ''), (True, False, 'not_stated', ''),
    (False, False, 'not_stated', '')])
def test_a_commanded_row_settles_to_its_inline_authority_and_end(cases, request_, commanded, end, until):
    inline, deferred = cases('inline'), cases('deferred')
    together(inline, request_, False, commanded, end, until)
    expected = authority(inline, tool(inline, owner(inline, COMMAND, 'i'), defer=False)(trade_args(inline)))
    batch_engine(deferred, request_, False, commanded, end, until)
    job = owner(deferred, COMMAND, 'd')
    row = tool(deferred, job)(trade_args(deferred))
    settle(deferred, job)
    assert authority(deferred, row) == expected


@pytest.mark.parametrize('request_, line_today, commanded', FACTS)
def test_an_engine_without_structured_answers_settles_row_by_row_as_inline(cases, request_, line_today, commanded):
    inline, deferred = cases('inline'), cases('deferred')
    per_question_engine(inline, request_, line_today, commanded)
    expected = authority(inline, tool(inline, owner(inline, 'Turn Incoming reports back on', 'i'), defer=False)(
        line_args(inline, open_line(inline))))
    calls = per_question_engine(deferred, request_, line_today, commanded)
    job = owner(deferred, 'Turn Incoming reports back on', 'd')
    row = tool(deferred, job)(line_args(deferred, open_line(deferred)))
    assert calls and held(deferred) == []  # a line row is asked in its call, alone
    assert authority(deferred, row) == expected


def judged(outcome, value=None):
    return Judgment(outcome, value=value)


@pytest.mark.parametrize('requested, line_today, commanded', list(itertools.product(
    (JUDGMENT_YES, JUDGMENT_NO, JUDGMENT_UNAVAILABLE), repeat=3)))
@pytest.mark.parametrize('line_end', [None, 5000.0])
@pytest.mark.parametrize('replacing', [False, True])
def test_the_decision_table(requested, line_today, commanded, line_end, replacing):
    """The pure function: unavailable is no; the command is read only when nothing else asked (or a replacement)."""
    answers = {SchedulingAuthority.REQUEST: judged(requested), SchedulingAuthority.LINE: judged(line_today),
               SchedulingAuthority.COMMAND: judged(commanded, {'end': 'until_stopped', 'until': ''})}
    read = []

    def answer(name):
        read.append(name)
        return answers[name]
    decision = scheduling_decision(owner_work=True, answer=answer, line_end=line_end, window_end=None,
                                   command_ready=True, replacing=replacing, command_end=lambda value: 9000.0,
                                   declined=lambda: True)
    by_line = line_end is not None and line_today == JUDGMENT_YES
    by_request = requested == JUDGMENT_YES
    asks_command = replacing or not (by_line or by_request)
    by_command = asks_command and commanded == JUDGMENT_YES
    assert decision['asked'] == (by_request or by_line or by_command)
    assert decision['accepted_by'] == (prep.ACCEPTED_OWNER_REQUEST if decision['asked'] else prep.ACCEPTED_OWNER_WORK)
    assert decision['commanded'] == by_command
    assert decision['standing_end'] == (9000.0 if by_command else line_end if by_line else None)
    assert decision['keep_today'] == by_line
    assert decision['refusal'] == (None if decision['asked'] else 'declined_before')
    assert (SchedulingAuthority.COMMAND in read) == asks_command


# -- fail-closed: failed batches and changed rows --------------------------------------------------------------

@pytest.mark.parametrize('broken', ['unavailable', 'misshapen', 'reordered', 'typed'])
def test_a_failed_or_misshapen_batch_leaves_every_row_unasked(cases, broken):
    c = cases(broken)
    calls = batch_engine(c, request=True, line_today=True, commanded=True, broken=broken)
    job = owner(c, COMMAND, broken)
    schedule = tool(c, job)
    rows = [schedule(trade_args(c, step))['preparation_id'] for step in range(3)]
    settle(c, job)
    assert calls == [(ROWS, 3)]
    assert held(c) == []  # released: they run as unasked rows
    for preparation_id in rows:
        row = c.preps.get(preparation_id)
        assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK and row['root_id'] is None
        assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'
        assert preparation_id in due_ids(c)


def test_a_judgment_error_leaves_every_row_unasked(cases):
    c = cases('error')
    batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'error')
    row = tool(c, job)(trade_args(c))

    def boom(*_args, **_kwargs):
        raise RuntimeError('transport')
    c.service.decision_judge.scheduling_authority_rows = boom
    settle(c, job)
    assert held(c) == []
    assert c.preps.get(row['preparation_id'])['accepted_by'] == prep.ACCEPTED_OWNER_WORK


@pytest.mark.parametrize('change', ['cancelled', 'edited', 'ran'])
def test_a_row_changed_or_stopped_before_settlement_is_not_upgraded(cases, change):
    c = cases(change)
    batch_engine(c, commanded=True)
    job = owner(c, COMMAND, change)
    schedule = tool(c, job)
    changed, kept = (schedule(trade_args(c, step))['preparation_id'] for step in range(2))
    if change == 'cancelled':
        c.preps.cancel(changed)
    with c.store.db() as db:
        if change == 'edited':
            db.execute("UPDATE preparations SET goal_text='Something else',updated_at=updated_at+1 WHERE id=?",
                       (changed,))
        if change == 'ran':
            db.execute("UPDATE preparations SET last_run_job_id='other' WHERE id=?", (changed,))
    settle(c, job)
    assert held(c) == []
    row = c.preps.get(changed)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK and row['root_id'] is None
    assert c.preps.get(kept)['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST


# -- recovery (C8) ---------------------------------------------------------------------------------------------

def test_recovery_settles_the_rows_of_an_ended_work_once(cases):
    c = cases('ended')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'ended')
    schedule = tool(c, job)
    rows = [schedule(trade_args(c, step))['preparation_id'] for step in range(2)]
    sweep = c.service.preparations_service.settle_held_work_authority
    assert sweep(c.clock[0]) == 0 and calls == []  # its Work still runs: it settles its own rows
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job['id'],))
    assert sweep(c.clock[0]) == 2 and calls == [(ROWS, 2)]
    assert sweep(c.clock[0]) == 0 and calls == [(ROWS, 2)]
    assert {c.preps.get(item)['accepted_by'] for item in rows} == {prep.ACCEPTED_OWNER_REQUEST}


def test_recovery_settles_an_overrunning_works_rows(cases):
    c = cases('overrun')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'overrun')
    tool(c, job)(trade_args(c, 30))
    sweep = c.service.preparations_service.settle_held_work_authority
    assert sweep(c.clock[0] + WORK_DEADLINE_SECONDS) == 0
    assert sweep(c.clock[0] + WORK_DEADLINE_SECONDS + 301) == 1 and calls == [(ROWS, 1)]


def test_the_tick_runs_the_recovery_sweep(cases):
    c = cases('tick')
    batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'tick')
    tool(c, job)(trade_args(c))
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job['id'],))
    c.service.run_due_preparation()
    assert held(c) == []


# -- what still judges inline ----------------------------------------------------------------------------------

def test_a_row_due_before_the_work_can_settle_is_judged_in_its_call(cases):
    c = cases('soon')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'soon')
    row = tool(c, job)(trade_args(c, due=at(c.clock[0] + DEFER_LEAD_SECONDS - 1)))
    assert calls == ['scheduling-authority'] and held(c) == [] and 'authority' not in row
    assert c.preps.get(row['preparation_id'])['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST


def test_a_replacement_is_judged_in_its_call(cases):
    c = cases('replace')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'replace')
    first = tool(c, job)(trade_args(c))
    settle(c, job)
    calls.clear()
    second = tool(c, owner(c, COMMAND + ', and check every 10 minutes', 'again'))(
        trade_args(c, every_minutes='10', replaces=first['preparation_id']))
    assert calls == ['scheduling-authority'] and held(c) == []
    assert c.preps.get(second['preparation_id'])['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST


def test_a_save_that_would_revise_another_row_is_judged_in_its_call(cases, monkeypatch):
    c = cases('revise')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'revise')
    original = c.preps.create

    def revising(**kwargs):
        if kwargs.get('provisional'):
            raise prep.AnswerNeeded('reconcile')
        return original(**kwargs)
    monkeypatch.setattr(c.preps, 'create', revising)
    row = tool(c, job)(trade_args(c))
    assert calls == ['scheduling-authority'] and held(c) == [] and 'authority' not in row


def test_an_inherited_root_with_two_same_shape_rows_is_judged_not_refused(cases):
    """Codex P2 on #1778: the unasked save inherits the line's root, under which two earlier rows of the same shape
    would make it ``reconcile_ambiguous``; the judged command gives it this Work's own root, so it is saved."""
    c = cases('ambiguous')
    calls = batch_engine(c, commanded=True)
    line_id = open_line(c)
    earlier = owner(c, 'Trade on incoming reports until I stop you', 'earlier')
    for goal in ('Process the next report and buy', 'Process the next report and sell'):
        tool(c, earlier, defer=False)({**line_args(c, line_id), 'goal': goal, 'replaces': 'none'})
    calls.clear()
    job = owner(c, 'Also hold the reports line steady tomorrow', 'now')
    result = tool(c, job)({**line_args(c, line_id), 'goal': 'Process the next report and hold'})
    assert 'code' not in result and 'authority' not in result
    assert calls == ['scheduling-authority'] and held(c) == []
    row = c.preps.get(result['preparation_id'])
    root = c.service.row_root(row)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST and root['source_work'] == job['id']


def inheritance_engine(c):
    """Commands only the row whose goal says ``buy``; every other row is unasked (structured per-row and batched)."""
    def answer_for(text):
        return {'requested': False, 'line_today': False, **command_answer('buy' in text, 'until_stopped', '')}

    def structured(context, _question, schema):
        if context.purpose == ROWS:
            rows = context.facts['scheduled_rows'].split('\n\n')
            return StructuredDecision(OUTCOME_DECIDED, {'rows': [
                {'row': number, **answer_for(text)} for number, text in enumerate(rows, 1)]}, fixture_confidence())
        if context.purpose == 'scheduling-authority':
            data = answer_for(context.facts['command_proposal'])
            return StructuredDecision(OUTCOME_DECIDED, {name: data[name] for name in schema['properties']},
                                      fixture_confidence())
        return UNSUPPORTED
    c.service.use_decision_engine(FixtureDecisionEngine(judge=lambda *_: None, structured=structured))


@pytest.mark.parametrize('order', ['commanded_first', 'follow_up_first'])
def test_an_unasked_follow_up_inherits_the_same_works_commanded_line_root_as_inline(cases, order):
    """Codex P2 on #1778: inline, an unasked row of a line inherits the root of a row of that line saved before it
    (#1568), including this Work's commanded row; settlement gives it the same, and only from a row saved before it."""
    goals = ['Process the next report and buy', 'Process the next report and summarise']
    if order == 'follow_up_first':
        goals.reverse()
    results = {}
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)
        inheritance_engine(c)
        line_id = open_line(c)
        job = owner(c, 'Trade on incoming reports until I stop you', name)
        schedule = tool(c, job, defer=defer)
        rows = [schedule({**line_args(c, line_id), 'goal': goal, 'replaces': 'none'})['preparation_id']
                for goal in goals]
        if defer:
            settle(c, job)
        results[name] = [authority(c, {'id': item}) for item in rows]
    assert results['deferred'] == results['inline']
    follow_up = results['inline'][goals.index('Process the next report and summarise')]
    assert follow_up[0] == prep.ACCEPTED_OWNER_WORK
    assert (follow_up[2] is not None) == (order == 'commanded_first')


def test_a_follow_up_saved_under_an_older_line_root_takes_this_works_command_root_as_inline(cases):
    """Codex P1 on #1778: the line already stands under an earlier Work's root, so both held rows provisionally inherit
    it; inline, the follow-up inherits the newly commanded row's root and cutoff instead.  Settlement does the same."""
    results = {}
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)
        calls = []

        def structured(context, _question, schema, calls=calls):
            calls.append(context.purpose)
            if context.purpose == ROWS:
                rows = context.facts['scheduled_rows'].split('\n\n')
                return StructuredDecision(OUTCOME_DECIDED, {'rows': [
                    {'row': number, 'requested': False, 'line_today': False,
                     **command_answer('buy' in text, 'owner_end', '2026-10-16T20:00')}
                    for number, text in enumerate(rows, 1)]}, fixture_confidence())
            if context.purpose == 'scheduling-authority':
                text = context.facts['command_proposal']
                fresh = 'earlier' not in context.facts['owner_message']
                data = {'requested': False, 'line_today': False,
                        **command_answer('buy' in text or not fresh, 'owner_end' if fresh else 'until_stopped',
                                         '2026-10-16T20:00' if fresh else '')}
                return StructuredDecision(OUTCOME_DECIDED, {key: data[key] for key in schema['properties']},
                                          fixture_confidence())
            return UNSUPPORTED
        c.service.use_decision_engine(FixtureDecisionEngine(judge=lambda *_: None, structured=structured))
        line_id = open_line(c)
        earlier = owner(c, 'Trade on incoming reports until I stop you, as earlier agreed', 'earlier')
        tool(c, earlier, defer=False)({**line_args(c, line_id), 'goal': 'Process the next report'})
        job = owner(c, 'Buy on the reports until 8 pm on the 16th', 'now')
        once = {key: value for key, value in line_args(c, line_id).items() if key not in ('every_minutes', 'until')}
        schedule = tool(c, job, defer=defer)
        rows = []
        for goal in ('Process the next report and buy', 'Process the next report and summarise'):
            c.clock[0] += 5  # a Work's saves happen at increasing times
            rows.append(schedule({**once, 'goal': goal, 'replaces': 'none'})['preparation_id'])
        if defer:
            assert held(c, job['id']) == []  # line rows are judged in their calls
            c.clock[0] += 5
            settle(c, job)
        works = {earlier['id']: 'earlier', job['id']: 'now'}
        results[name] = [(authority(c, {'id': item}), works.get(c.service.row_root(c.preps.get(item))['source_work']))
                         for item in rows]
    assert results['deferred'] == results['inline']
    assert [work for _authority, work in results['inline']] == ['now', 'now']


LONG_END, SHORT_END = '2026-10-18T20:00', '2026-10-16T20:00'


def ended_command(text):
    return command_answer('buy' in text, 'owner_end', LONG_END if 'long' in text else SHORT_END)


def test_settlement_replays_the_save_order_for_line_inheritance(cases):
    """Codex P1 on #1778: commanded A (long cutoff), unasked B, commanded C (short cutoff), unasked D on one line.
    Inline, B inherits A's cutoff and D inherits C's; settlement in save order gives every row the same."""
    goals = ('Process the next report and buy long', 'Process the next report and summarise',
             'Process the next report and buy short', 'Process the next report and note')
    results = {}
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)

        def structured(context, _question, schema):
            if context.purpose == ROWS:
                rows = context.facts['scheduled_rows'].split('\n\n')
                return StructuredDecision(OUTCOME_DECIDED, {'rows': [
                    {'row': number, 'requested': False, 'line_today': False, **ended_command(text)}
                    for number, text in enumerate(rows, 1)]}, fixture_confidence())
            if context.purpose == 'scheduling-authority':
                data = {'requested': False, 'line_today': False, **ended_command(context.facts['command_proposal'])}
                return StructuredDecision(OUTCOME_DECIDED, {key: data[key] for key in schema['properties']},
                                          fixture_confidence())
            return UNSUPPORTED
        c.service.use_decision_engine(FixtureDecisionEngine(judge=lambda *_: None, structured=structured))
        line_id = open_line(c)
        job = owner(c, 'Buy on the reports, the first until the 18th and the second until the 16th', name)
        once = {key: value for key, value in line_args(c, line_id).items() if key not in ('every_minutes', 'until')}
        schedule = tool(c, job, defer=defer)
        rows = []
        for goal in goals:
            c.clock[0] += 5
            rows.append(schedule({**once, 'goal': goal, 'replaces': 'none'})['preparation_id'])
        if defer:
            c.clock[0] += 5
            settle(c, job)
        results[name] = [authority(c, {'id': item}) for item in rows]
    assert results['deferred'] == results['inline']
    a, b, c_, d = results['inline']
    assert b[1] == a[1] and d[1] == c_[1] and a[1] != c_[1]


def test_a_held_row_never_inherits_from_a_row_saved_after_it(cases):
    """A held unasked row, then another Work's commanded row of the same line (rooted at once): inline the first row
    had no parent when it was saved, so settlement gives it none either."""
    results = {}
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)
        inheritance_engine(c)
        line_id = open_line(c)
        job = owner(c, 'Trade on incoming reports until I stop you', name)
        once = {key: value for key, value in line_args(c, line_id).items() if key not in ('every_minutes', 'until')}
        schedule = tool(c, job, defer=defer)
        follow_up = schedule({**once, 'goal': 'Process the next report and summarise', 'replaces': 'none'})
        c.clock[0] += 5
        # Another Work's watch from now through the follow-up's time: a standing parent if save order were ignored.
        other = owner(c, 'Trade on incoming reports until I stop you', name + '-other')
        soon = tool(c, other, defer=False)({**line_args(c, line_id), 'goal': 'Process the next report and buy',
                                             'replaces': 'none', 'due': at(c.clock[0] + 60)})
        assert 'authority' not in soon
        if defer:
            assert follow_up.get('authority') != 'pending'
            settle(c, job)
        results[name] = authority(c, follow_up)
    assert results['deferred'] == results['inline'] == (prep.ACCEPTED_OWNER_WORK, None, None,
                                                       'payment_autonomy.changed')


def test_a_replacement_of_a_held_row_derives_from_its_settled_authority_as_inline(cases):
    """Codex P2 on #1778: a Work schedules a commanded row, then replaces it with an adjustment its words did not ask
    for.  Inline, the replacement keeps the commanded row's root and cutoff (#1416); the held target is settled first."""
    results = {}
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)

        def structured(context, _question, schema):
            def commanded(text):
                return command_answer('buy' in text and 'replaces scheduled work' not in text, 'owner_end', LONG_END)
            if context.purpose == ROWS:
                rows = context.facts['scheduled_rows'].split('\n\n')
                return StructuredDecision(OUTCOME_DECIDED, {'rows': [
                    {'row': number, 'requested': False, 'line_today': False, **commanded(text)}
                    for number, text in enumerate(rows, 1)]}, fixture_confidence())
            if context.purpose == 'scheduling-authority':
                data = {'requested': False, 'line_today': False, **commanded(context.facts['command_proposal'])}
                return StructuredDecision(OUTCOME_DECIDED, {key: data[key] for key in schema['properties']},
                                          fixture_confidence())
            return UNSUPPORTED
        c.service.use_decision_engine(FixtureDecisionEngine(judge=lambda *_: None, structured=structured))
        job = owner(c, 'Buy the stock with limit orders until the 18th', name)
        schedule = tool(c, job, defer=defer)
        first = schedule(trade_args(c, goal='Check the price and buy with a limit order'))
        c.clock[0] += 5
        second = schedule(trade_args(c, goal='Check the price and adjust the limit', replaces=first['preparation_id']))
        assert 'code' not in second, second
        if defer:
            settle(c, job)
        results[name] = authority(c, second)
    assert results['deferred'] == results['inline']
    assert results['inline'][0] == prep.ACCEPTED_OWNER_REQUEST and results['inline'][2] is not None


def test_the_tick_settles_a_running_works_held_row_before_it_is_due(cases):
    """Codex P2 on #1778: a long Work never makes its held row late; the tick settles it as it comes due."""
    c = cases('due')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'due')
    row = tool(c, job)(trade_args(c, due=at(c.clock[0] + 180)))
    sweep = c.service.preparations_service.settle_held_work_authority
    assert sweep(c.clock[0] + 10) == 0 and calls == []  # its Work runs, and the row is not due soon
    assert sweep(c.clock[0] + 180 - DEFER_LEAD_SECONDS) == 1 and calls == [(ROWS, 1)]
    assert held(c) == [] and row['preparation_id'] in due_ids(c)


def ended_engine(c):
    """Commands a row whose goal says ``buy`` (until LONG_END for ``long``, else SHORT_END); nothing else is asked."""
    def structured(context, _question, schema):
        if context.purpose == ROWS:
            rows = context.facts['scheduled_rows'].split('\n\n')
            return StructuredDecision(OUTCOME_DECIDED, {'rows': [
                {'row': number, 'requested': False, 'line_today': False, **ended_command(text)}
                for number, text in enumerate(rows, 1)]}, fixture_confidence())
        if context.purpose == 'scheduling-authority':
            data = {'requested': False, 'line_today': False, **ended_command(context.facts['command_proposal'])}
            return StructuredDecision(OUTCOME_DECIDED, {key: data[key] for key in schema['properties']},
                                      fixture_confidence())
        return UNSUPPORTED
    c.service.use_decision_engine(FixtureDecisionEngine(judge=lambda *_: None, structured=structured))


def mixed_saves(cases, steps):
    """``steps`` of (goal, soon) on one line in one Work, inline and deferred; ``soon`` rows are due in 60 s (judged in
    their call).  Returns each mode's authority per row, and whether each deferred row was held."""
    results, pending = {}, []
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)
        ended_engine(c)
        line_id = open_line(c)
        job = owner(c, 'Buy on the reports, the first until the 18th and the second until the 16th', name)
        schedule = tool(c, job, defer=defer)
        rows = []
        for goal, soon in steps:
            c.clock[0] += 5
            args = {**line_args(c, line_id), 'goal': goal, 'replaces': 'none'}
            if soon:
                args['due'] = at(c.clock[0] + 60)
            result = schedule(args)
            assert 'code' not in result, result
            rows.append(result['preparation_id'])
            if defer:
                pending.append(result.get('authority') == 'pending')
        if defer:
            c.clock[0] += 5
            settle(c, job)
        results[name] = [authority(c, {'id': item}) for item in rows]
    return results, pending


def test_an_inline_follow_up_after_a_held_parent_inherits_its_root_as_inline(cases):
    """Codex P2 on #1778: commanded A held, then an unasked follow-up B judged in its call (due soon): B inherits A's
    root and cutoff, as with every save inline."""
    results, pending = mixed_saves(cases, [('Process the next report and buy long', False),
                                           ('Process the next report and summarise', True)])
    assert pending == [False, False]  # line rows are judged in their calls
    assert results['deferred'] == results['inline']
    assert results['inline'][1][1] == results['inline'][0][1] is not None


def test_an_inline_row_between_held_rows_keeps_the_save_order(cases):
    """Codex P1 on #1778: commanded A (long) held, commanded C (short) judged in its call, unasked D held: D inherits
    C's shorter cutoff, as with every save inline."""
    results, pending = mixed_saves(cases, [('Process the next report and buy long', False),
                                           ('Process the next report and buy short', True),
                                           ('Process the next report and note', False)])
    assert pending == [False, False, False]  # line rows are judged in their calls
    assert results['deferred'] == results['inline']
    a, c_, d = results['inline']
    assert d[1] == c_[1] != a[1]


def test_another_works_inline_row_keeps_its_place_among_line_parents(cases):
    """Codex P1 on #1778: Work 1 holds commanded A (long), Work 2 saves commanded C (short) inline, Work 1 holds
    unasked D.  Settling A keeps its save time, so D inherits C's shorter cutoff, as with every save inline."""
    results = {}
    for name, defer in (('inline', False), ('deferred', True)):
        c = cases(name)
        ended_engine(c)
        line_id = open_line(c)
        first = owner(c, 'Buy on the reports until the 18th', name + '-1')
        second = owner(c, 'Buy on the reports until the 16th', name + '-2')
        rows = []
        for job, goal, held_now in ((first, 'Process the next report and buy long', defer),
                                    (second, 'Process the next report and buy short', False),
                                    (first, 'Process the next report and note', defer)):
            c.clock[0] += 5
            result = tool(c, job, defer=held_now)({**line_args(c, line_id), 'goal': goal, 'replaces': 'none'})
            assert result.get('authority') != 'pending', result  # line rows are judged in their calls
            rows.append(result['preparation_id'])
        if defer:
            c.clock[0] += 5
            settle(c, first)
        results[name] = [authority(c, {'id': item}) for item in rows]
    assert results['deferred'] == results['inline']
    a, c_, d = results['inline']
    assert d[1] == c_[1] != a[1]


def test_a_retry_of_a_held_row_returns_it_without_judging(cases):
    c = cases('retry')
    calls = batch_engine(c, commanded=True)
    job = owner(c, COMMAND, 'retry')
    schedule = tool(c, job)
    args = trade_args(c)
    first, second = schedule(args), schedule(args)
    assert first['preparation_id'] == second['preparation_id'] and second['authority'] == 'pending'
    assert calls == [] and len(held(c)) == 1


def test_without_defer_nothing_is_held(cases):
    c = cases('direct')
    calls = batch_engine(c, commanded=True)
    tool(c, owner(c, COMMAND, 'direct'), defer=False)(trade_args(c))
    assert calls == ['scheduling-authority'] and held(c) == []


def test_the_held_inputs_are_redacted_and_deleted_after_settlement(cases):
    c = cases('redacted')
    batch_engine(c, commanded=True)
    c.service._redact_known_secrets = lambda text: str(text).replace('hunter2', '[secret]')
    job = owner(c, COMMAND + ' with the password hunter2', 'redacted')
    tool(c, job)(trade_args(c))
    with c.store.db() as db:
        facts = db.execute(f'SELECT facts FROM {prep.PENDING_TABLE}').fetchone()['facts']
    assert 'hunter2' not in facts and '[secret]' in facts
    settle(c, job)
    assert held(c) == []


# -- the batched judgment itself -------------------------------------------------------------------------------

def test_a_batch_is_bounded_and_split(cases, monkeypatch):
    c = cases('bounded')
    calls = batch_engine(c, commanded=True)
    monkeypatch.setattr(conversation_handoff, 'SCHEDULING_AUTHORITY_BATCH', 2)
    job = owner(c, COMMAND, 'bounded')
    schedule = tool(c, job)
    for step in range(5):
        schedule(trade_args(c, step))
    settle(c, job)
    assert calls == [(ROWS, 2), (ROWS, 2), (ROWS, 1)]
    with pytest.raises(ValueError):
        c.service.decision_judge.scheduling_authority_rows('words', rows=[{'request': 'r', 'command': 'c'}] * 3)


def test_the_batched_question_is_one_strict_array_under_an_object_root(cases):
    c = cases('schema')
    seen = []

    def structured(context, question, schema):
        seen.append((context, question, schema))
        return StructuredDecision(OUTCOME_DECIDED, {'rows': [
            {'row': 1, 'requested': False, 'line_today': True, **command_answer(True, 'owner_end', '2026-10-14T20:00')},
            {'row': 2, 'requested': True, 'line_today': False, **command_answer(False, 'not_stated', '')}]},
            fixture_confidence())
    c.service.use_decision_engine(FixtureDecisionEngine(judge=lambda *_: None, structured=structured))
    answers = c.service.decision_judge.scheduling_authority_rows(
        'words', 'talk', 'clock', rows=[{'request': 'r1', 'line': 'l1', 'command': 'c1'},
                                        {'request': 'r2', 'command': 'c2'}])
    context, _question, schema = seen[0]
    items = schema['properties']['rows']['items']
    assert schema['type'] == 'object' and schema['required'] == ['rows'] and schema['additionalProperties'] is False
    assert items['additionalProperties'] is False and set(items['required']) == set(items['properties'])
    assert 'line_proposal: l1' in context.facts['scheduled_rows'] and context.host
    assert [answer['commanded'].outcome for answer in answers] == [JUDGMENT_YES, JUDGMENT_NO]
    assert answers[0]['line_today'].outcome == JUDGMENT_YES and 'line_today' not in answers[1]
    assert answers[0]['commanded'].value == {'end': 'owner_end', 'until': '2026-10-14T20:00'}
    assert answers[1]['requested'].outcome == JUDGMENT_YES
