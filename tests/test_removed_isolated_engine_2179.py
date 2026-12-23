"""#2179: an install that still sets the removed AGENTOS_ISOLATED_ENGINE_URL does not start without its isolation."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from personal_agent import quickstart
from personal_agent.quickstart_store import QuickStore


class RemovedIsolatedEngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = temp.name

    def test_start_stops_with_one_plain_message_and_builds_no_service(self):
        stderr = io.StringIO()
        environ = {**os.environ, 'AGENTOS_ISOLATED_ENGINE_URL': 'http://engine:8790'}
        with patch.dict(os.environ, environ, clear=True), \
             patch.object(sys, 'argv', ['agentos', 'start', '--data', self.data, '--no-browser']), \
             patch.object(quickstart, 'AgentService') as service, \
             patch.object(quickstart, 'StillHTTPServer') as server, \
             contextlib.redirect_stderr(stderr), \
             self.assertRaises(SystemExit) as stopped:
            quickstart.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(stderr.getvalue(), quickstart.REMOVED_ISOLATED_ENGINE_TEXT + '\n')
        for words in ('AGENTOS_ISOLATED_ENGINE_URL', 'separate container', 'removed', 'Unset'):
            self.assertIn(words, stderr.getvalue())
        service.assert_not_called()
        server.assert_not_called()

    def test_an_unset_or_empty_variable_builds_the_service_as_before(self):
        store = QuickStore(self.data)
        for environ in ({}, {'AGENTOS_ISOLATED_ENGINE_URL': ''}):
            with self.subTest(environ=environ):
                self.assertIsNotNone(quickstart.configured_service(store, environ))


if __name__ == '__main__':
    unittest.main()
