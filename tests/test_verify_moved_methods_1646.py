"""#1646: the moved-method verifier accepts an exact move and refuses a changed body."""

import ast
import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    'verify_moved_methods', Path(__file__).resolve().parents[1] / 'scripts/dev/verify_moved_methods.py')
verify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify)

ORIGINAL = '''
def pick(self, kind, *, note=None):
    """Doc."""
    if kind not in self.kinds():raise ValueError(kind)
    return lambda:self.store.get(kind, note)
'''

MOVED = '''
def pick(self, kind, *, note=None):
    """Doc."""
    service=self.service
    if kind not in service.kinds():raise ValueError(kind)
    return lambda:service.store.get(kind, note)
'''


def _func(text):
    return ast.parse(text).body[0]


def test_an_exact_move_matches_its_original():
    assert verify._normal_moved(_func(MOVED)) == verify._normal_original(_func(ORIGINAL))


def test_a_changed_body_does_not_match():
    changed = MOVED.replace('kind not in', 'kind in')
    assert verify._normal_moved(_func(changed)) != verify._normal_original(_func(ORIGINAL))


def test_a_move_without_the_service_binding_is_refused():
    assert verify._normal_moved(_func(ORIGINAL)) is None


def test_a_delegate_must_forward_every_argument():
    good = _func('def pick(self, kind, *, note=None):\n    return self.helper.pick(kind, note=note)\n')
    dropped = _func('def pick(self, kind, *, note=None):\n    return self.helper.pick(kind)\n')
    assert verify._is_delegate(good, 'helper', 'pick') and verify._forwards_every_argument(good)
    assert verify._is_delegate(dropped, 'helper', 'pick') and not verify._forwards_every_argument(dropped)
