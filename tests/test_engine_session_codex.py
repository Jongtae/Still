import json
import tempfile
import unittest
from pathlib import Path

from personal_agent.engine_session_codex import prepare_home, session_argv, thread_id


SESSION_ID = '4e0bbfac-b25a-4bb9-86d1-3bce750b5aea'
PROMPT = 'Prepare the next briefing'


class SessionArgvTests(unittest.TestCase):
    def setUp(self):
        self.argv = [
            '/usr/bin/codex', 'exec', '--json', '--sandbox', 'read-only', '--ignore-rules',
            '-c', 'web_search="disabled"', '--skip-git-repo-check', '--ignore-user-config',
            '--ephemeral', '-c', 'mcp_servers.agentos.args=["-m", "x"]',
            '--model', 'gpt-6.2-sol', '-c', 'model_reasoning_effort="medium"',
            '-c', 'developer_instructions="INSTR"', PROMPT,
            '--image', 'first photo.png', '--image', 'second photo.png',
        ]

    def test_fresh_drops_ephemeral_and_preserves_other_arguments(self):
        original = self.argv.copy()
        expected = original.copy()
        expected.remove('--ephemeral')
        at = expected.index(PROMPT)
        expected[at:at] = ['-c', 'model_auto_compact_token_limit=60000']
        self.assertEqual(session_argv(self.argv, PROMPT), expected)
        self.assertEqual(self.argv, original)

    def test_resume_converts_sandbox_and_preserves_option_and_image_order(self):
        cwd = Path('/fixture/intent work')
        self.assertEqual(session_argv(self.argv, PROMPT, SESSION_ID.upper(), cwd=cwd), [
            '/usr/bin/codex', 'exec', '-C', str(cwd), 'resume', '--json', '-c', 'sandbox_mode="read-only"',
            '--ignore-rules', '-c', 'web_search="disabled"', '--skip-git-repo-check',
            '--ignore-user-config', '-c', 'mcp_servers.agentos.args=["-m", "x"]',
            '--model', 'gpt-6.2-sol', '-c', 'model_reasoning_effort="medium"',
            '-c', 'model_auto_compact_token_limit=60000',
            SESSION_ID, PROMPT, '--image', 'first photo.png', '--image', 'second photo.png',
        ])

    def test_option_like_prompt_is_preserved_as_the_prompt(self):
        argv = ['codex', 'exec', '--json', '--ephemeral', '--image', 'photo.png']
        self.assertEqual(session_argv(argv, '--ephemeral'), [
            'codex', 'exec', '--json', '-c', 'model_auto_compact_token_limit=60000',
            '--ephemeral', '--image', 'photo.png',
        ])
        self.assertEqual(session_argv(argv, '--ephemeral', SESSION_ID), [
            'codex', 'exec', 'resume', '--json', '-c', 'model_auto_compact_token_limit=60000',
            SESSION_ID, '--ephemeral', '--image', 'photo.png',
        ])

    def test_prompt_must_match_exactly_one_element(self):
        for argv, prompt in (
            (self.argv, 'Prepare the next'),
            (['codex', 'exec', '--ephemeral', '--ephemeral'], '--ephemeral'),
            (['codex', 'exec', '--model', 'gpt-6.2-sol', 'gpt-6.2-sol'], 'gpt-6.2-sol'),
        ):
            with self.subTest(prompt=prompt), self.assertRaises(ValueError):
                session_argv(argv, prompt)

    def test_rejects_non_exec_commands_and_invalid_session_ids(self):
        for prefix in (['claude', 'exec'], ['codex', 'login'], ['codex', 'exec', 'resume']):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                session_argv([*prefix, PROMPT], PROMPT)
        for invalid_id in ('', 'not-a-uuid', 123):
            with self.subTest(invalid_id=invalid_id), self.assertRaises(ValueError):
                session_argv(self.argv, PROMPT, invalid_id)

    def test_accepts_argv_built_by_bounded_execution_adapter(self):
        from personal_agent.bounded_execution import BoundedExecutionAdapter

        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'mcp.json'
            config.write_text(json.dumps({'mcpServers': {'agentos': {'args': ['-m', 'x']}}}))
            argv = BoundedExecutionAdapter().command(
                'codex', '/usr/bin/codex', 'PROMPT', config, 'INSTR',
                model='gpt-6.2-sol', effort='medium',
            )

        resumed = session_argv(argv, 'PROMPT', SESSION_ID)
        self.assertEqual(resumed[:3], ['/usr/bin/codex', 'exec', 'resume'])
        self.assertIn('sandbox_mode="read-only"', resumed)
        self.assertNotIn('--sandbox', resumed)
        self.assertNotIn('--ephemeral', resumed)
        self.assertNotIn('developer_instructions="INSTR"', resumed)
        self.assertEqual(resumed[-8:], [
            '--model', 'gpt-6.2-sol', '-c', 'model_reasoning_effort="medium"',
            '-c', 'model_auto_compact_token_limit=60000', SESSION_ID, 'PROMPT',
        ])


class ThreadIdTests(unittest.TestCase):
    def test_reads_first_thread_started_event_through_other_output(self):
        stdout = '\n'.join([
            'a warning', '[]', '{"type":"turn.started"}',
            json.dumps({'type': 'thread.started', 'thread_id': SESSION_ID.upper()}),
            '{"type":"thread.started","thread_id":"338a690a-5907-4337-9200-c00d607568d4"}',
        ])
        self.assertEqual(thread_id(stdout), SESSION_ID)

    def test_invalid_first_thread_started_event_returns_none(self):
        valid = json.dumps({'type': 'thread.started', 'thread_id': SESSION_ID})
        self.assertIsNone(thread_id('garbage\n{"type":"turn.started"}'))
        for invalid_id in ('garbage', None, 123):
            invalid = json.dumps({'type': 'thread.started', 'thread_id': invalid_id})
            with self.subTest(invalid_id=invalid_id):
                self.assertIsNone(thread_id(f'{invalid}\n{valid}'))


class PrepareHomeTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = folder / 'login'
        self.profile.mkdir()
        self.auth = self.profile / 'auth.json'
        self.auth.write_text('fixture login')
        self.home = folder / 'sessions' / 'codex'

    def test_creates_private_home_and_links_and_can_repeat(self):
        self.assertEqual(prepare_home(self.home, self.profile), self.home)
        self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
        for name in ('auth.json', 'auth.lock'):
            self.assertEqual((self.home / name).readlink(), self.profile / name)
        self.assertEqual(prepare_home(self.home, self.profile), self.home)
        self.assertEqual(self.auth.read_text(), 'fixture login')
        self.assertFalse((self.profile / 'auth.lock').exists())

    def test_replaces_stale_symlink(self):
        self.home.mkdir(parents=True)
        link = self.home / 'auth.json'
        link.symlink_to(self.profile / 'missing.json')
        prepare_home(self.home, self.profile)
        self.assertEqual(link.readlink(), self.auth)

    def test_refuses_to_overwrite_regular_file(self):
        self.home.mkdir(parents=True)
        existing = self.home / 'auth.json'
        existing.write_text('existing file')
        with self.assertRaises(FileExistsError):
            prepare_home(self.home, self.profile)
        self.assertEqual(existing.read_text(), 'existing file')
        self.assertFalse(existing.is_symlink())

    def test_requires_login_file(self):
        self.auth.unlink()
        with self.assertRaises(FileNotFoundError):
            prepare_home(self.home, self.profile)
        self.assertFalse(self.home.exists())
