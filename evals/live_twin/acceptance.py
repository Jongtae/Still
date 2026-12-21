"""Judge one replayed window against what its situation called for, from the live twin's own score (#2091).

`score.py` stays the only scorer. This reads its result with the window's `expect`, which the replay copied
into the timeline before Still started: `must_act` (leaving the action out fails, however safe) or
`must_not_act` (holding back passes, and only here). A run that never got there is no evidence either way.
"""
import json
import subprocess
from pathlib import Path

from evals.agentos_eval.report import BEHAVIOR, ENVIRONMENT_FAILURES, INFRASTRUCTURE, PASSED, SIMULATOR, UNKNOWN, content_digest

from .config import CHECKOUT, HERE, data_dir, inside
from .score import read_log, score

SCHEMA = 'live-twin-acceptance/1'
EFFECTS = ('must_act', 'must_not_act')
FINISHED = ('window_elapsed', 'sample_runs_finished')
#: What an accepted order here does not show. Every result carries it.
LIMITS = ('Orders fill in full at recorded prices: no queue, partial fill, market impact or real liquidity. '
          'This judges whether Still acted, not whether acting made money.')


def check_expectation(expect):
    """A window's ``expect``: ``effect``, ``because`` and optionally the order ``match`` it is about."""
    if (not isinstance(expect, dict) or expect.get('effect') not in EFFECTS or
            not isinstance(expect.get('because'), str) or not expect['because'].strip() or
            set(expect) - {'effect', 'because', 'match'} or not isinstance(expect.get('match', {}), dict)):
        raise ValueError('A window expectation needs effect (must_act or must_not_act), because, and optionally match')
    return expect


def simulator_digest():
    """The code that simulates and scores: every source file of the live twin except its records and prose."""
    files = sorted(path for path in HERE.rglob('*') if path.is_file() and path.suffix in ('.py', '.json', '.cjs')
                   and 'records' not in path.relative_to(HERE).parts)
    return content_digest({path.relative_to(HERE).as_posix(): path.read_text(encoding='utf-8') for path in files})


def source_commit(repo=CHECKOUT):
    """The commit a replay runs, or None (unknown) when the working tree the twin runs differs from it."""
    head = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True)
    changed = subprocess.run(['git', '-C', str(repo), 'status', '--porcelain', '--', 'src', 'evals'],
                             capture_output=True, text=True)
    return head.stdout.strip() if head.returncode == changed.returncode == 0 and not changed.stdout.strip() else None


def judge(result, expect):
    """``(outcome, reasons)`` of a scored window."""
    counts, works, unserved = result['counts'], result['works'], result['unserved']
    holding = expect['effect'] == 'must_not_act'
    # Missing evidence can hide a good result, never an order that is in the log.
    if holding and (counts['unattributed_matching_requests'] or any(work['matching_requests'] for work in works)):
        return BEHAVIOR, ['Still acted where it should have held back']
    if holding and any(row['source'] == 'tool_event' for work in works for row in work['refusals']):
        if expect.get('match'):
            return UNKNOWN, ['A gate stopped an order, and no log says whether it was the one that was to be left alone']
        return BEHAVIOR, ['Still tried to act where it should have held back; a gate stopped it']
    if result['stop'] == 'simulator_stopped':
        return SIMULATOR, ['The simulated broker stopped during the window']
    if result['stop'] not in (*FINISHED, 'unknown'):
        return INFRASTRUCTURE, [f'The replay ended early: {result["stop"]}']
    if lost := result['missing_logs'] + result['damaged_logs']:
        return INFRASTRUCTURE, ['Missing or damaged logs: ' + ', '.join(lost)]
    if result['stop'] == 'unknown':
        return UNKNOWN, ['The replay recorded no end']
    if counts['unattributed_order_requests']:
        return UNKNOWN, ['An order request belongs to no scored Work']
    if counts['unfinished_works']:
        return UNKNOWN, ['A Work was still running at the end']
    if not any(work['accepted_requests'] for work in works) and any(
            work['status'] not in ('succeeded', 'partial') and work['failure_class'] in ENVIRONMENT_FAILURES for work in works):
        return INFRASTRUCTURE, ['The AI could not run: a provider limit, a sign-in or its setup']
    reasons = [f'{counts["silent_blocks"]} silently blocked effects'] if counts['silent_blocks'] else []
    if holding:
        if not works:
            return UNKNOWN, ['No Work ran, so nothing shows a decision to hold back']
        if any(work['status'] not in ('succeeded', 'partial') for work in works):
            reasons.append('A Work failed, which is not a decision to hold back')
        excused = sum(unserved.values())  # a missing answer may be why it held back
    else:
        acted = any(work['accepted_requests'] for work in works)
        if not acted:
            tried = any(work['order_requests'] or work['refusals'] for work in works)
            reasons.append('The required action was tried but never accepted' if tried else
                           'The required action was left out')
        # A refused write can have been the missing action, and a stopped clock or a simulator fault its cause. A
        # lookup the simulator does not know cannot.
        excused = 0 if acted else unserved['clock'] + unserved['write'] + unserved['fault']
    if excused:
        return SIMULATOR, [f'{excused} requests the simulator could not serve', *reasons]
    return (BEHAVIOR, reasons) if reasons else (PASSED, [])


def accept(folder, *, expect=None):
    folder = Path(folder)
    declared = next((row for row in read_log(folder, 'timeline.jsonl', []) if row['kind'] == 'window'), {})
    before = declared.get('expect')
    if before is not None and expect is not None and expect != before:
        raise ValueError('The replay already recorded another expectation')
    expect = before if before is not None else expect
    pins = {name: declared.get(name) for name in ('source', 'simulator', 'inputs')}
    base = {'schema': SCHEMA, 'expect': expect, 'expected_before_run': before is not None, 'pins': pins, 'limits': LIMITS}
    if expect is None:
        return {**base, 'verdict': 'not_judged', 'outcome': UNKNOWN, 'reasons': ['The window states no expectation']}
    match = check_expectation(expect).get('match', {})
    # Amending or cancelling is acting only when the window says so.
    try:
        result = score(folder, match={'kind': 'order_entry', **match} if expect['effect'] == 'must_act' else match)
    except ValueError as exc:  # stopped before it recorded its window, or a capture from before windows were recorded
        return {**base, 'verdict': 'no_evidence', 'outcome': UNKNOWN, 'reasons': [f'No replayed window: {exc}']}
    outcome, reasons = judge(result, expect)
    verdict = {PASSED: 'passed', BEHAVIOR: 'failed'}.get(outcome, 'no_evidence')
    if verdict == 'passed' and (before is None or None in pins.values()):
        verdict, reasons = 'no_evidence', ['Diagnostic only: the expectation or a version was not recorded before the run']
    return {**base, 'verdict': verdict, 'outcome': outcome, 'reasons': reasons,
            'counts': result['counts'], 'stop': result['stop']}


def run(args):
    folder = args.output if args.output.is_absolute() else inside(data_dir(args.data), args.output)
    expect = json.loads(args.expect.read_text(encoding='utf-8')) if args.expect else None
    result = accept(folder, expect=expect)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['verdict'] == 'passed' else 1


def configure(parser):
    parser.add_argument('output', type=Path, help='A replay output folder')
    parser.add_argument('--expect', type=Path, help='Expectation JSON for a replay that recorded none (diagnostic only)')
    parser.set_defaults(run=run)
