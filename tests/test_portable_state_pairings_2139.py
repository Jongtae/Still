"""#2139: a restored backup carries no messenger pairing and no retired confirmation material.

Evidence class: local deterministic export/restore over a temporary QuickStore.
"""
import importlib
import pkgutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import personal_agent
from personal_agent import portable_state
from personal_agent.direct_message_surface import DirectMessageSurface
from personal_agent.portable_state import export_owner_state, restore_owner_state
from personal_agent.quickstart_store import QuickStore

PAIRED = {'enabled': True, 'owner_user_id': 'u', 'channel_id': 'c', 'generation': 'g'}


def messenger_surfaces():
    """Every DirectMessageSurface subclass in the package, imported or not, at any depth."""
    for module in pkgutil.walk_packages(personal_agent.__path__, 'personal_agent.'):
        if module.name.rsplit('.', 1)[-1].endswith('_surface'):
            importlib.import_module(module.name)
    found, todo = [], list(DirectMessageSurface.__subclasses__())
    while todo:
        surface = todo.pop()
        found.append(surface)
        todo.extend(surface.__subclasses__())
    return found


class RestoredCopyIsUnpaired(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = QuickStore(self.root / 'state')
        self.surfaces = messenger_surfaces()
        self.assertGreaterEqual(len(self.surfaces), 4)
        for surface in self.surfaces:
            self.store.put(surface.CONFIG_KEY, dict(PAIRED))
            self.store.put(surface.STATUS_KEY, {'state': 'connected'})
        self.store.put('slack', {**PAIRED, 'company_approved': True})
        self.store.put('retired_family_657', {'settings_change_drafts': {'d': {'confirmation': 'x'}}})
        self.store.put('retired_drive_739', {'chat': {'owner': 7}})
        self.store.put('owner_profile_note', {'kept': True})

    def restored(self, archive):
        return QuickStore(restore_owner_state(archive, self.root / 'restored'))

    def assert_unpaired(self, restored):
        for surface in self.surfaces:
            self.assertIsNone(restored.config(surface.STATUS_KEY, None), surface.__name__)
            expected = {'company_approved': True} if surface.CONFIG_KEY == 'slack' else None
            self.assertEqual(restored.config(surface.CONFIG_KEY, None), expected, surface.__name__)
        self.assertIsNone(restored.config('retired_family_657', None))
        # Kept: work-source labels read it (#703), and it holds no credential.
        self.assertEqual(restored.config('retired_drive_739', None), {'chat': {'owner': 7}})
        self.assertEqual(restored.config('owner_profile_note', None), {'kept': True})

    def test_a_new_export_carries_no_pairing_and_keeps_the_owners_work_mode_approval(self):
        self.assert_unpaired(self.restored(export_owner_state(self.root / 'state', self.root / 'owner.tar.gz')))

    def test_an_archive_made_before_this_fix_is_cleaned_on_restore(self):
        with mock.patch.object(portable_state, '_unpair', lambda db: None):
            archive = export_owner_state(self.root / 'state', self.root / 'old.tar.gz')
        self.assert_unpaired(self.restored(archive))
