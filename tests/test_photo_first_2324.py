"""#2324: a photo the owner sent first is read first, or beside what follows it, and never becomes a steer.

Evidence class: model-free.  Telegram ingress, the steer judgment's wiring and the claim order are real; the judgment is
scripted and no photo is downloaded.
"""

from personal_agent.agent_runtime import STEER_EVENT
from personal_agent.decision import OUTCOME_DECIDED, FixtureDecisionEngine, SelectionDecision, fixture_confidence
from test_preparations import CHAT, GENERATION, _Case

TASK, CAPTION, LATER = 'long running task', 'what I paid today', 'split it between us'
PHOTO = [{'file_id': 'p1', 'width': 1, 'height': 1}]


class PhotoFirst(_Case):
    def setUp(self):
        super().setUp()
        self.store.put('work_lanes', 3)
        self.service.work_lanes = 3
        self.answers, self.asked = {}, []

        def choose(context, candidates, question):
            if context.purpose != 'running-work-steer':
                return None
            said = context.facts['owner_message']
            self.asked.append(said)
            answer = self.answers.get(said, 'wait')
            choice = next(c for c in candidates if c.startswith('steer:')) if answer == 'steer' else answer
            return SelectionDecision(OUTCOME_DECIDED, choice, candidates, fixture_confidence())
        self.service.use_decision_engine(FixtureDecisionEngine(choose=choose))
        self.service.steer_spawn = lambda target: target()
        self.running = self.store.enqueue(TASK, 'tg-task', f'telegram:{GENERATION}', CHAT, owner_typed=True)
        self.start(self.running)

    def start(self, work):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))

    def send(self, text='', photo=None, album=None):
        self.update_id += 1
        self.message_id += 1
        message = {'message_id': self.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'}, 'date': int(self.now)}
        message.update({'photo': photo, **({'caption': text} if text else {})} if photo else {'text': text})
        if album:
            message['media_group_id'] = album
        self.service.ingest_update({'update_id': self.update_id, 'message': message}, GENERATION)
        with self.store.db() as db:
            return db.execute('SELECT id FROM jobs ORDER BY rowid DESC LIMIT 1').fetchone()['id']

    def next_claim(self):
        job = self.service._claim_queued_work()
        return job['id'] if isinstance(job, dict) else None

    def steer_events(self, work):
        with self.store.db() as db:
            return [row['status'] for row in db.execute('SELECT status FROM tool_events WHERE job_id=? AND tool=?', (work, STEER_EVENT))]

    def test_a_captioned_photo_may_run_beside_the_running_work(self):
        self.answers = {CAPTION: 'beside'}
        photo = self.send(CAPTION, PHOTO)
        self.assertEqual((self.asked, self.next_claim()), ([CAPTION], photo))

    def test_a_later_message_does_not_overtake_a_photo_that_waits(self):
        self.answers = {LATER: 'beside'}
        for caption in (CAPTION, ''):
            with self.subTest(caption=caption):
                photo, later = self.send(caption, PHOTO), self.send(LATER)
                self.assertEqual(self.steer_events(later), ['beside'])
                self.assertIsNone(self.next_claim(), 'nothing of this conversation goes ahead of the photo')
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (self.running,))
                self.assertEqual(self.next_claim(), photo)
                self.assertEqual(self.next_claim(), later, 'it runs beside the photo once that has started')
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='succeeded' WHERE id IN (?,?)", (photo, later))
                self.start(self.running)

    def test_without_a_photo_a_message_still_runs_beside_an_earlier_waiting_one(self):
        self.answers = {LATER: 'beside'}
        self.send('an earlier message without a photo')
        later = self.send(LATER)
        self.assertEqual(self.next_claim(), later)

    def test_another_conversation_is_not_held(self):
        self.send(CAPTION, PHOTO)
        other = self.store.enqueue('elsewhere', 'web-1', 'web', None, owner_typed=True)
        self.assertEqual(self.next_claim(), other)

    def test_a_photo_is_never_folded_into_the_running_work(self):
        self.answers = {CAPTION: 'steer'}
        photo = self.send(CAPTION, PHOTO)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM work_steers').fetchone()[0], 0)
        self.assertEqual(self.store.job(photo)['status'], 'queued')
        self.assertEqual(self.store.telegram_photo_file_ids(photo), ['p1'])

    def test_an_album_is_judged_once_and_a_photo_without_words_is_not(self):
        self.send(CAPTION, PHOTO, album='g1')
        self.send('', [{'file_id': 'p2', 'width': 1, 'height': 1}], album='g1')
        self.send('', PHOTO)
        self.assertEqual(self.asked, [CAPTION])
