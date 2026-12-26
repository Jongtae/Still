"""#1927: the owner changes a standing delegation in the conversation, wider or narrower.

Live 2026-12-15: an owner's typed request to stop applying a loss limit ended with no change, because a delegation could
only be added, narrowed or revoked.

Evidence class: model-free local tests with the real store, settings drafts and payment gate.
"""
import json

import pytest

from personal_agent import owner_roots
from personal_agent.settings_orchestrator import SettingsError
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import capped_run, delegate, gate, observe
from test_owner_root_delegation_1704 import run_of, still_row


def change(c, root, work=None, **fields):
    """The AI's draft of the owner's change, confirmed by the owner exactly."""
    settings = c.service.settings_orchestrator
    channel = (work or {}).get('channel', 'web')
    draft = settings.propose('owner', channel, 'standing_delegations', 'change', json.dumps({'id': root, **fields}),
                             work_id=(work or {}).get('id'))
    assert settings.confirm('owner', channel, draft['draft_id'], draft['digest'])['state'] == 'applied'
    [item] = c.service.standing_delegations()['delegations']
    return item


def standing(c):
    [item] = c.service.standing_delegations()['delegations']
    return item


def both_limits_run(c):
    """A day's loss of 150 on 1000, under an amount limit of 100 and a share limit of 50 %."""
    line = open_line(c, 'Account')
    for total in (1000, 850):
        observe(c, line, total)
    root = delegate(c, line, day_loss_limit=100, day_loss_pct=50)
    switch(c, True)
    return line, root, run_of(c, still_row(c, line=line))


def test_lifting_an_unmeasurable_loss_cap_lets_the_next_order_go(case):
    c = case
    line = open_line(c, 'Account')
    delegate(c, line, day_loss_pct=2, capabilities=['broker'])
    switch(c, True)
    run = run_of(c, still_row(c, line=line))
    assert gate(c, run, capability='broker') is None  # no balance read: the loss cannot be measured
    item = change(c, standing(c)['id'], day_loss_pct=None)
    assert (item['day_loss_pct'], item['capabilities'], item['line_id']) == (None, ['broker'], line)
    assert gate(c, run, argument='buy 2', capability='broker')['root'] == item['id']


def test_raising_a_reached_cap_measures_the_loss_against_the_new_one(case):
    c = case
    line, _root, run = capped_run(c, day=100, cumulative=500, totals=(1000, 850))
    assert gate(c, run) is None  # 150 lost, over 100
    change(c, standing(c)['id'], day_loss_limit=200)
    assert gate(c, run, argument='buy 2')
    observe(c, line, 750)  # 250 lost, over the new limit too
    assert gate(c, run, argument='buy 3') is None


@pytest.mark.parametrize('fields', [{'note': 'renamed'}, {'cumulative_loss_limit': None}, {'day_loss_limit': 90}])
def test_a_reached_cap_keeps_holding_when_the_change_does_not_raise_it(case, fields):
    c = case
    line, _root, run = capped_run(c, day=100, cumulative=500, totals=(1000, 850))
    assert gate(c, run) is None
    observe(c, line, 1000)  # recovered, but the day's latch holds
    change(c, standing(c)['id'], **fields)
    assert gate(c, run, argument='buy 2') is None
    # Nor does a second change that still leaves the cap alone.
    change(c, standing(c)['id'], note='again')
    assert gate(c, run, argument='buy 3') is None


@pytest.mark.parametrize('raised, sent', [({'day_loss_pct': 60}, False), ({'day_loss_limit': 200}, True),
                                          ({'day_loss_limit': None}, True), ({'day_loss_pct': None}, False),
                                          ({'day_loss_limit': 200, 'day_loss_pct': 60}, True)])
def test_raising_one_limit_of_a_day_keeps_a_latch_the_other_reached(case, raised, sent):
    """Codex P1 on #1932: 150 of 1000 is over the amount limit 100, not over the 50 % one."""
    c = case
    line, _root, run = both_limits_run(c)
    assert gate(c, run) is None
    observe(c, line, 1000)  # recovered, but the day's latch holds
    change(c, standing(c)['id'], **raised)
    assert bool(gate(c, run, argument='buy 2')) is sent


def test_a_limit_reached_after_the_first_also_keeps_the_latch(case):
    c = case
    line, _root, run = both_limits_run(c)
    assert gate(c, run) is None
    observe(c, line, 400)  # now over 50 % too
    assert gate(c, run, argument='buy 2') is None
    observe(c, line, 1000)
    change(c, standing(c)['id'], day_loss_limit=2000)
    assert gate(c, run, argument='buy 3') is None


@pytest.mark.parametrize('raised, sent', [({'cumulative_loss_limit': 200}, False), ({'cumulative_loss_pct': 60}, False),
                                          ({'cumulative_loss_limit': 200, 'cumulative_loss_pct': 60}, True)])
def test_a_cumulative_amount_and_share_each_keep_their_own_latch(case, raised, sent):
    """Codex P1 on #1932: 1000, then the delegation, 1450 and 850: 150 lost by amount and by share (10 % is 100).

    Both are measured from when the line was entrusted (#2138); raising one limit leaves the other's latch.
    """
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    delegate(c, line, cumulative_loss_limit=100, cumulative_loss_pct=10)
    observe(c, line, 1450)
    observe(c, line, 850)
    switch(c, True)
    run = run_of(c, still_row(c, line=line))
    assert gate(c, run) is None
    with c.store.db() as db:
        [trip] = db.execute('SELECT loss,limits FROM owner_root_cap_trips').fetchall()
    assert tuple(trip) == ('150', 'cumulative_loss_limit cumulative_loss_pct')
    observe(c, line, 1450)  # recovered
    change(c, standing(c)['id'], **raised)
    assert bool(gate(c, run, argument='buy 2')) is sent


def test_a_latch_written_before_limits_were_recorded_counts_for_every_limit(case):
    c = case
    line, _root, run = both_limits_run(c)
    assert gate(c, run) is None
    with c.store.db() as db:
        db.execute('UPDATE owner_root_cap_trips SET limits=NULL')
    observe(c, line, 1000)
    change(c, standing(c)['id'], day_loss_limit=200)
    assert gate(c, run, argument='buy 2') is None
    change(c, standing(c)['id'], day_loss_pct=60)
    assert gate(c, run, argument='buy 3')


def test_the_preview_shows_what_stands_now_and_what_it_becomes(case):
    c = case
    line = open_line(c, 'Account')
    delegate(c, line, day_loss_limit=100)
    settings = c.service.settings_orchestrator
    before = standing(c)
    draft = settings.propose('owner', 'web', 'standing_delegations', 'change',
                             json.dumps({'id': before['id'], 'day_loss_limit': 300}))
    now, after = settings._standing_scope_text(before), settings._standing_scope_text({**before, 'day_loss_limit': 300.0})
    assert now != after and draft['summary'].index(now) < draft['summary'].index(after)
    assert standing(c) == before  # a draft changes nothing


@pytest.mark.parametrize('asked', [False, True])
def test_only_the_owners_own_typed_words_change_one(case, monkeypatch, asked):
    c = case
    line = open_line(c, 'Account')
    delegate(c, line, day_loss_limit=100)
    root = standing(c)['id']
    run = run_of(c, still_row(c, line=line))
    with pytest.raises(SettingsError):  # a run Still set up itself
        change(c, root, work=run, day_loss_limit=None)
    work = owner(c, 'Stop applying the day loss limit', 'typed')
    monkeypatch.setattr(c.service, 'owner_settings_request', lambda job: lambda summary: asked)
    if asked:
        assert change(c, root, work=work, day_loss_limit=None)['day_loss_limit'] is None
    else:
        with pytest.raises(SettingsError):
            change(c, root, work=work, day_loss_limit=None)
        assert standing(c)['day_loss_limit'] == 100


def test_a_change_cannot_move_the_line_its_caps_are_measured_on_or_revive_an_ended_one(case):
    c = case
    line, other = open_line(c, 'Account'), open_line(c, 'Other')
    delegate(c, line, day_loss_limit=100)
    root = standing(c)['id']
    for fields in ({'line_id': other}, {'line_id': None}, {'ends_at': c.clock[0] - 1}):
        with pytest.raises(SettingsError):
            change(c, root, **fields)
    c.service.set_standing_delegation({'revoke': root})
    with pytest.raises(SettingsError):
        change(c, root, note='again')
    with c.store.db() as db, pytest.raises(owner_roots.RootRefusal):
        owner_roots.change_standing(db, c.clock[0], root, {'note': 'again'})
