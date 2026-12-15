"""#1923: a code-run state change under a bare set host names its exact port in the approval and order map.

Before, a POST the run sent to ``host:9443`` under a set listing the bare host was shown to the owner and bound
as ``https://host/...`` (the default port), so the approval named a different destination than the one sent to.
"""
import json
import unittest

import pytest

from personal_agent.api_requests import order_amount
from personal_agent.draft_formats import CodeSetDraft, FormatError, validate
from test_condition_checks_972 import case, HOST  # noqa: F401
import test_code_run_secrets as code_secrets

MAP = {'method': 'POST', 'host': HOST, 'path': '/orders', 'price': '$.order.price', 'quantity': '$.order.qty'}
BODY = json.dumps({'order': {'price': 100, 'qty': 5}})


def test_a_bare_map_covers_every_port_and_a_ported_map_only_its_port():
    ported = {**MAP, 'host': f'{HOST}:9443'}
    assert order_amount([{'order_fields': [MAP]}], 'POST', (f'{HOST}:9443', HOST), '/orders', BODY) == 500.0
    assert order_amount([{'order_fields': [ported]}], 'POST', (f'{HOST}:9443', HOST), '/orders', BODY) == 500.0
    assert order_amount([{'order_fields': [ported]}], 'POST', (f'{HOST}:8443', HOST), '/orders', BODY) is None
    # Two maps for the same request (bare and ported) are ambiguous: not computed.
    assert order_amount([{'order_fields': [MAP, ported]}], 'POST', (f'{HOST}:9443', HOST), '/orders', BODY) is None


def test_an_order_map_may_name_a_port_of_a_bare_set_host_only():
    base = {'name': 'broker', 'hosts': [HOST], 'fields': ['TOKEN']}
    assert validate(CodeSetDraft, {**base, 'order_fields': [{**MAP, 'host': f'{HOST}:9443'}]}).order_fields
    with pytest.raises(FormatError):
        validate(CodeSetDraft, {**base, 'hosts': [f'{HOST}:8443'], 'order_fields': [{**MAP, 'host': f'{HOST}:9443'}]})
    with pytest.raises(FormatError):
        validate(CodeSetDraft, {**base, 'order_fields': [{**MAP, 'host': f'evil-{HOST}:9443'}]})


class PortedPaymentUnderBareHost(unittest.TestCase):
    """The set lists the bare host; the run sends its order to :9443."""

    def setUp(self):
        storage = code_secrets.Storage(methodName='setUp')
        storage.setUp()
        self.addCleanup(storage.doCleanups)
        self.store, self.save = storage.store, storage.save
        bare = code_secrets.HOST.rsplit(':', 1)[0]
        self.bare, self.ported = bare, f'{bare}:9443'
        self.save(hosts=[bare], reads=[])
        self.work = self.store.enqueue('Buy 2 shares', 'order-1923')
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.work,))
        self.approvals = code_secrets.FakeApprovals()

    def run_order(self, host):
        from personal_agent.code_run import CodeRunner
        from test_code_run import FakeProcess
        process = FakeProcess(requests=[{'method': 'POST', 'host': host, 'path': '/orders', 'query': '',
                                         'bodyText': '{"qty":"2"}'}], result={'stdout': 'ok', 'stderr': ''})
        runner = CodeRunner(self.store, self.work, popen=lambda *a, **k: process, node='/usr/bin/node',
                            install=lambda store, node: store.root, approvals=self.approvals)
        result = runner.run({'code': 'print(1)', 'hosts': '', 'secrets': 'example-broker',
                             'approval_note': 'Buy 2 shares'})
        return [item['allow'] for item in process.decisions], result

    def test_the_approval_names_the_port_and_covers_only_it(self):
        allowed, _result = self.run_order(self.ported)
        self.assertEqual(allowed, [False])
        [(binding, label)] = self.approvals.requested
        self.assertIn(f'{self.ported}/orders', label)
        self.approvals.granted.append(binding)
        # The approval of :9443 is not spent on the same order to the default port.
        allowed, _result = self.run_order(self.bare)
        self.assertEqual(allowed, [False])
        allowed, result = self.run_order(self.ported)
        self.assertEqual(allowed, [True])
        self.assertEqual(result['effects'], [{'method': 'POST', 'host': self.ported, 'path': '/orders'}])
