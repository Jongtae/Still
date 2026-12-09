"""#1757: a scheduled row's authority questions are answered in one structured judgment.

On 2026-12-09 one owner-typed Work set up 6 rows and spent 18 judgments (3 per row) on who asked for them;
the Work hit its model-call limit after one worker attempt.  The save path now registers every question it
will read (the request, the line for the day, the command and its end) and asks them together when the
first answer is read.  An engine that cannot answer structured questions is asked each one alone, as before.

These tests hold: one call per row; for the same facts, the row's authority (``accepted_by``, its root and
``standing_end``) equals the authority the separate judgments give; an undecided or misshapen answer leaves
the row as an unasked row (no command root, so no order or payment authority).

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations and standing
rule, FixtureDecisionEngine scripts and a fake clock.
"""
import itertools
from types import SimpleNamespace

import pytest

from personal_agent import preparations as prep
from personal_agent.decision import (BinaryDecision, DecisionConfidence, FixtureDecisionEngine, OUTCOME_DECIDED,
                                     OUTCOME_UNAVAILABLE, STRUCTURED_UNSUPPORTED, StructuredDecision,
                                     fixture_confidence)
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from test_condition_checks_972 import START
from test_continuous_line_1218 import at, open_line, owner, schedule

COMMAND = 'Trade the held stock in the after-hours session until 8 pm'
AUTHORITY = ('explicit-preparation-request', 'commanded-action-run', 'scheduling-authority')


def make(path):
    def offline(*args, **kwargs):
        pytest.fail('unexpected external transport')

    path.mkdir()
    store = QuickStore(path)
    service = AgentService(store, ModelAdapter(offline), offline)
    clock = [START]
    service.preparations.clock = lambda: clock[0]
    owner_id = store.enqueue('Run on a condition', 'owner', owner_typed=True)
    return SimpleNamespace(service=service, store=store, clock=clock, owner=owner_id, preps=service.preparations)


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


def command_answer(commanded, end, until):
    return {'commanded': commanded, 'end': end if commanded else 'not_stated', 'until': until if commanded else ''}


def alone(c, request, line_today, commanded, end='until_stopped', until=''):
    """The judgments asked one by one (an engine without structured answers for the merged question)."""
    calls = []

    def judge(context, _proposition):
        if context.purpose != 'explicit-preparation-request':
            return None
        calls.append(context.purpose)
        answer = line_today if 'Continue the line' in context.facts['proposed_preparation'] else request
        return BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence())

    def structured(context, _question, _schema):
        if context.purpose != 'commanded-action-run':
            return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(engine=STRUCTURED_UNSUPPORTED,
                                                                                         sent=False))
        calls.append(context.purpose)
        return StructuredDecision(OUTCOME_DECIDED, command_answer(commanded, end, until), fixture_confidence())

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=structured))
    return calls


def together(c, request, line_today, commanded, end='until_stopped', until='', answer=None):
    """The one structured judgment; ``answer`` replaces the scripted decision when given."""
    calls = []

    def structured(context, _question, schema):
        assert context.purpose == 'scheduling-authority', context.purpose
        calls.append(dict(context.facts))
        if answer is not None:
            return answer(schema)
        data = {}
        if 'requested' in schema['properties']:
            data['requested'] = request
        if 'line_today' in schema['properties']:
            data['line_today'] = line_today
        if 'commanded' in schema['properties']:
            data.update(command_answer(commanded, end, until))
        return StructuredDecision(OUTCOME_DECIDED, data, fixture_confidence())

    def judge(context, _proposition):
        assert context.purpose not in AUTHORITY, context.purpose
        return None

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=structured))
    return calls


def authority(c, row):
    root = c.service.row_root(row)
    return (row['accepted_by'], row['standing_end'], root and (root['kind'], root['ends_at']),
            c.service.row_standing_refusal(row))


def trade_row(c, **overrides):
    result = c.service.preparation_scheduler(owner(c, COMMAND, 'cmd'), '')({
        'kind': 'prepare', 'offer': 'Trade every 5 minutes', 'line': 'none',
        'goal': 'Check the price and place the limit order the rules allow',
        'due': at(c.clock[0] + 120), 'every_minutes': '5', 'until': at(c.clock[0] + 2 * 3600), **overrides})
    return c.preps.get(result['preparation_id'])


def line_row(c):
    line_id = open_line(c)
    today_end = c.preps.owner_day_end(c.clock[0])
    return schedule(c, owner(c, 'Turn Incoming reports back on and trade it', 'evening'), line_id,
                    due=at(today_end + 8 * 3600), every_minutes='30', until=at(today_end + 15 * 3600))


FACTS = list(itertools.product((True, False), repeat=3))


@pytest.mark.parametrize('request_, line_today, commanded', FACTS)
def test_a_line_row_gets_the_same_authority_from_one_judgment(cases, request_, line_today, commanded):
    first, second = cases('alone'), cases('together')
    separate = alone(first, request_, line_today, commanded)
    expected = authority(first, line_row(first))
    merged = together(second, request_, line_today, commanded)
    assert authority(second, line_row(second)) == expected
    assert len(merged) == 1 and len(separate) >= 1
    assert {'request_proposal', 'line_proposal', 'command_proposal'} <= set(merged[0])
    assert 'Continue the line' in merged[0]['line_proposal']


@pytest.mark.parametrize('request_, commanded, end, until', [
    (False, True, 'until_stopped', ''), (False, True, 'owner_end', '2026-10-14T20:00'),
    (False, True, 'not_stated', ''), (True, True, 'until_stopped', ''), (True, False, 'not_stated', ''),
    (False, False, 'not_stated', '')])
def test_a_commanded_row_gets_the_same_authority_and_end_from_one_judgment(cases, request_, commanded, end, until):
    first, second = cases('alone'), cases('together')
    alone(first, request_, False, commanded, end, until)
    expected = authority(first, trade_row(first))
    merged = together(second, request_, False, commanded, end, until)
    assert authority(second, trade_row(second)) == expected
    assert len(merged) == 1
    assert 'line_proposal' not in merged[0]
    assert merged[0]['owner_message'] == COMMAND


def test_six_rows_cost_six_judgments(cases):
    """The 2026-12-09 shape: 6 commanded rows were 18 judgments; now one per row."""
    c = cases('six')
    merged = together(c, False, False, True)
    job = owner(c, COMMAND, 'six')
    for hour in range(6):
        c.service.preparation_scheduler(job, '')({
            'kind': 'prepare', 'offer': f'Step {hour}', 'line': 'none', 'goal': f'Carry out step {hour} of the trade',
            'due': at(c.clock[0] + 600 + hour * 3600)})
    assert len(merged) == 6


@pytest.mark.parametrize('broken', ['unavailable', 'misshapen'])
def test_an_undecided_or_misshapen_answer_leaves_the_row_unasked(cases, broken):
    """Fail-closed: no command root, so the row's runs cannot order or pay; nothing is asked again."""
    c = cases(broken)

    def answer(schema):
        if broken == 'unavailable':
            return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(failure='timeout'))
        return StructuredDecision(OUTCOME_DECIDED, {name: 'yes' for name in schema['properties']},
                                  fixture_confidence())
    merged = together(c, True, True, True, answer=answer)
    row = trade_row(c)
    assert len(merged) == 1
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert c.service.row_root(row) is None
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'


def test_a_work_not_in_the_owners_words_asks_only_the_request(cases):
    c = cases('relayed')
    merged = together(c, False, False, True)
    work_id = c.store.enqueue(COMMAND, 'relayed', owner_typed=True, owner_words=False)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work_id,))
    c.service.preparation_scheduler(c.store.job(work_id), '')({
        'kind': 'prepare', 'offer': 'Trade', 'line': 'none', 'goal': 'Place the order', 'due': at(c.clock[0] + 600)})
    assert len(merged) == 1
    assert set(merged[0]) & {'line_proposal', 'command_proposal'} == set()
