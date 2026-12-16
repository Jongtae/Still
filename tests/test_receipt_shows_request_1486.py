"""#1486: a later run sees when each dispatch receipt was sent and what it asked (Still's redacted copy)."""
import json
import tempfile
from pathlib import Path

from personal_agent.agent_runtime import RECEIPT_REQUEST_CHARS, effect_receipt_note
from personal_agent.prompt_files import prompt
from personal_agent.quickstart_store import QuickStore

REQUEST = ('POST [redacted]:9443[redacted]\n{"CANO":"[redacted]","PDNO":"034020","ORD_QTY":"5",'
           '"ORD_UNPR":"56500","EXCG_ID_DVSN_CD":"NXT","SLL_TYPE":"01"}')


def receipt_store(request=REQUEST):
    tmp = tempfile.TemporaryDirectory()
    store = QuickStore(Path(tmp.name) / 'state')
    job = store.enqueue('sell', 'receipt-1486')
    evidence = {'engine': 'agentos', 'kind': 'api-slot', 'identity': 'koreainvestment', 'operation': 'POST',
                'effect': 'payment', 'host': 'openapi.example', 'work_id': job, 'request_ref': None,
                'response_status': None, **({'request': request} if request is not None else {})}
    with store.db() as db:
        receipt = db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                             (job, 'api_dispatch', 'observed', json.dumps({'scope': 'api', 'evidence': evidence}),
                              1796340000.0)).lastrowid
    return tmp, store, job, receipt


def facts(note):
    return json.loads(note.rsplit('\n', 1)[-1])


def test_a_receipt_shows_its_sent_time_and_redacted_request():
    tmp, store, job, receipt = receipt_store()
    with tmp:
        shown = facts(effect_receipt_note(store, job))
    assert shown == [{'receipt': receipt, 'state': 'observed', 'sent_at': '2026-12-03T23:20:00+00:00',
                      'identity': 'koreainvestment', 'operation': 'POST', 'host': 'openapi.example',
                      'response_status': None, 'request_ref': None, 'request': REQUEST}]
    assert '"CANO":"[redacted]"' in shown[0]['request']


def test_a_long_request_is_bounded_and_a_receipt_without_one_shows_none():
    tmp, store, job, _ = receipt_store('x' * (RECEIPT_REQUEST_CHARS + 100))
    with tmp:
        assert len(facts(effect_receipt_note(store, job))[0]['request']) == RECEIPT_REQUEST_CHARS
    tmp, store, job, _ = receipt_store(None)
    with tmp:
        assert 'request' not in facts(effect_receipt_note(store, job))[0]


def test_a_judgment_reads_the_receipts_without_the_next_workers_instructions_1986():
    tmp, store, job, _receipt = receipt_store()
    with tmp:
        brief, evidence = effect_receipt_note(store, job), effect_receipt_note(store, job, evidence=True)
    assert facts(evidence) == facts(brief)
    assert prompt('effect_continuation') in brief and prompt('effect_continuation') not in evidence
