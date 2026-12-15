"""#1935: a settings draft that waits for the owner reaches the owner.

Both replays of the recorded conversation drafted the ledger mapping and cancelled its message unsent: one
because a second draft joined the Work, one because the service was shutting down.
"""
import pytest

from test_cut_off_prompts_842 import _draft_state, _tap
from test_recovery_matrix_826 import (  # noqa: F401  (case, env are pytest fixtures)
    case, env, _recording_telegram, _restart_wired, _telegram)

KIND = 'settings_change_proposed'


@pytest.fixture
def offered(case):  # noqa: F811
    c, work = _telegram(case, 'partial', 'sent')
    job = c.store.job(work)
    transport, sends = _recording_telegram(c.store, user_id=c.store.config('telegram')['user_id'])
    service = _restart_wired(c.store, transport)

    def draft(setting='timezone', value='Asia/Tokyo', category='current_context'):
        row = service.settings_orchestrator.propose(
            service.settings_owner(job), job['channel'], category, setting, value, work_id=work)
        service.queue_settings_confirmation(job)
        return row

    return service, work, job, draft, sends


def note_of(service, work):
    return service.store.notification_of(work, KIND)


def second(service, draft):
    return draft(setting='language', value='en') if 'language' in service.context_observations.settings() else \
        draft(value='Asia/Seoul')


def test_a_draft_added_before_the_message_goes_out_is_in_that_message(offered):
    service, work, _job, draft, sends = offered
    draft()
    before = note_of(service, work)['fingerprint']
    second(service, draft)
    assert note_of(service, work)['fingerprint'] != before
    assert service.deliver_notification()
    note = note_of(service, work)
    assert note['state'] == 'sent' and len(service.offered_settings_drafts(note)) == 2


def test_a_draft_added_after_the_message_is_offered_in_a_new_one(offered):
    service, work, job, draft, _sends = offered
    first = draft()
    assert service.deliver_notification()
    old = note_of(service, work)
    second(service, draft)
    assert note_of(service, work)['state'] == 'queued'
    _tap(service, f"p7s:{old['id']}:confirm", old['message_id'])
    assert _draft_state(service, first) == 'awaiting-confirmation'  # the old message never covers the new draft
    assert service.deliver_notification()
    new = note_of(service, work)
    assert new['state'] == 'sent' and new['message_id'] != old['message_id']
    service.queue_settings_confirmation(job)
    assert note_of(service, work)['state'] == 'sent'  # nothing new, so it is not sent again


def test_a_shutdown_does_not_cancel_the_waiting_message(offered):
    service, work, _job, draft, _sends = offered
    draft()
    service.stop.set()
    service.deliver_notification()
    assert note_of(service, work)['state'] in ('queued', 'sent')


def test_a_stopped_work_still_ends_its_drafts(offered):
    service, work, _job, draft, _sends = offered
    draft()
    with service.store.db() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (work,))
    service.deliver_notification()
    assert note_of(service, work)['state'] == 'cancelled'
