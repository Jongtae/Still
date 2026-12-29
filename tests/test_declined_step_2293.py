"""#2293: a press, a typing or a connection write the owner said no to is not made by a later, milder judgment.

Before, the no only took the request away: the same step judged reversible (or only a look) afterwards was made
without asking.

Evidence class: model-free; the real store, approval queue and write gate.  Judgments are scripted.
"""
from types import SimpleNamespace
from unittest import mock

import pytest

from personal_agent import browser_session as bs
from personal_agent.agent_runtime import ToolError
from personal_agent.conversation_handoff import JUDGMENT_NO, JUDGMENT_YES
from test_browser_session import ORIGIN
from test_ended_approval_asked_again_2206 import run  # noqa: F401 - fixture

steps = pytest.mark.parametrize('operation', ['browser_click', 'browser_type'])


class Step:
    """One press or typing of a scheduled run, straight at the write gate that every such step passes."""

    def __init__(self, run, operation, target='Remove'):  # noqa: F811
        self.run, self.operation, self.target = run, operation, target
        self.binding = bs.step_binding(run.job['id'], operation, ORIGIN + '/list', target, target)

    def make(self, judged):
        """The gate's answer: the refusal's code, or ``'made'`` when the step may go on."""
        with mock.patch.object(self.run.service.decision_judge, 'connector_effect', return_value=judged):
            try:
                self.ticket = self.run.service.self_set_write(
                    self.run.job, self.binding, None, self.operation, ORIGIN + '/list', ('button', self.target),
                    description=self.target, note='Remove the entry.', values={'target': self.target})
            except ToolError as exc:
                return exc.code
        return 'made'

    def waiting(self):
        row = self.run.service._browser_request(self.run.job['id']) or {}
        return row.get('state') == 'requested' and row['offer_digest']

    def answer(self, decision):
        self.run.status('partial')
        self.run.service.browser_step_decision({'work_id': self.run.job['id'], 'decision': decision, 'digest': self.waiting()})
        self.run.status('running')


@pytest.fixture
def step(run, request):  # noqa: F811
    run.begin('press')
    made = Step(run, request.param)
    assert made.make('irreversible') == 'approval_required' and made.waiting()
    return made


both = pytest.mark.parametrize('step', ['browser_click', 'browser_type'], indirect=True)


@both
@pytest.mark.parametrize('outside', [False, True], ids=['', 'outside content read'])
@pytest.mark.parametrize('judged', ['reversible', 'read', 'navigate', 'irreversible', None])
def test_a_declined_step_is_neither_made_nor_asked_again(step, judged, outside):
    """Once outside content was read, every press is judged anew; that judgment does not undo the no either."""
    step.answer('deny')
    if outside:
        step.run.store.mark_outside_content(step.run.job['id'], {'category': 'ai-connection'})
        assert step.run.store.outside_content_sources(step.run.job['id'])
    assert [step.make(judged) for _ in range(2)] == ['owner_declined'] * 2
    assert not step.waiting()


@pytest.mark.parametrize('declared', ['read', 'navigate', 'mutate'])
def test_declined_typing_is_not_let_through_by_what_the_step_declares(run, declared):  # noqa: F811
    """Through the browser tool: typing declared as no change does not reach the gate unless it was declined."""
    run.begin('type')
    typed = []
    original = run.page.type
    run.page.type = lambda *args, **kwargs: typed.append(args) or original(*args, **kwargs)

    def write(effect):
        with run.judged('irreversible', 'irreversible'), pytest.raises(ToolError) as refused:
            run.browser.run('browser_type', {'target': 'Memo', 'text': 'one line', 'effect': effect, 'approval_note': 'Write it.'})
        return refused.value.code
    assert write('mutate') == 'approval_required'
    Step.answer(SimpleNamespace(run=run, waiting=lambda: run.service._browser_request(run.job['id'])['offer_digest']), 'deny')
    assert write(declared) == 'owner_declined' and typed == []


@both
def test_newer_owner_words_ask_again_and_only_a_yes_makes_it_once(step):
    step.answer('deny')

    def judge(words, *_args, **_kwargs):
        return SimpleNamespace(outcome=JUDGMENT_YES if 'remove it after all' in words else JUDGMENT_NO)
    with mock.patch.object(step.run.service.decision_judge, 'press_requested', side_effect=judge):
        step.run.says('remove it after all', 'later')
        step.run.handed()
        assert step.make('reversible') == 'approval_required' and step.waiting()
        assert step.make('reversible') == 'approval_required', 'a milder judgment does not answer for the owner'
        step.answer('approve')
        assert step.make('reversible') == 'made'
        step.run.service.browser_approvals_for(step.run.job).self_set_write_finished(step.ticket)
        assert step.make('reversible') == 'effect_replayed'


@both
def test_another_step_and_a_step_never_declined_are_judged_as_before(step):
    step.answer('deny')
    assert Step(step.run, step.operation, 'Collapse').make('reversible') == 'made'


@both
def test_an_unanswered_step_is_not_taken_as_declined(step):
    assert step.make('reversible') == 'made'


def test_a_declined_connection_write_is_not_made_by_a_milder_judgment(run):  # noqa: F811
    run.begin('press')
    binding = {**bs.step_binding(run.job['id'], 'api_request', 'https://notes.test/items', 'POST', 'one'), 'action': 'api_request'}

    def write(judged):
        with mock.patch.object(run.service.decision_judge, 'connector_effect', return_value=judged):
            try:
                run.service.self_set_write(run.job, binding, 'api:notes', 'POST', 'https://notes.test/items', ('text',),
                                           description='add an item', note='Add an item.', values={'text': 'one'})
            except ToolError as exc:
                return exc.code
        return 'made'
    assert write('irreversible') == 'approval_required'
    Step.answer(SimpleNamespace(run=run, waiting=lambda: run.service._browser_request(run.job['id'])['offer_digest']), 'deny')
    assert write('reversible') == 'owner_declined'
