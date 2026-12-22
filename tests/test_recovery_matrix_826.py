"""#826 recovery spikes: real entry points, temporary SQLite stores, fixture wires.

The matrix's unsupported paths assert the desired invariant under strict xfail;
separate characterizations show the state actually persisted today. X4/X9 are
implemented invariants (#841). No start(),
network, live model, or runtime changes. Reuse review: N/A, tests only, reusing
existing service/store and fixture APIs without introducing runtime machinery.
"""
import json
import sqlite3
import time
from unittest import mock

import pytest

from personal_agent.agent_runtime import (ToolError, WorkBudget, WorkLedger, ENGINE_UNMEDIATED,
                                         WORK_STOP_KEY, STEER_EVENT, MAX_CONTINUATIONS,
                                         renew_for_owner_prerequisite)
from personal_agent.conversation_handoff import TelegramNotSent
from personal_agent.decision import FixtureDecisionEngine
from personal_agent.providers import ProviderError
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.work_execution import WorkRun
from personal_agent import trust_record, preparations as prep

# Import modules, not TestCase classes, so pytest collects only this file's rows.
import test_quickstart as quick
import test_connect_effects as effects
import test_connect_api_effects as api_effects
import test_owner_settings_conversation as settings_cases
import test_connect_mcp_continuation as mcp_cases
import test_connect_schedule as schedule_cases
import test_budget_continue as budget_cases
import test_mattermost_surface as mm_cases
import test_slack_surface as slack_cases


@pytest.fixture
def case(request):
    """Reuse unittest harness lifetimes without collecting their whole suites."""
    def make(cls):
        value = cls(methodName='runTest')
        request.addfinalizer(value.doCleanups)
        request.addfinalizer(value.tearDown)
        value.setUp()
        return value
    return make


@pytest.fixture
def env(tmp_path):
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    service.use_decision_engine(FixtureDecisionEngine())
    return store, service


def _status(store, work, status, delivery=None):
    with store.db() as db:
        db.execute('UPDATE jobs SET status=? WHERE id=?', (status, work))
        if delivery is not None:
            db.execute('UPDATE jobs SET delivery=? WHERE id=?', (delivery, work))


def _event(store, work, tool, status, **detail):
    with store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work, tool, status, json.dumps(detail), time.time()))


def _restart(store, old=None):
    restarted = AgentService(QuickStore(store.root),
                             telegram_transport=old.telegram_transport if old else None)
    restarted.use_decision_engine(FixtureDecisionEngine())
    restarted.recover_interrupted_work()
    return restarted


def _telegram(case, status='succeeded', delivery='pending'):
    c = case(quick.QuickstartTests)
    c.store.secret('telegram_token', '123456:TEST_TOKEN')
    c.store.put('telegram', {'enabled': True, 'generation': 'g', 'user_id': 42, 'cursor': 0})
    c.service.use_decision_engine(FixtureDecisionEngine())
    work = c.store.enqueue('fixture request', 'original', channel='telegram:g', chat_id=42)
    c.service.telegram_turns.record_source(work, 42, 101)
    _status(c.store, work, status, delivery)
    return c, work


def _payment(case):
    c = case(effects.EffectBoundary)
    trust_record.set_money(c.store, c.target, True)
    assert c.offer()['behavior'] == 'deny'
    c.partial()
    return c


def _recording_telegram(store, first_message_id=900, user_id=42):
    """A paired Telegram config plus a transport that records its sends (#842)."""
    store.secret('telegram_token', '123456:TEST_TOKEN')
    store.put('telegram', {'enabled': True, 'generation': 'g', 'user_id': user_id, 'cursor': 0})
    sends = []

    def transport(url, body, headers=None, timeout=60):
        if url.endswith('/sendMessage'):
            sends.append(body)
            return {'ok': True, 'result': {'message_id': first_message_id + len(sends) - 1}}
        return {'ok': True, 'result': True}
    return transport, sends


def _restart_wired(store, transport):
    restarted = AgentService(QuickStore(store.root), telegram_transport=transport)
    restarted.use_decision_engine(FixtureDecisionEngine())
    restarted.recover_interrupted_work()
    return restarted


def _scheduled(env):
    """The schedule fixture's preparation setup without its unrelated HTTP UI."""
    store, service = env
    now = time.time()
    service.preparations.clock = lambda: now
    row = service.preparations.create(
        kind='prepare', goal='Read requested records', due_at=now, timezone='UTC',
        recurrence=None, channel='web', created_from='settings', state=prep.STATE_SCHEDULED,
        accepted_by=prep.ACCEPTED_OWNER_SETTINGS, window=(600, now + 3600, 1))
    work = service.preparations.start(row, channel='web', chat_id=None, now=now)
    return store, service, row, work, now


def test_q1_queued_request_claimed_once(env):
    """Q1 queued idempotent requests survive restart and are claimed once."""
    store, _ = env
    work = store.enqueue('hello', 'same')
    assert store.enqueue('hello', 'same') == work
    with pytest.raises(ValueError):
        store.enqueue('different', 'same')
    service = _restart(store)
    assert service.store.job(work)['status'] == 'queued'
    assert service._claim_queued_work()['id'] == work
    assert service._claim_queued_work() is False
    assert service.store.job(work)['status'] == 'running'


def test_q2_unknown_dispatch_withholds_guarded_continuation(case):
    """Q2 an unobserved connector dispatch cannot admit another guarded action."""
    c = _payment(case)
    assert c.approve()['resumed']
    assert c.call()['behavior'] == 'allow'
    c.service = _restart(c.store)
    assert c.call()['behavior'] == 'deny'
    assert c.service._work_has_unknown_effect(c.job['id'])
    assert c.service._browser_request(c.job['id']) is None


def test_q3_approval_receipt_and_queue_are_atomic_and_admitted_once(case):
    """Q3 approval persists one queued continuation despite repeated reconciliation."""
    c = _payment(case)
    assert c.approve()['resumed']
    restarted = _restart(c.store)
    restarted.resume_action_work()
    restarted.resume_action_work()
    assert restarted.store.job(c.job['id'])['status'] == 'queued'
    receipts = [e for e in restarted.store.task_events(c.job['id'])
                if e['tool'] == 'action_continuation' and e['status'] == 'queued']
    assert len(receipts) == 1
    assert receipts[0]['trace']['resumed']


def test_q4_telegram_cursor_commits_with_typed_work(case):
    """Q4 replaying a typed update after restart does not create another Work."""
    c, seed = _telegram(case)
    update = {'update_id': 12, 'message': {'message_id': 102, 'from': {'id': 42},
              'chat': {'id': 42, 'type': 'private'}, 'text': 'a fresh fixture request'}}
    c.service.ingest_update(update, 'g')
    before = {j['id'] for j in c.store.jobs()}
    restarted = _restart(c.store, c.service)
    restarted.ingest_update(update, 'g')
    assert restarted.store.config('telegram')['cursor'] == 13  # next update offset
    assert {j['id'] for j in restarted.store.jobs()} == before
    assert len(before - {seed}) == 1


def test_r1_running_without_dispatch_gets_one_interrupted_reply(case):
    """R1 claimed but undispatched Work is interrupted and safe for owner retry."""
    c, work = _telegram(case, 'running', 'none')
    service = _restart(c.store, c.service)
    assert service.store.job(work)['status'] == 'interrupted'
    assert service.store.job(work)['delivery'] == 'pending'
    assert service.safe_retry(service.store.job(work)) == (True, None)
    service.deliver_one()
    service.deliver_one()
    assert service.store.job(work)['delivery'] == 'sent'
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1
    assert not service.run_one()


@pytest.mark.parametrize('tool,status,detail,reason', [
    ('save_note', 'running', {'call_id': 'cut-off'}, 'unknown'),
    ('subscription_engine', 'running', {}, 'unaccounted'),
])
def test_r2_dispatch_markers_hold_resume_and_preserve_retry_policy(env, tool, status, detail, reason):
    """R2 a cut-off tool or CLI turn is not replayed after recovery."""
    store, _ = env
    work = store.enqueue('fixture', 'dispatch')
    _status(store, work, 'running')
    _event(store, work, tool, status, **detail)
    service = _restart(store)
    assert service.store.job(work)['status'] == 'interrupted'
    assert reason in service.continuation_reasons(work, 'resume')
    if tool == 'subscription_engine':
        # Matrix discrepancy: a bare running engine marker holds resume, but
        # retry only sees unmediated actions if their source was also recorded.
        assert service.continuation_reasons(work, 'retry') == ()
        assert service.safe_retry(service.store.job(work)) == (True, None)
    else:
        assert not service.safe_retry(service.store.job(work))[0]
    assert service.store.task_events(work)[0]['status'] == status
    assert not service.run_one()


def test_r3_receipt_does_not_recover_worker_reply(env):
    """R3 a durable changed-effect receipt does not settle an in-memory answer."""
    store, _ = env
    work = store.enqueue('fixture', 'receipt')
    _status(store, work, 'running')
    _event(store, work, 'browser_click', 'succeeded', call_id='done', effect='changed')
    service = _restart(store)
    assert service.store.job(work)['status'] == 'interrupted'
    assert not service.store.job(work)['response']
    assert 'effect' in service.continuation_reasons(work, 'resume')
    assert service.store.task_events(work)[0]['status'] == 'succeeded'


def test_r4_sending_prompt_is_offered_once_more_with_a_new_message(case):
    """R4 (#842 D1) a prompt cut off while sending is re-sent once, unchanged, as a new message."""
    c = _payment(case)
    transport, sends = _recording_telegram(c.store)
    work = c.job['id']
    note = c.store.queue_notification(work, 42, 'g', 'browser_approval_needed',
                                      c.service._browser_request(work)['offer_digest'])
    c.store.update_notification(note['id'], 'sending')   # receipt lost; message 201 exists only at Telegram
    requests = c.store.config('browser_requests')
    service = _restart_wired(c.store, transport)
    assert service.store.notification(note['id'])['state'] == 'unknown'
    assert not sends, 'a restart never resends by itself'
    assert service.settle_unknown_deliveries()[0] == 1
    queued = service.store.notification(note['id'])
    assert (queued['state'], queued['message_id'], queued['sent_at']) == ('queued', None, None)

    def tap(message_id, sender=42):
        service.ingest_callback({'id': f'approve-{sender}-{message_id}', 'from': {'id': sender},
            'message': {'chat': {'id': 42, 'type': 'private'}, 'message_id': message_id},
            'data': f"p7w:{note['id']}:approve"}, 'g')
    tap(201)
    assert service.store.config('browser_requests') == requests
    assert service.deliver_notification()
    after = service.store.notification(note['id'])
    assert (after['state'], len(sends)) == ('sent', 1)
    assert after['message_id'] == 900 != 201
    assert after['fingerprint'] == note['fingerprint']
    assert service.store.config('browser_requests') == requests
    assert service.settle_unknown_deliveries() == (0, 0)
    assert not service.deliver_notification()
    assert len(sends) == 1

    tap(201)
    tap(after['message_id'], sender=99)
    assert service.store.config('browser_requests') == requests
    tap(after['message_id'])
    assert service.store.notification(note['id'])['state'] == 'browser_approved'
    assert service._browser_request(work)['offer_digest'] == note['fingerprint']


def test_r4_unknown_prompt_callback_does_not_apply_settings(case):
    """R4 characterize a dead prompt: its callback cannot apply the draft."""
    c, work = _telegram(case, 'partial', 'sent')
    job = c.store.job(work)
    draft = c.service.settings_orchestrator.propose(
        c.service.settings_owner(job), job['channel'], 'current_context',
        'timezone', 'Asia/Tokyo', work_id=work)
    c.service.queue_settings_confirmation(job)
    note = c.store.notification_of(work, 'settings_change_proposed')
    c.store.update_notification(note['id'], 'sending')
    service = _restart(c.store, c.service)
    service.ingest_callback({'id': 'dead-prompt', 'from': {'id': 42},
        'message': {'chat': {'id': 42, 'type': 'private'}, 'message_id': 201},
        'data': f"p7s:{note['id']}:confirm"}, 'g')
    assert service.store.notification(note['id'])['state'] == 'unknown'
    assert service.store.config('settings_change_drafts')[draft['draft_id']]['state'] == 'awaiting-confirmation'
    assert service.context_observations.settings()['timezone'] == ''


def test_r4_reoffered_settings_prompt_old_button_settles_nothing_new_one_applies(case):
    """R4 (#842 D1) only the new message of a re-offered settings prompt applies the draft."""
    c, work = _telegram(case, 'partial', 'sent')
    job = c.store.job(work)
    draft = c.service.settings_orchestrator.propose(
        c.service.settings_owner(job), job['channel'], 'current_context',
        'timezone', 'Asia/Tokyo', work_id=work)
    c.service.queue_settings_confirmation(job)
    note = c.store.notification_of(work, 'settings_change_proposed')
    c.store.update_notification(note['id'], 'sending')
    service = _restart(c.store, c.service)
    assert service.settle_unknown_deliveries()[0] == 1
    queued = service.store.notification(note['id'])
    assert (queued['state'], queued['message_id'], queued['sent_at']) == ('queued', None, None)
    assert service.deliver_notification()
    new = service.store.notification(note['id'])
    assert new['state'] == 'sent' and new['message_id'] not in (None, 201)

    def tap(message_id):
        service.ingest_callback({'id': f'tap-{message_id}', 'from': {'id': 42},
            'message': {'chat': {'id': 42, 'type': 'private'}, 'message_id': message_id},
            'data': f"p7s:{note['id']}:confirm"}, 'g')
    tap(201)
    assert service.store.config('settings_change_drafts')[draft['draft_id']]['state'] == 'awaiting-confirmation'
    assert service.context_observations.settings()['timezone'] == ''
    tap(new['message_id'])
    assert service.store.config('settings_change_drafts')[draft['draft_id']]['state'] == 'applied'
    assert service.context_observations.settings()['timezone'] == 'Asia/Tokyo'


def test_w1_absolute_approval_expiry_withholds_on_restart(case):
    """W1 downtime expires an approval and persists a withheld continuation."""
    c = _payment(case)
    at = c.service._browser_request(c.job['id'])['requested_at']
    with mock.patch('personal_agent.quickstart_service.time.time', return_value=at + 601):
        service = _restart(c.store)
        service.resume_action_work()
        service.resume_action_work()
    receipts = [e for e in service.store.task_events(c.job['id'])
                if e['tool'] == 'action_continuation' and e['status'] == 'withheld']
    assert len(receipts) == 1
    assert service.store.job(c.job['id'])['status'] == 'partial'
    assert service.store.job(c.job['id'])['owner_cause']


def test_w2_applying_settings_settle_unknown_without_setter(case):
    """W2 an applying draft becomes unknown even if its setter never ran."""
    c = case(settings_cases._Case)
    draft = c.draft('current_context', 'timezone', 'Asia/Seoul')
    rows = c.store.config('settings_change_drafts')
    rows[draft['draft_id']].update(state='applying', applying_at=c.clock[0])
    c.store.put('settings_change_drafts', rows)
    service = _restart(c.store)
    service.settings_orchestrator.now = lambda: c.clock[0]
    service.settings_orchestrator.reconcile()
    service.settings_orchestrator.reconcile()
    assert service.store.config('settings_change_drafts')[draft['draft_id']]['state'] == 'unknown'
    assert service.store.config('settings_audit')[-1]['error_class'] == 'interrupted'
    assert service.context_observations.settings()['timezone'] == ''


def test_w3_committed_mcp_receipt_resumes_same_work_once(case):
    """W3 committed setup receipt recovers queue admission without repeating setup."""
    c = case(mcp_cases.McpContinuation)
    draft = c.propose()
    with mock.patch.object(c.service, 'resume_settings_work'):
        c.confirm(draft)
    assert c.store.config('settings_change_drafts')[draft['draft_id']]['setup_receipt']
    service = _restart(c.store)
    service.mcp_setup_home = c.home
    service.resume_settings_work()
    service.resume_settings_work()
    assert service.store.job(c.job['id'])['status'] == 'queued'
    assert len([e for e in service.store.task_events(c.job['id'])
                if e['tool'] == 'settings_continuation' and e['status'] == 'queued']) == 1
    assert c.calls == ['register', 'observe']


def test_w3_committed_generic_setter_is_reported_unknown(case):
    """W3 a committed generic setter is not read back after losing settlement."""
    c = case(settings_cases._Case)
    draft = c.draft('current_context', 'timezone', 'Asia/Seoul')
    settle = c.settings._settle
    def crash_after_setter(ident, state, *args, **kwargs):
        if state == 'applied':
            raise KeyboardInterrupt('crash before draft settlement')
        return settle(ident, state, *args, **kwargs)
    with mock.patch.object(c.settings, '_settle', side_effect=crash_after_setter):
        with pytest.raises(KeyboardInterrupt):
            c.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
    assert c.context()['timezone'] == 'Asia/Seoul'
    service = _restart(c.store)
    service.settings_orchestrator.now = lambda: c.clock[0]
    service.settings_orchestrator.reconcile()
    assert service.store.config('settings_change_drafts')[draft['draft_id']]['state'] == 'unknown'
    assert service.context_observations.settings()['timezone'] == 'Asia/Seoul'


def _not_sent_notification(case):
    c, work = _telegram(case)
    note = c.store.queue_notification(work, 42, 'g', 'completed')
    original = c.service.telegram_transport
    def offline(url, *args, **kwargs):
        if url.endswith('/sendMessage'):
            raise TelegramNotSent('fixture connection refused before send')
        return original(url, *args, **kwargs)
    c.recovered_transport = original
    c.service.telegram_transport = offline
    assert c.service.deliver_notification()
    return c, note


def test_w4_telegram_definitely_unsent_notice_is_requeued(case):
    """W4 a definitely unsent Telegram notification stays queued and is delivered once after the backoff."""
    c, note = _not_sent_notification(case)
    assert c.store.notification(note['id'])['state'] == 'queued'
    assert not [x for x in c.calls if x[0].endswith('/sendMessage')]
    service = _restart(c.store, c.service)
    service.telegram_transport = c.recovered_transport
    service._unsent_retry_at = 0
    assert service.deliver_notification()
    assert not service.deliver_notification()
    assert service.store.notification(note['id'])['state'] == 'sent'
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1


def test_w4_telegram_uncertain_notice_stays_unknown(case):
    """W4 a generic provider error leaves the notification unknown and it is never resent."""
    c, work = _telegram(case)
    note = c.store.queue_notification(work, 42, 'g', 'completed')
    original = c.service.telegram_transport
    def uncertain(url, *args, **kwargs):
        if url.endswith('/sendMessage'):
            raise ProviderError('fixture timeout after request')
        return original(url, *args, **kwargs)
    c.service.telegram_transport = uncertain
    assert c.service.deliver_notification()
    assert c.store.notification(note['id'])['state'] == 'unknown'
    service = _restart(c.store, c.service)
    service._unsent_retry_at = 0
    assert not service.deliver_notification()
    assert service.store.notification(note['id'])['state'] == 'unknown'
    assert not [x for x in c.calls if x[0].endswith('/sendMessage')]


def test_w4_mattermost_reaction_survives_cursor_crash(case):
    """W4 a reaction lost after cursor commit should be replayed after restart."""
    c = case(mm_cases.OwnerActs)
    _, draft, note = c.settings_notice()
    c.fake.react(mm_cases.OWNER, note['message_id'], '+1')
    with mock.patch.object(c.surface, 'ingest_reaction', side_effect=RuntimeError('crash before reaction')):
        c.surface.receive()
    service = _restart(c.store)
    service.mattermost_transport = c.fake
    service.steer_spawn = lambda target: target()
    from owner_act_script import with_owner_acts
    service.use_decision_engine(with_owner_acts(FixtureDecisionEngine()))
    service.mattermost_surface.receive()
    assert service.store.notification(note['id'])['state'] == 'sent'
    assert service.store.config('settings_change_drafts')[draft]['state'] == 'applied'


def test_w4_mattermost_correction_survives_cursor_crash(case):
    """Characterize existing behavior, not the #843 inbox change.

    The correction is queued as Work before the cursor; recovery interrupts the running Work.
    """
    c = case(mm_cases.OwnerActs)
    c.owner_says('Read the requested records')
    running = c.mm_jobs()[0]['id']
    _status(c.store, running, 'running')
    post = c.fake.post(mm_cases.OWNER, c.dm(), 'Use the updated records instead')
    with mock.patch.object(c.service, 'consider_steer', side_effect=RuntimeError('crash before steer')):
        with pytest.raises(RuntimeError, match='crash before steer'):
            c.surface.receive()
    assert c.surface.config()['cursor'] == post['update_at']
    correction = next(job for job in c.mm_jobs() if job['id'] != running)
    assert correction['status'] == 'queued'
    service = _restart(c.store)
    service.mattermost_transport = c.fake
    service.mattermost_surface.receive()
    assert service.store.job(running)['status'] == 'interrupted'
    assert service.store.job(correction['id'])['status'] == 'queued'
    assert service.store.job(correction['id'])['message'] == post['message']
    assert len(service.store.jobs()) == 2


def test_w4_slack_press_survives_answer_crash(case):
    """W4 replay of a pressed Slack button should settle its pending draft."""
    c = case(slack_cases.Buttons)
    _, draft, note = c.settings_notice()
    ts = slack_cases.slack_ts(note['message_id'])
    action_at = c.fake.tick()
    # Queueing is the crash boundary: the durable dedupe key is already written.
    with mock.patch.object(c.service, 'steer_spawn', side_effect=RuntimeError('crash before answer')):
        c.press(ts, slack_cases.ACTION_APPROVE, action_ts=action_at)
    # The Socket Mode receiver catches exceptions, after it has acknowledged.
    with c.store.db() as db:
        assert db.execute('SELECT 1 FROM slack_events WHERE key=?',
                          (f'press:{ts}:{action_at}',)).fetchone()
    service = _restart(c.store)
    service.slack_web = c.fake.client
    service.slack_socket = slack_cases.FakeSocket
    service.steer_spawn = lambda target: target()
    c.service, c.surface = service, service.slack_surface
    c.surface.receive()
    c.press(ts, slack_cases.ACTION_APPROVE, action_ts=action_at)
    assert service.store.notification(note['id'])['state'] == 'sent'
    assert service.store.config('settings_change_drafts')[draft]['state'] == 'applied'


def test_i1_interrupted_stays_until_owner_retries(env):
    """I1 recovery does not requeue interrupted Work; an owner retry can do so."""
    store, _ = env
    work = store.enqueue('fixture', 'retry')
    _status(store, work, 'running')
    service = _restart(store)
    assert not service.run_one()
    assert service.store.job(work)['status'] == 'interrupted'
    assert service.safe_retry(service.store.job(work)) == (True, None)
    retry, reason = service.retry_from_control(service.store.job(work), 'g', 42)
    assert reason is None
    assert service.store.job(retry)['status'] == 'queued'
    assert service.store.job(retry)['related_job_id'] == work
    assert service.retry_from_control(service.store.job(work), 'g', 42)[0] is None


def test_i2_cut_off_attempt_refuses_owner_retry(env):
    """I2 a cut-off action remains a retry blocker on an interrupted Work."""
    store, _ = env
    work = store.enqueue('fixture', 'interrupted')
    _status(store, work, 'running')
    _event(store, work, 'save_note', 'running', call_id='cut-off')
    service = _restart(store)
    allowed, reason = service.safe_retry(service.store.job(work))
    assert not allowed
    assert service.retry_from_control(service.store.job(work), 'g', 42) == (None, reason)
    assert [j['id'] for j in service.store.jobs()] == [work]


def test_i3_interrupted_preparation_slot_settles_failed(env):
    """I3 interrupted preparation slots fail rather than executing again."""
    store, _, original, work, now = _scheduled(env)
    _status(store, work, 'running', 'none')
    service = _restart(store)
    service.preparations.clock = lambda: now
    row = service.preparations.get(original['id'])
    assert row['last_run_job_id'] == work
    assert any(r['id'] == row['id'] for r in service.preparations.due(now))
    service.preparations.settle(row, now)
    assert service.preparations.get(row['id'])['last_outcome'] == 'failed'
    assert service.store.job(work)['status'] == 'interrupted'
    assert len(service.store.jobs()) == 1


def test_i4_interrupted_sending_reply_has_no_reply_anchor(case):
    """I4 an ambiguous interrupted reply is not resent and has no reply anchor."""
    c, work = _telegram(case, 'interrupted', 'sending')
    service = _restart(c.store, c.service)
    service.deliver_one()
    assert service.store.job(work)['delivery'] == 'unknown'
    assert service.telegram_turns.get(work)['reply_message_id'] is None
    assert not [x for x in c.calls if x[0].endswith('/sendMessage')]
    # #842 D1: conservative, but the owner is told once and the reply is still not resent.
    assert service.settle_unknown_deliveries() == (0, 1)
    assert service.deliver_notification()
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1
    assert service.store.job(work)['delivery'] == 'unknown'
    assert service.settle_unknown_deliveries() == (0, 0)
    assert not service.deliver_notification()
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1

    assert service.store.recovery_summary() == {'interrupted_jobs': 1, 'uncertain_deliveries': 0,
                                                'uncertain_notifications': 0}
    assert service.home()['state'] == 'attention'


def test_u1_unknown_work_not_resumable(env):
    """U1 an unknown terminal outcome cannot be automatically retried."""
    store, _ = env
    work = store.enqueue('fixture', 'unknown')
    _status(store, work, 'unknown')
    service = _restart(store)
    assert not service.safe_retry(service.store.job(work))[0]
    assert not service.run_one()
    assert service.store.job(work)['status'] == 'unknown'
    # Matrix discrepancy: status admission, not continuation_reasons, holds it.
    for purpose in ('resume', 'retry', 'redelegate'):
        assert service.continuation_reasons(work, purpose) == ()


def test_u2_read_does_not_reconcile_unknown_write(case):
    """U2 a successful read after an unknown API write cannot clear the effect."""
    c = case(api_effects.ApiEffects)
    def timeout(*args):
        raise TimeoutError('fixture lost receipt')
    with pytest.raises(api_effects.ApiError):
        c.client(timeout).call(api_effects.CALL)
    result = c.api.call({**api_effects.CALL, 'method': 'GET', 'effect': 'read', 'body': None})
    assert result['data'] == {'result': 'changed'}
    service = _restart(c.store)
    assert service._work_has_unknown_effect(c.work)
    assert not service.safe_retry(service.store.job(c.work))[0]
    assert any(e['tool'] == 'api_dispatch' for e in service.store.task_events(c.work))


def test_u3_dispatch_without_settlement_holds_slot_and_host(case):
    """U3 a lost API settlement stays dispatching and blocks subsequent writes."""
    c = case(api_effects.ApiEffects)
    with mock.patch.object(c.api, '_settle_effect', side_effect=RuntimeError('lost settlement')):
        with pytest.raises(RuntimeError, match='lost settlement'):
            c.api.call(api_effects.CALL)
    service = _restart(c.store)
    api = api_effects.ApiRequests(service.store, c.work, transport=c.transport)
    with pytest.raises(api_effects.ApiError) as caught:
        api.call({**api_effects.CALL, 'body': '{"different":true}'})
    assert caught.value.code == 'effect_unknown'
    assert service._work_has_unknown_effect(c.work)
    assert any(e['tool'] == 'api_dispatch' and e['status'] == 'dispatching'
               for e in service.store.task_events(c.work))
    assert len(c.sent) == 1


def test_u4_unknown_delivery_is_not_retried(case):
    """U4 unknown replies and notifications remain unknown and block retry."""
    c, work = _telegram(case, 'failed', 'unknown')
    note = c.store.queue_notification(work, 42, 'g', 'failed')
    c.store.update_notification(note['id'], 'unknown')
    service = _restart(c.store, c.service)
    service.deliver_one()
    assert not service.deliver_notification()
    assert not service.safe_retry(service.store.job(work))[0]
    assert service.store.job(work)['delivery'] == 'unknown'
    assert service.store.notification(note['id'])['state'] == 'unknown'
    assert not [x for x in c.calls if x[0].endswith('/sendMessage')]
    # #842 D1: the owner is told once; the reply is still never resent and retry stays refused.
    assert service.store.recovery_summary()['uncertain_deliveries'] == 1
    assert service.settle_unknown_deliveries() == (0, 1)
    assert service.deliver_notification()
    sends = [x[1]['text'] for x in c.calls if x[0].endswith('/sendMessage')]
    assert len(sends) == 1 and 'fixture request' in sends[0] and 'original' not in sends[0]
    assert service.store.job(work)['delivery'] == 'unknown'
    assert not service.safe_retry(service.store.job(work))[0]
    assert service.settle_unknown_deliveries() == (0, 0)
    assert not service.deliver_notification()
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1
    assert service.store.recovery_summary() == {'interrupted_jobs': 0, 'uncertain_deliveries': 0,
                                                'uncertain_notifications': 0}


def test_d1_pending_reply_and_notice_sent_once_after_restart(case):
    """D1 pending delivery survives restart and is sent exactly once."""
    c, work = _telegram(case)
    note = c.store.queue_notification(work, 42, 'g', 'completed')
    service = _restart(c.store, c.service)
    service.deliver_one()
    assert service.deliver_notification()
    service.deliver_one()
    assert not service.deliver_notification()
    assert service.store.job(work)['delivery'] == 'sent'
    assert service.store.notification(note['id'])['state'] == 'sent'
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 2


def test_d2_sending_reply_becomes_unknown(case):
    """D2 an in-flight reply becomes unknown and is never resent."""
    c, work = _telegram(case, delivery='sending')
    service = _restart(c.store, c.service)
    service.deliver_one()
    assert service.store.job(work)['delivery'] == 'unknown'
    assert not [x for x in c.calls if x[0].endswith('/sendMessage')]


def _anchor_reaction():
    return {'chat': {'id': 42, 'type': 'private'}, 'user': {'id': 42}, 'message_id': 1,
            'new_reaction': [{'type': 'emoji', 'emoji': '👍'}]}


def test_d3_sent_reply_has_its_anchor_in_the_same_commit(case):
    """D3 a confirmed sent reply keeps its anchor, so a reaction on it is answered."""
    c, work = _telegram(case)
    c.service.deliver_one()
    assert c.store.job(work)['delivery'] == 'sent'
    assert isinstance(c.service.telegram_turns.get(work)['reply_message_id'], int)
    assert c.service.ingest_reaction(_anchor_reaction(), 'g') == 'answer'


def test_d3_anchor_write_failure_leaves_delivery_unknown_not_resent(case):
    """D3 a failed anchor write never leaves sent without an anchor, and nothing is resent."""
    c, work = _telegram(case)
    with mock.patch.object(c.service.telegram_turns, 'record_reply', side_effect=RuntimeError('crash in anchor write')):
        c.service.deliver_one()
    assert c.store.job(work)['delivery'] == 'unknown'
    assert c.service.telegram_turns.get(work)['reply_message_id'] is None
    service = _restart(c.store, c.service)
    service.deliver_one()
    assert service.store.job(work)['delivery'] == 'unknown'
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1


def test_d3_after_work_prompt_is_queued_after_a_stop(case):
    """D3 a Work finished but cut off before _after_work still gets its prompt, once."""
    c, work = _telegram(case, status='running', delivery=None)
    draft_job = c.store.job(work)
    c.service.settings_orchestrator.propose(c.service.settings_owner(draft_job), draft_job['channel'],
        'current_context', 'enabled', 'on', work_id=work)
    run = WorkRun(draft_job, time.time())
    run.response = 'fixture answer'
    c.service._finish_work(run)
    assert not c.store.notification_of(work, 'settings_change_proposed')
    service = _restart(c.store, c.service)
    service._after_work_sweep = 0
    assert service.sweep_after_work() == 1
    assert service.deliver_notification()
    assert not service.deliver_notification()
    service._after_work_sweep = 0
    assert service.sweep_after_work() == 0
    assert not service.deliver_notification()
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1


def test_d4_delivered_but_unacknowledged_reply_is_unknown(case):
    """D4 a reply sent before process death stays unknown after restart."""
    c, work = _telegram(case)
    original = c.service.telegram_transport
    def delivered_then_crashed(url, *args, **kwargs):
        result = original(url, *args, **kwargs)
        if url.endswith('/sendMessage'):
            raise KeyboardInterrupt('crash after surface accepted reply')
        return result
    c.service.telegram_transport = delivered_then_crashed
    with pytest.raises(KeyboardInterrupt):
        c.service.deliver_one()
    assert c.store.job(work)['delivery'] == 'sending'
    c.service.telegram_transport = original
    service = _restart(c.store, c.service)
    service.deliver_one()
    assert service.store.job(work)['delivery'] == 'unknown'
    assert len([x for x in c.calls if x[0].endswith('/sendMessage')]) == 1


def test_x1_legacy_ledger_defaults_and_login_expiry(env):
    """X1 legacy budget counters default once and windowless login rows expire."""
    store, _ = env
    work = store.enqueue('fixture', 'legacy')
    _status(store, work, 'partial')
    store.put('work_budget:' + work, {'attempts': 2, 'deadline': time.time() + 300})
    service = _restart(store)
    ledger = WorkLedger(service.store, work)
    assert ledger.used() == 2
    assert ledger.used('turns') == 0
    assert service.store.config('work_budget:' + work)['epoch'] == 0
    service._put_browser_login(work, {'work_id': work, 'host': 'fixture.test', 'state': 'offered',
                                    'window': None, 'nonce': 'legacy', 'intent': 'resume',
                                    'offered_at': time.time()})
    assert service.process_browser_logins() == [work]
    assert service._browser_login(work)['state'] == 'expired'
    assert service.store.job(work)['status'] == 'partial'


def test_x2_ledger_deadline_includes_downtime(env):
    """X2 restart does not extend an absolute ledger deadline."""
    store, service = env
    work = store.enqueue('fixture', 'deadline')
    _status(store, work, 'running')
    ledger = service.work_budget(work).ledger
    before = store.config(ledger.key)
    restarted = _restart(store)
    resumed = restarted.work_budget(work).ledger
    with mock.patch.object(resumed, 'wall', return_value=before['deadline'] + 1):
        assert resumed.refusal(40) == 'deadline'
    assert ledger.refusal(40) == 'superseded'
    assert restarted.store.config(ledger.key)['deadline'] == before['deadline']
    assert restarted.store.config(ledger.key)['attempts'] == before['attempts']


def test_x3_scheduled_run_creates_no_settings_wait(env):
    """X3 current unattended contract refuses to create scheduled settings waits."""
    store, service, _, work, _ = _scheduled(env)
    result = service.settings_tools(store.job(work))('settings_change', {
        'category': 'api_connections', 'setting': 'connect',
        'value': json.dumps(schedule_cases.PUBLIC), 'continue_work': 'yes'})
    assert result['state'] == 'not_proposed'
    service = _restart(store)
    service.retire_unattended_waits()
    assert service.store.config('settings_change_drafts', {}) == {}
    assert service.work_waits_for_owner(service.store.job(work)) == ()


def _stale_bridge(env):
    store, service = env
    work = store.enqueue('fixture', 'stale')
    _status(store, work, 'running')
    service.work_budget(work)
    # Exactly mcp_bridge.serve's constructor: no fresh=True on the child.
    bridge = WorkBudget(stop=lambda: service.work_stopped(work), ledger=WorkLedger(store, work))
    assert bridge.ledger.refusal(40) is None
    before = store.config('work_budget:' + work)
    restarted = _restart(store)
    assert restarted.store.job(work)['status'] == 'interrupted'
    with restarted.store.db() as db:
        db.execute("UPDATE jobs SET status='queued' WHERE id=?", (work,))
    assert restarted._claim_queued_work()['id'] == work
    restarted.work_budget(work)
    return restarted.store, bridge, before


def test_x4_pre_restart_bridge_is_superseded_after_same_id_resume(env):
    """X4 a pre-restart bridge must be superseded once the same Work resumes."""
    _, bridge, _ = _stale_bridge(env)
    assert bridge.ledger.refusal(40) == 'superseded'


def test_x4_pre_restart_bridge_refuses_spend_without_changing_allowance(env):
    """X4 recovery fences spending without replenishing the allowance."""
    store, bridge, before = _stale_bridge(env)
    assert bridge.ledger.refusal(40) == 'superseded'
    after = store.config(bridge.ledger.key)
    assert after['attempts'] == before['attempts']
    assert after['epoch'] == before['epoch'] + 1
    assert after['deadline'] == before['deadline']


def _superseded_bridge_steer(env):
    """Drive serve's real refused-call/_with_steer path; only stdio is replaced.

    The budget is bound before recovery, exactly as a real child binds it.
    """
    from personal_agent import mcp_bridge

    store, bridge, _ = _stale_bridge(env)
    work = bridge.ledger.job_id
    assert bridge.ledger.refusal(40) == 'superseded'
    source = store.enqueue('Use the updated comparison criteria', 'stale-steer')
    assert store.add_steer(work, source, 'Use the updated comparison criteria')
    replies = []

    def drive(handle, concurrent):
        replies.append(handle('tools/call', {'name': 'list_notes', 'arguments': {}}))

    with mock.patch.object(mcp_bridge, 'WorkBudget', return_value=bridge), \
            mock.patch.object(mcp_bridge, '_serve_stdio', side_effect=drive):
        mcp_bridge.serve(str(store.root), work)
    result = replies[0]
    assert result['isError']
    assert result['structuredContent']['code'] == 'run_superseded'
    failed = [e for e in store.task_events(work)
              if e['tool'] == 'list_notes' and e['status'] == 'failed']
    assert len(failed) == 1
    assert failed[0]['trace']['code'] == 'run_superseded'
    assert failed[0]['trace']['ran'] is False
    return store, work, source, result


def test_x4_superseded_bridge_call_leaves_owner_steer_unclaimed(env):
    """X4 a refused stale call records ran:false and claims no owner steer."""
    store, work, source, result = _superseded_bridge_steer(env)
    assert not store.steer_delivered(source)
    assert not any('updated comparison criteria' in part.get('text', '')
                   for part in result['content'])
    assert not any(e['tool'] == 'owner_steer' for e in store.task_events(work))


def test_x4_bridge_bound_before_recovery_and_fresh_host_spends(env):
    """1: child binding is stale immediately after recovery and after resume."""
    store, service = env
    work = store.enqueue('fixture', 'bound-child')
    _status(store, work, 'running')
    service.work_budget(work)
    child = WorkLedger(store, work)
    assert child.refusal(40) is None
    before = store.config(child.key)
    store.recover()
    assert child.refusal(40) == 'superseded'
    assert store.config(child.key)['attempts'] == before['attempts']
    _status(store, work, 'queued')
    assert service._claim_queued_work()['id'] == work
    host = service.work_budget(work).ledger
    assert child.refusal(40) == 'superseded'
    assert host.refusal(40) is None
    assert store.config(child.key)['attempts'] == before['attempts'] + 1


def test_x4_recovery_preserves_allowance_and_new_continue_is_bounded(case):
    """2: fencing changes only epoch; a new-run Continue still renews once."""
    c = case(budget_cases.BudgetContinueTests)
    service, store, work, _, old = c.stopped()
    _status(store, work, 'running')
    active = service.work_budget(work)
    for counter in ('turns', 'nudges', 'presentation'):
        assert active.ledger.refusal(40, counter) is None
    before = store.config(active.ledger.key)
    assert 'remaining_seconds' in before
    restarted = _restart(store)
    assert store.config(active.ledger.key) == {**before, 'epoch': before['epoch'] + 1}
    with store.db() as db:
        assert not renew_for_owner_prerequisite(db, work)
    assert store.config(active.ledger.key) == {**before, 'epoch': before['epoch'] + 1}
    _status(store, work, 'queued')
    assert restarted._claim_queued_work()['id'] == work
    run = WorkRun(store.job(work), time.time())
    run.work_budget = restarted.work_budget(work)
    run.work_budget.spend_attempt()
    _event(store, work, 'list_notes', 'succeeded', evidence={'count': 1})
    _event(store, work, 'list_notes', 'failed', code='attempt_budget', ran=False, effect='none')
    run.work_budget.ledger.pause()
    run.outcome = 'partial'
    _status(store, work, 'partial')
    assert restarted.offer_budget_continue(run)
    offer = restarted.budget_continue_offer(work)
    assert c.press(restarted, work)['resumed']
    assert not restarted.budget_continue_decision({'work_id': work, 'nonce': offer['nonce']})['resumed']
    renewed = store.config(active.ledger.key)
    assert all(renewed[key] == 0 for key in ('attempts', 'turns', 'nudges', 'presentation'))
    assert renewed['epoch'] > before['epoch'] + 1
    assert old.ledger.refusal(40) == 'superseded'
    for index in range(MAX_CONTINUATIONS - 1):
        _event(store, work, 'action_continuation', 'queued', resumed=True, offer_digest=str(index))
    assert 'limit' in restarted.continuation_reasons(work, 'resume')
    assert not restarted.offer_budget_continue(run)


def _ledger_bytes(store, work):
    with store.db() as db:
        row = db.execute('SELECT value FROM config WHERE key=?', ('work_budget:' + work,)).fetchone()
    return row['value'] if row else None


def test_x4_recovery_leaves_nonrunning_rows_and_absent_ledger_untouched(env):
    """3: only a running holder's existing row is fenced."""
    store, service = env
    before = {}
    for status in ('queued', 'awaiting_connection', 'awaiting_context', 'partial',
                   'succeeded', 'failed', 'cancelled', 'interrupted'):
        work = store.enqueue('fixture', 'untouched-' + status)
        service.work_budget(work)
        _status(store, work, status)
        before[work] = _ledger_bytes(store, work)
    absent = store.enqueue('fixture', 'no-budget')
    _status(store, absent, 'running')
    assert _ledger_bytes(store, absent) is None
    store.recover()
    assert store.job(absent)['status'] == 'interrupted'
    assert _ledger_bytes(store, absent) is None
    for work, raw in before.items():
        assert _ledger_bytes(store, work) == raw


@pytest.mark.parametrize('damage', ['missing-parent', 'cross-owner', 'invalid-json', 'negative-counter'])
def test_x4_bad_chain_or_ledger_does_not_abort_other_fences(env, damage):
    """4: bad rows fail closed without aborting the recovery transaction."""
    store, service = env
    bad = store.enqueue('fixture', 'bad')
    good = store.enqueue('fixture', 'good')
    for work in (bad, good):
        _status(store, work, 'running')
        service.work_budget(work)
    before = store.config('work_budget:' + good)
    if damage in ('missing-parent', 'cross-owner'):
        parent = 'missing'
        if damage == 'cross-owner':
            parent = store.enqueue('other owner', 'parent', channel='telegram:other', chat_id=999)
        with store.db() as db:
            db.execute("UPDATE jobs SET relation_kind='retry',related_job_id=? WHERE id=?", (parent, bad))
    else:
        raw = '{invalid' if damage == 'invalid-json' else json.dumps({
            **store.config('work_budget:' + bad), 'attempts': -1})
        with store.db() as db:
            db.execute('UPDATE config SET value=? WHERE key=?', (raw, 'work_budget:' + bad))
    bad_before = _ledger_bytes(store, bad)
    store.recover()
    assert all(store.job(work)['status'] == 'interrupted' for work in (bad, good))
    assert store.config('work_budget:' + good) == {**before, 'epoch': before['epoch'] + 1}
    assert _ledger_bytes(store, bad) == bad_before
    ledger = WorkLedger(store, bad)
    assert ledger.refusal(40) in ('unavailable', 'superseded')
    assert ledger.lapse() in ('unavailable', 'superseded')


@pytest.mark.parametrize('running_again', [False, True])
def test_x4_two_restarts_fence_only_current_running_holders(env, running_again):
    """5: each recovery fences precisely the Works that it interrupts."""
    store, service = env
    a = store.enqueue('fixture A', 'restart-a')
    b = store.enqueue('fixture B', 'restart-b')
    _status(store, a, 'running')
    service.work_budget(a)
    service.work_budget(b)
    original = {work: store.config('work_budget:' + work) for work in (a, b)}
    restarted = _restart(store)
    assert store.config('work_budget:' + a)['epoch'] == original[a]['epoch'] + 1
    assert store.config('work_budget:' + b) == original[b]
    _status(store, a, 'queued')
    assert restarted._claim_queued_work()['id'] == a
    host = restarted.work_budget(a)
    assert host.ledger.refusal(40) is None
    if not running_again:
        host.ledger.pause()
        _status(store, a, 'partial')
    _status(store, b, 'running')
    restarted.work_budget(b)
    before = {work: store.config('work_budget:' + work) for work in (a, b)}
    _restart(store)
    assert store.config('work_budget:' + a)['epoch'] == before[a]['epoch'] + int(running_again)
    assert store.config('work_budget:' + b)['epoch'] == before[b]['epoch'] + 1


@pytest.mark.parametrize('refusal', ['not-running', 'superseded'])
def test_x4_stale_bridge_leaves_steer_for_live_resumed_call(env, refusal):
    """7: both refusal kinds leave the steer for the live run's bridge."""
    from personal_agent import mcp_bridge

    store, bridge, _ = _stale_bridge(env)
    work = bridge.ledger.job_id
    source = store.enqueue('Updated owner criteria', 'pending-steer')
    assert store.add_steer(work, source, 'Updated owner criteria')
    if refusal == 'not-running':
        _status(store, work, 'interrupted')
    replies = []
    def drive(handle, concurrent):
        replies.append(handle('tools/call', {'name': 'list_notes', 'arguments': {}}))
    with mock.patch.object(mcp_bridge, 'WorkBudget', return_value=bridge), \
            mock.patch.object(mcp_bridge, '_serve_stdio', side_effect=drive):
        mcp_bridge.serve(str(store.root), work)
    result = replies[-1]
    assert result['isError']
    code = 'stopped' if refusal == 'not-running' else 'run_superseded'
    assert result['structuredContent']['code'] == code
    assert not store.steer_delivered(source)
    assert 'Updated owner criteria' not in json.dumps(result)
    assert not any(e['tool'] == STEER_EVENT for e in store.task_events(work))
    failed = [e for e in store.task_events(work) if e['status'] == 'failed']
    assert len(failed) == 1
    assert failed[0]['trace']['code'] == code
    assert failed[0]['trace']['ran'] is False
    # The separate Continue test below also exercises stale-event filtering.
    _status(store, work, 'queued')
    service = AgentService(store)
    assert service._claim_queued_work()['id'] == work
    service.work_budget(work)
    with mock.patch.object(mcp_bridge, '_serve_stdio', side_effect=drive):
        mcp_bridge.serve(str(store.root), work)
    assert not replies[-1].get('isError')
    assert store.steer_delivered(source)
    assert 'Updated owner criteria' in json.dumps(replies[-1])
    assert len([e for e in store.task_events(work) if e['tool'] == STEER_EVENT]) == 1


@pytest.mark.parametrize('error', [ValueError('ordinary failure'), RuntimeError('unexpected failure'),
                                  ToolError('Owner stopped', 'stopped', ran=False),
                                  ToolError('Deadline', 'deadline_exceeded', ran=False),
                                  ToolError('Attempts', 'attempt_budget', ran=False)])
def test_x4_live_bridge_failure_still_delivers_owner_steer(env, error):
    """7 guard: a live call's failures, including owner Stop, still take steers."""
    from personal_agent import mcp_bridge

    store, service = env
    work = store.enqueue('fixture', 'live-failure')
    _status(store, work, 'running')
    service.work_budget(work)
    source = store.enqueue('Live owner criteria', 'live-steer')
    assert store.add_steer(work, source, 'Live owner criteria')
    replies = []
    def drive(handle, concurrent):
        replies.append(handle('tools/call', {'name': 'list_notes', 'arguments': {}}))
    with mock.patch.object(mcp_bridge.AgentOSMcpTools, 'call', side_effect=error), \
            mock.patch.object(mcp_bridge, '_serve_stdio', side_effect=drive):
        mcp_bridge.serve(str(store.root), work)
    assert replies[0]['isError']
    assert all(e['trace']['bound_epoch'] == store.config('work_budget:' + work)['epoch']
               for e in store.task_events(work) if e['status'] == 'failed')
    assert store.steer_delivered(source)
    assert 'Live owner criteria' in json.dumps(replies[0])
    assert len([e for e in store.task_events(work) if e['tool'] == STEER_EVENT]) == 1


def test_x4_action_continuation_after_restart_keeps_old_bridge_fenced(case):
    """Acceptance 2: an actual owner approval resumes the same Work id."""
    c = _payment(case)
    work = c.job['id']
    _status(c.store, work, 'running')
    c.service.work_budget(work)
    old = WorkLedger(c.store, work)
    before = c.store.config(old.key)
    c.service = _restart(c.store)
    assert old.refusal(40) == 'superseded'
    request = c.service._browser_request(work)
    result = c.service.browser_step_decision({'work_id': work, 'decision': 'approve',
                                             'digest': request['offer_digest']})
    assert result['resumed']
    assert c.service._claim_queued_work()['id'] == work
    fresh = c.service.work_budget(work).ledger
    assert old.refusal(40) == 'superseded'
    assert fresh.refusal(40) is None
    assert c.store.config(old.key)['attempts'] == before['attempts'] + 1
    assert len([e for e in c.store.task_events(work)
                if e['tool'] == 'action_continuation' and e['status'] == 'queued']) == 1


def _bridge_call(store, work, budget=None, relay=None, name='list_notes'):
    """Real bridge/tool dispatch; replace only inherited budget and the wires."""
    from personal_agent import mcp_bridge

    replies = []
    def drive(handle, concurrent):
        replies.append(handle('tools/call', {'name': name, 'arguments': {}}))
    with mock.patch.object(mcp_bridge, '_serve_stdio', side_effect=drive):
        if budget is None:
            mcp_bridge.serve(str(store.root), work)
        else:
            with mock.patch.object(mcp_bridge, 'WorkBudget', return_value=budget):
                if relay is None:
                    mcp_bridge.serve(str(store.root), work)
                else:
                    with mock.patch.object(mcp_bridge, 'RelayClient', return_value=relay):
                        mcp_bridge.serve(str(store.root), work, browser_relay='fixture-relay')
    return replies[0]


@pytest.mark.parametrize('binding', ['stale', 'absent', 'current'])
def test_x4_stale_refusal_during_resumed_run_does_not_suppress_continue(env, binding):
    """Acceptance 8: the real stale record is excluded only by its old epoch."""
    store, bridge, _ = _stale_bridge(env)
    work = bridge.ledger.job_id
    service = AgentService(store)
    run = WorkRun(store.job(work), time.time())
    run.work_budget = service.work_budget(work)
    assert run.work_budget.ledger.epoch != bridge.ledger.epoch
    result = _bridge_call(store, work, bridge)
    assert result['structuredContent']['code'] == 'run_superseded'
    failed = [e for e in store.task_events(work) if e['status'] == 'failed']
    assert len(failed) == 1
    assert failed[0]['created'] >= run.claimed_at
    assert failed[0]['trace']['bound_epoch'] == bridge.ledger.epoch
    if binding != 'stale':
        with store.db() as db:
            row = db.execute("SELECT id,detail FROM tool_events WHERE job_id=? AND status='failed'", (work,)).fetchone()
            detail = json.loads(row['detail'])
            if binding == 'absent':
                detail.pop('bound_epoch')
            else:
                detail['bound_epoch'] = run.work_budget.ledger.epoch
            db.execute('UPDATE tool_events SET detail=? WHERE id=?', (json.dumps(detail), row['id']))
    run.work_budget.spend_attempt()
    _event(store, work, 'list_notes', 'succeeded', evidence={'count': 1})
    _event(store, work, 'list_notes', 'failed', code='attempt_budget', ran=False, effect='none')
    run.work_budget.ledger.pause()
    run.outcome = 'partial'
    _status(store, work, 'partial')
    assert service.offer_budget_continue(run) is (binding == 'stale')
    if binding == 'stale':
        offer = service.budget_continue_offer(work)
        assert offer['epoch'] == run.work_budget.ledger.epoch
        assert service.budget_continue_decision({'work_id': work, 'nonce': offer['nonce']})['resumed']
    else:
        assert service.budget_continue_offer(work).get('state') != 'offered'


@pytest.mark.parametrize('outcome', ['oserror', 'unexpected', 'success'])
@pytest.mark.parametrize('stale', [True, False])
def test_x4_relay_result_claims_steer_only_for_current_run(env, outcome, stale):
    """Negative a and success/generic guards: relay calls bypass the local budget."""
    store, bridge, _ = _stale_bridge(env)
    work = bridge.ledger.job_id
    if not stale:
        bridge = AgentService(store).work_budget(work)
    source = store.enqueue('Relay owner correction', 'relay-steer')
    assert store.add_steer(work, source, 'Relay owner correction')
    relay = mock.Mock()
    if outcome == 'success':
        relay.call.return_value = {'state': 'fixture'}
    else:
        relay.call.side_effect = OSError('relay failed') if outcome == 'oserror' else RuntimeError('relay failed')
    result = _bridge_call(store, work, bridge, relay, 'information_use')
    assert relay.call.call_args_list[0] == mock.call('information_use', {})
    assert sum(call.args[0] == 'information_use' for call in relay.call.call_args_list) == 1
    assert store.steer_delivered(source) is (not stale)
    assert ('Relay owner correction' in json.dumps(result)) is (not stale)
    delivered = [e for e in store.task_events(work) if e['tool'] == STEER_EVENT]
    assert len(delivered) == int(not stale)
    failed = [e for e in store.task_events(work) if e['status'] == 'failed']
    if outcome == 'success':
        assert not result.get('isError')
        assert not failed
    else:
        assert result['isError']
        assert len(failed) == 1
        assert failed[0]['trace']['bound_epoch'] == bridge.ledger.epoch


@pytest.mark.parametrize('refusal,code,delivered', [
    ('owner-stop', 'stopped', True), ('not-running', 'stopped', False),
    ('deadline', 'deadline_exceeded', True), ('attempts', 'attempt_budget', True)])
def test_x4_live_budget_refusals_deliver_steer_but_not_running_does_not(env, refusal, code, delivered):
    """Negatives b/c: exercise actual Stop/deadline/attempt refusal paths."""
    store, service = env
    work = store.enqueue('fixture', 'real-refusal')
    _status(store, work, 'running')
    bridge = service.work_budget(work)
    source = store.enqueue('Budget-bound correction', 'budget-steer')
    assert store.add_steer(work, source, 'Budget-bound correction')
    if refusal == 'owner-stop':
        store.put(WORK_STOP_KEY, [work])
    elif refusal == 'not-running':
        _status(store, work, 'interrupted')
    else:
        row = store.config(bridge.ledger.key)
        row.update({'deadline': 0} if refusal == 'deadline' else {'attempts': bridge.attempts})
        store.put(bridge.ledger.key, row)
    result = _bridge_call(store, work, bridge)
    assert result['structuredContent']['code'] == code
    assert store.steer_delivered(source) is delivered
    assert ('Budget-bound correction' in json.dumps(result)) is delivered
    failed = [e for e in store.task_events(work) if e['status'] == 'failed']
    assert len(failed) == 1
    assert failed[0]['trace']['ran'] is False
    assert failed[0]['trace']['bound_epoch'] == bridge.ledger.epoch


@pytest.mark.parametrize('bound_before_corruption', [True, False])
def test_x4_unavailable_bridge_leaves_unanswered_steer_for_later_attempt(env, bound_before_corruption):
    """Negative d: unreadable budgets cannot take a correction, even while running."""
    store, service = env
    work = store.enqueue('fixture', 'corrupt-budget-steer')
    _status(store, work, 'running')
    bridge = service.work_budget(work)
    source = store.enqueue('Retained correction', 'unavailable-steer')
    assert store.add_steer(work, source, 'Retained correction')
    store.put(bridge.ledger.key, {'attempts': -1})
    if not bound_before_corruption:
        bridge = WorkBudget(ledger=WorkLedger(store, work))
    result = _bridge_call(store, work, bridge)
    assert result['structuredContent']['code'] == 'budget_unavailable'
    assert not store.steer_delivered(source)
    assert 'Retained correction' not in json.dumps(result)
    assert not any(e['tool'] == STEER_EVENT for e in store.task_events(work))
    failed = [e for e in store.task_events(work) if e['status'] == 'failed']
    assert len(failed) == 1
    if bound_before_corruption:
        assert failed[0]['trace']['bound_epoch'] == bridge.ledger.epoch
    else:
        assert bridge.ledger.epoch == -1
        assert 'bound_epoch' not in failed[0]['trace']
    since = time.time()
    assert store.unanswered_steers(work, since) == ['Retained correction']
    assert store.claim_unanswered_steers(work, since) == ['Retained correction']
    assert store.steer_delivered(source)
    assert store.unanswered_steers(work, since) == []


@pytest.mark.parametrize('running', [True, False])
def test_x4_budget_without_ledger_uses_work_status_for_steers(env, running):
    """The ledger-less fallback still checks the canonical Work status."""
    store, _ = env
    work = store.enqueue('fixture', 'no-ledger-steer')
    _status(store, work, 'running')
    source = store.enqueue('Status-bound correction', 'status-steer')
    assert store.add_steer(work, source, 'Status-bound correction')
    if not running:
        _status(store, work, 'interrupted')
    result = _bridge_call(store, work, WorkBudget())
    assert store.steer_delivered(source) is running
    assert ('Status-bound correction' in json.dumps(result)) is running
    assert all('bound_epoch' not in e['trace'] for e in store.task_events(work) if e['status'] == 'failed')


def test_x4_paused_holder_is_not_fenced(env):
    """Negative e: the interrupted holder's paused row must retain its epoch."""
    store, service = env
    work = store.enqueue('paused holder', 'paused-holder')
    _status(store, work, 'running')
    budget = service.work_budget(work)
    budget.spend_attempt()
    budget.ledger.pause()
    before = _ledger_bytes(store, work)
    assert not json.loads(before)['active']
    store.recover()
    assert store.job(work)['status'] == 'interrupted'
    assert _ledger_bytes(store, work) == before
    assert budget.ledger.refusal(40) == 'superseded'


def test_x4_paused_root_offer_survives_recovery_of_running_retry(case):
    """Negative e: a paused request row still binds its outstanding Continue."""
    c = case(budget_cases.BudgetContinueTests)
    service, store, root, run, _ = c.stopped()
    assert service.offer_budget_continue(run)
    offer = service.budget_continue_offer(root)
    before = _ledger_bytes(store, root)
    child = store.enqueue('retry', 'running-retry')
    store.link_work_relation(child, root, 'retry')
    _status(store, child, 'running')
    restarted = _restart(store)
    assert store.job(child)['status'] == 'interrupted'
    assert _ledger_bytes(store, root) == before
    assert service.budget_continue_current(store.job(root), offer)
    assert c.press(restarted, root)['resumed']
    assert store.job(root)['status'] == 'queued'


@pytest.mark.parametrize('holder', ['root', 'retry'])
def test_x4_two_running_works_on_one_root_advance_epoch_once(env, holder):
    """Negative f: one shared request row, one fence for its active holder."""
    store, service = env
    root = store.enqueue('root', 'shared-root')
    service.work_budget(root)
    child = store.enqueue('retry', 'shared-retry')
    store.link_work_relation(child, root, 'retry')
    if holder == 'retry':
        _status(store, root, 'partial')
        service.work_budget(child)
    for work in (root, child):
        _status(store, work, 'running')
    before = store.config('work_budget:' + root)
    assert before['active_work_id'] == (root if holder == 'root' else child)
    store.recover()
    assert all(store.job(work)['status'] == 'interrupted' for work in (root, child))
    assert store.config('work_budget:' + root) == {**before, 'epoch': before['epoch'] + 1}
    assert _ledger_bytes(store, child) is None


def test_x4_legacy_ledger_without_epoch_or_holder_is_fenced(env):
    """Negative g: legacy defaults do not replenish attempts or the deadline."""
    store, _ = env
    work = store.enqueue('legacy', 'legacy-fence')
    _status(store, work, 'running')
    before = {'attempts': 7, 'turns': 2, 'nudges': 1, 'presentation': 1,
              'deadline': time.time() + 300, 'active': True}
    store.put('work_budget:' + work, before)
    store.recover()
    # #1760: the counter a legacy row lacks is written back at 0; nothing it recorded is replenished.
    assert store.config('work_budget:' + work) == {**before, 'host_judgments': 0, 'epoch': 1}


@pytest.mark.parametrize('damage', ['not-json', 'list', 'boolean-epoch', 'negative-epoch'])
def test_x9_malformed_ledger_still_recovers_reply_and_counts(case, damage):
    """Negative g: malformed budgets skip fencing, not recovery or pending replies."""
    c, work = _telegram(case, 'running', 'none')
    c.service.work_budget(work)
    before = c.store.config('work_budget:' + work)
    raw = {'not-json': '{broken', 'list': '[]',
           'boolean-epoch': json.dumps({**before, 'epoch': True}),
           'negative-epoch': json.dumps({**before, 'epoch': -1})}[damage]
    with c.store.db() as db:
        db.execute('UPDATE config SET value=? WHERE key=?', (raw, 'work_budget:' + work))
    # Exercise the other recovery counters in the same transaction.
    sending = c.store.enqueue('sending reply', 'sending-reply')
    _status(c.store, sending, 'succeeded', 'sending')
    note = c.store.queue_notification(sending, 42, 'g', 'completed')
    c.store.update_notification(note['id'], 'sending')
    assert c.service.recover_interrupted_work() == [work]
    assert c.store.job(work)['status'] == 'interrupted'
    assert c.store.job(work)['delivery'] == 'pending'
    assert _ledger_bytes(c.store, work) == raw
    assert c.store.job(sending)['delivery'] == 'unknown'
    assert c.store.notification(note['id'])['state'] == 'unknown'
    assert c.store.last_recovery() == {'interrupted_jobs': 1, 'uncertain_deliveries': 1,
                                      'uncertain_notifications': 1}
    assert WorkLedger(c.store, work).refusal(40) == 'unavailable'


def test_x5_cancelled_work_survives_restart(case):
    """X5 cancellation prevents approval-driven dispatch after restart."""
    c = _payment(case)
    _status(c.store, c.job['id'], 'cancelled')
    service = _restart(c.store)
    request = service._browser_request(c.job['id'])
    result = service.browser_step_decision({'work_id': c.job['id'], 'decision': 'approve',
                                           'digest': request['offer_digest']})
    assert not result['resumed']
    assert service.store.job(c.job['id'])['status'] == 'cancelled'
    assert not service.run_one()


def test_x5_stop_survives_restart_and_refuses_first_spend(env):
    """X5 durable stop is honored by the resumed host budget before spending."""
    store, service = env
    work = store.enqueue('fixture', 'stopped')
    _status(store, work, 'running')
    budget = service.work_budget(work)
    store.put(WORK_STOP_KEY, [work])
    before = store.config(budget.ledger.key)['attempts']
    restarted = _restart(store)
    resumed = restarted.work_budget(work)
    assert resumed.interrupted() == 'stopped'
    with pytest.raises(ToolError) as caught:
        resumed.spend_attempt()
    assert caught.value.code == 'stopped'
    assert restarted.store.config(budget.ledger.key)['attempts'] == before


def test_x5_forgotten_request_cancels_at_claim(env):
    """X5 a forgotten queued request is cancelled at the real claim boundary."""
    store, service = env
    work = store.enqueue('fixture', 'forgotten')
    # A previously attempted request has a transcript row; fresh queued Works
    # do not acquire one until their first claim.
    assert service._claim_queued_work()['id'] == work
    restarted = _restart(store)
    _status(store, work, 'queued')
    with store.db() as db:
        source = db.execute("SELECT id FROM messages WHERE job_id=? AND role='user'", (work,)).fetchone()
        db.execute('INSERT INTO forgotten_messages(message_id,receipt_id,created) VALUES (?,?,?)',
                   (source['id'], 'fixture-forget', time.time()))
    restarted = _restart(store)
    restarted._claim_queued_work()
    assert restarted.store.job(work)['status'] == 'cancelled'
    assert restarted.store.job(work)['error'] == 'forgotten'


def test_x6_restart_preserves_budget_and_continuation_count(case):
    """X6 restart preserves durable continuation limits and budget counters."""
    c = case(budget_cases.BudgetContinueTests)
    service, store, work, run, old = c.stopped()
    assert service.offer_budget_continue(run)
    assert c.press(service, work)['resumed']
    fresh = service.work_budget(work)
    fresh.spend_attempt()
    fresh.ledger.pause()
    _status(store, work, 'partial')
    for index in range(7):
        _event(store, work, 'action_continuation', 'queued', resumed=True, offer_digest=str(index))
    before = store.config('work_budget:' + work)
    restarted = _restart(store)
    assert 'limit' in restarted.continuation_reasons(work, 'resume')
    assert restarted.store.config('work_budget:' + work) == before
    assert old.ledger.refusal(200) == 'superseded'
    assert not restarted.offer_budget_continue(run)


def test_x6_active_crash_ledger_is_not_renewed(env):
    """X6 an active ledger left by restart does not gain a prerequisite allowance."""
    store, service = env
    work = store.enqueue('fixture', 'active-budget')
    _status(store, work, 'running')
    budget = service.work_budget(work)
    budget.spend_attempt()
    before = store.config(budget.ledger.key)
    restarted = _restart(store)
    with restarted.store.db() as db:
        assert not renew_for_owner_prerequisite(db, work)
    assert restarted.store.config(budget.ledger.key) == {**before, 'epoch': before['epoch'] + 1}


@pytest.mark.parametrize('terminal', [
    pytest.param('finish', marks=pytest.mark.xfail(
        strict=True, raises=AssertionError, reason='#826 X7: success writes do not compare the current Work status')),
    'fail',
])
@pytest.mark.parametrize('protected', ['interrupted', 'cancelled'])
def test_x7_late_terminal_writer_preserves_protected_status(env, terminal, protected):
    """X7 a late terminal writer must not overwrite interrupted or cancelled status."""
    store, service = env
    work = store.enqueue('fixture', 'late')
    _status(store, work, 'running')
    run = WorkRun(store.job(work), time.time())
    run.response = 'late worker response'
    _restart(store)
    assert store.job(work)['status'] == 'interrupted'
    if protected == 'cancelled':
        _status(store, work, 'cancelled')
    if terminal == 'finish':
        service._finish_work(run)
    else:
        service._fail_work(run, RuntimeError('late worker failure'))
    assert store.job(work)['status'] == protected


def test_x8_trusted_local_unaccounted_actions_block_retry(env):
    """X8 trusted-local CLI actions remain unaccounted after restart."""
    store, service = env
    work = store.enqueue('fixture', 'unmediated')
    _status(store, work, 'failed')
    service.record_work_sources(work, {ENGINE_UNMEDIATED})
    restarted = _restart(store)
    assert not restarted.safe_retry(restarted.store.job(work))[0]
    # Source labels are a separate safe_retry gate, not a continuation reason.
    assert restarted.continuation_reasons(work, 'resume') == ()
    assert restarted.continuation_reasons(work, 'retry') == ()
    assert not restarted.run_one()
    assert restarted.store.job(work)['status'] == 'failed'


def _recovery_commit_gap(case):
    """X9 stop after the single recovery commit, before reply delivery."""
    c, work = _telegram(case, 'running', 'none')
    c.store.recover(surface.channel_prefix for surface in c.service.surfaces if surface.channel_prefix)
    stranded = c.store.job(work)['delivery']
    service = _restart(c.store, c.service)
    service.deliver_one()
    service.deliver_one()
    sent = [call for call in c.calls if call[0].endswith('/sendMessage')]
    return service, work, sent, stranded


def test_x9_recovery_commit_gap_still_delivers_one_interrupted_reply(case):
    """X9 restarting recovery must queue the interrupted Telegram reply once."""
    service, work, sent, stranded = _recovery_commit_gap(case)
    assert stranded == 'pending'
    assert service.store.job(work)['status'] == 'interrupted'
    assert service.store.job(work)['delivery'] == 'sent'
    assert len(sent) == 1


@pytest.mark.parametrize('stop_at', ['fence', 'before_commit', 'sqlite'])
def test_x9_recovery_stop_rolls_back_status_fence_and_pending_reply(case, stop_at):
    """6: stopping after the status UPDATE commits neither half of recovery."""
    c, work = _telegram(case, 'running', 'none')
    budget = c.service.work_budget(work)
    before = _ledger_bytes(c.store, work)
    original = WorkLedger.fence_restart
    error = sqlite3.OperationalError if stop_at == 'sqlite' else RuntimeError
    def stop_in_fence(db, jobs):
        assert db.execute('SELECT status FROM jobs WHERE id=?', (work,)).fetchone()[0] == 'interrupted'
        original(db, jobs)
        raise error('stop inside recovery')
    def stop_before_commit(key, value, *, db=None):
        assert key == 'last_recovery'
        assert db.execute('SELECT status FROM jobs WHERE id=?', (work,)).fetchone()[0] == 'interrupted'
        row = db.execute('SELECT value FROM config WHERE key=?', (budget.ledger.key,)).fetchone()[0]
        assert json.loads(row)['epoch'] == json.loads(before)['epoch'] + 1
        assert db.execute('SELECT delivery FROM jobs WHERE id=?', (work,)).fetchone()[0] == 'pending'
        raise error('stop inside recovery')
    patch = (mock.patch.object(WorkLedger, 'fence_restart', side_effect=stop_in_fence)
             if stop_at in ('fence', 'sqlite') else
             mock.patch.object(c.store, 'put', side_effect=stop_before_commit))
    with patch, pytest.raises(error, match='stop inside recovery'):
        c.service.recover_interrupted_work()
    assert c.store.job(work)['status'] == 'running'
    assert c.store.job(work)['delivery'] == 'none'
    assert _ledger_bytes(c.store, work) == before
    service = _restart(c.store, c.service)
    assert service.store.job(work)['status'] == 'interrupted'
    assert service.store.job(work)['delivery'] == 'pending'
    assert service.store.config(budget.ledger.key)['epoch'] == json.loads(before)['epoch'] + 1
    service.deliver_one()
    service = _restart(service.store, service)
    service.deliver_one()
    assert service.store.job(work)['delivery'] == 'sent'
    assert len([call for call in c.calls if call[0].endswith('/sendMessage')]) == 1


def test_x11_finish_before_pause_leaves_active_ledger_without_continue(env):
    """X11 crash after _finish_work but before finally pauses the ledger.

    Characterization only: no recovery/renewal policy for this gap is specified.
    Use a partial budget-boundary result with observed progress so lack of a
    Continue offer is attributable to the active ledger, not a successful Work.
    """
    store, service = env
    work = store.enqueue('fixture', 'finish-before-pause')
    _status(store, work, 'running')
    run = WorkRun(store.job(work), time.time())
    run.work_budget = service.work_budget(work)
    run.work_budget.spend_attempt()
    run.outcome = 'partial'
    run.response = 'Read some material; comparison remains unfinished.'
    _event(store, work, 'list_notes', 'succeeded', evidence={'count': 1})
    _event(store, work, 'list_notes', 'failed', code='attempt_budget', ran=False, effect='none')
    service._finish_work(run)
    assert store.job(work)['status'] == 'partial'
    before = store.config(run.work_budget.ledger.key)
    assert before['active']
    restarted = _restart(store)
    assert restarted.store.job(work)['status'] == 'partial'
    with restarted.store.db() as db:
        assert not renew_for_owner_prerequisite(db, work)
    assert not restarted.offer_budget_continue(run)
    assert restarted.budget_continue_offer(work).get('state') != 'offered'
    assert restarted.store.config(run.work_budget.ledger.key) == before
    # Positive control: with the ordinary finalizer's pause, this same result
    # is eligible, ruling out unrelated offer prerequisites as the cause.
    run.work_budget.ledger.pause()
    assert restarted.offer_budget_continue(run)


@pytest.mark.parametrize('damage', ['huge-deadline', 'deep-json'])
def test_x9_unreadable_numeric_or_nested_ledger_does_not_abort_recovery(case, damage):
    c, work = _telegram(case, 'running', 'none')
    budget = c.service.work_budget(work)
    row = c.store.config(budget.ledger.key)
    raw = (json.dumps({**row, 'deadline': 10 ** 400}) if damage == 'huge-deadline'
           else '[' * 10000 + '0' + ']' * 10000)
    with c.store.db() as db:
        db.execute('UPDATE config SET value=? WHERE key=?', (raw, budget.ledger.key))
    assert c.service.recover_interrupted_work() == [work]
    assert c.store.job(work)['delivery'] == 'pending'
    assert c.store.job(work)['status'] == 'interrupted'
    assert _ledger_bytes(c.store, work) == raw
    assert budget.ledger.refusal(40) == 'unavailable'
    assert WorkLedger(c.store, work).refusal(40) == 'unavailable'


def test_x4_recovery_between_bridge_gate_and_claim_cannot_take_steer(env):
    from personal_agent import mcp_bridge

    store, service = env
    work = store.enqueue('fixture', 'claim-race')
    _status(store, work, 'running')
    budget = service.work_budget(work)
    source = store.enqueue('Keep this correction', 'claim-race-steer')
    assert store.add_steer(work, source, 'Keep this correction')
    original = mcp_bridge._with_steer
    def recover_before_claim(*args, **kwargs):
        store.recover()
        _status(store, work, 'running')
        service.work_budget(work)
        return original(*args, **kwargs)
    with mock.patch.object(mcp_bridge, '_with_steer', side_effect=recover_before_claim):
        result = _bridge_call(store, work, budget)
    assert not result.get('isError')  # the tool finished before recovery
    assert not store.steer_delivered(source)
    assert 'Keep this correction' not in json.dumps(result)


def test_x9_failure_at_last_write_rolls_back_every_recovery_write(case):
    c, work = _telegram(case, 'running', 'none')
    budget = c.service.work_budget(work)
    before = _ledger_bytes(c.store, work)
    sending = c.store.enqueue('sending', 'late-rollback-sending')
    _status(c.store, sending, 'succeeded', 'sending')
    note = c.store.queue_notification(sending, 42, 'g', 'completed')
    c.store.update_notification(note['id'], 'sending')
    c.store.put('last_recovery', {'prior': True})
    original = c.store.put
    def fail_after_put(key, value, *, db=None):
        original(key, value, db=db)
        if key == 'last_recovery':
            assert db.in_transaction
            assert db.execute('SELECT delivery FROM jobs WHERE id=?', (work,)).fetchone()[0] == 'pending'
            # A separate reader still sees the pre-recovery state, including
            # helper writes. A BaseException must roll back the entire unit.
            assert c.store.job(work)['status'] == 'running'
            assert c.store.job(sending)['delivery'] == 'sending'
            assert c.store.notification(note['id'])['state'] == 'sending'
            assert _ledger_bytes(c.store, work) == before
            raise KeyboardInterrupt('last recovery write')
    with mock.patch.object(c.store, 'put', side_effect=fail_after_put), pytest.raises(KeyboardInterrupt):
        c.service.recover_interrupted_work()
    assert c.store.job(work)['status'] == 'running'
    assert c.store.job(work)['delivery'] == 'none'
    assert c.store.job(sending)['delivery'] == 'sending'
    assert c.store.notification(note['id'])['state'] == 'sending'
    assert _ledger_bytes(c.store, work) == before
    assert c.store.config('last_recovery') == {'prior': True}


def test_x4_fenced_root_migrates_legacy_retry_without_epoch_reuse(env):
    store, service = env
    root = store.enqueue('root', 'legacy-root')
    _status(store, root, 'running')
    old = service.work_budget(root).ledger
    assert old.spend(40)
    child = store.enqueue('retry', 'legacy-child')
    store.link_work_relation(child, root, 'retry')
    legacy = {**store.config(old.key), 'epoch': 30, 'attempts': 3}
    store.put('work_budget:' + child, legacy)
    store.recover()
    _status(store, child, 'running')
    resumed = service.work_budget(child).ledger
    assert resumed.epoch > legacy['epoch']
    assert resumed.lapse() is None
    assert resumed.counts()['attempts'] == 4
    assert _ledger_bytes(store, child) is None
    old.pause()
    assert resumed.lapse() is None
    assert old.refusal(40) == 'superseded'
    assert resumed.refusal(40) is None


@pytest.mark.parametrize('code', ['stopped', 'deadline_exceeded', 'run_superseded', 'budget_unavailable'])
def test_x4_current_run_stop_row_survives_epoch_filter(env, code):
    store, service = env
    work = store.enqueue('fixture', 'filter-current')
    run = WorkRun(store.job(work), time.time())
    run.work_budget = service.work_budget(work)
    epoch = run.work_budget.ledger.epoch
    current = {'status': 'failed', 'detail': json.dumps({'code': code, 'bound_epoch': epoch})}
    stale = {'status': 'failed', 'detail': json.dumps({'code': 'run_superseded', 'bound_epoch': epoch + 1})}
    assert service._attempt_stop_codes(service._without_stale_bridge_refusals([current, stale], run)) == [code]


def test_x4_restart_between_failure_encoding_and_insert_keeps_continue(env):
    from personal_agent import mcp_bridge

    store, service = env
    work = store.enqueue('fixture', 'late-failure-record')
    _status(store, work, 'running')
    old = service.work_budget(work)
    encode = json.dumps
    resumed = []
    fired = False
    def restart_before_insert(value, *args, **kwargs):
        nonlocal fired
        if (not fired and isinstance(value, dict) and value.get('scope') == 'subscription-mcp-bridge'
                and value.get('code') == 'stopped'):
            fired = True
            # The epoch payload has already been evaluated, but INSERT and
            # its timestamp happen after the next host claims this same Work.
            store.recover()
            _status(store, work, 'running')
            run = WorkRun(store.job(work), time.time())
            run.work_budget = service.work_budget(work)
            resumed.append(run)
        return encode(value, *args, **kwargs)
    with mock.patch.object(mcp_bridge.AgentOSMcpTools, 'call',
                           side_effect=ToolError('Stopped', 'stopped', ran=False)), \
            mock.patch.object(mcp_bridge.json, 'dumps', side_effect=restart_before_insert):
        result = _bridge_call(store, work, old)
    assert result['structuredContent']['code'] == 'stopped'
    [run] = resumed
    failed = [e for e in store.task_events(work) if e['status'] == 'failed']
    assert failed[0]['created'] >= run.claimed_at
    run.work_budget.spend_attempt()
    _event(store, work, 'list_notes', 'succeeded', evidence={'count': 1})
    _event(store, work, 'list_notes', 'failed', code='attempt_budget', ran=False, effect='none')
    run.work_budget.ledger.pause()
    run.outcome = 'partial'
    _status(store, work, 'partial')
    assert service.offer_budget_continue(run)
    assert failed[0]['trace']['bound_epoch'] == old.ledger.epoch
