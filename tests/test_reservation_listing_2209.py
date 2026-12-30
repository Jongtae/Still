"""#2209: the owner's AI reads each reservation once, and a whole brief only by id."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personal_agent import preparations as prep
from personal_agent.agent_runtime import fallback_response
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.settings_orchestrator import RESERVATION_BRIEF_CHARS, UNAVAILABLE_MESSAGE, SettingsError

TAIL = 'THE-END-OF-THE-BRIEF'


class ReservationListingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name))
        self.service = AgentService(self.store)
        self.settings = self.service.settings_orchestrator
        self.tools = self.settings.work_tools('owner', 'web', None)
        self.rows = [self.add(f'Report {n}') for n in range(3)]

    def add(self, title, goal=None):
        return self.service.preparations.create(
            kind='prepare', goal=goal or (title + ' step. ' + 'read the sources and compare them. ' * 20 + TAIL),
            title=title, due_at=self.service.preparations.clock() + 86400, timezone='Asia/Seoul', recurrence='daily',
            channel='web', created_from=None, state=prep.STATE_SCHEDULED)

    def listed(self, **args):
        return self.tools('settings_read', {'category': 'preparations', **args})['settings']['preparations']

    def test_every_reservation_is_there_once_with_what_may_be_done(self):
        view = self.listed()
        self.assertEqual({row['id'] for row in view['reservations']}, {row['id'] for row in self.rows})
        text = json.dumps(self.tools('settings_read', {'category': 'preparations'}), ensure_ascii=False)
        for row in self.rows:
            self.assertEqual(text.count(row['id']), 1)
            self.assertEqual(text.count(f'"{row["title_text"]}"'), 1)
        operations = self.settings.read('owner', 'preparations')['settings']['preparations']
        for entry in view['reservations']:
            offered = {name for name, row in operations.items()
                       if entry['id'] in [option['value'] for option in row['options']]}
            self.assertEqual(set(entry['can']), offered)
            self.assertIn(entry['payment'], view['payment_texts'])

    def test_the_list_cuts_a_brief_and_the_id_gives_it_whole(self):
        entry = self.listed()['reservations'][0]
        self.assertLessEqual(len(entry['brief']), RESERVATION_BRIEF_CHARS + 1)
        one = self.listed(reservation=self.rows[1]['id'])['reservations']
        self.assertEqual([row['id'] for row in one], [self.rows[1]['id']])
        self.assertTrue(one[0]['brief'].endswith(TAIL))

    def test_an_unknown_id_is_refused(self):
        with self.assertRaises(SettingsError):
            self.listed(reservation='nope')

    def test_an_id_alone_reads_that_reservation_and_beside_another_category_changes_nothing(self):
        item = self.rows[0]['id']
        alone = self.tools('settings_read', {'reservation': item})
        self.assertEqual([row['id'] for row in alone['settings']['preparations']['reservations']], [item])
        self.assertEqual(self.tools('settings_read', {'category': 'current_context', 'reservation': item}),
                         self.tools('settings_read', {'category': 'current_context'}))

    def test_an_ended_one_is_listed_for_what_may_be_undone_and_read_by_id(self):
        self.service.cancel_preparation(self.rows[0]['id'])
        entry = next(row for row in self.listed()['reservations'] if row['id'] == self.rows[0]['id'])
        self.assertEqual(entry['can'], ['restore'])
        self.assertNotIn('brief', entry)
        self.assertTrue(self.listed(reservation=self.rows[0]['id'])['reservations'][0]['brief'].endswith(TAIL))

    def test_a_secret_across_the_cut_is_redacted(self):
        secret = 'sk-' + 'q7' * 20
        self.store.secret('model_key', secret)
        row = self.add('Keyed', 'x' * (RESERVATION_BRIEF_CHARS - 10) + ' ' + secret)
        entry = next(item for item in self.listed()['reservations'] if item['id'] == row['id'])
        self.assertNotIn(secret[:8], entry['brief'])

    def test_a_secret_across_the_cut_of_an_untitled_name_is_redacted(self):
        secret = 'Zk4pQ9vT2mXw7LrB8nYc3HdJ'
        self.store.secret('model_key', secret)
        row = self.add(None, 'x' * 105 + ' ' + secret)
        for view in (self.listed(), self.listed(reservation=row['id'])):
            entry = next(item for item in view['reservations'] if item['id'] == row['id'])
            self.assertNotIn(secret[:6], entry['name'])

    def test_a_secret_in_the_schedule_text_is_redacted(self):
        secret = 'zk4pq9vt2mxw7lrb8nyc3hdj'
        self.store.secret('model_key', secret)
        with patch.object(prep, 'schedule_text', return_value=f'checks {secret}.example.com'):
            self.assertNotIn(secret, json.dumps(self.listed()))

    def test_the_check_record_and_the_command_it_works_under_are_listed(self):
        with patch.object(self.settings, '_preparation_under', return_value='under a command'), \
                patch.object(self.settings, '_check_status_text', return_value='checked'), \
                patch.object(self.service.preparations, 'rows',
                             return_value=[{**row, 'check_spec': '{}'} for row in self.rows]), \
                patch.object(prep, 'schedule_text', return_value='daily'):
            for entry in self.listed()['reservations']:
                self.assertEqual((entry['under'], entry['check']), ('under a command', 'checked'))

    def test_a_failed_read_is_never_told_as_no_reservations(self):
        with patch.object(self.service, 'row_payment_text', side_effect=RuntimeError):
            result = self.tools('settings_read', {'category': 'preparations'})
            everything = self.tools('settings_read', {})
        self.assertIn(UNAVAILABLE_MESSAGE, fallback_response([('settings_read', result)]))
        self.assertIn(UNAVAILABLE_MESSAGE, everything['response'])

    def test_the_read_of_everything_uses_the_same_list(self):
        view = self.tools('settings_read', {})
        self.assertEqual(len(view['settings']['preparations']['reservations']), 3)
        self.assertNotIn(self.rows[0]['title_text'], view['response'])

    def test_the_owner_surfaces_still_read_the_full_text(self):
        read = self.settings.read('owner', 'preparations')
        self.assertIn(self.rows[0]['title_text'], read['settings']['preparations']['cancel']['value_label'])
        self.assertIn(self.rows[0]['title_text'], read['response'])

    def test_a_fallback_answer_still_names_the_reservations(self):
        text = fallback_response([('settings_read', self.tools('settings_read', {'category': 'preparations'}))])
        for row in self.rows:
            self.assertIn(row['title_text'], text)
        self.assertNotIn(self.rows[0]['id'], text)


if __name__ == '__main__':
    unittest.main()
