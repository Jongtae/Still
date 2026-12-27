"""#1896: the owner's entrusting of a line is one root that belongs to the line, not to each derived row.

On 2026-12-14 the owner entrusted a brokerage line in one typed message (goal, loss limits, weekly review).
The owner's AI set up its checks: a pre-market check, an intraday check, a limit check.  Each row was judged
on its own schedule, which the owner never named, so every row was saved as the AI's own with no root, and
about 40 runs placed no order.  Authority is now recorded once, when the owner's own words entrust the line
(judged over those words and the line's task), and every row of the line records it.  Only the line's stop,
the owner's revoke or the end the owner's words gave end it; the cancellation or replacement of a row does not.

What stays: the judgment decides from the owner's own words (C17 case 3); without a yes there is no root.
A row with no line is judged as before.  The line's stop ends the root, and a restart needs the owner's
words again.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, entrusted lines, preparations
and standing rule, a FixtureDecisionEngine and a fake clock.
"""
from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.decision import (FixtureDecisionEngine, OUTCOME_DECIDED, StructuredDecision,
                                     fixture_confidence)
from test_continuous_line_1218 import at, owner
from test_line_terms_1838 import TERMS
from test_one_scheduling_judgment_1757 import cases, command_answer  # noqa: F401 (fixture)

TASK = 'Manage the brokerage account toward +10% a year; stop new buys after a 2% day loss'
ENTRUSTING = 'I entrust my brokerage account to you: 10% a year, stop new buys after a 2% day loss'
ASKING = 'How is the account doing?'


def owner_judge(c, end='until_stopped', until=''):
    """A judge whose command answer is yes exactly when the owner's message entrusts the work it is shown."""
    seen = []

    def commanded(facts):
        proposal = facts.get('command_proposal') or facts.get('proposed_preparation') or ''
        return facts['owner_message'] == ENTRUSTING and TASK in proposal

    def structured(context, _question, schema):
        facts = dict(context.facts)
        seen.append((context.purpose, facts))
        data = {}
        if 'requested' in schema['properties']:
            data['requested'] = False
        if 'line_today' in schema['properties']:
            data['line_today'] = False
        if 'orders_work' in schema['properties']:   # #2258: these first terms wait for the owner's confirmation
            data.update({name: '' if kind['type'] == 'string' else False for name, kind in schema['properties'].items()})
        if 'commanded' in schema['properties']:
            data.update(command_answer(commanded(facts), end, until))
        return StructuredDecision(OUTCOME_DECIDED, data, fixture_confidence())

    def judge(context, _proposition):
        seen.append((context.purpose, dict(context.facts)))
        return None

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=structured))
    return seen


def entrusted_line(c):
    return c.service.lines.open(c.owner, title='Brokerage account', task=TASK,
                                report_promise='Weekly review')['line_id']


def check(c, job, line, offer='Pre-market check', minutes=600, recurrence='weekdays'):
    args = {'kind': 'prepare', 'offer': offer, 'line': line,
            'goal': f'{offer}: read the account and the market and place the orders the rules allow',
            'due': at(c.clock[0] + minutes)}
    if recurrence:
        args['recurrence'] = recurrence
    result = c.service.preparation_scheduler(job, '')(args)
    return c.preps.get(result['preparation_id'])


def root_of(c, row):
    return c.service.row_root(c.preps.get(row['id']))


def test_a_check_the_owner_never_named_acts_under_the_lines_root(cases):
    c = cases('entrusted')
    line = entrusted_line(c)
    owner_judge(c)
    row = check(c, owner(c, ENTRUSTING, 'entrust'), line)
    root = root_of(c, row)
    assert root is not None and root['kind'] == 'command' and root['line_id'] == line
    assert c.service.row_standing_refusal(c.preps.get(row['id'])) is None


def test_drafting_terms_when_the_owner_entrusts_an_existing_line_records_the_root_in_that_work(cases):
    c = cases('draft-terms')
    line = entrusted_line(c)
    owner_judge(c)
    report = owner(c, ASKING, 'report')
    entrust = owner(c, ENTRUSTING, 'entrust')
    with c.store.db() as db:
        assert owner_roots.standing_line_root(db, c.clock[0], line) is None
    handler = c.service.preparations_service.line_handler
    handler(report)({'action': 'draft_terms', 'line': line, 'entrust': 'yes', **TERMS})
    with c.store.db() as db:
        assert owner_roots.standing_line_root(db, c.clock[0], line) is None

    draft = handler(entrust)({'action': 'draft_terms', 'line': line, 'entrust': 'yes', 'terms_version': '1', **TERMS})
    assert draft['terms_state'] == 'draft'
    with c.store.db() as db:
        root = owner_roots.standing_line_root(db, c.clock[0], line)
        assert root['source_work'] == entrust['id']
        status = c.service.preparations_service.terms_service.status(line, db)
        assert status['pending']['written_in'] == entrust['id']
        assert status['running'] is None


def test_every_row_of_the_line_shares_the_one_root(cases):
    c = cases('second')
    line = entrusted_line(c)
    owner_judge(c)
    job = owner(c, ENTRUSTING, 'entrust')
    first = check(c, job, line)
    second = check(c, job, line, 'Loss limit check', 3600)
    assert first['root_id'] and second['root_id'] == first['root_id']


def test_the_root_outlives_the_work_the_ai_added(cases):
    """The 2026-12-14 shape: the AI cancelled and recreated its checks; the authority must not go with them."""
    c = cases('rows-replaced')
    line = entrusted_line(c)
    owner_judge(c)
    first = check(c, owner(c, ENTRUSTING, 'entrust'), line)
    # A different shape from the first row, so it is added work, not a revision of it (#1710).
    added = check(c, owner(c, ASKING, 'added'), line, 'Intraday check', 1200, recurrence=None)
    assert added['root_id'] == first['root_id'] and added['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    c.preps.cancel(added['id'])
    with c.store.db() as db:
        assert owner_roots.standing_line_root(db, c.clock[0], line)['id'] == first['root_id']
    later = check(c, owner(c, ASKING, 'later'), line, 'Limit check', 1800, recurrence=None)
    assert later['root_id'] == first['root_id']
    assert c.service.row_standing_refusal(c.preps.get(later['id'])) is None


def test_a_line_entrusted_without_a_row_keeps_its_root_through_the_ais_changes(cases):
    c = cases('revise-only')
    line = entrusted_line(c)
    owner_judge(c)
    job = owner(c, ENTRUSTING, 'entrust')
    c.service.preparations_service.line_handler(job)({'action': 'revise', 'line': line,
                                                       'version': c.service.lines.current(line)['version'],
                                                       'report_promise': 'Weekly review with costs'})
    first = check(c, owner(c, ASKING, 'a'), line)
    c.preps.cancel(first['id'])
    second = check(c, owner(c, ASKING, 'b'), line, 'Intraday check', 1200)
    assert first['root_id'] and second['root_id'] == first['root_id']
    assert c.service.row_root(c.preps.get(second['id']))['line_id'] == line


def test_rows_set_up_before_the_owner_entrusted_the_line_get_its_root(cases):
    c = cases('revise')
    line = entrusted_line(c)
    owner_judge(c)
    before = check(c, owner(c, ASKING, 'earlier'), line)
    assert root_of(c, before) is None
    job = owner(c, ENTRUSTING, 'entrust')
    current = c.service.lines.current(line)
    c.service.preparations_service.line_handler(job)({'action': 'revise', 'line': line, 'version': current['version'],
                                                       'report_promise': 'Weekly review with costs'})
    root = root_of(c, before)
    assert root is not None and root['line_id'] == line


def test_the_lines_stop_ends_the_root_and_a_restart_needs_the_owners_words(cases):
    c = cases('stop')
    line = entrusted_line(c)
    owner_judge(c)
    row = check(c, owner(c, ENTRUSTING, 'entrust'), line)
    root_id = row['root_id']
    c.service.preparations_service.stop_line(line, end_line=False)
    assert c.service.row_root({**c.preps.get(row['id'])}) is None
    with c.store.db() as db:
        assert owner_roots.get(db, root_id)['revoked_reason'] == owner_roots.LINE_STOPPED
        assert owner_roots.standing_line_root(db, c.clock[0], line) is None
        # Codex P1 on #1897: undoing the cancellation of the row that carried the command never brings the
        # line's authority back after the line's stop.
        owner_roots.restore_cancelled_command(db, c.preps.get(row['id']))
        assert owner_roots.standing_line_root(db, c.clock[0], line) is None
    after = check(c, owner(c, ASKING, 'after'), line, 'Intraday check', 1200)
    assert root_of(c, after) is None


def test_without_a_yes_from_the_owners_words_the_line_has_no_root(cases):
    c = cases('no')
    line = entrusted_line(c)
    owner_judge(c)
    row = check(c, owner(c, ASKING, 'ask'), line)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert root_of(c, row) is None
    assert c.service.row_standing_refusal(c.preps.get(row['id'])) == 'payment_autonomy.changed'
    with c.store.db() as db:
        assert owner_roots.standing_line_root(db, c.clock[0], line) is None


def test_a_row_with_no_line_is_judged_over_its_own_schedule(cases):
    c = cases('no-line')
    seen = owner_judge(c)
    row = check(c, owner(c, ENTRUSTING, 'entrust'), 'none')
    assert not any(TASK in (facts.get('command_proposal') or '') for _purpose, facts in seen)
    assert root_of(c, row) is None


def test_one_row_still_costs_one_judgment(cases):
    """#1757 stays: the entrusting question is part of the row's one scheduling judgment."""
    c = cases('one')
    line = entrusted_line(c)
    seen = owner_judge(c)
    check(c, owner(c, ENTRUSTING, 'entrust'), line)
    assert [purpose for purpose, _facts in seen] == ['scheduling-authority']


def test_the_lines_stop_ends_a_root_no_row_carries(cases):
    c = cases('stop-revise')
    line = entrusted_line(c)
    owner_judge(c)
    job = owner(c, ENTRUSTING, 'entrust')
    c.service.preparations_service.line_handler(job)({'action': 'revise', 'line': line,
                                                       'version': c.service.lines.current(line)['version'],
                                                       'report_promise': 'Weekly review with costs'})
    with c.store.db() as db:
        root_id = owner_roots.standing_line_root(db, c.clock[0], line)['id']
    c.service.preparations_service.stop_line(line, end_line=False)
    with c.store.db() as db:
        assert owner_roots.get(db, root_id)['revoked_reason'] == owner_roots.LINE_STOPPED
        assert owner_roots.standing_line_root(db, c.clock[0], line) is None


def test_entrusting_the_line_again_renews_the_work_already_set_up(cases):
    """Codex P2 on #1897: rows under an ended root of the line's entrusting get the renewed root and end."""
    from test_condition_checks_972 import START
    from datetime import datetime, timedelta, timezone
    c = cases('renew')
    line = entrusted_line(c)
    soon = datetime.fromtimestamp(START + 3600, timezone(timedelta(hours=9))).strftime('%Y-%m-%dT%H:%M%z')
    owner_judge(c, 'owner_end', soon)
    row = check(c, owner(c, ENTRUSTING, 'entrust'), line)
    old_root = row['root_id']
    assert root_of(c, row) is not None
    c.clock[0] = START + 2 * 3600
    assert root_of(c, row) is None
    owner_judge(c)
    job = owner(c, ENTRUSTING, 'again')
    c.service.preparations_service.line_handler(job)({'action': 'revise', 'line': line,
                                                       'version': c.service.lines.current(line)['version'],
                                                       'report_promise': 'Weekly review with costs'})
    renewed = c.preps.get(row['id'])
    assert renewed['root_id'] != old_root and renewed['standing_end'] is None
    assert root_of(c, renewed)['line_id'] == line
    assert c.service.row_standing_refusal(renewed) is None
