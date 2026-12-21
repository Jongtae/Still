"""#2084: the AI is told when the owner's own typed message entrusts a line, with that command's end.

On 2026-12-21 the owner typed one message entrusting an existing money line for a year.  Still recorded the
owner command root for the line (#1896), but the order-authority line of the current context (#2026) listed only
standing delegations, so the plan and the worker read an older standing delegation that ended a week earlier as
the line's authority.  The worker then drafted an extension of that delegation and asked the owner to renew
authority the owner had just given.  Now the context line, the line's read and the result of the call that recorded
the root state the standing owner command and its end.  Facts only: nothing here creates or widens a root.

Evidence class: model-free unit tests (local deterministic) with the real QuickStore, ``AgentService``, entrusted
lines, owner roots and a FixtureDecisionEngine with a fake clock.
"""
from personal_agent import owner_roots
from personal_agent.information_use import ORDER_AUTHORITY_LINE
from personal_agent.messages import msg
from test_entrusted_line_command_1896 import ASKING, ENTRUSTING, entrusted_line, owner_judge
from test_continuous_line_1218 import owner
from test_line_terms_1838 import TERMS
from test_one_scheduling_judgment_1757 import cases  # noqa: F401 (fixture)

COMMAND = "owner command: the owner's own typed message entrusted line 'Brokerage account'"


def authority_line(c, job):
    text = c.service.current_context_text(job) or ''
    return next((line for line in text.split('\n') if line.startswith(ORDER_AUTHORITY_LINE)), None)


def draft(c, job, line, version=None):
    args = {'action': 'draft_terms', 'line': line, 'entrust': 'yes', **TERMS}
    if version is not None:
        args['terms_version'] = version
    return c.service.preparations_service.line_handler(job)(args)


def standing_on(c, line, ends_at):
    with c.store.db() as db:
        owner_roots.set_standing(db, c.clock[0], {'effects': list(owner_roots.EFFECT_KINDS), 'ends_at': ends_at,
                                                  'line_id': line})


def test_the_context_states_the_owner_command_beside_an_earlier_ending_delegation(cases):  # noqa: F811
    """The live shape: a standing delegation on the line ends first; the owner's typed entrusting ends later."""
    c = cases('both')
    line = entrusted_line(c)
    owner_judge(c)
    asking = owner(c, ASKING, 'ask')
    standing_on(c, line, c.clock[0] + 7 * 86400)
    before = authority_line(c, asking)
    assert '| standing delegation:' in before and COMMAND not in before
    draft(c, owner(c, ENTRUSTING, 'entrust'), line)
    after = authority_line(c, owner(c, ASKING, 'later'))
    assert '| standing delegation:' in after and COMMAND in after
    assert 'until the owner ends it' in after and 'no renewal' in after


def test_an_owner_command_alone_is_stated_even_with_autonomy_off_and_no_delegation(cases):  # noqa: F811
    c = cases('alone')
    line = entrusted_line(c)
    owner_judge(c)
    asking = owner(c, ASKING, 'ask')
    assert authority_line(c, asking) is None
    draft(c, owner(c, ENTRUSTING, 'entrust'), line)
    told = authority_line(c, asking)
    assert COMMAND in told and 'payment autonomy off' in told


def test_words_that_do_not_entrust_record_and_state_no_command(cases):  # noqa: F811
    c = cases('no-entrust')
    line = entrusted_line(c)
    owner_judge(c)
    asking = owner(c, ASKING, 'ask')
    result = draft(c, asking, line)
    assert 'owner_command' not in result
    assert msg('lines.owner_command_next', command='').split(':')[0] not in result['next_step']
    assert authority_line(c, asking) is None
    read = c.service.preparations_service.line_read(line)
    assert 'owner_command' not in read and 'Owner command:' not in read['text']


def test_the_call_that_records_the_command_tells_the_worker_to_act_under_it(cases):  # noqa: F811
    c = cases('told')
    line = entrusted_line(c)
    owner_judge(c)
    entrust = owner(c, ENTRUSTING, 'entrust')
    result = draft(c, entrust, line)
    assert result['terms_state'] == 'draft'
    assert "entrusted line 'Brokerage account'" in result['owner_command']
    assert result['next_step'].endswith(msg('lines.owner_command_next', command=result['owner_command']))
    # Another Work of the owner's that records no root of its own is not told that its words entrusted the line.
    other = c.service.preparations_service.line_handler(owner(c, ASKING, 'other'))(
        {'action': 'revise', 'line': line, 'version': c.service.lines.current(line)['version'],
         'report_promise': 'Weekly review with costs'})
    assert 'owner_command' not in other


def test_the_lines_read_states_the_command_until_the_line_stops(cases):  # noqa: F811
    c = cases('read')
    line = entrusted_line(c)
    owner_judge(c)
    draft(c, owner(c, ENTRUSTING, 'entrust'), line)
    read = c.service.preparations_service.line_read(line)
    assert 'Owner command: ' in read['text'] and 'no standing delegation' in read['owner_command']
    c.service.preparations_service.stop_line(line, end_line=False)
    asking = owner(c, ASKING, 'after')
    assert authority_line(c, asking) is None


def test_an_ended_command_is_not_stated(cases):  # noqa: F811
    c = cases('ended')
    line = entrusted_line(c)
    owner_judge(c)
    draft(c, owner(c, ENTRUSTING, 'entrust'), line)
    with c.store.db() as db:
        db.execute('UPDATE owner_roots SET ends_at=? WHERE line_id=? AND kind=?',
                   (c.clock[0] - 1, line, owner_roots.KIND_COMMAND))
    assert authority_line(c, owner(c, ASKING, 'later')) is None
    assert 'owner_command' not in c.service.preparations_service.line_read(line)
