"""#2139: a restored backup carries no messenger pairing and no retired confirmation material.

Evidence class: local deterministic export/restore over a temporary QuickStore.
"""
import tempfile
import unittest
from pathlib import Path

from personal_agent.direct_message_surface import DirectMessageSurface
from personal_agent.imessage_surface import IMessageSurface
from personal_agent.mattermost_surface import MattermostSurface
from personal_agent.portable_state import export_owner_state, restore_owner_state
from personal_agent.quickstart_store import QuickStore
from personal_agent.slack_surface import SlackSurface
from personal_agent.terminal_surface import TerminalSurface


class RestoredCopyIsUnpaired(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = QuickStore(self.root / 'state')

    def restored(self):
        archive = export_owner_state(self.root / 'state', self.root / 'owner.tar.gz')
        return QuickStore(restore_owner_state(archive, self.root / 'restored'))

    def test_messenger_pairings_and_retired_drafts_do_not_survive_a_restore(self):
        surfaces = (IMessageSurface, SlackSurface, MattermostSurface, TerminalSurface)
        keys = [key for surface in surfaces for key in (surface.CONFIG_KEY, surface.STATUS_KEY)]
        for key in keys:
            self.store.put(key, {'enabled': True, 'owner_user_id': 'u', 'channel_id': 'c', 'generation': 'g'})
        self.store.put('retired_family_657', {'settings_change_drafts': {'d': {'confirmation': 'x'}}})
        self.store.put('retired_drive_739', {'selected': [{'id': 'f'}]})
        self.store.put('owner_profile_note', {'kept': True})
        restored = self.restored()
        for key in keys + ['retired_family_657', 'retired_drive_739']:
            self.assertIsNone(restored.config(key, None), key)
        self.assertEqual(restored.config('owner_profile_note', None), {'kept': True})

    def test_every_messenger_surface_is_covered(self):
        """A new messenger subclass is covered too, not only the ones named today."""
        from personal_agent import portable_state
        for surface in DirectMessageSurface.__subclasses__():
            self.assertIn(surface.CONFIG_KEY, portable_state._RESET_CONFIG, surface.__name__)
            self.assertIn(surface.STATUS_KEY, portable_state._RESET_CONFIG, surface.__name__)
