"""#1765: a later command's revision of earlier work is shown as a revision, not as a second command.

Display and status only: each row still shows (and runs under) its own ``root_id``.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService`` and preparations status, a
FixtureDecisionEngine and a fake clock.
"""
from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_commanded_standing_1678 import judges, trade
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import at, owner

FIRST, SECOND = 'Every 5 minutes until the close, and I leave the orders to you', 'Change the exit rule to a tighter stop'


def revised_pair(c):
    judges(c, request=False, commanded=True, end='until_stopped')
    first = trade(c, owner(c, FIRST, 'first'), every_minutes='5', until=at(c.clock[0] + 3600))
    judges(c, request=False, commanded=True, end='until_stopped')
    second = trade(c, owner(c, SECOND, 'second'), replaces=first['id'], every_minutes='5', until=at(c.clock[0] + 3600))
    assert first['root_id'] and second['root_id'] and first['root_id'] != second['root_id']
    return first, second


def status(c):
    data = c.service.preparations_status()
    return data, {row['id']: row for row in data['preparations']}, {root['id']: root for root in data['roots']}


def test_a_revision_shows_as_changed_work_of_the_earlier_command(case):  # noqa: F811
    c = case
    first, second = revised_pair(c)
    data, rows, roots = status(c)
    # Truthful authority: the live revision runs under the later command, whose group lists it.
    assert rows[second['id']]['root_id'] == second['root_id'] == c.preps.get(second['id'])['root_id']
    assert roots[second['root_id']]['rows'] == [second['id']]
    group = roots[second['root_id']]
    assert group['revision_only'] is True
    assert group['revises'] == [{'id': first['root_id'], 'name': FIRST, 'count': 1}]
    assert rows[second['id']]['revised_from'] == [{'id': first['root_id'], 'name': FIRST}]
    # The earlier version is cancelled, not listed as live work of its command.
    assert rows[first['id']]['state'] == prep.STATE_CANCELLED
    assert all(item['state'] in prep.ACTIVE_STATES for item in rows.values() if item['id'] in group['rows'])


def test_the_status_text_names_the_earlier_command(case):  # noqa: F811
    c = case
    first, second = revised_pair(c)
    label = c.service.settings_orchestrator._preparation_label(c.preps.get(second['id']))
    assert msg('owner_roots.display_under', name=SECOND) in label
    assert msg('owner_roots.display_revised', earlier=FIRST) in label


def test_a_separate_command_is_not_marked_as_a_revision(case):  # noqa: F811
    c = case
    judges(c, request=False, commanded=True, end='until_stopped')
    first = trade(c, owner(c, FIRST, 'first'), every_minutes='5', until=at(c.clock[0] + 3600))
    judges(c, request=False, commanded=True, end='until_stopped')
    other = trade(c, owner(c, 'Another unrelated position', 'other'), every_minutes='5', until=at(c.clock[0] + 3600),
                  goal='Watch a different thing and report')
    assert other['root_id'] != first['root_id']
    _, rows, roots = status(c)
    for row in (first, other):
        assert 'revised_from' not in rows[row['id']]
        group = roots[row['root_id']]
        assert group['revises'] == [] and group['revised_by'] == [] and group['revision_only'] is False
    label = c.service.settings_orchestrator._preparation_label(c.preps.get(other['id']))
    assert 'display_revised' not in label and msg('owner_roots.display_revised', earlier=FIRST) not in label


def test_the_cancelled_earlier_version_is_not_live_and_the_earlier_command_has_no_live_row(case):  # noqa: F811
    c = case
    first, second = revised_pair(c)
    data, rows, roots = status(c)
    live = {row_id for root in roots.values() for row_id in root['rows'] if rows[row_id]['state'] in prep.ACTIVE_STATES}
    assert live == {second['id']}  # the cancelled first version is listed under no live group
    assert rows[first['id']]['state'] == prep.STATE_CANCELLED and 'revised_from' not in rows[first['id']]


def test_an_undone_revision_does_not_make_the_original_look_revised(case):  # noqa: F811
    """Codex P2 on #1766: restoring A's row after B revised it must not show A's work as B's revision."""
    c = case
    first, second = revised_pair(c)
    c.preps.restore(first['id'])
    _, rows, roots = status(c)
    assert rows[first['id']]['state'] in prep.ACTIVE_STATES and rows[second['id']]['state'] == prep.STATE_CANCELLED
    assert 'revised_from' not in rows[first['id']]
    assert roots[first['root_id']]['revises'] == [] and roots[first['root_id']]['revision_only'] is False


def test_an_abandoned_branch_is_not_an_ancestor_of_a_later_revision(case):  # noqa: F811
    """Codex P2 on #1766: B replaces A, the owner restores A, C replaces A: C revised A only, not B."""
    c = case
    first, second = revised_pair(c)
    c.preps.restore(first['id'])
    judges(c, request=False, commanded=True, end='until_stopped')
    third = trade(c, owner(c, 'Third change to the same work', 'third'), replaces=first['id'], every_minutes='5',
                  until=at(c.clock[0] + 3600))
    _, rows, roots = status(c)
    assert rows[third['id']]['revised_from'] == [{'id': first['root_id'], 'name': FIRST}]
    assert [item['id'] for item in roots[third['root_id']]['revises']] == [first['root_id']]


def test_clearing_finished_rows_keeps_the_revision_shown(case):  # noqa: F811
    """Codex P2 on #1766: deleting the cancelled earlier row does not turn the revision back into a plain command."""
    c = case
    first, second = revised_pair(c)
    c.preps.delete_finished()
    assert c.preps.get(first['id']) is None
    _, rows, roots = status(c)
    assert [item['id'] for item in rows[second['id']]['revised_from']] == [first['root_id']]
    assert roots[second['root_id']]['revision_only'] is True
