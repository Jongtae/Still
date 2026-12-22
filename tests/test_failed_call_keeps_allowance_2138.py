"""A failed call on a connection is not an owner authority change (#2138).

The connection's standing write allowance (``self_set_writes.connections``) and a pending connector approval
(``_connector_authority_state``) are both bound to the trust record's revision and epoch.  A failed read used to
write a new revision, which turned the allowance off and voided the approval.  An owner change still does.
"""
import tempfile
import unittest
from pathlib import Path

from personal_agent import trust_record as trust
from personal_agent.quickstart_store import QuickStore


class FailedCallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = QuickStore(Path(temp.name) / 'state')
        self.target = trust.connection('codex', 'owner-mcp', 'notes')
        trust.set_operation(self.store, self.target, 'list_notes', 'read')

    def identity(self):
        record = trust.hand(self.store, self.target)
        return record['revision'], record['epoch']

    def test_a_failed_read_keeps_the_revision_and_is_still_recorded(self):
        before = self.identity()
        rung = trust.hand(self.store, self.target)['rung']
        failed = trust.observe(self.store, self.target, 'list_notes', 'failed', 'work-1')
        self.assertEqual(self.identity(), before)
        self.assertEqual(failed['history'][-1]['outcome'], 'failed')
        self.assertEqual(failed['rung'], rung)

    def test_undo_after_a_failure_is_the_change_it_previewed(self):
        # Codex P1/P2 on #2155: a failure changes nothing an undo restores, so its preview stays exact.
        trust.set_rung(self.store, self.target, 'mandate')
        change = trust.set_operation(self.store, self.target, 'read_public', 'read')['revision']
        preview = {**trust.hand(self.store, self.target), **trust.undo_snapshot(trust.hand(self.store, self.target), change)}
        trust.observe(self.store, self.target, 'list_notes', 'failed', 'work-1')
        restored = trust.undo(self.store, self.target, change)
        self.assertEqual((restored['rung'], restored['operations']), (preview['rung'], preview['operations']))

    def test_an_owner_change_still_moves_the_revision(self):
        before = self.identity()
        trust.observe(self.store, self.target, 'list_notes', 'failed', 'work-1')
        trust.set_operation(self.store, self.target, 'list_notes', 'refused')
        self.assertNotEqual(self.identity(), before)


from personal_agent.self_set_writes import set_allowance, settings  # noqa: E402
from test_owner_settings_conversation import _Case  # noqa: E402


class AllowanceTests(_Case):
    def test_a_failed_read_leaves_the_write_allowance_on(self):
        target = trust.connection('codex', 'owner-mcp', 'notes')
        trust.set_operation(self.store, target, 'list_notes', 'read')
        key = 'connector:' + trust._key(trust._descriptor(target))

        def row():
            return next(item for item in settings(self.service)['connections'] if item['connection'] == key)

        set_allowance(self.service, key, True, 0, 'owner')
        self.assertTrue(row()['enabled'])
        trust.observe(self.store, target, 'list_notes', 'failed', 'work-1')
        self.assertTrue(row()['enabled'])
        trust.set_operation(self.store, target, 'list_notes', 'refused')
        self.assertFalse(row()['enabled'])
