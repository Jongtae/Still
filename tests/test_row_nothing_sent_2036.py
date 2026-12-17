"""#2036: a money row whose runs sent nothing is told so, and whose conditions its instruction carries.

Real local code over a fixture store: the line, its row's Works and the effect ledger. What an AI then does
with the fact is not shown here.
"""
import json
import time
from types import SimpleNamespace

from unittest.mock import patch

import pytest

from personal_agent import line_pace
from personal_agent.messages import msg
from personal_agent.preparations_service import ROW_NOTHING_SENT_RUNS

from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_line_effects_1252 import line_with_check
from test_line_version_results_1333 import run_of


def held_runs(c, count=ROW_NOTHING_SENT_RUNS, key='payment_autonomy.run_allowed'):
    """A commanded money row with ``count`` finished runs, and the run about to read its input."""
    line, row = line_with_check(c)
    helper = c.service.preparations_service
    helper.line_touches_money = lambda line_id: True
    c.service.payment_authority.run_authority = lambda row, db=None: {'key': key}
    ids = [run_of(c, row, f'slot-{index}', c.service.lines.current(line), status='succeeded') for index in range(count)]
    with c.store.db() as db:
        db.execute("UPDATE preparations SET root_id='root-1' WHERE id=?", (row['id'],))
        db.execute("UPDATE jobs SET response='held' WHERE id IN (" + ','.join('?' * len(ids)) + ')', ids)
    now = run_of(c, row, 'now', status='running')
    return helper, current(c, row), c.store.job(now), ids


def record(c, job_id, tool, detail):
    with c.store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job_id, tool, 'authorized' if tool == 'payment_autonomy' else 'observed', json.dumps(detail), time.time()))


def test_the_next_run_is_told_and_reads_its_methods_again(case):
    helper, row, job, ids = held_runs(case)
    assert helper.row_nothing_sent(row, job) == len(ids)
    text = str(helper.line_run_input(job, row))
    assert msg('lines.row_nothing_sent', runs=len(ids)) in text and line_pace.REVIEW_NOTE in text
    # The owner's pace for a routine run still applies: nothing in the method changed.
    assert helper.line_carry(job, row)['changes'] == []
    record(case, ids[0], 'payment_autonomy', {'scope': 'payment'})
    text = str(helper.line_run_input(job, row))
    assert msg('lines.row_nothing_sent', runs=len(ids)) not in text and line_pace.REVIEW_NOTE not in text


def test_a_request_that_orders_nothing_does_not_hide_it(case):
    helper, row, job, ids = held_runs(case)
    record(case, ids[0], 'api_dispatch', {'scope': 'api', 'evidence': {
        'engine': 'agentos', 'kind': 'api-slot', 'identity': 'fixture', 'operation': 'POST', 'effect': 'mutate',
        'host': 'receipt.example', 'input_digest': 'd' * 64, 'work_id': ids[0], 'request_ref': 'ref-1',
        'response_status': 200}})
    assert helper.row_nothing_sent(row, job) == len(ids)


def test_one_authorised_order_ends_it(case):
    helper, row, job, ids = held_runs(case)
    record(case, ids[0], 'payment_autonomy', {'scope': 'payment'})
    assert helper.row_nothing_sent(row, job) == 0
    # One released before it was sent keeps its receipt as ``not_run`` and ordered nothing.
    with case.store.db() as db:
        db.execute("UPDATE tool_events SET status='not_run' WHERE tool='payment_autonomy'")
    assert helper.row_nothing_sent(row, job) == len(ids)


def test_too_few_runs_say_nothing(case):
    helper, row, job, _ids = held_runs(case, ROW_NOTHING_SENT_RUNS - 1)
    assert helper.row_nothing_sent(row, job) == 0


@pytest.mark.parametrize('key', ['payment_autonomy.run_capped', 'payment_autonomy.run_approval', 'payment_autonomy.run_self_set'])
def test_a_run_that_may_not_order_is_not_pushed_to(case, key):
    helper, row, job, _ids = held_runs(case, key=key)
    assert helper.row_nothing_sent(row, job) == 0


@pytest.mark.parametrize('money, root', [(False, 'root-1'), (True, None)])
def test_a_row_that_moves_no_money_or_has_no_owner_command_says_nothing(case, money, root):
    helper, row, job, _ids = held_runs(case)
    helper.line_touches_money = lambda line_id: money
    assert helper.row_nothing_sent({**row, 'root_id': root}, job) == 0


def test_the_request_is_the_owners_own_words_and_never_an_ai_text(case):
    helper, row, job, _ids = held_runs(case)
    typed = case.store.enqueue('Trade for me today on what you see', 'tg:a:1')
    other = case.store.enqueue('Text no owner typed', 'tg:a:2')
    with case.store.db() as db:
        db.execute('UPDATE jobs SET owner_typed=1, channel=? WHERE id=?', ('telegram:1', typed))
        db.execute('UPDATE jobs SET owner_typed=0 WHERE id=?', (other,))
        db.execute('UPDATE preparations SET created_from=? WHERE id=?', (typed, row['id']))
    request = helper.preparation_history(job)[-1]['content']
    assert request.startswith(msg('lines.row_request', words='- Trade for me today on what you see', plan=job['message']))
    # The plan and the judgment read the same request.
    read = {}
    with patch('personal_agent.quickstart_service.Orchestration', side_effect=lambda *a, **k: read.update(k) or SimpleNamespace()), \
            patch('personal_agent.quickstart_service.worker_catalogue', return_value=SimpleNamespace(default=True)):
        case.service.work_orchestration(job, job['message'], [], {}, None)
    assert read['request'].startswith('\n'.join(request.split('\n')[:2]))
    assert helper.row_owner_words({**row, 'created_from': other}) == ''
    # A stored value the owner typed is taken out before the text's spaces and lines are joined.
    secret = 'plain  stored\tvalue-1'
    case.store.secret('decision_jev_key', secret)
    with case.store.db() as db:
        db.execute('UPDATE jobs SET message=? WHERE id=?', (f'Trade with {secret} today', typed))
    words = helper.row_owner_words({**row, 'created_from': typed})
    assert 'stored' not in words and 'value-1' not in words and words.startswith('- Trade with')
    assert helper.row_owner_words({**row, 'created_from': typed, 'root_id': None}) == ''
