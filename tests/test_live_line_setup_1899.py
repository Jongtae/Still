"""Owner-reviewed setup for a capped line with no balance measurement."""
from decimal import Decimal

from personal_agent import line_ledger as ll, owner_roots
from personal_agent.messages import msg
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import cap_messages, delegate, gate
from test_owner_root_delegation_1704 import run_of, still_row


def test_owner_value_answers_current_notice_and_opens_only_that_day(case):
    line = open_line(case, 'Account')
    root = delegate(case, line, day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    assert gate(case, job) is None
    ledger = case.service.preparations_service.ledger_service
    window = ll.cut_at_or_before(case.clock[0], ledger.cut(line))
    reference = f'{root}-{window:.0f}'
    assert msg('owner_roots.baseline_question', reference=reference) in cap_messages(case)[0]

    words = f'Account value {reference} is 1250.50'
    assert ledger.owner_baseline_reply({**job, 'message': words}) is None
    untrusted = case.store.enqueue(words, 'non-owner-web', owner_typed=True)
    assert ledger.owner_baseline_reply(case.store.job(untrusted)) is None
    assert gate(case, job, argument='buy 2') is None

    reply = owner(case, words, 'baseline')
    assert ledger.owner_baseline_reply(reply) == msg('owner_roots.baseline_saved', value='1250.50')
    assert ledger.owner_baseline_reply(reply) == msg('owner_roots.baseline_unavailable')
    with case.store.db() as db:
        root_row = owner_roots.get(db, root)
        losses, _ = case.service.payment_authority._cap_measurements(root_row, db)
        assert owner_roots.share_amount(root_row, losses, 'day') == Decimal('25.01')
        assert losses['owner']['cumulative']['unknown']
    assert gate(case, job, argument='buy 3')

    case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    assert gate(case, job, argument='buy 4') is None
    assert ledger.owner_baseline_reply(reply) == msg('owner_roots.baseline_unavailable')


def test_loss_unknown_holds_exact_order_until_owner_approves(case):
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import POST, run_work
    from test_condition_checks_972 import HOST, SECRET

    line = open_line(case, 'Account')
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN']})
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    request = dict(POST, bodyText='{"quantity":2}')
    sent = []
    assert not run_work(case, job, sent, request=request)['allow']
    assert not sent

    offer = case.service._browser_request(job['id'])
    assert msg('owner_roots.exact_unknown_order') in offer['label']
    assert '/orders' in offer['label'] and '"quantity":2' in offer['label']
    assert not case.service._decide_browser_step(job['id'], True, 'different')['approved']
    assert not run_work(case, job, sent, request=request)['allow']
    assert not sent

    assert case.service._decide_browser_step(job['id'], True, offer['offer_digest'])['approved']
    assert not run_work(case, job, sent, request=dict(request, bodyText='{"quantity":3}'))['allow']
    assert not sent
    assert run_work(case, job, sent, request=request)['allow']
    assert sent == [request]
    assert not run_work(case, job, sent, request=request)['allow']
    assert sent == [request]
