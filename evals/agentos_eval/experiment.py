"""Freeze an experiment before its runs, and keep count of who has already looked at a held-out case (#2091).

Adapt: the pre-registration this repository already writes by hand (`evals/records/*/README.md`) and the
fields `revise_loop` already froze in `loop.json`, as one checked record. The decision itself stays in
`arm_compare.compare_versioned_text`; nothing here scores a run or calls a model.

A registration carries the digest of its own content. Every arm run under it records that digest, so a
threshold, budget or case list changed later no longer matches the arms and cannot earn a promotion.
"""
import fcntl
import json
import math
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from personal_agent import arm_verdict
from personal_agent.arm_verdict import INSUFFICIENT, PREFERRED

from . import arm_compare, report
from .arm_compare import DECISION_SPLITS, LESS, compare_versioned_text
from .paths import eval_home
from .report import content_digest

SCHEMA = 'experiment-registration/1'
USE_SCHEMA = 'heldout-use/1'
#: Every field is required, so nothing about the question is decided after the results.
FIELDS = ('cause', 'change', 'target_path', 'measure', 'tolerances', 'splits', 'scenario_ids', 'epochs',
          'min_trials', 'effect', 'max_worker_runs', 'stopping_rule')


def evaluator():
    """The code that decides: a comparison made by other code is another experiment."""
    return content_digest({name: Path(module.__file__).read_text(encoding='utf-8')
                           for name, module in (('arm_compare', arm_compare), ('arm_verdict', arm_verdict),
                                                ('experiment', sys.modules[__name__]), ('report', report))})


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def register(fields, *, registered_at):
    """A frozen registration. ``effect`` is the smallest gain worth adopting, in the target's own unit."""
    if not isinstance(fields, dict) or fields.keys() != set(FIELDS):
        raise ValueError('A registration needs exactly: ' + ', '.join(FIELDS))
    text = ('cause', 'change', 'target_path', 'measure', 'stopping_rule')
    if any(not isinstance(fields[key], str) or not fields[key].strip() for key in text):
        raise ValueError('Registration text fields must be non-empty: ' + ', '.join(text))
    tolerances, splits, ids = fields['tolerances'], fields['splits'], fields['scenario_ids']
    if not isinstance(tolerances, dict) or not tolerances or any(not _number(v) or v < 0 for v in tolerances.values()):
        raise ValueError('A registration needs finite, non-negative tolerances')
    if fields['measure'] in LESS and ('passed' not in tolerances or len(tolerances) < 2):
        raise ValueError(f'{fields["measure"]} needs a margin for passed and at least one more guard measure')
    if set(tolerances) & set(LESS):
        raise ValueError('A guard measure cannot be one of ' + ', '.join(LESS))
    if not isinstance(splits, list) or not splits or len(set(splits)) != len(splits) or not set(splits) <= set(DECISION_SPLITS):
        raise ValueError('Registered splits must be distinct names from ' + ', '.join(DECISION_SPLITS))
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        raise ValueError('A registration needs distinct scenario ids')
    if any(type(fields[key]) is not int or fields[key] < 1 for key in ('epochs', 'min_trials', 'max_worker_runs')):
        raise ValueError('Epochs, min_trials and max_worker_runs must be positive integers')
    if not 2 <= fields['min_trials'] <= fields['epochs']:
        raise ValueError('min_trials must be at least 2 and at most the epochs')
    if not _number(fields['effect']) or fields['effect'] < 0:
        raise ValueError('The registered effect must be a finite, non-negative number')
    body = {'schema': SCHEMA, **json.loads(json.dumps(fields)), 'evaluator': evaluator(),
            'registered_at': registered_at}
    return {**body, 'digest': content_digest(body)}


def verify(registration):
    """The registration unchanged since it was made; refuses one whose content no longer matches its digest."""
    if not isinstance(registration, dict) or registration.get('schema') != SCHEMA:
        raise ValueError('Expected an experiment-registration/1 record')
    body = {key: value for key, value in registration.items() if key != 'digest'}
    if content_digest(body) != registration.get('digest'):
        raise ValueError('The registration was changed after it was made')
    return registration


def _ledger(registration):
    return eval_home() / 'experiment-runs' / registration['digest'].removeprefix('sha256:')


def _entries(folder):
    # An unreadable entry may hold spent runs or an earlier look; it must stop the reader, not be skipped.
    return [json.loads(path.read_text(encoding='utf-8')) for path in sorted(folder.glob('*.json'))]


def _add(folder, entry):
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, suffix='.json', delete=False) as output:
        output.write(json.dumps(entry, indent=2) + '\n')
    return Path(output.name)


@contextmanager
def _locked(folder):
    """One process at a time over a ledger folder, as `budget.JudgeBudget` does over its file."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # closing the file releases it
        yield


def reserve(registration, runs, *, role, text_digest):
    """Charge an arm's runs to the registered cap before it starts; one that dies keeps its charge."""
    folder = _ledger(registration)
    with _locked(folder):
        spent = sum(entry['worker_runs'] for entry in _entries(folder))
        if spent + runs > registration['max_worker_runs']:
            raise ValueError(f'This arm needs {runs} worker runs; {registration["max_worker_runs"] - spent} of the '
                             f'registered {registration["max_worker_runs"]} remain')
        return _add(folder, {'role': role, 'text_digest': text_digest, 'worker_runs': runs, 'run_id': None})


def settle(path, run_id, runs):
    with _locked(path.parent):
        entry = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps({**entry, 'run_id': run_id, 'worker_runs': max(runs, entry['worker_runs'])},
                                   indent=2) + '\n', encoding='utf-8')


def _run_ids(arm):
    return {arm.get('run_id'), *arm.get('merged_runs', [])}


def compare(registration, baseline, candidates, *, meta, equal_retries):
    """Decide with the registered rule only; the caller cannot pass another target, tolerance, split or bar."""
    verify(registration)
    result = compare_versioned_text(
        baseline, candidates, meta=meta, target=registration['measure'], tolerances=registration['tolerances'],
        equal_retries=equal_retries, min_trials=registration['min_trials'], splits=tuple(registration['splits']))
    arms = [baseline, *candidates.values(), *([equal_retries] if equal_retries is not None else [])]
    blocked = []
    if registration['evaluator'] != evaluator():
        blocked.append('The evaluator changed after registration; register again and rerun every arm')
    if any(arm.get('registration') != registration['digest'] for arm in arms):
        blocked.append('An arm was not run under this registration')
    if sorted(baseline['scenario_ids']) != sorted(registration['scenario_ids']):
        blocked.append('The arms ran other scenarios than registered')
    if any(arm.get('target_path') != registration['target_path'] for arm in arms):
        blocked.append('The arms revised another text than registered')
    cells = len(registration['scenario_ids']) * registration['epochs']
    if any(len(arm['records']) != cells for arm in arms[:1 + len(candidates)]):
        blocked.append('An arm has more or fewer runs than registered')
    shown = set().union(*map(_run_ids, arms))
    with _locked(_ledger(registration)):
        finished = {entry['run_id'] for entry in _entries(_ledger(registration))} - {None}
    if hidden := finished - shown:
        blocked.append(f'{len(hidden)} finished arms of this registration are not in the comparison')
    if shown - finished:
        blocked.append('An arm has no entry in this registration\'s run ledger')
    spent = [(arm.get('cost') or {}).get('worker_runs') for arm in arms]
    if any(type(runs) is not int for runs in spent) or sum(spent) > registration['max_worker_runs']:
        blocked.append('The arms used more worker runs than registered, or an unknown number')
    for row in result['candidates'].values():
        short = [f'{registration["measure"]} gains less than the registered effect against {label} on {part}'
                 for label, deltas in row['against'].items() for part in registration['splits']
                 if deltas[part][registration['measure']] is None or
                 deltas[part][registration['measure']] < registration['effect'] - 1e-9]
        if row['verdict'] == PREFERRED and (blocked or short):
            row.update(verdict=INSUFFICIENT, preferred=False, reasons=blocked + short)
    heldout = heldout_use([baseline, *candidates.values()], meta)
    for row in result['candidates'].values():
        # A verdict on dev alone, or on held-out cases already looked at, is evidence for the next step only.
        row['final_claim'] = row['preferred'] and heldout is not None and heldout['status'] == 'fresh'
    return {**result, 'registration': registration['digest'], 'registration_blocked': blocked, 'heldout': heldout}


def _uses(target_path):
    from .revise import _slug
    return eval_home() / 'heldout-uses' / _slug(target_path)


def looked_at(target_path, idents):
    """Which of these cases an earlier held-out result for the same target text already showed, in any version."""
    return {ident for entry in _entries(_uses(target_path)) for ident in entry['cases']} & set(idents)


def heldout_use(arms, meta, *, now=None):
    """Record that these arms' held-out results were looked at, and say whether they were still unseen.

    ``fresh``: no earlier look at any of these exact cases for the same target text. ``reused``: an earlier
    look exists, so the result is validation evidence, not a final claim. ``unknown``: a case's content or the
    run is not recorded; the look still counts for later ones. Looks from before #2091 are not counted. Looking again at the same runs, or some of them, is the same look. A case whose content changed is new.
    """
    cases, runs, targets = {}, set(), set()
    for arm in arms:
        targets.add(arm.get('target_path'))
        runs.add(arm.get('run_id'))  # a merge only fills lost cells, so it is the same look
        for ident in arm['scenario_ids']:
            row = meta.get(ident) or {}
            if row.get('source') != 'local' and row.get('split') == 'heldout':
                cases[ident] = ((arm.get('pins') or {}).get('scenarios') or {}).get(ident)
    if not cases:
        return None
    if len(targets) != 1 or None in targets:
        return {'status': 'unknown', 'cases': len(cases), 'earlier_looks': None}
    target = targets.pop()
    folder, known = _uses(target), None not in cases.values() and None not in runs
    runs.discard(None)

    def seen(entry):
        # A case whose version either look did not record counts as the same case.
        return any(ident in entry['cases'] and (None in (digest, entry['cases'][ident]) or digest == entry['cases'][ident])
                   for ident, digest in cases.items())

    with _locked(folder):
        earlier = 0
        for entry in _entries(folder):
            if known and entry['status'] != 'unknown' and runs <= set(entry['runs']):
                return {'status': entry['status'], 'cases': len(cases), 'earlier_looks': entry['earlier_looks']}
            earlier += seen(entry)
        status = 'reused' if earlier else 'fresh' if known else 'unknown'
        entry = {'schema': USE_SCHEMA, 'target_path': target, 'runs': sorted(runs), 'cases': cases, 'status': status,
                 'earlier_looks': earlier, 'looked_at': (now or datetime.now(timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')}
        _add(folder, entry)
    return {'status': status, 'cases': len(cases), 'earlier_looks': earlier}


def load(path):
    return verify(json.loads(Path(path).expanduser().read_text(encoding='utf-8')))
