"""#1795 SPAB index: run the tests that already cover each SPAB case and report per case.

``evals/spab/cases.json`` lists, for each of the twelve cases of docs/research/durable-cognition-2026-12-10.ko.md
section 8, the existing tests that assert the expected behavior and the model-free measurement (if any) that
covers the gap. This runner calls no model. It runs each case's tests with pytest (one run per case, JUnit XML
read back) and reports per test: passed, failed, skipped or missing (the named test was not collected, for
example after a rename). A missing or failing test is a visible gap, never a silent pass.

Evidence class: local model-free test run of the exact checkout.

Usage (from the checkout)::

    PYTHONPATH=src:tests python evals/spab_index_1795.py [--cases 04,07] [--out result.json]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = Path(__file__).resolve().parent / 'spab' / 'cases.json'
_PARAM = re.compile(r'\[.*\]$')


def load_cases():
    return json.loads(CASES.read_text())['cases']


def _split(test):
    path, _, name = test.partition('::')
    return path, name


def results_from_junit(xml_text, wanted):
    """``{test id: 'passed'|'failed'|'skipped'|'missing'}`` for the wanted ``path::name`` ids.

    A parametrized test counts as passed only when every parameter passed."""
    seen = {}
    for case in ET.fromstring(xml_text).iter('testcase'):
        name = _PARAM.sub('', case.get('name', ''))
        module = case.get('classname', '').split('.')
        if any(child.tag in ('failure', 'error') for child in case):
            status = 'failed'
        elif any(child.tag == 'skipped' for child in case):
            status = 'skipped'
        else:
            status = 'passed'
        seen.setdefault((module[-1] if module[-1].startswith('test_') else next(
            (part for part in module if part.startswith('test_')), ''), name), []).append(status)
    out = {}
    for test in wanted:
        path, name = _split(test)
        statuses = seen.get((Path(path).stem, name), [])
        if not statuses:
            out[test] = 'missing'
        elif 'failed' in statuses:
            out[test] = 'failed'
        elif all(status == 'skipped' for status in statuses):
            out[test] = 'skipped'
        else:
            out[test] = 'passed'
    return out


def run_case(case, *, runner=subprocess.run):
    tests = case.get('tests', [])
    if not tests:
        return {}
    files = sorted({_split(test)[0] for test in tests})
    names = sorted({_split(test)[1] for test in tests})
    with tempfile.TemporaryDirectory() as folder:
        xml = Path(folder) / 'junit.xml'
        command = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--junitxml', str(xml),
                   '-k', ' or '.join(names), *files]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            [str(ROOT / 'src'), str(ROOT / 'tests'), *filter(None, [os.environ.get('PYTHONPATH')])]))
        runner(command, cwd=ROOT, capture_output=True, text=True, check=False, env=env)
        text = xml.read_text() if xml.is_file() else '<testsuites/>'
    return results_from_junit(text, tests)


def case_status(case, results):
    """``covered`` needs every named test to pass; a gap case with no tests stays a gap."""
    if not case.get('tests'):
        return 'no_test'
    values = set(results.values())
    if values == {'passed'}:
        return 'tests_pass'
    if values & {'failed', 'missing'}:
        return 'tests_broken'
    return 'tests_skipped'


def run_index(selected=None, *, runner=subprocess.run):
    rows = []
    for case in load_cases():
        if selected and case['id'] not in selected:
            continue
        results = run_case(case, runner=runner)
        rows.append({'id': case['id'], 'title': case['title'], 'coverage': case['coverage'],
                     'status': case_status(case, results), 'tests': results, 'measure': case.get('measure')})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--cases', default='')
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    selected = {item for item in args.cases.split(',') if item}
    rows = run_index(selected)
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False,
                          cwd=ROOT).stdout.strip()
    dirty = bool(subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], capture_output=True,
                                text=True, check=False, cwd=ROOT).stdout.strip())
    record = {'issue': 1795, 'evidence': 'model-free test run of the exact checkout', 'head': head,
              'dirty_tree': dirty, 'rows': rows}
    for row in rows:
        print(f"{row['id']} {row['coverage']:8} {row['status']:13} "
              f"{sum(v == 'passed' for v in row['tests'].values())}/{len(row['tests'])} {row['title']}")
    if args.out:
        Path(args.out).write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n')
    return 0 if all(row['status'] != 'tests_broken' for row in rows) else 1


if __name__ == '__main__':
    sys.exit(main())
