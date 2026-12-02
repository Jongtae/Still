"""#1463: a cut-off code run's own call record follows the outcome of the claims it names.

A code run that sent a change and was then cut off is recorded twice: its dispatch claim (unknown until
reconciled, #1446) and the Work's record of the call itself (``effect: unknown``).  The call record has no
``dispatch_event``; it names its changes by keyed identity (``effect_digests``).  Once the claim is
reconciled, the call record must not keep every later change of the Work held as an unscoped unknown.

Real receipt broker, code runner, reconciliation and effect fence, with the #1446 fixtures (fake sandbox,
fixture transport, fixture judgment).  No live call is made.
"""
import json

from personal_agent.agent_runtime import external_effect_events
from personal_agent.code_run import evidence

from test_code_run_reconcile_1446 import CANCEL, PLACE, broker, reconcile, run  # noqa: F401 - fixture
from test_effect_continuation_1000 import setup  # noqa: F401 - fixture


def record_call(case, output, call_id='call-1'):
    """The Work's own record of one code_run call, as the tool bridge writes it after the call returns."""
    store, _, job, _ = case
    detail = {'scope': 'subscription-mcp-bridge', 'call_id': call_id, 'host_action': 'code_run'}
    with store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job['id'], 'code_run', 'running', json.dumps({**detail, 'step': {'action': 'code_run'}}), 1.0))
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job['id'], 'code_run', 'succeeded', json.dumps({**detail, 'evidence': evidence(output)}), 2.0))


def cut_off_order(case):
    store, _, job, _ = case
    allowed, output = run(case, [PLACE], result={'timedOut': True, 'exit': None})
    assert allowed == [True] and output['effect'] == 'unknown' and output['effect_digests']
    record_call(case, output)
    [], [(receipt, _)] = external_effect_events(store, job['id'])
    return receipt


def test_a_reconciled_order_can_be_cancelled_although_its_call_was_recorded_unknown(broker):
    receipt = cut_off_order(broker)
    output, _ = reconcile(broker, receipt, 'applied')
    assert output['reconciled_receipt'] == receipt
    allowed, output = run(broker, [CANCEL])
    assert allowed == [True] and len(output['effects']) == 1
    # The reconciled order itself is still never sent again.
    assert run(broker, [PLACE])[0] == [False]


def test_an_unreconciled_order_still_holds_a_cancel(broker):
    cut_off_order(broker)
    allowed, output = run(broker, [CANCEL])
    assert allowed == [False] and output['refused_effects'][0]['path'] == '/order-cancel'


def test_a_call_record_naming_a_change_without_its_claim_still_holds(broker):
    store, _, job, _ = broker
    receipt = cut_off_order(broker)
    reconcile(broker, receipt, 'applied')
    # Another cut-off call whose record names one more change than it has keyed identities for:
    # Still cannot tell which claim carries it, so it stays an unknown that holds every change.
    record_call(broker, {'effects': [{'method': 'POST', 'host': 'x', 'path': '/a'}, {'method': 'POST', 'host': 'x', 'path': '/b'}],
                         'effect_digests': [external_effect_events(store, job['id'])[0][0][1]['input_digest']],
                         'effect': 'unknown'}, call_id='call-2')
    assert run(broker, [CANCEL])[0] == [False]
