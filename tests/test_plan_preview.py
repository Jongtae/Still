"""#407: the owner reads what was understood and the plan before a long Work runs.

Evidence class: model-free, fixture transports.  A FixtureDecisionEngine
answers the plan call, a scripted compatible-API model is the worker and a
recording Telegram transport replaces the wire; the real QuickStore,
``AgentService`` (Telegram ingress, ``run_one``) and ``Orchestration`` run
unchanged.  No live model or Telegram is contacted, and none is claimed.
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from personal_agent import mcp_bridge
from personal_agent.agent_runtime import Capabilities, ToolError, evidence_summary, recorded_arguments
from personal_agent.bounded_execution import BOUNDED_PROFILE
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.decision import OUTCOME_DECIDED, FixtureDecisionEngine, StructuredDecision, fixture_confidence
from personal_agent.orchestrator import (MAX_PREVIEW_STEPS, PREVIEW_SHOWN, Orchestration, plan_preview, preview_text)
from personal_agent.quickstart_store import PREVIEW_PROJECTION, UPDATE_PROJECTION, QuickStore

from test_orchestrator import decided, plan, unit_catalogue
from test_preparations import CHAT, GENERATION, SECRET, _Case, call, finish

PREVIEW = {'understanding': '이번 주말 부산 1박 숙소를 찾으시는 걸로 이해했어요.',
           'approach': '해운대 근처에서 가격과 후기를 비교해 볼게요.',
           'steps': ['후보 숙소 찾기', '가격과 후기 비교', '세 곳 추천']}
EMPTY = {'understanding': '', 'approach': '', 'steps': []}


class PlanPreviewUnit(unittest.TestCase):
    """The decision model writes the preview with the first plan; Still bounds and carries it."""

    def orchestration(self, answers, can_preview):
        asked, events = [], []
        answers = list(answers)

        def structured(context, question, schema):
            asked.append((question, schema))
            return decided(answers.pop(0)) if answers else None
        orchestration = Orchestration(ConversationJudgments(FixtureDecisionEngine(structured=structured)),
                                      unit_catalogue(), request='부산 숙소 찾아줘',
                                      record=lambda status, detail: events.append((status, detail)),
                                      can_preview=can_preview)
        return orchestration, asked, events

    def test_offered_only_on_the_first_plan_of_a_work_that_can_show_it(self):
        orchestration, asked, events = self.orchestration([{**plan('a', ''), 'preview': PREVIEW}], True)
        attempt = orchestration.first()
        question, schema = asked[0]
        self.assertIn('preview', question)
        self.assertEqual(schema['required'][-1], 'preview')
        self.assertEqual(attempt.preview, PREVIEW)
        self.assertEqual(events[0][1]['preview_steps'], 3)
        self.assertNotIn(PREVIEW['understanding'], json.dumps(events, ensure_ascii=False),
                         'Evidence keeps the step count; the words are the transcript\'s')
        self.assertFalse(orchestration.can_preview, 'a re-plan never writes one')
        self.assertNotIn('preview', orchestration._schema(orchestration.catalogue.available())['properties'])

        orchestration, asked, events = self.orchestration([{**plan('a', ''), 'preview': PREVIEW}], False)
        attempt = orchestration.first()
        question, schema = asked[0]
        self.assertNotIn('preview', schema['properties'])
        self.assertNotIn('planner_preview', question)
        self.assertIsNone(attempt.preview)
        self.assertNotIn('preview_steps', events[0][1])

    def test_a_short_reply_has_no_preview_and_a_malformed_one_is_refused(self):
        orchestration, _asked, _events = self.orchestration([{**plan('a', ''), 'preview': EMPTY}], True)
        self.assertIsNone(orchestration.first().preview)
        orchestration, _asked, _events = self.orchestration(
            [{**plan('a', ''), 'preview': {'understanding': '', 'approach': '찾아볼게요.', 'steps': ['찾기']}}], True)
        self.assertIsNone(orchestration.first().preview, 'without an understanding nothing is shown')
        orchestration, _asked, _events = self.orchestration(
            [{**plan('a', ''), 'preview': {'understanding': '네, 22일 라운딩을 11시 12분으로 바꿀게요.', 'approach': '',
                                          'steps': []}}], True)
        self.assertEqual(preview_text(orchestration.first().preview), '네, 22일 라운딩을 11시 12분으로 바꿀게요.',
                         'one natural message, no list (owner feedback 2026-10-31)')
        orchestration, _asked, _events = self.orchestration(
            [{**plan('a', ''), 'preview': {'understanding': 'x', 'approach': '', 'steps': '한 단계'}}], True)
        self.assertEqual(orchestration.first().fallback, 'plan_invalid')

    def test_the_preview_is_bounded_and_reads_as_understanding_approach_then_numbered_steps(self):
        bounded = plan_preview({'understanding': ' 길게\n' + 'u' * 400, 'approach': '',
                                'steps': ['  하나  ', '', *(f'단계 {n}' for n in range(9))]})
        self.assertEqual(len(bounded['understanding']), 300)
        self.assertEqual(len(bounded['steps']), MAX_PREVIEW_STEPS)
        self.assertEqual(bounded['steps'][0], '하나', 'blank steps are dropped and whitespace folded')
        self.assertEqual(preview_text(PREVIEW),
                         '이번 주말 부산 1박 숙소를 찾으시는 걸로 이해했어요. 해운대 근처에서 가격과 후기를 비교해 볼게요.\n\n'
                         '1. 후보 숙소 찾기\n2. 가격과 후기 비교\n3. 세 곳 추천')

    def test_only_a_shown_preview_reaches_the_brief_and_every_later_attempt_keeps_it(self):
        orchestration, _asked, events = self.orchestration(
            [{**plan('a', ''), 'preview': PREVIEW}], True)
        attempt = orchestration.first()
        self.assertIsNone(attempt.brief(), 'not shown yet: the worker is not told about it')
        orchestration.preview_shown(attempt, preview_text(PREVIEW))
        self.assertIn('1. 후보 숙소 찾기', attempt.brief())
        self.assertIn('not an instruction', attempt.brief())
        self.assertEqual([status for status, _detail in events][-1], PREVIEW_SHOWN)
        orchestration.attempts.append(attempt)
        redelegated, _invalid = orchestration.validate(plan('a', '다른 방법'), orchestration.catalogue.available(), 2)
        self.assertIsNone(redelegated.preview)
        self.assertIn('1. 후보 숙소 찾기', redelegated.brief(adjusted=True))


class PlanFactsCarryConnections(unittest.TestCase):
    """#501: the plan call (and so the preview it writes) reads what each connection can do, uncut.

    The browser sign-ins and API-slot lines come after the current-state snapshot in the
    current-context section; cut with the snapshot at ``CURRENT_CONTEXT_FACT_CHARS`` they were
    the first text lost.  Real snapshot renderer, real slot notes, a fixture decision engine.
    """

    @staticmethod
    def snapshot(note_repeat=4):
        from personal_agent.current_context import SITUATION_CHARS, render
        note = ('오늘 아침 판교로 출근했고 오후에 회의가 두 개 있으며 저녁에는 가족과 외식 약속이 있다고 함. '
                '메일을 여섯 가지로 분류하기로 합의했고 처리해 달라고 함. ' * note_repeat)[:SITUATION_CHARS]
        return render({'version': 1, 'as_of': '2026-10-31T09:12:00+09:00', 'timezone': 'Asia/Seoul',
                       'timezone_source': 'owner', 'local_time': '2026-10-31T09:12 Saturday',
                       'hypotheses': [{'ref': 'state:a1', 'predicate': 'situation', 'value': note, 'kind': 'situation',
                                       'state': 'active', 'until': '2026-10-31T23:59'},
                                      {'ref': 'state:a2', 'predicate': 'current_place', 'value': '회사 (판교)',
                                       'place_ref': 'profile:work', 'kind': 'place', 'state': 'active',
                                       'until': '2026-10-31T18:00'}],
                       'anchors': [{'ref': 'profile:home', 'label': '집 (성남시 분당구)'},
                                   {'ref': 'profile:work', 'label': '회사 (판교)'},
                                   {'ref': 'profile:parents', 'label': '부모님 댁 (수원)'}],
                       'locations': [{'ref': 'obs:1', 'status': 'stale', 'approx': '37.39,127.11', 'age_min': 300,
                                      'label': '판교역 근처', 'kind': 'sender'}]})

    @staticmethod
    def route_lines():
        from personal_agent.api_requests import context_line
        from personal_agent.connection_slots import SLOT_SPECS, _slot
        from personal_agent.quickstart_service import BROWSER_SIGNINS_LINE

        class Store:
            def config(self, key, default=None):
                return default
        browser = BROWSER_SIGNINS_LINE + ', '.join(f'{site} (owner signed in 2026-10-20 10:00)' for site in
                                                   ('shop.example', 'news.example', 'books.example', 'market.example'))
        slots = context_line(Store(), {name: _slot(name, None, writable=bool(spec.get('write_requires')))
                                       for name, spec in SLOT_SPECS.items()})
        return browser, slots

    def plan_facts(self, current):
        seen = []
        engine = FixtureDecisionEngine(structured=lambda context, question, schema: seen.append(context))
        orchestration = Orchestration(ConversationJudgments(engine), unit_catalogue(), request='처리해줘',
                                      sections={'current_context': current}, can_preview=True)
        orchestration.first()
        return orchestration, seen[0]

    def test_a_long_snapshot_no_longer_cuts_what_the_connections_can_do(self):
        from personal_agent.orchestrator import CURRENT_CONTEXT_FACT_CHARS
        browser, slots = self.route_lines()
        for snapshot in (self.snapshot(), self.snapshot() + ' ' + 'x' * 3000):
            current = f'{snapshot}\n{browser}\n{slots}'
            self.assertGreater(len(current), CURRENT_CONTEXT_FACT_CHARS, 'the measured case: the section is cut')
            self.assertNotIn(slots, current[:CURRENT_CONTEXT_FACT_CHARS], 'the slot line was what the old cut lost')
            orchestration, context = self.plan_facts(current)
            self.assertTrue(any(slots in str(value) for value in context.facts.values()),
                            'every slot note reaches the plan call whole')
            self.assertEqual(context.facts['connections'], f'{browser}\n{slots}')
            self.assertNotIn(slots, context.facts['current_context'])
            self.assertNotIn(browser, context.facts['current_context'])
            self.assertTrue(context.facts['current_context'].startswith(snapshot[:CURRENT_CONTEXT_FACT_CHARS]),
                            'the snapshot keeps its own bound')
            self.assertLessEqual(len(context.facts['current_context']), CURRENT_CONTEXT_FACT_CHARS)
            self.assertFalse(context.too_large())
            self.assertEqual(orchestration.sections['current_context'], current, 'the worker section is unchanged')

    def test_the_code_run_line_is_a_route_line_too(self):
        # #983: code-run secret sets have their own line; the plan still reads it as a connection.
        from personal_agent.api_requests import CODE_RUN_LINE
        browser, slots = self.route_lines()
        code = CODE_RUN_LINE + 'example-set (api.example.com) [code_run secrets only: EXAMPLE_SET_KEY [header_or_body]]'
        _orchestration, context = self.plan_facts(f'{self.snapshot()}\n{browser}\n{slots}\n{code}')
        self.assertEqual(context.facts['connections'], f'{browser}\n{slots}\n{code}')
        self.assertNotIn(code, context.facts['current_context'])

    def test_a_section_without_route_lines_reads_as_before(self):
        from personal_agent.orchestrator import CURRENT_CONTEXT_FACT_CHARS
        snapshot = self.snapshot() + ' ' + 'x' * 3000
        _orchestration, context = self.plan_facts(snapshot)
        self.assertEqual(context.facts['current_context'], snapshot[:CURRENT_CONTEXT_FACT_CHARS])
        self.assertEqual(context.facts['connections'], 'none')

    def test_the_information_use_audit_still_names_the_signed_in_sites_the_plan_read(self):
        from personal_agent.information_use import context_claims
        browser, slots = self.route_lines()
        orchestration, _context = self.plan_facts(f'{self.snapshot()}\n{browser}\n{slots}')
        labels = [claim['label'] for claim in context_claims(orchestration.sent_sections['current_context'])]
        self.assertIn('로그인한 사이트: shop.example', labels)
        self.assertTrue(any(label.startswith('장소:') for label in labels), 'the snapshot claims stay too')

    def test_guard_the_preview_question_points_at_the_routes_it_was_given(self):
        """A wording guard only; the behaviour above is what the plan call receives."""
        from personal_agent.orchestrator import PREVIEW_QUESTION, QUESTION
        self.assertIn('connections', PREVIEW_QUESTION)
        self.assertIn('connections', QUESTION)


class _PreviewCase(_Case):
    """A paired Telegram Work whose first plan writes ``self.preview``."""
    REQUEST = '이번 주말 부산 숙소 찾아줘'

    def setUp(self):
        super().setUp()
        self.preview = dict(PREVIEW)
        self.schemas = []

        def structured(context, question, schema):
            self.schemas.append(schema)
            offered = 'preview' in schema['properties']
            data = {'reply': '', 'worker': schema['properties']['worker']['enum'][0], 'model': '', 'brief': {'notes': ''},
                    'reason': 'fits', 'account_change': False, 'owner_situation': False,
                    **({'preview': self.preview} if offered else {})}
            return StructuredDecision(OUTCOME_DECIDED, data, fixture_confidence())
        base = self.judge
        self.judge = FixtureDecisionEngine(judge=base._judge, structured=structured)
        self.service.use_decision_engine(self.judge)
        self.sent_before_worker = None

        def first_step(body):
            self.sent_before_worker = list(self.texts())
            return {'content': '해운대 근처 숙소 세 곳을 골랐어요.'}
        self.script = [first_step]

    def preview_rows(self, work):
        with self.store.db() as db:
            return [dict(row) for row in db.execute(
                'SELECT content FROM messages WHERE job_id=? AND delivery_projection=?', (work, PREVIEW_PROJECTION))]



class PlanPreviewService(_PreviewCase):
    """A paired Telegram Work: the preview goes out once before the worker, then the reply."""

    def test_the_preview_is_sent_once_before_the_worker_and_is_not_the_reply(self):
        work = self.receive(self.REQUEST)
        text = preview_text(PREVIEW)
        self.assertEqual(self.sent_before_worker, [text], 'the owner reads it before the worker starts')
        [sent] = self.sends()
        self.assertEqual(sent['reply_parameters']['message_id'], self.message_id, 'anchored to the owner message')
        self.assertEqual(self.preview_rows(work), [{'content': text}])
        self.assertIn('1. 후보 숙소 찾기', json.dumps(self.model_calls[0], ensure_ascii=False),
                      'the worker is told what the owner was shown')
        reply = self.store.job(work)['response']
        self.assertTrue(reply and reply != text)
        self.assertEqual(self.store.last_reply(work)['content'], reply, 'the reply, never the preview')
        self.assertEqual(self.store.shown_preview(work), text)
        with self.store.db() as db:
            shown = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='orchestrator' AND status=?",
                               (work, PREVIEW_SHOWN)).fetchall()
        self.assertEqual(len(shown), 1)
        self.service.deliver_one()
        self.assertEqual(self.texts(), [text, reply])

    def resumed(self, work):
        """The owner approved a step of ``work``: it runs again (``_queue_action_continuation``)."""
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='queued',delivery='none' WHERE id=?", (work,))
            db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'action_continuation','queued',"
                       "'{\"resumed\": true}',?)", (work, self.now))
        self.schemas.clear()
        self.model_calls.clear()
        self.assertTrue(self.service.run_one())

    def test_a_work_resumed_after_an_approval_does_not_say_its_first_line_again(self):
        """#2242: the plan is not asked for one, and the worker still knows what the owner was shown."""
        work = self.receive(self.REQUEST)
        text = preview_text(PREVIEW)
        for _approval in range(2):
            self.script = [{'content': '두 곳을 더 예약했어요.'}] * 3
            self.resumed(work)
            self.assertTrue(self.schemas)
            self.assertFalse([schema for schema in self.schemas if 'preview' in schema['properties']])
            self.assertIn('1. 후보 숙소 찾기', json.dumps(self.model_calls[0], ensure_ascii=False))
        self.assertEqual(self.texts().count(text), 1)
        self.assertEqual(len(self.preview_rows(work)), 1)
        self.assertIsNotNone(self.service.owner_updater(self.store.job(work)), 'the worker may still tell what it finds')

    def test_a_resumed_work_that_never_said_one_still_can(self):
        self.preview = dict(EMPTY)
        work = self.receive(self.REQUEST)
        self.assertEqual(self.preview_rows(work), [])
        self.preview = dict(PREVIEW)
        self.script = [{'content': '골랐어요.'}] * 3
        self.resumed(work)
        self.assertEqual(self.preview_rows(work), [{'content': preview_text(PREVIEW)}])

    def test_a_preview_row_is_not_an_earlier_answer_of_its_work(self):
        work = self.store.enqueue(self.REQUEST, 'tg-preview', 'telegram:gen-1', 77)
        with self.store.db() as db:
            db.execute('INSERT INTO messages(role,content,channel,created,job_id,delivery_projection) VALUES (?,?,?,?,?,?)',
                       ('assistant', 'preview', 'telegram:gen-1', self.now, work, PREVIEW_PROJECTION))
        self.assertFalse(self.service._answered_before(work))
        self.assertIsNone(self.store.last_reply(work))

    def test_a_short_reply_sends_no_preview(self):
        self.preview = dict(EMPTY)
        work = self.receive('고마워')
        self.assertEqual(self.sent_before_worker, [])
        self.assertEqual(self.preview_rows(work), [])

    def test_a_web_work_is_not_offered_a_preview(self):
        work = self.web_turn(self.REQUEST)
        self.assertNotIn('preview', self.schemas[-1]['properties'])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.preview_rows(work), [])
        self.assertEqual(self.store.job(work)['status'], 'succeeded')

    def test_a_preview_that_could_not_be_sent_leaves_the_work_running_as_before(self):
        original = self._telegram

        def refusing(url, body=None, headers=None, timeout=60):
            if url.endswith('/sendMessage') and self.sent_before_worker is None:
                return {'ok': False, 'error_code': 400, 'description': 'Bad Request'}
            return original(url, body, headers, timeout)
        self.service.telegram_transport = refusing
        work = self.receive(self.REQUEST)
        self.assertEqual(self.store.job(work)['status'], 'succeeded')
        self.assertEqual(self.preview_rows(work), [])
        self.assertNotIn('1. 후보 숙소 찾기', json.dumps(self.model_calls[0], ensure_ascii=False),
                         'the worker is not told about a preview the owner never saw')

    def test_a_stored_secret_never_reaches_the_preview(self):
        self.preview = {**PREVIEW, 'understanding': f'토큰 {SECRET} 로 확인하시는 걸로 이해했어요.'}
        work = self.receive(self.REQUEST)
        self.assertNotIn(SECRET, json.dumps(self.sends(), ensure_ascii=False))
        self.assertNotIn(SECRET, self.preview_rows(work)[0]['content'])

    def test_the_steer_judgment_reads_the_shown_preview(self):
        work = self.receive(self.REQUEST)
        asked = []

        def judge(context, proposition):
            asked.append(context)
            return None
        self.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        side = self.store.enqueue('아니 해운대 말고 광안리로', 'tg-side', 'telegram:gen-1', 77)
        self.service.judge_steer(work, side, '아니 해운대 말고 광안리로')
        [context] = [item for item in asked if item.purpose == 'running-work-steer']
        self.assertEqual(context.facts['shown_plan'], preview_text(PREVIEW))


class TellOwnerTool(unittest.TestCase):
    """#407: the worker speaks up in the conversation; the tool exists only where the service wired it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name) / 'data')

    def caps(self, **kwargs):
        return Capabilities(self.store, None, {}, '', 'job', lambda *a: None, **kwargs)

    def names(self, caps):
        return [d['function']['name'] for d in caps.definitions()]

    def test_offered_only_when_wired_and_it_sends_the_words_it_was_given(self):
        self.assertNotIn('tell_owner', self.names(self.caps()))
        told = []
        caps = self.caps(owner_update=told.append)
        self.assertIn('tell_owner', self.names(caps))
        result = caps.execute('tell_owner', {'text': '  후보 다섯 곳 찾았어요. 이제 가격을 비교해 볼게요.  '})
        self.assertEqual(told, ['후보 다섯 곳 찾았어요. 이제 가격을 비교해 볼게요.'])
        self.assertEqual(evidence_summary('tell_owner', result), {'sent': True, 'channel': 'telegram'})
        for bad in ('', '   ', 'x' * 501, 3):
            with self.subTest(text=bad), self.assertRaises(ToolError):
                caps.execute('tell_owner', {'text': bad})
        self.assertEqual(len(told), 1)

    def test_a_delegated_specialist_cannot_message_the_owner(self):
        with self.assertRaises(ToolError) as raised:
            self.caps(owner_update=lambda text: None, delegated=True).execute('tell_owner', {'text': '안녕하세요'})
        self.assertEqual(raised.exception.code, 'owner_update_unavailable')

    def test_its_text_is_recorded_by_length_only(self):
        recorded = recorded_arguments('tell_owner', {'text': '후보 다섯 곳 찾았어요.'})
        self.assertNotIn('후보', json.dumps(recorded, ensure_ascii=False))

    def listed(self, job_id):
        requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]
        out = io.StringIO()
        with mock.patch.object(sys, 'stdin', io.StringIO(''.join(json.dumps(r) + '\n' for r in requests))), \
                contextlib.redirect_stdout(out):
            mcp_bridge.serve(str(self.store.root), job_id, profile=BOUNDED_PROFILE, browser_relay=str(self.store.root / 'relay'))
        replies = {reply['id']: reply for reply in map(json.loads, out.getvalue().splitlines())}
        return [tool['name'] for tool in replies[2]['result']['tools']]

    def test_the_bridge_lists_it_only_after_a_preview_was_shown(self):
        work = self.store.enqueue('부산 숙소 찾아줘', 'tg-1', f'telegram:{GENERATION}', CHAT)
        self.assertNotIn('tell_owner', self.listed(work))
        with self.store.db() as db:
            db.execute('INSERT INTO messages(role,content,channel,created,job_id,delivery_projection) VALUES (?,?,?,?,?,?)',
                       ('assistant', '미리보기', f'telegram:{GENERATION}', 1.0, work, PREVIEW_PROJECTION))
        self.assertIn('tell_owner', self.listed(work))


class TellOwnerService(_PreviewCase):
    """After a preview the worker's own messages reach the chat mid-Work, at most three, then the reply."""

    def updates(self, work):
        with self.store.db() as db:
            return [row['content'] for row in db.execute(
                'SELECT content FROM messages WHERE job_id=? AND delivery_projection=? ORDER BY id', (work, UPDATE_PROJECTION))]

    def offered(self, body):
        return [tool['function']['name'] for tool in body.get('tools') or ()]

    def test_the_worker_speaks_up_mid_work_and_its_answer_still_comes_last(self):
        sent_at_answer = []

        def answer(body):
            sent_at_answer.append(list(self.texts()))
            return finish('f', '1', summary='세 곳을 골랐어요.')
        self.script = [{'content': None, 'tool_calls': [call('1', 'tell_owner', text='후보 다섯 곳 찾았어요. 이제 가격을 비교해 볼게요.')]},
                       answer]
        work = self.receive(self.REQUEST)
        self.assertIn('tell_owner', self.offered(self.model_calls[0]))
        self.assertIn('tell_owner if it is offered', json.dumps(self.model_calls[0], ensure_ascii=False))
        self.assertEqual(sent_at_answer[0], [preview_text(PREVIEW), '후보 다섯 곳 찾았어요. 이제 가격을 비교해 볼게요.'],
                         'the owner read it while the worker was still working')
        self.assertEqual(self.updates(work), ['후보 다섯 곳 찾았어요. 이제 가격을 비교해 볼게요.'])
        reply = self.store.job(work)['response']
        self.assertEqual(self.store.last_reply(work)['content'], reply, 'an interim message is never the reply')
        self.service.deliver_one()
        self.assertEqual(len(self.sends()), 3)

    def test_at_most_three_messages_and_a_secret_never_reaches_the_chat(self):
        self.script = [{'content': None, 'tool_calls': [call(str(n), 'tell_owner', text=f'{n}번째 소식 {SECRET}')]}
                       for n in range(1, 5)] + [finish('f', '1', summary='끝났어요.')]
        work = self.receive(self.REQUEST)
        self.assertEqual(len(self.updates(work)), 3)
        self.assertNotIn(SECRET, json.dumps(self.sends(), ensure_ascii=False))
        with self.store.db() as db:
            refused = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='tell_owner' AND status='failed'",
                                 (work,)).fetchall()
        self.assertEqual(len(refused), 1)
        self.assertIn('owner_update_limit', refused[0]['detail'])

    def test_an_unavailable_chat_tells_the_worker_to_include_the_update_in_its_answer(self):
        work = self.receive(self.REQUEST)
        tell = self.service.owner_updater(self.store.job(work))
        self.store.put('telegram', {'enabled': False})
        with self.assertRaises(ToolError) as raised:
            tell('소식이 있어요.')
        self.assertEqual(raised.exception.code, 'owner_update_unavailable')
        self.assertEqual(str(raised.exception), '지금은 대화로 메시지를 보낼 수 없어요. 답에 담아 주세요.')
        self.assertFalse(self.updates(work))

    def test_without_a_preview_the_tool_is_not_offered(self):
        self.preview = dict(EMPTY)
        self.receive('고마워')
        self.assertNotIn('tell_owner', self.offered(self.model_calls[0]))


if __name__ == '__main__':
    unittest.main()


class PlanReplyDelivery749(_PreviewCase):
    def test_direct_plan_reply_uses_the_shared_delivery_and_reaction_path(self):
        base = self.judge
        def structured(context, question, schema):
            data = {'reply': '이미 주신 내용으로 답할 수 있어요.', 'needs_doing': False,
                    'worker': schema['properties']['worker']['enum'][0], 'model': '',
                    'brief': {'notes': ''}, 'reason': 'Given facts suffice.',
                    'account_change': False, 'owner_situation': False, 'technical_work': False,
                    'preview': dict(EMPTY)}
            return StructuredDecision(OUTCOME_DECIDED, data, fixture_confidence())
        self.service.use_decision_engine(FixtureDecisionEngine(judge=base._judge, structured=structured))
        work = self.receive(self.REQUEST)
        row = self.store.job(work)
        self.assertEqual((row['status'], row['goal_outcome'], row['effect_state'], row['delivery']),
                         ('succeeded', 'answered_by_plan', 'none', 'pending'))
        self.assertEqual(self.model_calls, [])
        self.assertEqual(self.sends(), [])
        self.service.deliver_one()
        self.assertEqual(self.store.job(work)['delivery'], 'sent')
        self.assertEqual(self.texts(), [row['response']])
        self.assertTrue(any(method == 'setMessageReaction' for method, _body in self.telegram))
