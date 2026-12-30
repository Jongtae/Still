"""#2322: what the owner's message replied to reaches the worker and the judgments, and is never the owner's own words.

Evidence class: model-free.  Telegram ingress, the store, ``run_one`` and the finish guard are real; the model and the
judgments are scripted (``test_steer_running_work``, ``test_cancel_keeps_rest_1261``).
"""
import json
import time

from personal_agent.agent_runtime import REPLIED_TO_LEAD, claim_owner_steers
from personal_agent.conversation_handoff import FOLLOWUP_CANCEL
from personal_agent.preparations import NOTIFY_KIND
from test_cancel_keeps_rest_1261 import CancelKeepsRestTests as _Cancel
from test_preparations import CHAT, GENERATION
from test_steer_running_work import FIRST, _SteerCase

REPORT = 'Report A: nothing to decide.'
OTHER = 'Report B: all quiet.'
THIS = 'this is the one I meant'
#: Message ids no fixture message uses.
SHOWN, NOTICE, UNKNOWN = 7001, 7002, 7999


def shown_reply(case, text, message_id, *, key, channel=f'telegram:{GENERATION}', notice=False):
    """An earlier Work whose answer the owner saw as Telegram message ``message_id``."""
    work = case.store.enqueue('earlier request ' + key, key, channel, CHAT)
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded',response=? WHERE id=?", (text, work))
        db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('assistant',?,?,?,?)",
                   (text, channel, time.time(), work))
        if notice:
            db.execute('INSERT INTO telegram_notifications(id,job_id,chat_id,generation,kind,fingerprint,state,message_id,created,surface) '
                       "VALUES (?,?,?,?,?,?,'sent',?,?,'telegram')", ('n-' + key, work, CHAT, GENERATION, NOTIFY_KIND, key, message_id, time.time()))
    if not notice:
        case.service.telegram_turns.record_reply(work, CHAT, message_id)
    return work


def reply(case, text, message_id):
    case.update_id += 1
    case.message_id += 1
    case.service.ingest_update({'update_id': case.update_id, 'message': {
        'message_id': case.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'}, 'text': text,
        'date': int(case.now), **({'reply_to_message': {'message_id': message_id}} if message_id else {})}}, GENERATION)
    with case.store.db() as db:
        return db.execute('SELECT id FROM jobs WHERE message=? ORDER BY rowid DESC LIMIT 1', (text,)).fetchone()['id']


class WhichMessage(_SteerCase):
    def test_a_reply_and_a_sent_notice_are_found_by_their_message_id(self):
        shown_reply(self, OTHER, NOTICE, key='b', notice=True)
        shown_reply(self, REPORT, SHOWN, key='a')
        for target, expected in ((SHOWN, REPORT), (NOTICE, OTHER), (UNKNOWN, None), (None, None)):
            with self.subTest(target=target):
                self.assertEqual(self.store.replied_message(reply(self, f'{THIS} {target}', target)), expected)

    def test_a_notice_is_quoted_as_it_was_sent_never_as_its_works_reply(self):
        """#2328: a prompt or proposal has its own words; when they were not kept, nothing is quoted."""
        work = shown_reply(self, OTHER, NOTICE, key='b', notice=True)
        with self.store.db() as db:
            db.execute("UPDATE telegram_notifications SET kind='browser_login_needed' WHERE id='n-b'")
        self.assertIsNone(self.store.replied_message(reply(self, THIS, NOTICE)))
        with self.store.db() as db:
            self.store.record_delivered_notice(db, 'n-b', 'Please sign in to the shop.', f'telegram:{GENERATION}')
        self.assertEqual(self.store.replied_message(reply(self, THIS + ' again', NOTICE)), 'Please sign in to the shop.')
        self.assertEqual(self.store.last_reply(work)['content'], OTHER)

    def test_another_pairings_message_with_the_same_id_is_not_it(self):
        shown_reply(self, REPORT, SHOWN, key='a', channel='telegram:earlier-pairing')
        self.assertIsNone(self.store.replied_message(reply(self, THIS, SHOWN)))

    def test_a_long_message_is_cut(self):
        shown_reply(self, 'x' * 5000, SHOWN, key='a')
        self.assertEqual(len(self.store.replied_message(reply(self, THIS, SHOWN))), self.store.REPLIED_TO_CHARS)


class Steering(_SteerCase):
    def running(self):
        work = self.store.enqueue(FIRST, 'tg-first', f'telegram:{GENERATION}', CHAT, owner_typed=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        return work

    def steer_facts(self):
        return [asked[1].facts for asked in self.judge.asked if asked[1].purpose == 'running-work-steer']

    def test_the_steer_and_its_judgment_carry_the_message_it_replied_to(self):
        shown_reply(self, REPORT, SHOWN, key='a')
        work = self.running()
        source = reply(self, THIS, SHOWN)
        self.assertEqual([facts.get('owner_replied_to') for facts in self.steer_facts()], [REPORT])
        handed = claim_owner_steers(self.store, work)
        self.assertIn('- ' + THIS, handed)
        self.assertIn(REPLIED_TO_LEAD, handed)
        self.assertIn(REPORT, handed)
        # What the owner is held to have said is their message alone.
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT content FROM work_steers WHERE source_job_id=?', (source,)).fetchone()['content'], THIS)
        self.assertEqual([text for _job, text in self.service.owner_request_messages(self.store.job(work))], [FIRST, THIS])

    def test_a_message_that_replied_to_nothing_is_handed_over_as_before(self):
        shown_reply(self, REPORT, SHOWN, key='a')
        work = self.running()
        reply(self, THIS, None)
        self.assertNotIn('owner_replied_to', self.steer_facts()[0])
        handed = claim_owner_steers(self.store, work)
        self.assertNotIn(REPLIED_TO_LEAD, handed)
        self.assertNotIn(REPORT, handed)


class NewWork(_Cancel):
    # Only the cases below; the inherited ones run in their own file.
    for _name in [name for name in dir(_Cancel) if name.startswith('test_')]:
        locals()[_name] = None
    del _name

    def worker_read(self, text):
        call = self.worker_saw(text)[0]
        return [m['content'] for m in call['messages'] if m['role'] == 'user'][-1]

    def test_the_worker_and_the_followup_judgment_read_what_a_new_message_replied_to(self):
        shown_reply(self, REPORT, SHOWN, key='a')
        self.judged('nothing')
        self.script = [{'content': 'Done.'}] * 3
        work = reply(self, THIS, SHOWN)
        self.assertTrue(self.service.run_one())
        latest = self.worker_read(THIS)
        self.assertIn(REPLIED_TO_LEAD, latest)
        self.assertIn(REPORT, latest)
        self.assertTrue(latest.endswith(THIS))
        self.assertEqual([facts.get('owner_replied_to') for facts in self.followup_facts()][:1], [REPORT])
        with self.store.db() as db:
            stored = db.execute("SELECT content FROM messages WHERE role='user' AND job_id=?", (work,)).fetchone()
        self.assertEqual((stored['content'], self.store.job(work)['message']), (THIS, THIS), 'the quote is never stored as owner text')

    def test_a_stop_that_ended_nothing_says_which_message_it_was_about(self):
        """The scene of the issue: a bare stop, judged to be about the first of two reports."""
        shown_reply(self, REPORT, SHOWN, key='a')
        shown_reply(self, OTHER, NOTICE, key='b', notice=True)
        self.judged('earlier request a')
        self.script = [{'content': 'Done.'}] * 3
        work = reply(self, 'stop', None)
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.store.job(work)['relation_kind'], FOLLOWUP_CANCEL)
        latest = self.worker_read('stop')
        self.assertIn('«' + REPORT + '»', latest)
        self.assertNotIn(OTHER, json.dumps(latest))
