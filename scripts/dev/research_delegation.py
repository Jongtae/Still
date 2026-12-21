"""Model-free check of the PROPOSED bounded research delegation (#2089); development process only.

Rules and meaning: docs/goal-execution-contract.en.md#proposed-bounded-research-delegation. This module
decides one question, "is this step inside the delegated research scope?". It starts nothing, stores nothing,
and never decides merge, installation, restart or live observation: those have their own authority.
"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

from .delivery import DeliveryError, DeliveryPlan

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / 'schemas/dev/research-delegation-v1.schema.json'
#: The owner has not adopted the proposal. Adoption changes this line and the contract section together,
#: in an escalated-review pull request the owner merges.
IN_FORCE = False

BUDGET_KEYS = ('worker_runs', 'model_calls', 'wall_clock_minutes', 'api_usd')
_REQUEST_KEYS = {'effect', 'paths', 'data_sources', 'needs'}
#: Never a candidate, whatever ``allowed.paths`` says: a candidate must not change its own authority, the
#: check that reads it, or the evaluation that judges it. Each of these is its own reviewed change.
PROTECTED = (
    'delivery-plan.yaml', 'AGENTS.md', 'CLAUDE.md', 'GEMINI.md', 'GOVERNANCE.md',
    'docs/development-constitution.en.md', 'docs/development-governance.en.md',
    'docs/goal-execution-contract.en.md', 'docs/incremental-delivery.en.md', 'docs/governance/',
    'schemas/dev/', 'scripts/dev/', 'scripts/ci/', '.github/', '.githooks/', '.agents/', '.claude/',
    '.cursor/', '.windsurf/', '.windsurfrules', 'tests/test_research_delegation_2089.py',
    'tests/test_research_tick_2092.py',
    'tests/fixtures/governance/',
    'evals/', 'src/personal_agent/arm_verdict.py',
)


def record_errors(record):
    """Schema and time errors of one record; an empty list means it is well formed, not that it is authorised."""
    from jsonschema import Draft202012Validator

    schema = json.loads(SCHEMA.read_text(encoding='utf-8'))
    errors = [f'{"/".join(map(str, error.absolute_path)) or "record"}: {error.message}'
              for error in Draft202012Validator(schema).iter_errors(record)]
    if errors:
        return sorted(errors)
    starts, expires = _moment(record['starts_at']), _moment(record['expires_at'])
    if starts is None or expires is None:
        errors.append('starts_at and expires_at must be RFC 3339 times with an offset')
    elif expires <= starts:
        errors.append('expires_at must be after starts_at')
    if not all(_amount(record['budget'][key]) for key in BUDGET_KEYS):
        errors.append('budget amounts must be finite')
    if any(_normal(path) is None for path in record['allowed']['paths']):
        errors.append('allowed/paths must be plain repository-relative paths')
    return errors


def _moment(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else None


def _normal(path):
    """The path unchanged when it is a plain repository-relative path, otherwise ``None``."""
    if not isinstance(path, str) or not path or any(char in path for char in '\\*?[\0'):
        return None
    body = path.removesuffix('/')
    if not body or body.startswith('/') or str(PurePosixPath(body)) != body or '..' in body.split('/') or body == '.':
        return None
    return path


def _within(path, scope):
    return path.startswith(scope) if scope.endswith('/') else path == scope


def _protected(path):
    # macOS file systems ignore case, so another spelling is the same file.
    folded = path.casefold()
    return any(_within(folded, item.casefold()) for item in PROTECTED)


def _amount(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def step_refusals(record, request, *, used, now):
    """Every reason this step is outside ``record``; an empty list means it may continue without a new approval.

    ``request``: ``{"effect", "paths", "data_sources", "needs"}``. ``paths`` are the files the candidate changes and
    ``needs`` the worst-case budget of the step. ``used`` is what the delegation has consumed so far; ``None`` or a
    missing amount means unknown, which is never read as zero.
    """
    if record is None:
        return ['no_delegation']
    if not isinstance(record, dict) or record_errors(record):
        return ['invalid_record']
    reasons = []
    if record['state'] != 'active':
        reasons.append('state_' + record['state'])
    if now < _moment(record['starts_at']):
        reasons.append('not_started')
    if now >= _moment(record['expires_at']):
        reasons.append('expired')

    if not isinstance(request, dict) or request.keys() != _REQUEST_KEYS or not all(
            isinstance(request[key], list) for key in ('paths', 'data_sources')) or not isinstance(request['needs'], dict):
        return reasons + ['invalid_request']
    allowed, budget, needs = record['allowed'], record['budget'], request['needs']
    if request['effect'] not in allowed['effects']:
        reasons.append('effect_outside_scope')
    if request['effect'] == 'change_proposal' and not request['paths']:
        reasons.append('paths_missing')
    for path in request['paths']:
        if _normal(path) is None or path.endswith('/'):
            reasons.append('path_invalid')
        elif _protected(path):
            reasons.append('path_protected')
        elif not any(_within(path, scope) for scope in allowed['paths']):
            reasons.append('path_outside_scope')
    if any(source not in allowed['data_sources'] for source in request['data_sources']):
        reasons.append('data_source_outside_scope')

    if needs.keys() != set(BUDGET_KEYS) or not all(_amount(value) for value in needs.values()):
        reasons.append('needs_unknown')
    elif request['effect'] == 'experiment' or any(needs.values()):
        # A step that spends is checked on every total, so an exhausted or unknown one stops it even when the
        # step declares no need of that kind. Submitting finished work spends nothing and is not held back.
        if not any(needs.values()):
            reasons.append('needs_missing')
        used = used if isinstance(used, dict) else {}
        for key in BUDGET_KEYS:
            if not _amount(used.get(key)):
                reasons.append('usage_unknown_' + key)
            elif used[key] + needs[key] > budget[key]:
                reasons.append('budget_exceeded_' + key)
    return list(dict.fromkeys(reasons))


def selected_record(plan_path):
    """The delegation of the plan's selected goal, or ``None``.

    Selection is ``DeliveryPlan.select``: an open issue, a closed program or a record on an unselected iteration
    is never authority.
    """
    item = DeliveryPlan(plan_path).select({})
    return item.get('research_delegation') if item else None


def reviewed_plan(root):
    """``delivery-plan.yaml`` as it is on ``main`` at ``origin`` now, never a working copy or a stale tracking ref."""
    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=True,
                              timeout=60).stdout
    git('fetch', '--quiet', 'origin', 'main')
    return git('show', 'FETCH_HEAD:delivery-plan.yaml')


def check_step(plan_path, request, *, used, now, in_force):
    """``step_refusals`` for the selected goal; everything is refused while the proposal is not adopted."""
    if in_force is not True:
        return ['not_adopted']
    return step_refusals(selected_record(plan_path), request, used=used, now=now)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('request', help='JSON file with effect, paths, data_sources, needs and used')
    args = parser.parse_args(argv)
    try:
        request = json.loads(Path(args.request).read_text(encoding='utf-8'))
        used = request.pop('used', None) if isinstance(request, dict) else None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'delivery-plan.yaml'
            if IN_FORCE:
                path.write_text(reviewed_plan(ROOT), encoding='utf-8')
            refusals = check_step(path, request, used=used, now=datetime.now(timezone.utc), in_force=IN_FORCE)
    except (OSError, ValueError, DeliveryError, subprocess.SubprocessError) as exc:
        refusals = ['unreadable: ' + type(exc).__name__]
    print(json.dumps({'within_scope': not refusals, 'refusals': refusals}))
    return 1 if refusals else 0


if __name__ == '__main__':
    sys.exit(main())
