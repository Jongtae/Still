"""The ACP client's per-call decisions and bounded turn, against a scripted agent (#1404)."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import acp  # noqa: F401
except ImportError:  # the SDK is a declared dependency; an environment without it skips
    acp = None

from personal_agent.acp_client import REFUSAL_FOLLOW_UPS, REFUSAL_TEXT, AcpError, McpServer, Steers, run_turn

FAKE_AGENT = str(Path(__file__).parent / 'fixtures' / 'acp_fake_agent.py')


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class AcpClientTurn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = Path(self.tmp.name)
        self.log = self.cwd / 'agent.log'

    def turn(self, prompt, decide=lambda call: False, mode='', **options):
        options.setdefault('auth_method', 'cached_token')
        options.setdefault('timeout', 30)
        return run_turn(sys.executable, (FAKE_AGENT, str(self.log), mode), cwd=self.cwd, env={'PATH': '/usr/bin:/bin'},
                        prompt=prompt, decide=decide, **options)

    def events(self, name=None):
        rows = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []
        return [row for row in rows if name is None or row['event'] == name]

    def test_a_turn_returns_the_agents_text_result_metadata_and_declares_no_client_capability(self):
        server = McpServer('bridge', '/runtime/python', ('-m', 'bridge'), (('TOKEN_FILE', '/runtime/token'),))
        turn = self.turn('say done', servers=(server,))
        self.assertEqual((turn.text, turn.stop_reason), ('working. done', 'end_turn'))
        self.assertEqual(turn.meta, {'modelId': 'fake-model', 'usage': {'inputTokens': 3}})
        self.assertEqual((turn.decisions, turn.tool_calls), ([], []))
        [started] = self.events('initialize')
        self.assertEqual((started['fs_read'], started['fs_write'], started['terminal']), (False, False, False))
        self.assertEqual(self.events('authenticate'), [{'event': 'authenticate', 'method': 'cached_token'}])
        [session] = self.events('new_session')
        self.assertEqual(session['servers'], [['bridge', '/runtime/python', ['-m', 'bridge'], [['TOKEN_FILE', '/runtime/token']]]])
        self.assertEqual(Path(session['cwd']).resolve(), self.cwd.resolve())

    def test_the_answer_is_the_last_message_and_an_agent_without_ids_is_read_as_before(self):
        # #2349: a correction reached the running turn, so the agent wrote two messages with no tool call between them.
        for chunks, answer in (('a=I will check |a=the link.|b=Yes, |b=cancelled.', 'Yes, cancelled.'),
                               ('a=One |a=answer.', 'One answer.'),
                               ('a=The answer.|b= ', 'The answer. '),
                               ('=I will check.|=Done.', 'working. I will check.Done.')):
            with self.subTest(chunks=chunks):
                turn = self.turn('messages:' + chunks)
                self.assertTrue(turn.answer.endswith(answer), turn.answer)
                self.assertNotIn('the link', turn.answer)
                self.assertIn(chunks.split('|')[0].partition('=')[2], turn.text, 'the whole text is still kept')

    def test_an_allowed_call_selects_allow_once_and_the_decision_sees_the_call(self):
        seen = []
        turn = self.turn('use the tool', decide=lambda call: seen.append(call) or True)
        # #1475: with what the agent reported about the call before it asked.
        self.assertEqual(seen, [{'id': 'call-1', 'title': 'probe__write', 'kind': 'other', 'input': {'path': 'note.txt', 'text': 'hi'},
                                 'reported': {'id': 'call-1', 'title': 'probe__write', 'status': 'pending', 'kind': '',
                                              'output': None, 'input': None, 'meta': {}}}])
        self.assertEqual(self.events('permission'), [{'event': 'permission', 'outcome': 'selected', 'option': 'allow-once'}])
        self.assertEqual(len(self.events('tool_ran')), 1)
        self.assertEqual(turn.decisions, [{'id': 'call-1', 'title': 'probe__write', 'input': {'path': 'note.txt', 'text': 'hi'},
                                           'allowed': True, 'selected': 'allow_once'}])
        self.assertEqual(turn.tool_calls, [{'id': 'call-1', 'title': 'probe__write', 'status': 'completed', 'kind': '', 'output': None}])
        self.assertTrue(turn.text.endswith('ran'))

    def test_each_report_on_a_tool_call_reaches_the_observer_in_order_and_an_observer_error_is_ignored(self):
        seen = []

        def observer(row):
            seen.append((row['title'], row['status']))
            raise RuntimeError('an observer never ends the turn')
        turn = self.turn('use the tool', decide=lambda call: True, on_tool=observer)
        self.assertEqual(seen, [('probe__write', 'pending'), ('probe__write', 'completed')])
        self.assertEqual(turn.stop_reason, 'end_turn')

    def test_a_refused_call_selects_reject_once_and_the_tool_does_not_run(self):
        for decide in (lambda call: False, lambda call: 'yes', lambda call: 1 / 0):
            with self.subTest(decide=decide):
                self.log.unlink(missing_ok=True)
                turn = self.turn('use the tool', decide=decide)
                self.assertEqual(self.events('permission'), [{'event': 'permission', 'outcome': 'selected', 'option': 'reject-once'}])
                self.assertEqual(self.events('tool_ran'), [])
                self.assertEqual((turn.decisions[0]['allowed'], turn.decisions[0]['selected']), (False, 'reject_once'))
                self.assertTrue(turn.text.endswith('refused'))

    def test_an_agent_that_stops_after_a_refusal_is_told_once_and_the_turn_continues(self):
        turn = self.turn('use the tool stops-when-refused')
        self.assertEqual(self.events('tool_ran'), [])
        self.assertEqual([row['text'] for row in self.events('prompt')], ['use the tool stops-when-refused', REFUSAL_TEXT])
        self.assertEqual((turn.stop_reason, turn.text), ('end_turn', 'working. refused continued'))
        # An allowed call that ran is not followed up, and nothing is sent when the turn simply ended.
        self.log.unlink()
        self.turn('use the tool stops-when-refused', decide=lambda call: True)
        self.assertEqual(len(self.events('prompt')), 1)

    def test_a_stop_that_arrives_with_the_refusal_sends_no_follow_up(self):
        # The owner stops as the refused prompt comes back cancelled: nothing more is asked of the agent.
        with self.assertRaises(AcpError) as failed:
            self.turn('use the tool stops-when-refused', stopped=lambda: bool(self.events('permission')))
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertEqual([row['text'] for row in self.events('prompt')], ['use the tool stops-when-refused'])

    def test_an_agent_that_keeps_cancelling_gets_one_follow_up_per_refusal_not_a_loop(self):
        turn = self.turn('use the tool stops-when-refused', mode='always-cancels')
        self.assertEqual(turn.stop_reason, 'cancelled')
        self.assertEqual(len(self.events('prompt')), 2)
        self.assertLessEqual(len(self.events('prompt')) - 1, REFUSAL_FOLLOW_UPS)

    def test_session_options_reach_the_agent_as_given(self):
        self.turn('say done', session_meta={'rules': 'answer briefly'})
        self.assertEqual(self.events('new_session')[0]['meta'], {'rules': 'answer briefly'})
        self.log.unlink()
        self.turn('say done')
        self.assertEqual(self.events('new_session')[0]['meta'], {})

    def test_a_standing_option_is_never_selected_even_for_an_allowed_call(self):
        turn = self.turn('standing-only', decide=lambda call: True)
        self.assertEqual(self.events('permission'), [{'event': 'permission', 'outcome': 'cancelled', 'option': None}])
        self.assertEqual(self.events('tool_ran'), [])
        self.assertEqual((turn.decisions[0]['allowed'], turn.decisions[0]['selected']), (False, 'cancelled'))
        self.log.unlink()
        self.turn('standing-only', decide=lambda call: False)
        self.assertEqual(self.events('permission'), [{'event': 'permission', 'outcome': 'cancelled', 'option': None}])

    def test_a_sign_in_method_the_agent_does_not_offer_is_refused_before_any_session(self):
        with self.assertRaises(AcpError) as failed:
            self.turn('say done', mode='no-auth')
        self.assertEqual(failed.exception.code, 'auth')
        self.assertEqual((self.events('new_session'), self.events('prompt')), ([], []))

    def test_a_turn_past_its_time_or_stopped_by_the_owner_ends_and_closes_the_agent(self):
        started = time.monotonic()
        with self.assertRaises(AcpError) as failed:
            self.turn('hang', timeout=1.5)
        self.assertEqual(failed.exception.code, 'timeout')
        deadline = time.monotonic() + 3
        with self.assertRaises(AcpError) as failed:
            self.turn('hang', stopped=lambda: time.monotonic() > deadline - 2)
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertLess(time.monotonic() - started, 20)

    def test_a_stop_before_or_during_setup_sends_no_prompt_and_does_not_wait_for_the_timeout(self):
        with self.assertRaises(AcpError) as failed:
            self.turn('say done', stopped=lambda: True)
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertEqual(self.events(), [], 'an already stopped turn starts no agent')
        started = time.monotonic()
        with self.assertRaises(AcpError) as failed:
            self.turn('say done', mode='stalls-in-setup', timeout=60, stopped=lambda: time.monotonic() - started > 1)
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(self.events('prompt'), [])

    def test_a_stop_set_while_the_session_is_created_sends_no_prompt(self):
        with self.assertRaises(AcpError) as failed:
            self.turn('say done', stopped=lambda: bool(self.events('new_session')))
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertEqual(self.events('prompt'), [])

    def test_a_stop_that_arrives_with_the_result_still_stops(self):
        # The agent completes its prompt and the stop turns true as it answers: the result
        # is there, and the turn is still stopped.
        with self.assertRaises(AcpError) as failed:
            self.turn('say done', stopped=lambda: bool(self.events('answering')))
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertEqual(len(self.events('prompt')), 1)
        self.assertEqual(len(self.events('answering')), 1, 'the prompt did complete on the agent side')

    def gone(self, pid):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_everything_the_agent_started_ends_with_the_turn(self):
        # Stopped, out of time, or finished: no process the agent launched outlives the turn.
        for prompt, options, code in (('starts-a-child hang', {'timeout': 1.5}, 'timeout'),
                                      ('starts-a-child hang', {'stopped': lambda: bool(self.events('child'))}, 'stopped'),
                                      ('starts-a-child say done', {}, None)):
            with self.subTest(code=code):
                self.log.unlink(missing_ok=True)
                if code:
                    with self.assertRaises(AcpError) as failed:
                        self.turn(prompt, **options)
                    self.assertEqual(failed.exception.code, code)
                else:
                    self.assertEqual(self.turn(prompt).stop_reason, 'end_turn')
                [child] = self.events('child')
                self.assertTrue(self.gone(child['pid']), 'the agent\'s own child process is ended too')

    def test_the_agent_gets_exactly_the_callers_environment(self):
        with patch.dict(os.environ, {'ACP_TEST_PARENT_ONLY': 'x', 'USER': 'someone'}):
            self.turn('say done')
        self.assertEqual(self.events('initialize')[0]['env'], sorted(['PATH']))

    def test_a_slow_decision_does_not_hold_the_deadline_or_the_stop_and_grants_nothing_late(self):
        released = threading.Event()
        self.addCleanup(released.set)

        def slow(call):
            self.asked = time.monotonic()
            released.wait(20)   # a judgment that takes far longer than the turn has
            return True
        for options, code in (({'timeout': 1}, 'timeout'),
                              ({'timeout': 60, 'stopped': lambda: time.monotonic() - getattr(self, 'asked', 1e18) > 0.5}, 'stopped')):
            with self.subTest(code=code):
                self.log.unlink(missing_ok=True)
                self.asked = 1e18
                started = time.monotonic()
                with self.assertRaises(AcpError) as failed:
                    self.turn('use the tool', decide=slow, **options)
                self.assertEqual(failed.exception.code, code)
                self.assertLess(time.monotonic() - started, 12, 'the turn did not wait for the decision')
                self.assertEqual(self.events('tool_ran'), [])
                self.assertEqual([row for row in self.events('permission') if row['option'] == 'allow-once'], [])

    def test_a_silent_agent_ends_as_idle_long_before_the_turns_whole_time(self):
        started = time.monotonic()
        with self.assertRaises(AcpError) as failed:
            self.turn('hang', timeout=120, idle_timeout=1)
        self.assertEqual(failed.exception.code, 'idle')
        self.assertLess(time.monotonic() - started, 15)
        # A turn longer than the limit that keeps sending events is not silent, and neither is the
        # time Still itself takes to answer the agent's permission request.  The limit here is far
        # above one gap between events (and above a slow start on a loaded machine), and well below
        # the turn's length, so only a limit that events reset lets these finish.
        started = time.monotonic()
        self.assertEqual(self.turn('keeps-talking say done', timeout=120, idle_timeout=4).stop_reason, 'end_turn')
        self.assertGreater(time.monotonic() - started, 6)
        turn = self.turn('use the tool', decide=lambda call: time.sleep(7) or True, timeout=120, idle_timeout=4)
        self.assertEqual((turn.stop_reason, turn.decisions[0]['selected']), ('end_turn', 'allow_once'))

    def test_an_agent_error_keeps_the_status_and_text_the_agent_reported(self):
        # #1421: the error Grok Build 1.0.92 sends for a spent usage balance, over the real protocol.
        with self.assertRaises(AcpError) as failed:
            self.turn('balance-exhausted')
        error = failed.exception
        self.assertEqual((error.code, error.status), ('agent_error', 402))
        self.assertEqual(error.detail, 'API error (status 402 Payment Required): Grok Build usage balance exhausted')
        with self.assertRaises(AcpError) as failed:
            self.turn('plain-error')
        self.assertEqual((failed.exception.code, failed.exception.status, failed.exception.detail),
                         ('agent_error', None, 'Internal error'))

    def test_a_command_that_cannot_start_is_unavailable(self):
        with self.assertRaises(AcpError) as failed:
            run_turn(str(self.cwd / 'missing-agent'), cwd=self.cwd, env={}, prompt='x', decide=lambda call: False, timeout=5)
        self.assertEqual(failed.exception.code, 'unavailable')


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class AcpClientSteers(unittest.TestCase):
    """#1774: an owner steer reaches the running prompt over the steering wire protocol."""
    setUp, turn, events = AcpClientTurn.setUp, AcpClientTurn.turn, AcpClientTurn.events

    def steers(self, texts):
        calls = {'claimed': [], 'accepted': 0, 'released': []}
        queue = list(texts)

        def claim():
            calls['claimed'].append(True)
            return queue.pop(0) if queue else None

        def accepted():
            calls['accepted'] += 1
        return Steers(claim=claim, accepted=accepted,
                      release=lambda since, count: calls['released'].append((since, count))), calls

    def sent(self):
        return [row['params'] for row in self.events('ext')]

    def test_a_claimed_steer_joins_the_running_prompt_and_is_accepted(self):
        steers, calls = self.steers(['- also check the evening price'])
        turn = self.turn('talks-briefly', mode='steer', steers=steers)
        self.assertEqual(turn.stop_reason, 'end_turn')
        [params] = self.sent()
        self.assertEqual([row['method'] for row in self.events('ext')], ['session/steering'])
        self.assertEqual(params, {'sessionId': 'session-1',
                                  'prompt': [{'type': 'text', 'text': '- also check the evening price'}],
                                  '_meta': {'steering': {'idleBehavior': 'promptRequired'}}})
        self.assertEqual((calls['accepted'], calls['released']), (1, []))
        # Sent while the prompt was still running: before the agent began its answer.
        order = [row['event'] for row in self.events()]
        self.assertLess(order.index('ext'), order.index('answering'))

    def test_an_agent_without_steering_is_sent_nothing_and_nothing_is_claimed(self):
        steers, calls = self.steers(['- a steer'])
        self.turn('talks-briefly', steers=steers)
        self.assertEqual((self.sent(), calls['claimed'], calls['released']), ([], [], []))

    def test_a_steer_the_agent_did_not_take_is_released_and_no_more_are_sent(self):
        steers, calls = self.steers(['- first', '- second'])
        before = time.time()
        self.turn('talks-briefly', mode='steer-idle', steers=steers)
        self.assertEqual([params['prompt'][0]['text'] for params in self.sent()], ['- first'])
        self.assertEqual(calls['accepted'], 0)
        [(since, count)] = calls['released']
        self.assertEqual(count, 1)
        self.assertGreaterEqual(since, before)

    def test_a_steer_still_on_its_way_when_the_turn_ends_is_released(self):
        steers, calls = self.steers(['- late'])
        turn = self.turn('talks-briefly', mode='steer-slow', steers=steers)
        self.assertEqual(turn.stop_reason, 'end_turn')
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual((calls['accepted'], [count for _since, count in calls['released']]), (0, [1]))

    def test_a_prompt_with_nothing_to_steer_claims_without_sending(self):
        steers, calls = self.steers([])
        self.turn('talks-briefly', mode='steer', steers=steers)
        self.assertTrue(calls['claimed'])
        self.assertEqual((self.sent(), calls['released']), ([], []))


if __name__ == '__main__':
    unittest.main()
