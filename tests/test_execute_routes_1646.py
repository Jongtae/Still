"""#1646: ``Capabilities.execute`` routes each host action through ``_EXECUTE_ROUTES``.

The table replaced an ordered chain of checks. It routes the same only while the action
sets are disjoint and every built-in action has a handler, so both are held here.
"""
import ast
from pathlib import Path

from personal_agent import agent_runtime as ar

ACTION_SETS = ('BROWSER_ACTIONS', 'API_ACTIONS', 'CODE_ACTIONS', 'DRIVE_ACTIONS', 'MAIL_ACTIONS',
               'SKILL_ACTIONS', 'INFORMATION_USE_ACTIONS', 'SETTINGS_ACTIONS')


def test_routed_action_sets_are_disjoint_so_no_entry_overrides_another():
    seen = {}
    for set_name in ACTION_SETS:
        for action in getattr(ar, set_name):
            assert action not in seen, (action, seen.get(action), set_name)
            seen[action] = set_name
    # A literal entry that is also in a set would silently replace that set's handler.
    table = next(node.value for node in ast.parse(Path(ar.__file__).read_text(encoding='utf-8')).body
                 if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == '_EXECUTE_ROUTES')
    literals = [key.value for key in table.keys if key is not None]
    assert len(literals) == len(set(literals))
    assert not set(literals) & set(seen), set(literals) & set(seen)
    assert set(seen) <= set(ar._EXECUTE_ROUTES)


def test_every_builtin_action_routes_to_a_capabilities_handler():
    actions = set(ar.BUILTIN_TOOLS.values())
    assert actions == set(ar._EXECUTE_ROUTES)
    for action in actions:
        handler = ar._EXECUTE_ROUTES[action]
        assert callable(getattr(ar.Capabilities, handler, None)), (action, handler)


def test_each_set_routes_to_one_handler():
    for set_name in ACTION_SETS:
        handlers = {ar._EXECUTE_ROUTES[action] for action in getattr(ar, set_name)}
        assert len(handlers) == 1, (set_name, handlers)
