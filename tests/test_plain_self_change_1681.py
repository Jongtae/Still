"""#1681: a run's self-change receipt reads as one plain sentence the owner can act on.

#984's guarantee is kept (every self-made change is told and undoable); the receipt names no check
digest, host or secret-set name and no full before-schedule, the outside-content marker appears only
as the undo line of the change it qualifies (C17 case 3), and the receipt follows its run's own report.
"""
import json

from personal_agent import preparations as prep
from personal_agent.messages import LANGUAGES, msg
from test_condition_checks_972 import case  # noqa: F401 - fixture

DIGEST = '0123456789abcdef0123'
HOSTS = ['quotes.example.org', 'orders.example.org']
SECRET_SET = 'broker-keys-set'


def spec(every, code='print(1)'):
    return json.dumps({'every_seconds': every, 'digest': DIGEST, 'libraries': {},
                       'arguments': {'code': code, 'hosts': HOSTS, 'secrets': [SECRET_SET], 'timeout_seconds': 90}})


def event(before, after, *, outside=False, target='preparations.check', reason='The price moves fast near the open.'):
    return {'preparation_id': 'missing-row', 'target': target, 'before': before, 'after': after,
            'reason': reason, 'outside_content': outside, 'snapshot': {'title_text': 'Morning price watch'}}


def text(c, receipt, lang='ko'):
    c.store.put('telegram', {**c.store.config('telegram', {}), 'owner_language': lang})
    return c.service.preparations_service.self_change_text(receipt)


def test_a_check_change_reads_as_cadence_and_reason_without_machinery(case):
    c = case
    for receipt, expected in (
            (event({'check_spec': None, 'every_seconds': 300}, {'check_spec': spec(60), 'every_seconds': 60}),
             lambda lang: msg('preparations.self_change_check_started', lang,
                              interval=prep._seconds_text(60, lang))),
            (event({'check_spec': spec(120)}, {'check_spec': spec(60, code='print(2)')}),
             lambda lang: msg('preparations.self_change_check_both', lang, before=prep._seconds_text(120, lang),
                              after=prep._seconds_text(60, lang))),
            (event({'check_spec': spec(60)}, {'check_spec': spec(60, code='print(2)')}),
             lambda lang: 'The price moves fast near the open.\n')):   # #2274: the run's sentence leads
        for lang in LANGUAGES:
            told = text(c, receipt, lang)
            assert expected(lang) in told, told
            assert 'The price moves fast near the open.' in told and 'Morning price watch' in told
            assert not any(value in told for value in (DIGEST[:12], *HOSTS, SECRET_SET, 'print(')), told
            # The undo stays offered, in the owner's words, with the button's own label.
            assert msg('button.undo', lang) in told
            # What changed, then the undo; the reservation is named once.
            assert len(told.split('\n')) <= 3 and told.count('Morning price watch') == 1, told


def test_a_change_of_the_checks_method_leads_with_what_is_different(case):
    """#2274: "changed how it checks" is true of every such change, so it is said only when the run gave no reason."""
    c = case
    receipt = event({'check_spec': spec(60)}, {'check_spec': spec(60, code='print(2)')})
    for lang in LANGUAGES:
        machinery = msg('preparations.self_change_check', lang)
        told = text(c, receipt, lang)
        assert told.startswith('The price moves fast near the open.\n') and machinery not in told, told
        assert machinery in text(c, {**receipt, 'reason': ''}, lang), 'never silent about what changed'
        # A fact Still observed itself stays first: the run's sentence never stands in for it.
        cancelled = text(c, event({}, {'state': prep.STATE_CANCELLED}, target='preparations.cancel'), lang)
        assert cancelled.index(msg('preparations.self_change_cancel', lang)) < cancelled.index('The price moves')


def test_a_narrowed_schedule_names_only_what_now_happens(case):
    c = case
    receipt = event({'max_runs': 10}, {'max_runs': 3}, target='preparations.edit')
    receipt['snapshot'].update(kind='prepare', due_at=1_800_000_000, timezone='UTC', recurrence=None,
                               every_seconds=None, until_at=None, window_terms=None, rule_start=None,
                               run_count=0, state=prep.STATE_SCHEDULED, delivery_mode=None, channel='web')
    told = text(c, receipt)
    assert msg('preparations.self_change_edit_now', 'ko', schedule='').strip() in told
    for key in ('preparations.proposal_brief',):
        assert msg(key, 'ko', goal='').strip() not in told, 'no full before-schedule or brief'


def test_the_outside_marker_appears_only_as_the_changes_own_undo_line(case):
    c = case
    receipt = event({'check_spec': spec(120)}, {'check_spec': spec(60)})
    outside_head = msg('preparations.self_change_outside', 'ko').split('{')[0]
    plain_head = msg('preparations.self_change_undo_hint', 'ko').split('{')[0]
    marked = text(c, {**receipt, 'outside_content': True})
    unmarked = text(c, receipt)
    assert outside_head in marked and plain_head not in marked
    assert outside_head not in unmarked and plain_head in unmarked
    # Each says what to look at and how to undo, on the same line as the change's receipt.
    for told in (marked, unmarked):
        assert told.split('\n')[-1].count(msg('button.undo', 'ko')) == 1


def test_a_self_change_receipt_follows_its_runs_own_queued_report(case):
    c = case
    store = c.store
    receipt_kind = prep.SELF_CHANGE_NOTICE_PREFIX + 'fp'
    store.telegram.queue_notification(c.owner, 1, 'gen', receipt_kind, 'fp', created=10.0)
    store.telegram.queue_notification(c.owner, 1, 'gen', prep.NOTIFY_KIND, 'digest', created=20.0)
    assert store.next_notification()['kind'] == prep.NOTIFY_KIND
    with store.db() as db:
        db.execute("UPDATE telegram_notifications SET state='sent' WHERE kind=?", (prep.NOTIFY_KIND,))
    # Nothing is held back: with no report left to go first, the receipt goes at once.
    assert store.next_notification()['kind'] == receipt_kind
