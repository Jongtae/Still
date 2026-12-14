"""#1901: a worker's chat answer whose form measurably reads badly is reshaped by the owner's AI.

Still measures form and checks the rewrite; it keeps the rewrite only when the same numbers and
links survive and the form is no worse.  Anything else sends the answer as written.
"""

from types import SimpleNamespace

from personal_agent.agent_runtime import CHAT_SURFACE_NOTE, SURFACE_NOTES, surface_section
from personal_agent.conversation_handoff import REPLY_FORM_QUESTION, ConversationJudgments
from personal_agent.decision import OUTCOME_DECIDED, FixtureDecisionEngine, StructuredDecision, fixture_confidence
from personal_agent.reply_form import (MAX_BOLD, MAX_CHARS, MAX_RESHAPE_CHARS, form_signals, keeps_content,
                                       needs_reshaping)
from personal_agent.work_executor import WorkExecutor

LINK = 'https://example.org/quote/1'
DENSE = (f"**Closed at 22,250 (+1.37%)**, in line with the index (+1.32%). **Watch 22,500** next session. [Source]({LINK})\n\n"
         "- **Range** opened 21,950 and moved between **21,850** and **22,500**, closing 250 below the high; "
         "volume was **296,898** shares, under half the previous session, and the after-market quote stayed at 22,250 "
         "with institutions net buyers of 54,087 shares while foreign holders sold 18,281 shares again.\n")
CLEAN = (f"**Closed at 22,250 (+1.37%)**, in line with the index (+1.32%). Watch 22,500 next session.\n\n"
         "- Range: opened 21,950, between 21,850 and 22,500, closing 250 below the high.\n"
         "- Volume: 296,898 shares, under half the previous session; after-market 22,250.\n"
         "- Flows: institutions bought 54,087 shares, foreign holders sold 18,281.\n\n"
         f"Source: {LINK}")


def test_form_signals_measure_bold_paragraphs_items_and_code():
    signals = form_signals(DENSE)
    assert signals['bold'] == 6
    assert signals['item'] > 220 and signals['paragraph'] < 220
    assert not signals['code'] and not signals['table']
    assert form_signals('```\nprint(1)\n```')['code']
    assert form_signals('| a | b |\n|---|---|\n| 1 | 2 |')['table']
    # A link's target is not counted as text the owner reads.
    assert form_signals(f'[a]({LINK})')['paragraph'] == 1


def test_needs_reshaping_only_past_a_limit_and_never_code_or_long_documents():
    assert needs_reshaping(form_signals(DENSE))
    assert not needs_reshaping(form_signals(CLEAN))
    assert not needs_reshaping(form_signals('**a** **b** **c**'))
    assert needs_reshaping(form_signals(' '.join(f'**{n}**' for n in range(MAX_BOLD + 1))))
    assert needs_reshaping(form_signals('word ' * (MAX_CHARS // 5 + 10)))
    assert not needs_reshaping(form_signals('```\n' + '**x** ' * 10 + '\n```\n' + '**y** ' * 10))
    assert not needs_reshaping(form_signals('word ' * (MAX_RESHAPE_CHARS // 5 + 10)))


def test_keeps_content_accepts_a_reshape_with_the_same_numbers_and_links():
    assert keeps_content(DENSE, CLEAN)


def test_keeps_content_refuses_a_dropped_added_or_changed_fact():
    assert not keeps_content(DENSE, CLEAN.replace('54,087', 'about 54 thousand'))  # a number dropped
    assert not keeps_content(DENSE, CLEAN.replace('Watch 22,500', 'Watch 22,600'))  # a number changed
    assert not keeps_content(DENSE, CLEAN + '\n\nAlso 3 more.')  # a number added
    assert not keeps_content(DENSE, CLEAN.replace(LINK, 'https://example.org/other'))  # a link changed
    assert not keeps_content(DENSE, CLEAN.replace('Source: ' + LINK, ''))  # a link dropped
    assert not keeps_content(DENSE, '')
    assert not keeps_content(DENSE, None)


def test_keeps_content_refuses_a_flipped_sign():
    assert not keeps_content('Change: **-1.37%**, *a* **b** **c** **d**', 'Change: **+1.37%**.')
    assert not keeps_content('Change: \u22121.37%.', 'Change: 1.37%.')
    assert keeps_content('Change: **-1.37%** today, **really**, **yes**, **ok**.', 'Change: **-1.37%** today, really.')


def test_keeps_content_compares_complete_link_destinations():
    band, film = 'https://en.wikipedia.org/wiki/Still_(band)', 'https://en.wikipedia.org/wiki/Still_(film)'
    assert not keeps_content(f'See [the page]({band}) for **a** **b**.', f'See [the page]({film}).')
    assert not keeps_content(f'See {band} for it.', f'See {film}.')
    assert keeps_content(f'See [the page]({band}) for **a** **b**.', f'Source: {band}')
    assert keeps_content(f'Read it ({band}).', f'Read {band}')


def test_keeps_content_refuses_a_longer_or_worse_form():
    assert not keeps_content(CLEAN, CLEAN + ' and more words')
    plain = 'one two three four five six seven eight nine ten eleven twelve.'
    assert keeps_content(plain, '**one** **two** **three** four.')
    assert not keeps_content(plain, '**one** **two** **three** **four**.')


def _judgments(reply):
    seen = []

    def structured(context, question, schema):
        seen.append((context, question, schema))
        return StructuredDecision(OUTCOME_DECIDED, {'reply': reply}, fixture_confidence())
    return ConversationJudgments(FixtureDecisionEngine(structured=structured)), seen


def test_reply_form_asks_the_judgment_ai_with_request_surface_and_answer():
    judgments, seen = _judgments(CLEAN)
    assert judgments.reply_form('How did it close?', DENSE, SURFACE_NOTES['telegram'], work_id='w1') == CLEAN
    (context, question, schema), = seen
    assert question == REPLY_FORM_QUESTION
    assert context.facts == {'owner_request': 'How did it close?', 'surface': SURFACE_NOTES['telegram'], 'answer': DENSE}
    assert schema['required'] == ['reply']


def test_reply_form_never_sends_an_answer_a_redaction_would_change():
    seen = []
    judgments = ConversationJudgments(FixtureDecisionEngine(structured=lambda *a: seen.append(a)),
                                      redactor=lambda text: text.replace('22,250', '[secret]'))
    assert judgments.reply_form('q', DENSE, CHAT_SURFACE_NOTE) is None
    assert seen == []


def test_reply_form_is_none_without_a_structured_answer():
    assert ConversationJudgments(FixtureDecisionEngine()).reply_form('q', DENSE, CHAT_SURFACE_NOTE) is None
    judgments, _ = _judgments('   ')
    assert judgments.reply_form('q', DENSE, CHAT_SURFACE_NOTE) is None


def test_imessage_worker_is_told_it_answers_in_a_chat_without_markdown():
    section = surface_section({'surface': 'imessage'})
    assert 'chat message' in section and 'Markdown does not render' in section


class _Service:
    def __init__(self, reshaped, surface='telegram'):
        self.asked, self.stages = [], []
        self.decision_judge = SimpleNamespace(reply_form=self._reply_form)
        self._reshaped, self._surface = reshaped, surface

    def _reply_form(self, request, answer, surface, work_id=None):
        self.asked.append((request, answer, surface, work_id))
        if isinstance(self._reshaped, Exception):
            raise self._reshaped
        return self._reshaped

    def surface_of(self, job):
        return SimpleNamespace(name=self._surface) if self._surface else None

    def record_stage(self, job_id, stage, since, db=None, **extra):
        self.stages.append((job_id, stage, extra))


def _run(response=DENSE, **overrides):
    values = dict(job={'id': 'w1', 'message': 'How did it close?', 'request_key': 'k'}, response=response,
                  outcome='succeeded', system_response=False, reply_source='worker', worker_answer=response)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_finish_keeps_a_reshape_that_keeps_the_content():
    service = _Service(CLEAN)
    run = _run()
    WorkExecutor(service)._reshape_reply(run)
    assert run.response.rstrip() == CLEAN
    assert service.asked == [('How did it close?', DENSE.rstrip(), SURFACE_NOTES['telegram'], 'w1')]
    assert service.stages == [('w1', 'reply_form', {'result': 'kept'})]


def test_finish_sends_the_answer_as_written_when_the_reshape_changes_a_fact():
    service = _Service(CLEAN.replace('54,087', '54,000'))
    run = _run()
    WorkExecutor(service)._reshape_reply(run)
    assert run.response == DENSE
    assert service.stages == [('w1', 'reply_form', {'result': 'refused'})]


def test_finish_sends_the_answer_as_written_when_the_judgment_fails():
    for reshaped, result in ((None, 'none'), (RuntimeError('down'), 'none')):
        service = _Service(reshaped)
        run = _run()
        WorkExecutor(service)._reshape_reply(run)
        assert run.response == DENSE and service.stages == [('w1', 'reply_form', {'result': result})]


def test_a_scheduled_run_without_a_chat_surface_gets_the_chat_note():
    service = _Service(CLEAN, surface=None)
    WorkExecutor(service)._reshape_reply(_run())
    assert service.asked[0][2] == CHAT_SURFACE_NOTE


def test_only_a_worker_answer_that_needs_it_is_reshaped():
    cases = (_run(response=CLEAN), _run(system_response=True), _run(reply_source='still_receipt'),
             _run(outcome='failed'), _run(worker_answer=None), _run(worker_answer='something else'),
             _run(job={'id': 'w1', 'message': 'q', 'request_key': 'replay:x'}))
    for run in cases:
        service = _Service(CLEAN)
        before = run.response
        WorkExecutor(service)._reshape_reply(run)
        assert run.response == before and service.asked == [] and service.stages == []


def test_still_notices_and_receipts_after_the_answer_are_never_sent_or_changed():
    """#1901 review: Still appends notices, disclosures and receipts before finish; they stay as written."""
    receipt = '\n\nSaved: /Users/owner/Results/report (1).md\n\nAnother AI answered this time.'
    service = _Service(CLEAN)
    run = _run(response=DENSE.rstrip() + receipt, worker_answer=DENSE)
    WorkExecutor(service)._reshape_reply(run)
    assert service.asked[0][1] == DENSE.rstrip()
    assert run.response == CLEAN + receipt
