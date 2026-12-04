"""#1513: a long saved-function listing keeps every listed function's name and signature.

Live 2026-12-03: in a set of eleven saved functions the listing's length bound was spent on the first
functions' descriptions, the later functions reached the AI with no signature, and a worker called one
without its required argument in every attempt.  Real QuickStore and ProcedureLibrary.
"""
import tempfile
import unittest

from personal_agent.procedures import LISTING_CHARS, ProcedureLibrary
from personal_agent.quickstart_store import QuickStore

SOURCE = 'def f():\n    return 1\n'


def functions(count, doc_chars=150):
    return [{'name': f'read_{index}', 'signature': f'(symbol, end_time_{index})',
             'doc': f'Read item {index}. ' + 'x' * doc_chars} for index in range(count)]


class ListingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = ProcedureLibrary(QuickStore(temp.name))

    def listed(self, rows, calls=None):
        row_id = self.library.propose('w1', 'set-a', SOURCE, rows)
        if calls:
            self.library.record_calls(row_id, calls)
        self.library.settle('w1', True)
        return self.library.listing('set-a')

    def test_every_signature_is_listed_when_descriptions_do_not_fit(self):
        rows = functions(11)
        text = self.listed(rows, {row['name']: [100, 3] for row in rows})
        self.assertLessEqual(len(text), LISTING_CHARS)
        for row in rows:
            self.assertIn(f"{row['name']}{row['signature']} [100 ok, 3 failed]", text)
        # Descriptions fill the room left, in order: the first fits, the last does not.
        self.assertIn('Read item 0.', text)
        self.assertNotIn('Read item 10.', text)
        self.assertFalse(text.endswith('…'))

    def test_short_listings_keep_every_description(self):
        rows = functions(3, doc_chars=10)
        text = self.listed(rows)
        for row in rows:
            self.assertIn(f"{row['name']}{row['signature']} - {row['doc']}", text)

    def test_signatures_alone_over_the_bound_are_still_cut_to_it(self):
        rows = [{'name': f'f{index}', 'signature': '(' + 'a' * 150 + ')', 'doc': 'd'} for index in range(12)]
        text = self.listed(rows)
        self.assertEqual(len(text), LISTING_CHARS)
        self.assertTrue(text.endswith('…'))


if __name__ == '__main__':
    unittest.main()
