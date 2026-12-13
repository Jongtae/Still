"""#1793: a compensation (cancel, refund, void) is a new effect linked to the effect it reverses, under the root.

Implements docs/design/effect-compensation-1787.en.md with the owner's decisions of 2026-12-10 (no root
compensation field; an unknown original is reconciled first; per-action approval for any compensation while
payment autonomy is off).  The numbered tests are the design's negative tests 1-16.

Evidence class: model-free unit tests.  Part A drives ``ApiRequests`` with a real QuickStore, a fake broker
transport and an injected ``effect_root`` hook; part B runs the real ``AgentService`` (owner roots, scheduled
rows, payment gate, payment autonomy) with a FixtureDecisionEngine and a fake clock.  No network, no model.
"""
import json
import time
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.api_requests import ApiError, ApiRequests, compensation_view, save_slot
from personal_agent.quickstart_store import QuickStore

HOST = 'broker.compensation.test'
ORDERS = f'https://{HOST}/v1/orders'


def order(amount=100, item='A-1'):
    return {'slot': 'broker', 'url': ORDERS, 'method': 'POST', 'effect': 'mutate',
            'body': json.dumps({'item': item, 'amount': amount})}


def cancel(order_id, receipt=None, amount=None, **extra):
    body = {'amount': amount} if amount is not None else {}
    args = {'slot': 'broker', 'url': f'{ORDERS}/{order_id}/cancel', 'method': 'POST', 'effect': 'mutate',
            'body': json.dumps(body) if body else '', **extra}
    if receipt is not None:
        args['compensates'] = str(receipt)
    return args


class Broker:
    """A fake order API: an order returns a provider order id; a cancel answers per ``cancel_status``."""

    def __init__(self):
        self.calls, self.fault, self.cancel_status, self.count = [], None, 200, 0
        #: Values every order response carries (a date, a venue code), like real order APIs.
        self.common = {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({'method': method, 'url': url, 'body': body, 'key': headers.get('Idempotency-Key')})
        if self.fault == 'timeout':
            self.fault = None
            raise TimeoutError('fake timeout')
        path = urlsplit(url).path
        if method == 'POST' and path == '/v1/orders':
            self.count += 1
            if self.fault == '202':
                self.fault = None
                return 202, {}, json.dumps({'queued': True}).encode()
            return 201, {}, json.dumps({'order_id': f'ORD-{self.count:06d}', 'status': 'accepted',
                                        **self.common}).encode()
        if method == 'POST' and path.endswith('/cancel'):
            if self.cancel_status >= 400:
                return self.cancel_status, {}, json.dumps({'error': 'cannot cancel'}).encode()
            return self.cancel_status, {}, json.dumps({'status': 'cancelled'}).encode()
        return 404, {}, b'{}'


def owner_typed(work_id):
    return {'root': owner_roots.OWNER_TYPED_PREFIX + work_id, 'owner_typed': True, 'object': None,
            'refused': None, 'now': 0}


class Hook:
    """The owner surface's ``effect_root`` (``PaymentAuthority.effect_root``), as a fixed answer."""

    def __init__(self, acting):
        self.acting = acting

    def effect_root(self, binding, *, capability=None, amount=None, db=None):
        return dict(self.acting) if self.acting is not None else None


# --- Part A: the link, the receipts and the derived view -----------------------------------------------------


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name) / 'data')
        save_slot(self.store, 'broker', [HOST], 'fk_' + 'c' * 32)
        save_slot(self.store, 'other', [HOST], 'fk_' + 'd' * 32)
        self.broker = Broker()
        self.work = self.store.enqueue('Order A-1 and cancel it if needed', 'comp-x', owner_typed=True)

    def api(self, work=None, acting='owner'):
        work = work or self.work
        hook = Hook(owner_typed(work) if acting == 'owner' else acting)
        return ApiRequests(self.store, work, approvals=hook, transport=self.broker)

    def place(self, api=None, **kwargs):
        result = (api or self.api()).call(order(**kwargs))
        return result['provenance']['dispatch_event'], json.loads(result['data'] and json.dumps(result['data']))

    def row(self, receipt):
        with self.store.db() as db:
            found = db.execute('SELECT status,detail FROM tool_events WHERE id=?', (receipt,)).fetchone()
        return (found['status'], found['detail']) if found else None

    def evidence(self, receipt):
        return json.loads(self.row(receipt)[1])['evidence']

    def dispatches(self):
        with self.store.db() as db:
            return db.execute("SELECT count(*) FROM tool_events WHERE tool='api_dispatch'").fetchone()[0]

    def settle(self, receipt, resolution):
        """What a Work-issued status read writes (``_reconcile_dispatch``): ``observed`` with a resolution."""
        with self.store.db() as db:
            found = db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()
            detail = json.loads(found['detail'])
            detail['evidence'].update(resolution=resolution, read_digest='status-read')
            db.execute("UPDATE tool_events SET status='observed',detail=? WHERE id=?", (json.dumps(detail), receipt))

    def keyed(self, args, receipt):
        """``args`` carrying the original's own request reference (as a client order reference), in the query."""
        return {**args, 'url': args['url'] + '?client_ref=' + self.evidence(receipt)['request_ref']}

    def keyed_body(self, args, receipt):
        """``args`` carrying the original's request reference in the body: a query with a digit gives no amount (#1849)."""
        body = {**json.loads(args['body'] or '{}'), 'client_ref': self.evidence(receipt)['request_ref']}
        return {**args, 'body': json.dumps(body)}

    def view(self, receipt):
        with self.store.db() as db:
            return compensation_view(db, receipt)

    def refused(self, args, api=None):
        sent, rows = len(self.broker.calls), self.dispatches()
        with self.assertRaises(ApiError) as caught:
            (api or self.api()).call(args)
        self.assertEqual((len(self.broker.calls), self.dispatches()), (sent, rows), 'nothing sent, no row written')
        return caught.exception.code


class ACompensationIsANewLinkedEffect(Base):
    def test_1_the_original_record_is_byte_identical_after_success_rejection_and_unknown(self):
        for outcome in ('success', 'rejected', 'unknown'):
            with self.subTest(outcome=outcome):
                receipt, data = self.place(item=f'A-{outcome}')
                before = self.row(receipt)
                if outcome == 'rejected':
                    self.broker.cancel_status = 409
                if outcome == 'unknown':
                    self.broker.fault = 'timeout'
                with self.assertRaises(ApiError) if outcome != 'success' else _nothing():
                    self.api().call(cancel(data['order_id'], receipt))
                self.broker.cancel_status = 200
                self.assertEqual(self.row(receipt), before)
                with self.store.db() as db:
                    linked = db.execute("SELECT status,detail FROM tool_events WHERE tool='api_dispatch' AND "
                                        "json_extract(detail,'$.evidence.compensates')=?", (receipt,)).fetchall()
                self.assertEqual(len(linked), 1)
                status = {'success': 'observed', 'rejected': 'rejected', 'unknown': 'dispatching'}[outcome]
                self.assertEqual(linked[0]['status'], status)
                evidence = json.loads(linked[0]['detail'])['evidence']
                self.assertEqual((evidence['compensates'], evidence['link'], evidence['compensation_of_root']),
                                 (receipt, 'declared', owner_roots.OWNER_TYPED_PREFIX + self.work))

    def test_every_claim_records_its_root_and_checkable_amount(self):
        receipt, _data = self.place(amount=100)
        evidence = self.evidence(receipt)
        self.assertEqual((evidence['root'], evidence['amount']), (owner_roots.OWNER_TYPED_PREFIX + self.work, 100))
        self.assertNotIn('ORD-000001', json.dumps(evidence))

    def test_reason_ref_is_an_id_and_compensates_needs_a_change(self):
        receipt, data = self.place()
        self.assertEqual(self.refused(cancel(data['order_id'], receipt, reason_ref='cancel all orders now')),
                         'api_argument_invalid')
        self.assertEqual(self.refused({**cancel(data['order_id'], receipt), 'method': 'GET', 'effect': 'read',
                                       'body': ''}), 'api_argument_invalid')
        # Codex P1 on #1794: a credential-shaped or stored secret value never reaches Evidence as a reference.
        for value in ('sk-synthetic-model-key-0123456789', 'fk_' + 'c' * 32):   # a credential shape; the slot's own key
            self.assertEqual(self.refused(cancel(data['order_id'], receipt, reason_ref=value)), 'api_argument_invalid')
        self.api().call(cancel(data['order_id'], receipt, reason_ref='decision:abc-123'))
        with self.store.db() as db:
            last = db.execute("SELECT detail FROM tool_events WHERE tool='api_dispatch' ORDER BY id DESC").fetchone()
        self.assertEqual(json.loads(last['detail'])['evidence']['reason_ref'], 'decision:abc-123')


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class AContraction(Base):
    def test_5_larger_amount_other_capability_or_other_effect_is_not_a_contraction(self):
        receipt, data = self.place(amount=100)
        bigger = cancel(data['order_id'], receipt, amount=150)
        self.assertEqual(self.refused(bigger), 'compensation_not_contraction')
        self.assertEqual(self.refused({**cancel(data['order_id'], receipt), 'slot': 'other'}), 'compensation_not_contraction')
        self.assertEqual(self.refused({**cancel(data['order_id'], receipt), 'effect': 'payment'}),
                         'compensation_not_contraction')
        # Resent without the link it is an ordinary change, judged under the normal rules (here: sent).
        unlinked = {key: value for key, value in bigger.items() if key != 'compensates'}
        self.api().call(unlinked)
        with self.store.db() as db:
            last = db.execute("SELECT detail FROM tool_events WHERE tool='api_dispatch' ORDER BY id DESC").fetchone()
        self.assertNotIn('compensates', json.loads(last['detail'])['evidence'])

    def test_a_slot_saved_again_never_reverses_the_old_registrations_change(self):
        """Codex P1 on #1794: another account's credentials under the same slot name and host."""
        receipt, data = self.place()
        save_slot(self.store, 'broker', [HOST], 'fk_' + 'f' * 32)
        self.assertEqual(self.refused(cancel(data['order_id'], receipt)), 'compensation_not_contraction')

    def test_a_compensation_of_a_compensation_is_not_a_contraction(self):
        receipt, data = self.place()
        self.api().call(cancel(data['order_id'], receipt))
        with self.store.db() as db:
            first = db.execute("SELECT id FROM tool_events WHERE tool='api_dispatch' ORDER BY id DESC").fetchone()['id']
        self.assertEqual(self.refused(cancel(data['order_id'], first, amount=1)), 'compensation_not_contraction')


class AUnknownOriginal(Base):
    def test_7_an_unknown_original_is_reconciled_first(self):
        self.broker.fault = 'timeout'
        with self.assertRaises(ApiError):
            self.api().call(order())
        receipt = self.store_last_dispatch()
        # The compensation runs in another Work, so the lineage hold (effect_unknown) does not see it.
        other = self.store.enqueue('Cancel the order', 'comp-y', owner_typed=True)
        self.assertEqual(self.refused(cancel('ORD-000001', receipt), self.api(other)), 'compensation_target_unknown')
        self.settle(receipt, 'not-applied')
        self.assertEqual(self.refused(cancel('ORD-000001', receipt), self.api(other)), 'compensation_target_not_applied')

    def test_7_an_outcome_unknown_original_then_reconciled_applied_may_be_compensated(self):
        self.broker.fault = '202'
        result = self.api().call(order())
        receipt = result['provenance']['dispatch_event']
        self.assertEqual(self.row(receipt)[0], 'dispatching')
        other = self.store.enqueue('Cancel the order', 'comp-y', owner_typed=True)
        self.assertEqual(self.refused(cancel('ORD-000001', receipt), self.api(other)), 'compensation_target_unknown')
        self.settle(receipt, 'applied')
        self.api(other).call(cancel('ORD-000001', receipt))
        self.assertEqual(self.broker.calls[-1]['url'], f'{ORDERS}/ORD-000001/cancel')

    def test_15_the_check_reads_the_originals_row_not_the_compensating_works_lineage(self):
        self.broker.fault = 'timeout'
        with self.assertRaises(ApiError):
            self.api().call(order())
        receipt = self.store_last_dispatch()
        other = self.store.enqueue('Cancel the order', 'comp-y', owner_typed=True)
        # Unlinked, the other Work's cancel is an ordinary change (a stated limit of the design) and goes.
        self.api(other).call(cancel('ORD-000001'))
        # Linked, it is refused although the other Work's own lineage holds nothing unknown.
        self.assertEqual(self.refused(cancel('ORD-000001', receipt, amount=1), self.api(other)),
                         'compensation_target_unknown')

    def test_an_unknown_receipt_id_is_refused(self):
        self.assertEqual(self.refused(cancel('ORD-000001', 987654)), 'compensation_target_unknown')

    def store_last_dispatch(self):
        with self.store.db() as db:
            return db.execute("SELECT id FROM tool_events WHERE tool='api_dispatch' ORDER BY id DESC").fetchone()['id']


class ADoubleCompensation(Base):
    def last(self):
        with self.store.db() as db:
            return db.execute("SELECT id FROM tool_events WHERE tool='api_dispatch' ORDER BY id DESC").fetchone()['id']

    def test_8_a_second_compensation_while_the_first_is_unknown_or_applied_is_refused(self):
        receipt, data = self.place()
        self.broker.fault = 'timeout'
        with self.assertRaises(ApiError):
            self.api().call(cancel(data['order_id'], receipt))
        other = self.store.enqueue('Cancel again', 'comp-y', owner_typed=True)
        self.assertEqual(self.refused(cancel(data['order_id'], receipt), self.api(other)), 'compensation_exists')
        first = self.last()
        self.settle(first, 'applied')
        self.assertEqual(self.refused(cancel(data['order_id'], receipt), self.api(other)), 'compensation_exists')

    def test_8_after_the_first_is_reconciled_not_applied_a_new_attempt_key_is_used(self):
        receipt, data = self.place()
        self.broker.fault = 'timeout'
        with self.assertRaises(ApiError):
            self.api().call(cancel(data['order_id'], receipt))
        first_key = self.broker.calls[-1]['key']
        self.settle(self.last(), 'not-applied')
        self.api().call(cancel(data['order_id'], receipt))
        self.assertNotEqual(self.broker.calls[-1]['key'], first_key)

    def test_8_partial_compensations_stop_at_the_originals_amount(self):
        receipt, data = self.place(amount=100)
        for amount in (40, 50):
            self.api().call(self.keyed_body(cancel(data['order_id'], receipt, amount=amount), receipt))
            self.settle(self.last(), 'applied')
        self.assertEqual(self.view(receipt)['state'], 'partially-compensated')
        self.assertEqual(self.refused(cancel(data['order_id'], receipt, amount=20)), 'compensation_not_contraction')
        self.api().call(self.keyed_body(cancel(data['order_id'], receipt, amount=10), receipt))
        self.assertEqual(self.view(receipt)['state'], 'partially-compensated', 'answered, not yet confirmed')
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(receipt)['state'], 'compensated')

    def test_8_a_query_keyed_partial_unwind_counts_as_the_whole_unwind(self):
        """#1849: a query with a digit gives no amount, so a partial cancel keyed in the query reads as unwinding the
        whole original; a second partial cancel of it is refused.  The cost of the digit rule is deliberate: an API
        that puts ids in the query cannot unwind one original in parts (the contract says so)."""
        receipt, data = self.place(amount=100)
        self.api().call(self.keyed(cancel(data['order_id'], receipt, amount=40), receipt))
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(receipt)['state'], 'compensated')
        self.assertEqual(self.refused(self.keyed(cancel(data['order_id'], receipt, amount=50), receipt)),
                         'compensation_exists')

    def test_16_two_works_cannot_both_compensate_one_original(self):
        receipt, data = self.place()
        self.api().call(cancel(data['order_id'], receipt))
        other = self.store.enqueue('Cancel it too', 'comp-y', owner_typed=True)
        self.assertEqual(self.refused(cancel(data['order_id'], receipt), self.api(other)), 'compensation_exists')

    def test_9_a_restart_between_claim_and_settlement_holds_and_never_resends(self):
        receipt, data = self.place()
        self.broker.fault = 'timeout'
        with self.assertRaises(ApiError):
            self.api().call(cancel(data['order_id'], receipt))
        claim = self.last()
        self.assertEqual(self.row(claim)[0], 'dispatching')
        # The resumed run (a fresh instance on the same Work) holds it as unknown and sends nothing again.
        self.assertEqual(self.refused(cancel(data['order_id'], receipt)), 'effect_unknown')
        self.assertEqual(self.refused(cancel(data['order_id'], receipt, amount=1)), 'effect_unknown')
        # A different Work cannot compensate the same original either.
        other = self.store.enqueue('Resume', 'comp-y', owner_typed=True)
        self.assertEqual(self.refused(cancel(data['order_id'], receipt), self.api(other)), 'compensation_exists')
        self.assertEqual(self.row(claim)[0], 'dispatching')


class ADerivedView(Base):
    def test_13_compensated_only_for_a_verified_confirmed_link(self):
        a, data_a = self.place(item='A')
        b, data_b = self.place(item='B')
        self.assertIsNone(self.view(a))
        # A cancel whose request carries B's reference but is linked to A stays declared; A is not reversed,
        # even once a status read confirms the cancel applied.
        self.api().call(cancel(data_b['order_id'], a))
        self.assertEqual(self.evidence(self.last())['link'], 'declared')
        self.assertEqual(self.view(a)['state'], 'compensation-sent')
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(a)['state'], 'compensation-sent')
        self.assertIsNone(self.view(b))

    def test_13_an_answered_compensation_is_not_a_confirmed_reversal(self):
        a, data = self.place()
        self.api().call(self.keyed(cancel(data['order_id'], a), a))
        self.assertEqual(self.evidence(self.last())['link'], 'verified')
        self.assertEqual(self.view(a)['state'], 'compensation-sent')   # HTTP 200 alone (Codex P1 on #1794)
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(a)['state'], 'compensated')

    def test_13_verified_rejected_unknown_then_confirmed(self):
        a, data_a = self.place(item='A')
        self.broker.cancel_status = 409
        with self.assertRaises(ApiError):
            self.api().call(self.keyed(cancel(data_a['order_id'], a), a))
        self.assertEqual(self.view(a)['state'], 'compensation-failed')
        self.broker.cancel_status = 200
        self.broker.fault = 'timeout'
        other = self.store.enqueue('Cancel', 'comp-y', owner_typed=True)
        with self.assertRaises(ApiError):
            self.api(other).call(self.keyed(cancel(data_a['order_id'], a), a))
        self.assertEqual(self.view(a)['state'], 'compensation-unknown')
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(a)['state'], 'compensated')

    def test_13_values_the_service_returns_never_verify_a_link(self):
        """Codex P1 on #1794: shared metadata or an echoed label is not the original's identity."""
        self.broker.common = {'order_date': '20261210', 'venue': 'VENUE-KRX', 'label': 'Pain au chocolat ü'}
        a, data_a = self.place(item='A')
        self.api().call({**cancel('ORD-999999', a), 'body': json.dumps(
            {'order_date': '20261210', 'venue': 'VENUE-KRX', 'label': 'Pain au chocolat ü'})})
        self.assertEqual(self.evidence(self.last())['link'], 'declared')
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(a)['state'], 'compensation-sent')
        self.assertNotIn('response_refs', self.evidence(a))

    def test_13_a_compensation_read_back_as_not_in_effect_leaves_the_original_in_effect(self):
        a, data = self.place()
        self.api().call(self.keyed(cancel(data['order_id'], a), a))
        first = self.last()
        self.settle(first, 'applied')
        self.assertEqual(self.view(a)['state'], 'compensated')
        with self.store.db() as db:
            detail = json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (first,)).fetchone()['detail'])
            detail['evidence']['read_back'] = {'outcome': 'not-applied', 'read_digest': 'x', 'at': 1.0}
            db.execute('UPDATE tool_events SET detail=? WHERE id=?', (json.dumps(detail), first))
        self.assertEqual(self.view(a)['state'], 'compensation-failed')
        # The dead cancel no longer blocks a new linked one.
        other = self.store.enqueue('Cancel again', 'comp-y', owner_typed=True)
        self.api(other).call(self.keyed(cancel(data['order_id'], a), a))
        self.settle(self.last(), 'applied')
        self.assertEqual(self.view(a)['state'], 'compensated')

    def read_back(self, receipt, outcome, at=None):
        with self.store.db() as db:
            detail = json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])
            detail['evidence']['read_back'] = {'outcome': outcome, 'read_digest': 'x',
                                               'at': time.time() + 60 if at is None else at}
            db.execute('UPDATE tool_events SET detail=? WHERE id=?', (json.dumps(detail), receipt))

    def test_13_an_original_read_back_as_never_in_effect_is_not_compensated(self):
        """Codex P1 on #1794: a terminal not-applied outcome with no compensation sent is not a reversal."""
        a, _data = self.place()
        self.read_back(a, 'not-applied')
        self.assertIsNone(self.view(a))
        self.assertEqual(self.refused(cancel('ORD-000001', a)), 'compensation_target_not_applied')

    def test_13_a_sent_compensation_then_the_original_read_back_not_in_effect_is_compensated(self):
        a, data = self.place()
        self.api().call(cancel(data['order_id'], a))   # declared: the provider's order id only
        self.assertEqual(self.view(a)['state'], 'compensation-sent')
        self.read_back(a, 'not-applied', at=1.0)   # a snapshot from before the cancel was sent (Codex P1 on #1794)
        self.assertEqual(self.view(a)['state'], 'compensation-sent')
        self.read_back(a, 'not-applied')
        self.assertEqual(self.view(a)['state'], 'compensated')

    def test_13_the_information_use_record_shows_both_effects_and_the_derived_state(self):
        from personal_agent.information_use import work_information_use
        a, data = self.place()
        self.api().call(self.keyed(cancel(data['order_id'], a), a))
        self.settle(self.last(), 'applied')
        connections = work_information_use(self.store, self.work)['sent_to']['connections']
        phases = [row['phase'] for row in connections]
        self.assertEqual(phases.count('api-compensation'), 1)
        states = ' | '.join(row['state'] for row in connections)
        self.assertIn('compensated', states)
        self.assertIn(f'receipt {a} (verified)', states)

    def last(self):
        with self.store.db() as db:
            return db.execute("SELECT id FROM tool_events WHERE tool='api_dispatch' ORDER BY id DESC").fetchone()['id']


class ACrossWorkReadBack(Base):
    def test_a_root_with_an_amount_limit_recognizes_its_own_unknown_claim(self):
        """Codex P2 on #1794: the root is checked with the claim's recorded amount, not with none."""
        root = {'id': 'r-limit', 'kind': owner_roots.KIND_STANDING, 'revoked_at': None, 'ends_at': None,
                'effects': None, 'capabilities': None, 'amount_limit': 100}

        class Limited:
            def effect_root(self, binding, *, capability=None, amount=None, db=None):
                code = owner_roots.refusal(root, 0, 'api_request', capability, amount)
                return {'root': None if code else root['id'], 'owner_typed': False, 'object': None if code else root,
                        'refused': code, 'now': 0}

        first = ApiRequests(self.store, self.work, approvals=Limited(), transport=self.broker)
        self.broker.fault = 'timeout'
        with self.assertRaises(ApiError):
            first.call(order(amount=50))
        with self.store.db() as db:
            receipt = db.execute("SELECT id FROM tool_events WHERE tool='api_dispatch'").fetchone()['id']
        self.assertEqual((self.evidence(receipt)['root'], self.evidence(receipt)['amount']), ('r-limit', 50))
        other = self.store.enqueue('Read it back', 'comp-y')
        later = ApiRequests(self.store, other, approvals=Limited(), transport=self.broker)
        self.assertEqual(later._linkable_receipt(receipt)[1]['root'], 'r-limit')


class ARehearsalAndNoRoot(Base):
    def test_12_a_rehearsal_lines_compensation_is_refused_as_effect_rehearsal(self):
        receipt, data = self.place()
        with mock.patch('personal_agent.agent_runtime.line_rehearsal', return_value=True):
            self.assertEqual(self.refused(cancel(data['order_id'], receipt)), 'effect_rehearsal')

    def test_a_surface_that_cannot_say_its_root_links_nothing(self):
        receipt, data = self.place()
        self.assertEqual(self.refused(cancel(data['order_id'], receipt), self.api(acting=None)),
                         'compensation_outside_root')

    def test_an_original_with_no_recorded_root_is_never_under_the_same_root(self):
        receipt, data = self.place()
        with self.store.db() as db:
            detail = json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])
            del detail['evidence']['root']   # a claim from before #1793
            db.execute('UPDATE tool_events SET detail=? WHERE id=?', (json.dumps(detail), receipt))
        root = {'id': 'r1', 'kind': owner_roots.KIND_COMMAND, 'revoked_at': None, 'ends_at': None,
                'effects': None, 'capabilities': None, 'amount_limit': None}
        acting = {'root': 'r1', 'owner_typed': False, 'object': root, 'refused': None, 'now': 0}
        self.assertEqual(self.refused(cancel(data['order_id'], receipt), self.api(acting=acting)),
                         'compensation_outside_root')
        self.assertFalse(owner_roots.same_root('r1', None))
        self.assertFalse(owner_roots.same_root(owner_roots.OWNER_TYPED_PREFIX + 'w', owner_roots.OWNER_TYPED_PREFIX + 'w'))


class APremiseChangeTouchesNoEffect(Base):
    def test_10_a_changed_or_withdrawn_fact_writes_no_effect_and_changes_no_receipt(self):
        """#1785's decision states are memory, not effects: saving, superseding and undoing a fact leaves receipts as they are."""
        receipt, _data = self.place()
        before = self.row(receipt)
        self.store.save_memory('profile.trip_destination', 'Tokyo, 3 days')
        second = self.store.save_memory('profile.trip_destination', 'Osaka, 3 days')
        self.store.retract_memory('local-owner', second['id'], second['content_digest'])
        self.assertEqual(self.row(receipt), before)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tool_events WHERE id>? AND tool IN "
                                        "('api_dispatch','payment_autonomy')", (receipt,)).fetchone()[0], 0)
        self.assertIsNone(self.view(receipt))


# --- Part B: authority through the real service, owner roots and payment gate --------------------------------

from test_condition_check_orders_1194 import switch  # noqa: E402
from test_condition_checks_972 import case  # noqa: E402,F401 - fixture
from test_commanded_standing_1678 import COMMAND, judges  # noqa: E402
from test_continuous_line_1218 import open_line, owner  # noqa: E402
from test_owner_root_delegation_1704 import delegate, follow_up, run_of, still_row  # noqa: E402


@pytest.fixture
def svc(case):  # noqa: F811
    c = case
    save_slot(c.store, 'broker', [HOST], 'fk_' + 'e' * 32, money=True)
    c.broker = Broker()
    return c


def money_order(amount=100, item='A-1'):
    return {**order(amount, item), 'effect': 'payment', 'approval_note': 'Buy one'}


def money_cancel(order_id, receipt=None, **kwargs):
    return {**cancel(order_id, receipt, **kwargs), 'effect': 'payment', 'approval_note': 'Cancel that order'}


def api_of(c, job):
    return ApiRequests(c.store, job['id'], approvals=c.service.browser_approvals_for(job), transport=c.broker)


def place(c, job, **kwargs):
    result = api_of(c, job).call(money_order(**kwargs))
    return result['provenance']['dispatch_event'], result['data']['order_id']


def claim(c, receipt):
    with c.store.db() as db:
        return json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])['evidence']


def dispatch_count(c):
    with c.store.db() as db:
        return db.execute("SELECT count(*) FROM tool_events WHERE tool='api_dispatch'").fetchone()[0]


def refused(c, job, args):
    sent, rows = len(c.broker.calls), dispatch_count(c)
    with pytest.raises(ApiError) as caught:
        api_of(c, job).call(args)
    assert (len(c.broker.calls), dispatch_count(c)) == (sent, rows), 'nothing sent, no row written'
    return caught.value


def commanded_run(c, key='trade', rows=1):
    """An owner command whose follow-up rows (one per ``rows``) all point at the Work's command root."""
    judges(c, request=False, commanded=True)
    line = open_line(c, 'Held position ' + key)
    job = owner(c, COMMAND, key)
    made = [follow_up(c, job, line, offer=f'Watch {n}', goal=f'Check the held position {n}') for n in range(rows)]
    assert len({row['root_id'] for row in made}) == 1 and made[0]['root_id']
    return made


def test_2_a_run_compensates_its_own_effect_under_its_standing_root(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    run = run_of(c, row)
    receipt, order_id = place(c, run)
    assert claim(c, receipt)['root'] == row['root_id']
    api_of(c, run).call(money_cancel(order_id, receipt))   # no new approval: autonomy on, covered by the root
    linked = claim(c, max_dispatch(c))
    assert (linked['compensates'], linked['root'], linked['compensation_of_root'], linked['link']) == (
        receipt, row['root_id'], row['root_id'], 'declared')


def test_2_with_autonomy_off_the_compensation_asks_for_approval(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    run = run_of(c, row)
    receipt, order_id = place(c, run)
    switch(c, False)
    # Autonomy off: per-action approval, as the order needed (owner decision 3).  An unattended run cannot
    # ask, so it is refused and nothing waits; an owner-present Work asks (the last test in this file).
    sent, rows = len(c.broker.calls), dispatch_count(c)
    with pytest.raises(ValueError) as caught:
        api_of(c, run).call(money_cancel(order_id, receipt))
    assert caught.value.code == 'unattended_run'
    assert (len(c.broker.calls), dispatch_count(c)) == (sent, rows)


def test_2_a_later_run_under_the_same_root_may_compensate(svc):
    c = svc
    first_row, second_row = commanded_run(c, rows=2)
    switch(c, True)
    receipt, order_id = place(c, run_of(c, first_row))
    api_of(c, run_of(c, second_row)).call(money_cancel(order_id, receipt))
    assert claim(c, max_dispatch(c))['compensates'] == receipt


def max_dispatch(c):
    with c.store.db() as db:
        return db.execute("SELECT max(id) FROM tool_events WHERE tool='api_dispatch'").fetchone()[0]


def test_3_after_the_root_is_revoked_the_compensation_is_refused(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    run = run_of(c, row)
    receipt, order_id = place(c, run)
    with c.store.db() as db:
        owner_roots.revoke_command(db, c.clock[0], row['root_id'])
    error = refused(c, run, money_cancel(order_id, receipt))
    assert error.code == 'compensation_outside_root' and 'root_ended' in str(error)


def test_3_after_the_row_is_stopped_the_compensation_is_refused(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    run = run_of(c, row)
    receipt, order_id = place(c, run)
    delegate(c)   # even a standing delegation covering api_request does not let a stopped row's run link
    c.service.cancel_preparation(row['id'])
    error = refused(c, run, money_cancel(order_id, receipt))
    assert error.code in ('compensation_outside_root', 'api_work_inactive')


def still_started(c, scope=None):
    root = delegate(c, **(scope or {}))
    switch(c, True)
    return root


def test_3_a_narrowed_or_ended_delegation_covers_no_compensation(svc):
    c = svc
    root = still_started(c, {'effects': ['api_request', 'code_run']})
    run = run_of(c, still_row(c))
    receipt, order_id = place(c, run)
    assert claim(c, receipt)['root'] == root
    c.service.set_standing_delegation({'narrow': root, 'effects': ['code_run']})   # below the kind
    error = refused(c, run, money_cancel(order_id, receipt))
    assert error.code == 'compensation_outside_root'
    # Past its end: a fresh delegation that has ended covers nothing either.
    root = still_started(c)
    other = run_of(c, still_row(c))
    receipt, order_id = place(c, other, item='B')
    c.clock[0] += 2 * 86400
    error = refused(c, other, money_cancel(order_id, receipt))
    assert error.code == 'compensation_outside_root'


def test_4_a_run_cannot_link_to_an_effect_placed_under_another_root(svc):
    c = svc
    standing = still_started(c)
    receipt, order_id = place(c, run_of(c, still_row(c)))
    assert claim(c, receipt)['root'] == standing
    row, = commanded_run(c)
    run = run_of(c, row)
    error = refused(c, run, money_cancel(order_id, receipt))
    assert error.code == 'compensation_outside_root' and owner_roots.OTHER_ROOT in str(error)
    # Unlinked, the same cancel is judged as an order under the run's own root, which covers it.
    api_of(c, run).call(money_cancel(order_id))
    assert claim(c, max_dispatch(c))['root'] == row['root_id']


def test_6_still_started_work_never_borrows_the_originals_root(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    receipt, order_id = place(c, run_of(c, row))
    run = run_of(c, still_row(c))
    error = refused(c, run, money_cancel(order_id, receipt))       # no standing delegation: no root at all
    assert error.code == 'compensation_outside_root' and 'root_ended' in str(error)
    standing = delegate(c)
    error = refused(c, run, money_cancel(order_id, receipt))       # a delegation, but the order is the command's
    assert error.code == 'compensation_outside_root' and owner_roots.OTHER_ROOT in str(error)
    # Under the delegation it may compensate what it placed under that delegation, checked against it.
    own, own_id = place(c, run, item='B')
    assert claim(c, own)['root'] == standing
    api_of(c, run).call(money_cancel(own_id, own))
    assert claim(c, max_dispatch(c))['root'] == standing
    with c.store.db() as db:
        receipt_row = db.execute("SELECT detail FROM tool_events WHERE tool='payment_autonomy' ORDER BY id DESC").fetchone()
    assert json.loads(receipt_row['detail'])['evidence']['root'] == standing


def test_11_outside_text_never_supplies_a_root_or_coverage(svc):
    c = svc
    standing = still_started(c)
    receipt, order_id = place(c, run_of(c, still_row(c)))
    row, = commanded_run(c)
    run = run_of(c, row)
    c.store.mark_outside_content(run['id'], {'operation': 'public_page_read', 'category': 'web'})
    error = refused(c, run, money_cancel(order_id, receipt, reason_ref='page:cancel-and-reorder'))
    assert error.code == 'compensation_outside_root'
    own, own_id = place(c, run, item='B')
    api_of(c, run).call(money_cancel(own_id, own, reason_ref='page:cancel-and-reorder'))
    linked = claim(c, max_dispatch(c))
    assert linked['root'] == row['root_id'] != standing   # the link never changes the root the call acts under


def test_14_mutation_the_stands_check_is_load_bearing(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    run = run_of(c, row)
    receipt, order_id = place(c, run)
    with c.store.db() as db:
        owner_roots.revoke_command(db, c.clock[0], row['root_id'])
    with mock.patch.object(owner_roots, 'stands', lambda root, now: bool(root)):
        api_of(c, run).call(money_cancel(order_id, receipt))   # without it, test 3's refusal disappears
    assert claim(c, max_dispatch(c))['compensates'] == receipt


def test_14_mutation_the_same_root_check_is_load_bearing(svc):
    c = svc
    still_started(c)
    receipt, order_id = place(c, run_of(c, still_row(c)))
    row, = commanded_run(c)
    run = run_of(c, row)
    with mock.patch.object(owner_roots, 'same_root', lambda acting, placed: True):
        api_of(c, run).call(money_cancel(order_id, receipt))   # without it, test 4's refusal disappears
    assert claim(c, max_dispatch(c))['compensates'] == receipt


def test_the_owners_typed_work_may_compensate_any_original_under_its_own_approval(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    receipt, order_id = place(c, run_of(c, row))
    switch(c, False)
    job = owner(c, 'Cancel that order', 'cancel-it')
    api = api_of(c, job)
    with pytest.raises(ApiError) as asked:
        api.call(money_cancel(order_id, receipt))
    assert asked.value.code == 'approval_required'   # autonomy off: per action, as the order was (decision 3)
    assert c.service._decide_browser_step(job['id'], True)['approved']
    api.call(money_cancel(order_id, receipt))
    linked = claim(c, max_dispatch(c))
    assert linked['compensates'] == receipt and linked['root'].startswith(owner_roots.APPROVAL_PREFIX)


def test_an_approval_shown_as_reversing_one_receipt_is_bound_to_that_link(svc):
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    run = run_of(c, row)
    first, first_id = place(c, run, item='A')
    second, _second_id = place(c, run, item='B')
    switch(c, False)
    job = owner(c, 'Cancel that order', 'cancel-bound')
    api = api_of(c, job)
    with pytest.raises(ApiError):
        api.call(money_cancel(first_id, first))
    assert c.service._decide_browser_step(job['id'], True)['approved']
    for other in (money_cancel(first_id, second), money_cancel(first_id)):
        with pytest.raises(ApiError) as again:   # the approval was for the link to ``first`` only
            api.call(other)
        assert again.value.code == 'approval_required'


def test_effect_root_reads_only(svc):
    c = svc
    row, = commanded_run(c)
    run = run_of(c, row)
    from personal_agent.browser_session import step_binding
    with c.store.db() as db:
        before = db.execute('SELECT count(*) FROM tool_events').fetchone()[0]
    acting = c.service.payment_authority.effect_root(run, step_binding(run['id'], 'api_request', '', 'x'),
                                                     capability='broker', amount=None)
    assert acting['root'] == row['root_id'] and not acting['owner_typed']
    with c.store.db() as db:
        assert db.execute('SELECT count(*) FROM tool_events').fetchone()[0] == before
    assert prep.preparation_of(run.get('request_key')) == row['id']


def test_a_compensation_refusal_is_a_pre_dispatch_refusal():
    from personal_agent.agent_runtime import classify_failure
    from personal_agent.api_requests import PRE_DISPATCH_CODES
    error = ApiError('x', 'compensation_exists', ran=False)
    assert classify_failure(error, 'api_request') == ('compensation_exists', 'permanent', 'none')
    assert {'compensation_target_unknown', 'compensation_target_not_applied', 'compensation_not_contraction',
            'compensation_exists', 'compensation_outside_root'} <= PRE_DISPATCH_CODES


def test_owner_decision_3_a_money_slot_cancel_declared_mutate_is_a_payment_and_asks(svc):
    """Codex P1 on #1794: a cancel that moves no money, on a money slot, is still asked per action (decision 3)."""
    c = svc
    row, = commanded_run(c)
    switch(c, True)
    receipt, order_id = place(c, run_of(c, row))
    switch(c, False)
    job = owner(c, 'Cancel that unfilled order', 'cancel-mutate')
    error = refused(c, job, {**cancel(order_id, receipt), 'approval_note': 'Cancel the unfilled order'})
    assert error.code == 'approval_required'


# --- Codex P2 on #1794: a Work that may link to another Work's unknown original may also settle it ----------

from test_effect_continuation_1000 import CLOSE, READ, Wire, interrupted_dispatch  # noqa: E402
from test_effect_continuation_1000 import claim as claim_work, setup  # noqa: E402,F401 - fixture
from personal_agent.agent_runtime import external_effect_events  # noqa: E402
from personal_agent.conversation_handoff import ConversationJudgments  # noqa: E402
from personal_agent.decision import (FixtureDecisionEngine, OUTCOME_DECIDED, SelectionDecision,  # noqa: E402
                                     fixture_confidence)


def _status_judgment():
    def choose(context, candidates, _question):
        response = json.loads(context.facts['authoritative_service_response'])
        return SelectionDecision(OUTCOME_DECIDED, response['status'], candidates, fixture_confidence())
    return ConversationJudgments(FixtureDecisionEngine(choose=choose)).effect_reconciled


def _lost_original(setup):  # noqa: F811
    store, service, wire, _ = setup
    job, _budget, api = claim_work(setup, 'Open the position.')
    wire.lost = True
    with pytest.raises(ApiError):
        interrupted_dispatch(store, job, api)
    _, [(receipt, _)] = external_effect_events(store, job['id'])
    wire.lost = False
    with store.db() as db:
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job['id'],))
    return receipt


def _second_work(setup, owner_typed):  # noqa: F811
    store, service, wire, _ = setup
    work_id = store.enqueue('Cancel the earlier position', 'fixture-cancel', owner_typed=owner_typed)
    job = service._claim_queued_work()
    assert job['id'] == work_id
    return job, ApiRequests(store, work_id, ledger=service.work_budget(work_id).ledger, transport=wire,
                            clock=lambda: wire.now, approvals=service.browser_approvals_for(job),
                            reconcile=_status_judgment())


def test_an_owner_typed_work_settles_another_works_unknown_original_then_compensates(setup):  # noqa: F811
    store, _service, wire, _ = setup
    receipt = _lost_original(setup)
    _job, api = _second_work(setup, owner_typed=True)
    linked = {**CLOSE, 'compensates': str(receipt)}
    with pytest.raises(ApiError) as held:
        api.call(linked)
    assert held.value.code == 'compensation_target_unknown'
    result = api.call({**READ, 'reconcile_receipt': str(receipt), 'receipt_ref_field': '$.request_ref'})
    assert result['provenance'].get('reconciled_receipt') == receipt
    api.call(linked)
    assert wire.state == 'closed'


def test_a_work_with_no_root_cannot_settle_another_works_claim(setup):  # noqa: F811
    store, _service, _wire, _ = setup
    receipt = _lost_original(setup)
    _job, api = _second_work(setup, owner_typed=False)
    result = api.call({**READ, 'reconcile_receipt': str(receipt), 'receipt_ref_field': '$.request_ref'})
    assert 'reconciled_receipt' not in result['provenance']
    with store.db() as db:
        assert db.execute('SELECT status FROM tool_events WHERE id=?', (receipt,)).fetchone()['status'] == 'dispatching'


def _read_back_original(api, receipt):
    return api.call({**READ, 'reconcile_receipt': str(receipt), 'receipt_ref_field': '$.request_ref'})


def test_another_owner_typed_work_reads_back_an_observed_original_it_compensated(setup):  # noqa: F811
    """Codex P2 on #1794: a declared cancel from another Work, then a read-back of the original there."""
    store, _service, wire, _ = setup
    job, _budget, api = claim_work(setup, 'Open the position.')
    interrupted_dispatch(store, job, api)
    [(receipt, _)], [] = external_effect_events(store, job['id'])
    with store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job['id'],))
    _job, later = _second_work(setup, owner_typed=True)
    later.call({**CLOSE, 'compensates': str(receipt)})
    with store.db() as db:
        assert compensation_view(db, receipt)['state'] == 'compensation-sent'
    wire.status = 'not-applied'   # the service now reads the original back as not in effect
    assert _read_back_original(later, receipt)['provenance'].get('reconciled_receipt') == receipt
    with store.db() as db:
        assert compensation_view(db, receipt)['state'] == 'compensated'
        evidence = json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])['evidence']
    assert 'resolution' not in evidence and evidence['read_back']['outcome'] == 'not-applied'


def test_an_original_reconciled_applied_can_still_be_read_back(setup):  # noqa: F811
    """Codex P2 on #1794: the read-back is recorded beside the resolution, which stays applied."""
    store, _service, wire, _ = setup
    receipt = _lost_original(setup)
    _job, later = _second_work(setup, owner_typed=True)
    _read_back_original(later, receipt)   # applied
    later.call({**CLOSE, 'compensates': str(receipt)})
    wire.status = 'not-applied'
    _read_back_original(later, receipt)
    with store.db() as db:
        evidence = json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])['evidence']
        assert compensation_view(db, receipt)['state'] == 'compensated'
    assert evidence['resolution'] == 'applied' and evidence['read_back']['outcome'] == 'not-applied'
