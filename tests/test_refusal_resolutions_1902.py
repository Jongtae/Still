"""Inventory Still's emitted Work refusal codes, including indirect gate codes."""
import ast
import re
from pathlib import Path

from personal_agent.refusal_resolutions import REGISTRY

SOURCE = Path(__file__).resolve().parents[1] / 'src'
ERROR_CODE_POSITION = {
    'ToolError': 1, 'ApiError': 1, 'CodeRunError': 1, 'ContextRefusal': 1,
    'WorkDownloadError': 1, 'SkillError': 1, 'SearchProviderError': 1,
    'PublicDownloadError': 0, 'PreparationRefusal': 0, 'RootRefusal': 0,
    'PaceRefusal': 0, 'TermsRefusal': 0, 'LineRefusal': 0, 'QueryRefused': 1,
}
GATE_TABLES = {
    'BUDGET_CODES', 'BUDGET_LAPSE_TEXTS', 'PRE_DISPATCH_CODES',
    'COMPENSATION_TEXT', 'CLAIM_REJECTIONS', 'UNUSABLE_CALL_CODES',
}
CODE_FUNCTIONS = {'effect_mutation_refusal', 'classify_failure'}


def _values(node, constants):
    """Read literals, aliases, code collections and conditional expressions."""
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else set()
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = node.id if isinstance(node, ast.Name) else node.attr
        return constants.get(name, set())
    if isinstance(node, ast.Dict):
        children = node.keys
    elif isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        children = node.elts
    elif isinstance(node, ast.IfExp):
        children = (node.body, node.orelse)
    elif isinstance(node, ast.BoolOp):
        children = node.values
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        children = node.args if node.func.id in {'tuple', 'frozenset', 'set'} else ()
        if node.func.id == 'getattr':
            children = node.args[2:3]
    elif isinstance(node, ast.Return):
        return _values(node.value, constants)
    else:
        return set()
    return set().union(*(_values(child, constants) for child in children))


def refusal_inventory():
    trees = {file.stem: ast.parse(file.read_bytes()) for file in SOURCE.rglob('*.py')}
    constants = {}
    for tree in trees.values():
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id.isupper():
                constants.setdefault(target.id, set()).update(_values(node.value, {}))
            if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                for name, value in zip(target.elts, node.value.elts):
                    if isinstance(name, ast.Name) and name.id.isupper():
                        constants.setdefault(name.id, set()).update(_values(value, {}))

    # Code-producing calls with context-dependent codes are traced to their
    # origin, rather than guessing from the local variable's name.
    codes = set().union(*(constants[name] for name in GATE_TABLES))
    for name, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                function = node.func
                called = getattr(function, 'id', getattr(function, 'attr', ''))
                position = ERROR_CODE_POSITION.get(called)
                if called in {'refuse', 'refusal_text', '_refuse_request', 'problem'}:
                    position = 0
                if position is not None and len(node.args) > position:
                    codes.update(_values(node.args[position], constants) - {'code'})
                for keyword in node.keywords:
                    if keyword.arg == 'code' and not isinstance(keyword.value, ast.Dict):
                        codes.update(_values(keyword.value, constants))
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == 'code' and not isinstance(value, ast.Dict):
                        codes.update(_values(value, constants))
            if isinstance(node, ast.FunctionDef):
                if name == 'payment_authority' and node.name == 'bound_codes':
                    for child in ast.walk(node):
                        if isinstance(child, ast.Return):
                            codes.update(_values(child, constants))
                if (name == 'agent_runtime' and node.name in CODE_FUNCTIONS or
                        name == 'owner_roots' and node.name in {'refusal', 'compensation_refusal'}):
                    for child in ast.walk(node):
                        if isinstance(child, ast.Return):
                            value = child.value
                            if isinstance(value, ast.Tuple):
                                value = value.elts[0]
                            codes.update(_values(value, constants))
    return {code for code in codes if re.fullmatch(r'[a-z][a-z0-9_]*', code)}


def test_emitted_refusals_have_registry_entries():
    assert not refusal_inventory() - REGISTRY.keys()


def test_every_refusal_names_a_catalog_action_in_each_language():
    from personal_agent.messages import LANGUAGES, catalog
    from personal_agent.refusal_resolutions import problem

    for code, entry in REGISTRY.items():
        for lang in LANGUAGES:
            for field in ('title', 'action'):
                assert catalog()[f'{entry.message_key}.{field}'][lang]
            record = problem(code, lang=lang)
            assert record['type'].endswith(f':{code}')
            assert record['title'] and record['detail']
            assert record['resolution']['kind'] == entry.kind.value
            assert record['resolution']['action']
