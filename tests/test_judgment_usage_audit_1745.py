"""#1745: a CLI judgment's audit carries the token counts its CLI reported and the size of what it sent."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from personal_agent.bounded_execution import BoundedExecutionAdapter
from personal_agent.decision import DecisionContext
from personal_agent.decision_adapters import SubscriptionCliDecisionEngine

ANSWER = json.dumps({'reply': 'ok', 'confidence': 0.9})
USAGE = {'input_tokens': 12345, 'cached_input_tokens': 8000, 'output_tokens': 67}

#: A stand-in ``codex`` binary that prints the given JSON lines and exits 0.
FAKE_CLI = '''#!{python}
import json
for line in json.loads({lines!r}):
    print(json.dumps(line), flush=True)
'''

SCHEMA = {'type': 'object', 'properties': {'reply': {'type': 'string'}}, 'required': ['reply']}


class JudgmentUsageAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / 'codex-home').mkdir()

    def engine(self, completed, *, binary=True):
        script = self.root / 'codex'
        lines = [{'type': 'thread.started', 'thread_id': 't'},
                 {'type': 'item.completed', 'item': {'id': 'i', 'type': 'agent_message', 'text': ANSWER}},
                 completed]
        script.write_text(FAKE_CLI.format(python=sys.executable, lines=json.dumps(lines)))
        script.chmod(0o700)
        adapter = BoundedExecutionAdapter(finder=lambda _name: str(script) if binary else None,
                                          runtime_root=self.root / 'runs', codex_home=self.root / 'codex-home')
        records = []
        return SubscriptionCliDecisionEngine(adapter, 'codex', codex_disabled_features=('shell_tool',),
                                             audit=records.append), records

    def test_the_cli_reported_token_counts_and_the_sent_size_are_recorded(self):
        engine, records = self.engine({'type': 'turn.completed', 'usage': USAGE})
        context = DecisionContext('usage', {'note': 'synthetic facts', 'other': 'more'})

        result = engine.structured(context, 'reply?', SCHEMA)

        self.assertEqual(result.outcome, 'decided')
        self.assertEqual(records[-1]['api_usage'], USAGE)
        self.assertEqual(records[-1]['context_chars'], len('note: synthetic facts\nother: more'))

    def test_no_reported_usage_records_none_and_an_unsent_call_records_no_size(self):
        engine, records = self.engine({'type': 'turn.completed'})
        engine.structured(DecisionContext('usage', {'note': 'x'}), 'reply?', SCHEMA)
        self.assertNotIn('api_usage', records[-1])
        self.assertIn('context_chars', records[-1])

        engine, records = self.engine({'type': 'turn.completed', 'usage': USAGE}, binary=False)
        result = engine.structured(DecisionContext('usage', {'note': 'x'}), 'reply?', SCHEMA)
        self.assertEqual(result.outcome, 'provider_unavailable')
        self.assertNotIn('api_usage', records[-1])
        self.assertNotIn('context_chars', records[-1])


if __name__ == '__main__':
    unittest.main()
