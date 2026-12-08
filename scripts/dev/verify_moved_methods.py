#!/usr/bin/env python3
"""Prove that methods moved out of a class (the #21 extraction pattern) are unchanged (#1646).

The pattern: a method of ``AgentService`` moves into a helper class that holds the
service as ``self.service``.  Its body is the original with ``self`` renamed to
``service`` and one ``service=self.service`` line added after the docstring, and
``AgentService`` keeps a same-signature delegate that only returns
``self.<attr>.<name>(...)``.

For each ``path:Class`` helper given, this compares every method with the original
at ``--base`` by AST (comments and formatting are ignored, nothing else is), and checks
that the remaining class holds exactly one delegate for it.  Methods the base did not
have in the source class (``__init__``) are skipped.

    python3 scripts/dev/verify_moved_methods.py --base origin/main \\
        src/personal_agent/tunnel_sessions.py:TunnelSessions

Exit status 1 and a list of differences when any moved method changed.
"""

import argparse
import ast
import copy
import subprocess
import sys


def _class(tree, name):
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise SystemExit(f'class {name} not found')


def _methods(cls):
    return {f.name: f for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}


class _Rename(ast.NodeTransformer):
    def visit_Name(self, node):
        if node.id == 'self':
            return ast.copy_location(ast.Name(id='service', ctx=node.ctx), node)
        return node

    def visit_arg(self, node):
        if node.arg == 'self':
            node.arg = 'service'
        return node


def _is_doc(stmt):
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _is_service_binding(stmt):
    return (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == 'service'
            and isinstance(stmt.value, ast.Attribute) and stmt.value.attr == 'service'
            and isinstance(stmt.value.value, ast.Name) and stmt.value.value.id == 'self')


def _normal_original(func):
    """The original with ``self`` renamed, its own first parameter kept as ``self``."""
    func = copy.deepcopy(func)
    body = [_Rename().visit(stmt) for stmt in func.body]
    for decorator in func.decorator_list:
        _Rename().visit(decorator)
    func.body = body
    return ast.dump(func, include_attributes=False)


def _normal_moved(func):
    func = copy.deepcopy(func)
    index = 1 if func.body and _is_doc(func.body[0]) else 0
    if len(func.body) <= index or not _is_service_binding(func.body[index]):
        return None
    del func.body[index]
    return ast.dump(func, include_attributes=False)


def _signature(func):
    return ast.dump(func.args, include_attributes=False)


def _is_delegate(func, attr, name):
    if len(func.body) != 1 or not isinstance(func.body[0], ast.Return):
        return False
    call = func.body[0].value
    target = getattr(call, 'func', None)
    return (isinstance(call, ast.Call) and isinstance(target, ast.Attribute) and target.attr == name
            and isinstance(target.value, ast.Attribute) and target.value.attr == attr
            and isinstance(target.value.value, ast.Name) and target.value.value.id == 'self')


def _forwards_every_argument(func):
    args = func.args
    call = func.body[0].value
    positional = [p.arg for p in (args.posonlyargs + args.args)[1:]]
    given = [a.id if isinstance(a, ast.Name) else (f'*{a.value.id}' if isinstance(a, ast.Starred) else None)
             for a in call.args]
    expected = positional + ([f'*{args.vararg.arg}'] if args.vararg else [])
    keywords = {(k.arg, k.value.id if isinstance(k.value, ast.Name) else None) for k in call.keywords}
    expected_kw = {(k.arg, k.arg) for k in args.kwonlyargs} | ({(None, args.kwarg.arg)} if args.kwarg else set())
    return given == expected and keywords == expected_kw


def _source_at(rev, path):
    return subprocess.run(['git', 'show', f'{rev}:{path}'], check=True, capture_output=True, text=True).stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base', default='origin/main', help='git revision holding the original class')
    parser.add_argument('--source', default='src/personal_agent/quickstart_service.py')
    parser.add_argument('--source-class', default='AgentService')
    parser.add_argument('--attr', action='append', default=[],
                        help='Class=attribute when the service reaches a helper under another name')
    parser.add_argument('helpers', nargs='+', help='path:Class of each helper the methods moved into')
    options = parser.parse_args(argv)

    original = _methods(_class(ast.parse(_source_at(options.base, options.source)), options.source_class))
    with open(options.source, encoding='utf-8') as handle:
        current = _methods(_class(ast.parse(handle.read()), options.source_class))
    names = dict(item.split('=', 1) for item in options.attr)

    problems = []
    checked = 0
    for spec in options.helpers:
        path, class_name = spec.rsplit(':', 1)
        with open(path, encoding='utf-8') as handle:
            helper = _methods(_class(ast.parse(handle.read()), class_name))
        attr = names.get(class_name) or path.rsplit('/', 1)[-1].removesuffix('.py')
        for name, moved in helper.items():
            if name not in original or name == '__init__':
                continue
            checked += 1
            normal = _normal_moved(moved)
            if normal is None:
                problems.append(f'{class_name}.{name}: no `service=self.service` binding as its first statement')
            elif normal != _normal_original(original[name]):
                problems.append(f'{class_name}.{name}: body differs from {options.base}')
            delegate = current.get(name)
            if delegate is None:
                problems.append(f'{options.source_class}.{name}: delegate missing')
            elif not _is_delegate(delegate, attr, name):
                problems.append(f'{options.source_class}.{name}: not a one-line delegate to self.{attr}.{name}')
            elif _signature(delegate) != _signature(original[name]) or not _forwards_every_argument(delegate):
                problems.append(f'{options.source_class}.{name}: delegate signature or forwarding differs')
            elif delegate.decorator_list:
                problems.append(f'{options.source_class}.{name}: delegate gained a decorator')

    for name, func in original.items():
        if name not in current:
            problems.append(f'{options.source_class}.{name}: removed, not delegated')

    for problem in problems:
        print(problem)
    print(f'{checked} moved methods checked, {len(problems)} problems')
    return 1 if problems or not checked else 0


if __name__ == '__main__':
    sys.exit(main())
