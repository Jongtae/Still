"""#1634: a refused condition check says what to change, so the owner's AI does not retry blind."""
import json

import pytest

from personal_agent import condition_checks as checks, preparations as prep
from personal_agent.messages import msg
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import owner


def refused(c, args):
    with pytest.raises(Exception) as caught:
        c.service.preparation_scheduler(owner(c, 'Watch it every minute', 'w'), '')(args)
    return str(caught.value)


def test_each_cause_is_named(case):
    c = case
    base = {'kind': 'prepare', 'goal': 'watch', 'due': prep.iso(c.clock[0] + 60, 'Asia/Seoul'),
            'until': prep.iso(c.clock[0] + 3600, 'Asia/Seoul'), 'title': 'Watch', 'offer': 'Watch it'}
    text = refused(c, {**base, 'every_minutes': '1', 'check': json.dumps({'code': 'print(1)'})})
    assert 'every_minutes' in text and 'every_seconds' in text
    with pytest.raises(prep.PreparationRefusal) as caught:
        checks.parse('not json', [])
    assert msg('preparations.check_json') in str(caught.value)
    with pytest.raises(prep.PreparationRefusal) as caught:
        checks.parse(json.dumps({'code': 'print(1)', 'hosts': [], 'secrets': [], 'interval': 60}), [])
    assert 'interval' in str(caught.value) and 'every_seconds' in str(caught.value)
    text = refused(c, {**base, 'until': prep.iso(c.clock[0] + 30, 'Asia/Seoul'), 'check': json.dumps({'code': 'print(1)'})})
    assert 'until' in text
