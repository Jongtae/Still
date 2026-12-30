"""#2326: an earlier exchange says when it was said, and an untitled report's heading is not cut mid-word.

Evidence class: local deterministic.  The store, its search and the block a request is given are real; no model is called.
"""
import json
import tempfile
import time
import unittest

from personal_agent.entrusted_lines import HEADING_CHARS, TITLE_CHARS, line_name
from personal_agent.memory_service import conversation_block, conversation_block_refs, dated_exchanges
from personal_agent.quickstart_store import QuickStore

DAY = 86400


class Dated(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = QuickStore(temp.name)

    def said(self, text, days):
        work = self.store.enqueue(text, f'key-{days}', 'web', None, owner_typed=True, owner_words=True)
        at = time.time() - days * DAY
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',created=?,source_at=? WHERE id=?", (at, at, work))
            db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user',?,'web',?,?)", (text, at, work))
            db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('assistant','Noted.','web',?,?)", (at + 1, work))
        return work, at

    def test_the_block_dates_each_exchange_and_carries_no_unix_time(self):
        old, at = self.said('lunch was noodles', 92)
        self.said('lunch today', 0)
        with self.store.db() as db:  # the recent window is never recalled
            db.executemany("INSERT INTO messages(role,content,channel,created) VALUES ('user',?,'web',?)",
                           [(f'unrelated {n}', time.time()) for n in range(20)])
        rows = self.store.search_conversation('lunch')
        block = conversation_block(rows)
        shown = {row['work_id']: row for row in (json.loads(line[len('[exchange] '):]) for line in block.splitlines()[1:])}
        self.assertEqual((shown[old]['days_ago'], shown[old]['said_at']), (92, time.strftime('%Y-%m-%d %H:%M', time.localtime(at))))
        self.assertEqual(sorted(row['days_ago'] for row in shown.values()), [0, 92])
        self.assertNotIn('"created"', block)
        self.assertNotIn(str(int(at)), block)
        self.assertEqual(len(conversation_block_refs(block)), 2, 'what was supplied is still recorded')

    def test_days_are_calendar_days_and_a_missing_time_adds_nothing(self):
        midnight = time.mktime((2026, 12, 29, 0, 5, 0, 0, 0, -1))
        row = {'work_id': 'w', 'matched_id': 1, 'turns': [{'id': 1, 'content': 'x', 'created': midnight - 600}]}
        self.assertEqual(dated_exchanges([row], now=midnight)[0]['days_ago'], 1)
        self.assertEqual(dated_exchanges([{**row, 'turns': [{'id': 1, 'content': 'x'}]}], now=midnight), [{**row, 'turns': [{'id': 1, 'content': 'x'}]}])


class Heading(unittest.TestCase):
    TASK = '다가오는 모임 가운데 장소를 알아봐 달라고 한 자리의 후보와 예약할 수 있는지를 확인해 알려 드려요. 나머지는 그대로 둬요.'

    def test_a_heading_shows_the_whole_first_sentence_and_a_name_stays_short(self):
        brief = {'title': '', 'task': self.TASK}
        self.assertEqual(line_name(brief, limit=HEADING_CHARS), self.TASK.split('. ')[0])
        self.assertEqual((len(line_name(brief)), line_name(brief)[-1]), (TITLE_CHARS, '…'))
        self.assertEqual(line_name({**brief, 'title': 'Dinner places'}, limit=HEADING_CHARS), 'Dinner places')
