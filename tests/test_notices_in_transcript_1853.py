"""#1853: a notice the owner received is part of the conversation the next turn reads.

Model-free, temporary stores, fixture Telegram and Slack transports reused from the surface suites.
A delivered notice's exact text becomes one assistant transcript row on that surface's channel; an
undelivered, failed or uncertain send adds nothing; a notice that repeats an existing transcript row
adds nothing; a resend records once; and the recorded row is never sent again as a reply.
"""
import pytest

from personal_agent.conversation_handoff import TelegramNotSent
from personal_agent.providers import ProviderError
from personal_agent.quickstart_service import AgentService

import test_slack_surface as slack_cases
from test_recovery_matrix_826 import case, _restart, _telegram  # noqa: F401  (case is a pytest fixture)


def _notice_rows(store, notification_id=None):
    with store.db() as db:
        rows = [dict(row) for row in db.execute(
            "SELECT id,role,content,channel,job_id,delivery_projection,notification_id FROM messages "
            "WHERE delivery_projection='notice' ORDER BY id")]
    return [row for row in rows if notification_id is None or row['notification_id'] == notification_id]


def _sends(calls):
    return [body for url, body, _headers in calls if url.endswith('/sendMessage')]


def _telegram_notice(case, kind='completed'):
    c, work = _telegram(case, 'succeeded', 'sent')
    note = c.store.queue_notification(work, 42, 'g', kind)
    return c, work, note


# -- Telegram ---------------------------------------------------------------------------------

def test_a_delivered_telegram_notice_is_in_the_next_turns_history(case):
    c, work, note = _telegram_notice(case)
    text = AgentService.notification_text('completed')
    assert c.service.deliver_notification()
    assert c.store.notification(note['id'])['state'] == 'sent'
    rows = [row for row in c.store.history() if row['content'] == text]
    assert len(rows) == 1
    row = rows[0]
    assert (row['role'], row['channel'], row['job_id']) == ('assistant', 'telegram:g', work)
    assert row['qualifier'] is None, 'Still\'s own notice is not its Work\'s claim'
    assert row['notice']
    # A later Work on the same conversation reads it.
    later = c.store.enqueue('그거 몇 번이야?', 'later', channel='telegram:g', chat_id=42)
    with c.store.db() as db:
        db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user',?,?,?,?)",
                   ('그거 몇 번이야?', 'telegram:g', 0, later))
    assert text in [row['content'] for row in c.store.history(later)]


def test_a_notice_never_sent_records_nothing(case):
    c, _work, note = _telegram_notice(case)
    original = c.service.telegram_transport

    def offline(url, *args, **kwargs):
        if url.endswith('/sendMessage'):
            raise TelegramNotSent('fixture connection refused before send')
        return original(url, *args, **kwargs)
    c.service.telegram_transport = offline
    assert c.service.deliver_notification()
    assert c.store.notification(note['id'])['state'] == 'queued'
    assert _notice_rows(c.store) == []


def test_an_uncertain_send_records_nothing(case):
    c, _work, note = _telegram_notice(case)
    original = c.service.telegram_transport

    def uncertain(url, *args, **kwargs):
        if url.endswith('/sendMessage'):
            raise ProviderError('fixture timeout after request')
        return original(url, *args, **kwargs)
    c.service.telegram_transport = uncertain
    assert c.service.deliver_notification()
    assert c.store.notification(note['id'])['state'] == 'unknown'
    assert _notice_rows(c.store) == []


def test_a_cancelled_notice_records_nothing(case):
    c, _work, note = _telegram_notice(case)
    c.store.update_notification(note['id'], 'cancelled')
    c.service.deliver_notification()
    assert _notice_rows(c.store) == []


def test_a_resent_notice_is_recorded_once(case):
    c, _work, note = _telegram_notice(case)
    assert c.service.deliver_notification()
    # Offered again on the same row (as #842 re-offers a prompt), and delivered again.
    c.store.update_notification(note['id'], 'queued')
    service = _restart(c.store, c.service)
    service._unsent_retry_at = 0
    assert service.deliver_notification()
    assert len(_sends(c.calls)) == 2
    assert len(_notice_rows(c.store, note['id'])) == 1
    # A direct second confirmation of the same notification adds nothing either.
    c.store.update_notification(note['id'], 'sent', delivered=True, said='다른 글', channel='telegram:g')
    assert len(_notice_rows(c.store, note['id'])) == 1


def test_a_notice_whose_text_already_is_a_transcript_row_is_not_duplicated(case):
    c, work, note = _telegram_notice(case)
    text = AgentService.notification_text('completed')
    # The notice sends a row its record already wrote (as check-dispatch and loss-cap notices do).
    c.service.record_conversation_notice(text, job=c.store.job(work))
    assert c.service.deliver_notification()
    assert c.store.notification(note['id'])['state'] == 'sent'
    assert [row['content'] for row in c.store.history()].count(text) == 1
    assert _notice_rows(c.store) == []


def test_a_short_earlier_reply_inside_a_longer_notice_does_not_suppress_it(case):
    c, work, note = _telegram_notice(case)
    text = AgentService.notification_text('completed')
    c.service.record_conversation_notice(text[:2], job=c.store.job(work))
    assert c.service.deliver_notification()
    assert [row['content'] for row in _notice_rows(c.store)] == [text]


def test_stored_secrets_are_redacted_in_the_recorded_notice(case):
    c, _work, note = _telegram_notice(case)
    secret = 'sk-fixture-secret-value-1853'
    c.store.secret('fixture_api_key', secret)
    c.store.update_notification(note['id'], 'sent', delivered=True, said=f'키는 {secret} 입니다', channel='telegram:g')
    rows = _notice_rows(c.store, note['id'])
    assert len(rows) == 1 and secret not in rows[0]['content']


def test_a_recorded_notice_is_never_sent_again_or_read_as_the_reply(case):
    c, work, note = _telegram_notice(case)
    reply = c.store.last_reply(work)
    assert c.service.deliver_notification()
    assert len(_sends(c.calls)) == 1
    for _ in range(3):
        c.service.deliver_one()
        c.service.deliver_notification()
    assert len(_sends(c.calls)) == 1, 'no surface sends the notice row again'
    assert c.store.last_reply(work) == reply, 'a notice is not its Work\'s reply'
    assert not c.service._answered_before(work)


# -- a direct-message surface (Slack) ----------------------------------------------------------

class _Slack(slack_cases.SlackCase):
    def runTest(self):
        pass

    def setUp(self):
        super().setUp()
        self.connect()


def _slack_notice(case):
    c = case(_Slack)
    c.owner_says('질문')
    job = c.sl_jobs()[0]
    note = c.store.queue_notification(job['id'], job['chat_id'], c.surface.owner_generation(), 'completed',
                                      surface='slack')
    return c, job, note


def test_a_delivered_slack_notice_is_in_the_conversation_once(case):
    c, job, note = _slack_notice(case)
    text = AgentService.notification_text('completed')
    while c.service.deliver_notification():
        pass
    assert c.store.notification(note['id'])['state'] == 'sent'
    rows = [row for row in c.store.history() if row['content'] == text]
    assert len(rows) == 1
    assert rows[0]['channel'] == job['channel'] and rows[0]['channel'].startswith('slack:')
    posted = c.fake.posted().count(text)
    for _ in range(3):
        c.service.deliver_one()
        c.service.deliver_notification()
    assert c.fake.posted().count(text) == posted, 'no surface sends the notice row again'
    assert len(_notice_rows(c.store, note['id'])) == 1


@pytest.mark.parametrize('failure,state', [('not_sent', 'queued'), ('lost', 'unknown')])
def test_an_undelivered_slack_notice_records_nothing(case, failure, state):
    c, _job, note = _slack_notice(case)
    c.fake.fail = failure
    c.service.deliver_notification()
    assert c.store.notification(note['id'])['state'] == state
    assert _notice_rows(c.store) == []
