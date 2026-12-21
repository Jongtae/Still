"""One bounded research step, then exit (#2092); development process only, no timer and no model of its own.

    python3 -m scripts.dev.research_tick status
    python3 -m scripts.dev.research_tick plan [experiment.json]     # the next step and what refuses it; writes nothing
    python3 -m scripts.dev.research_tick run [experiment.json]      # take that step; without a file, the open experiment
    python3 -m scripts.dev.research_tick pause --by owner|session --note <why>
    python3 -m scripts.dev.research_tick resume --by owner|session [--changed <what changed>] [<experiment>]
    python3 -m scripts.dev.research_tick close <experiment> --note <why>
    python3 -m scripts.dev.research_tick settle <experiment> --worker-runs <n> --note <how it is known>
    python3 -m scripts.dev.research_tick adopted <experiment> --merge <sha> [--retire]

Whether a step may run is ``research_delegation.check_step`` on the reviewed plan, asked before an experiment is
selected, again before its runner starts, and again while it runs. While that proposal is not in force every ``run``
is refused before it reads or writes anything. A run the owner asked for directly is NOT served here: no local file,
flag or GitHub comment can show that the owner, rather than a session, wrote it. Use the runners themselves then.

An experiment is one JSON file (``check_spec``; ``tests/test_research_tick_2092.py`` has examples)::

    {"schema": "research-experiment/1", "finding": <intake finding>, "implementation": "Adopt" | "Adapt" | "Build" | "N/A",
     "note": "why this experiment", "recheck": <intake recheck>, "paths": [<changed files>], "data_sources": [...],
     "registration": "<experiment-registration/1 file>",        # text only
     "steps": [{"id": "...", "kind": <KINDS>, "needs": {<budget keys, worst case>}, ...}]}

- text (``agentos_eval revise``): ``arm`` steps with ``role`` current, candidate (``candidate``: its text file) and
  equal_retries, each with ``sweep_args`` and optional ``lines``; then one ``compare``.
- code: ``tests`` steps with ``commit`` ("base" or a full sha), ``tests``, ``expect`` "pass" or "fail" and, when the
  candidate changes a test file, ``tests_from``, the commit whose test files both sides use.
- twin: ``twin`` steps with ``commit``, ``data``, ``live`` (absolute paths), ``seed``, ``day``, ``window`` and
  ``expect`` "passed" or "failed", the ``live_twin accept`` verdict.

Code and twin steps come in pairs: the same check on the base and on the candidate, where the candidate must pass and
the base must fail at least once. A base that passes too is a guard, and enough for the removal of a workaround.

The base is the reviewed commit the tick ran from when it selected the experiment; every runner works in a fresh
clone of an exact commit. State is one JSON checkpoint per experiment under ``$AGENTOS_EVAL_HOME/research-ticks/``.
"""
import argparse
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import threading
import time
from typing import Callable
import xml.etree.ElementTree as ElementTree

from . import bounded_run, research_delegation as delegation
from .delivery import DeliveryError, DeliveryPlan

ROOT = delegation.ROOT
sys.path[:0] = [entry for entry in (str(ROOT / 'evals'), str(ROOT / 'src'), str(ROOT)) if entry not in sys.path]
from agentos_eval import arm_run, experiment, intake, revise  # noqa: E402
from agentos_eval.arm_compare import text_digest  # noqa: E402
from agentos_eval.paths import LIVE_DATA, eval_home  # noqa: E402
from agentos_eval.report import content_digest, file_digest  # noqa: E402

SPEC, STATE, HANDOFF = 'research-experiment/1', 'research-tick/1', 'research-tick-handoff/1'
KEYS = delegation.BUDGET_KEYS
KINDS = {'arm': ({'role', 'sweep_args'}, {'candidate', 'lines'}), 'compare': (set(), set()),
         'tests': ({'commit', 'tests', 'expect'}, {'tests_from'}),
         'twin': ({'commit', 'data', 'live', 'seed', 'day', 'window', 'expect'}, set())}
SPENDS = ('arm', 'twin')
WINDOW = ('data', 'live', 'seed', 'day', 'window')
#: What the interpreter of each runner must be able to import; no one environment here has all of it.
MODULES = {'arm': 'inspect_ai', 'tests': 'pytest', 'twin': 'time_machine'}
#: How long a step may queue for the machine-wide lock. Nothing has started then, so nothing is charged.
QUEUE_SECONDS = 1800
#: Which runners answer which intake route. A route missing here has none: observe, evaluator_change.
ROUTES = {'revise': {'arm', 'compare'}, 'worktree_tests': {'tests', 'twin'}, 'integration_spike': {'tests', 'twin'},
          'removal_comparison': set(KINDS), 'live_twin': {'tests', 'twin'}}
#: C6 class of what each runner shows.
CLASSES = {'arm': 'sandbox world', 'compare': 'sandbox world', 'tests': 'local deterministic', 'twin': 'sandbox world'}
#: The sweep options a step may use. The rest are refused: an API-billed route, another reporting form, a world, or
#: an option added later that nobody has looked at yet.
SWEEP_FLAGS = {'--worker', '--worker-model', '--worker-effort', '--engine-transport', '--instances', '--epochs', '--seed',
               '--scenarios', '--judge', '--judge-seed', '--max-judge-calls', '--turn-timeout', '--judgment-timeout'}
#: Percent of each Codex plan window left to the live Still, by window length in minutes (the lane rule: 80 % and 85 %).
LIVE_RESERVE = {300: 20, 10080: 15}
METER_MAX_AGE = timedelta(minutes=5)
RECHECK_SECONDS = 300
#: A step cut off by a crash runs again once by itself; after that somebody has to say what changed.
MAX_CRASHES = 2
MACHINE = Path.home() / '.claude/skills/parallel-lanes'
_LIMIT = re.compile(r'^STOPPED: a subscription usage limit', re.M)


class Refused(Exception):
    """Nothing consequential happens now; ``reasons`` say why."""

    def __init__(self, *reasons):
        super().__init__(', '.join(reasons))
        self.reasons = list(reasons)


@dataclass
class Setup:
    """What a tick reads from outside. ``main`` builds the only real one; tests build theirs on another repository."""
    repo: Path
    in_force: bool
    main: Callable        # () -> (text of delivery-plan.yaml, commit), both as reviewed on main now
    now: Callable         # () -> aware datetime
    meter: Callable       # () -> {'read_at': datetime, 'windows': [{'minutes', 'used_percent', 'resets_at'}]} or None
    python: Callable      # (kind of step) -> interpreter that can run it, or None
    machine_lock: tuple = ()      # command prefix that queues for the machine-wide lock
    recheck_seconds: float = RECHECK_SECONDS

    def __post_init__(self):
        self.repo = Path(self.repo).resolve()
        if self.repo == ROOT and self.in_force is not delegation.IN_FORCE:
            raise ValueError('A synthetic authorisation never runs on the real checkout')


# --- the experiment file --------------------------------------------------------------------------

def _need(condition, message):
    if not condition:
        raise ValueError(message)


def _options(sweep_args):
    """The sweep options of an arm as ``{flag: value}``."""
    _need(isinstance(sweep_args, list) and all(isinstance(arg, str) for arg in sweep_args), 'sweep_args is a list of text')
    options, rest = {}, list(sweep_args)
    while rest:
        flag, joined, value = rest.pop(0).partition('=')
        _need(flag in SWEEP_FLAGS, f'Sweep option not supported by the tick: {flag}')
        _need(joined or rest, f'{flag} needs a value')
        _need(flag not in options, f'{flag} is given twice')
        options[flag] = value if joined else rest.pop(0)
        _need(not options[flag].startswith('--'), f'{flag} needs a value')
    return options


def _check_arm(step, registration):
    options, needs = _options(step['sweep_args']), step['needs']
    _need(step['role'] in ('current', 'candidate', 'equal_retries'), 'Unknown arm role')
    _need((step['role'] == 'candidate') == ('candidate' in step), 'Exactly a candidate arm names its candidate file')
    _need(step['role'] != 'candidate' or 'lines' not in step, 'The candidate file already names its lines')
    _need(step.get('lines') is None or re.fullmatch(r'\d+-\d+', str(step['lines'])), 'lines is A-B')
    _need(options.get('--worker', 'codex') == 'codex', 'Only the Codex subscription has a usage reading, so only it is run')
    judge = options.get('--judge', 'none')
    _need(judge == 'none' or judge.split(':')[:2] == ['subscription-cli', 'codex'], 'An API-billed judge is not run')
    ids, epochs = arm_run._check_plan(registration, step['sweep_args'], step['role'], registration['target_path'])
    _need(needs['worker_runs'] >= len(ids) * epochs, f'Step {step["id"]} runs {len(ids) * epochs} worker runs')
    calls = options.get('--max-judge-calls', '')
    _need(judge == 'none' or calls.isdecimal(), 'A judged arm caps --max-judge-calls')
    # Still's own Judgment AI is qualified and used in every sandbox, and no record counts those calls.
    _need(needs['model_calls'] > (0 if judge == 'none' else int(calls)),
          'model_calls leaves no room for the Judgment AI of the sandboxes beside --max-judge-calls')


def _check_commits(step):
    for key in ('commit', 'tests_from'):
        value = step.get(key, 'base')
        _need(value == 'base' or isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value),
              f'{key} is "base" or a full commit id')
    if step['kind'] == 'tests':
        _need(step['expect'] in ('pass', 'fail'), 'expect is pass or fail')
        _need(isinstance(step['tests'], list) and step['tests'] and all(
            isinstance(item, str) and delegation._normal(item.partition('::')[0]) and item.startswith('tests/')
            for item in step['tests']), 'tests lists files under tests/')
    else:
        _need(step['expect'] in ('passed', 'failed'), 'expect is passed or failed')
        _need(all(isinstance(step[key], str) and step[key] and not step[key].startswith('-')
                  for key in ('data', 'live', 'seed', 'day', 'window')), 'A twin step names its inputs as text')
        _need(all(Path(step[key]).expanduser().is_absolute() for key in ('data', 'live')), 'data and live are absolute paths')
        _need(not _is_live(step['live']) and not _is_live(step['data']), 'A replay reads a capture, never the live store')


def _is_live(value, live=None):
    """Whether a path is in the live store under any spelling: macOS ignores case, and a link has another name."""
    live, path = Path(live or LIVE_DATA).resolve(), Path(value).expanduser().resolve()
    same = any(str(item).casefold() == str(live).casefold() or item.exists() and live.exists() and item.samefile(live)
               for item in (path, *path.parents))
    store = live / 'private/quickstart.db'
    return same or path.exists() and store.exists() and path.samefile(store)


def _check_pairs(spec):
    """Each check runs the same way on the base and on the candidate, so passing says something about the change."""
    pairs, good = {}, {'tests': 'pass', 'twin': 'passed'}
    for step in spec['steps']:
        what = [step['kind'], *(step.get(key) for key in (('tests', 'tests_from') if step['kind'] == 'tests' else WINDOW))]
        side = 'base' if step['commit'] == 'base' else 'candidate'
        pair = pairs.setdefault(json.dumps(what), {})
        _need(side not in pair, 'Two steps run the same check on the same commit')
        pair[side] = step['expect'] == good[step['kind']]
        if step['kind'] == 'tests':
            _need('tests_from' in step or not {item.partition('::')[0] for item in step['tests']} & set(spec['paths']),
                  'A candidate that changes a test file names tests_from, so both sides run the same test')
    _need(all(pair.keys() == {'base', 'candidate'} for pair in pairs.values()),
          'Every check runs on the base and on the candidate')
    _need(all(pair['candidate'] for pair in pairs.values()), 'The candidate is expected to pass')
    _need(spec['finding']['kind'] == 'workaround' or not all(pair['base'] for pair in pairs.values()),
          'At least one check fails on the base, or nothing shows an improvement')


def _sources(steps):
    """The data sources the steps really read, by the names the delegation uses."""
    used = set()
    for step in steps:
        if step['kind'] == 'twin':
            used.add('owner_replay')
        elif step['kind'] == 'arm':
            used.add('synthetic_scenarios')
            if {'--seed', '--judge-seed'} & _options(step['sweep_args']).keys():
                used.add('owner_seed')
    return used


def check_spec(spec):
    """Raise ``ValueError`` unless ``spec`` is one experiment this tick can run; returns its registration or ``None``."""
    keys = {'schema', 'finding', 'implementation', 'note', 'recheck', 'paths', 'data_sources', 'steps'}
    _need(isinstance(spec, dict) and keys <= spec.keys() <= keys | {'registration'} and spec['schema'] == SPEC,
          'Expected a research-experiment/1 file')
    intake.check_finding(spec['finding'])
    _need(all(isinstance(spec[key], list) and all(isinstance(item, str) for item in spec[key])
              for key in ('paths', 'data_sources')) and spec['paths'], 'paths and data_sources are lists of text')
    steps = spec['steps']
    _need(isinstance(steps, list) and steps and all(isinstance(step, dict) and step.get('kind') in KINDS for step in steps),
          'steps lists known kinds')
    for step in steps:
        required, optional = KINDS[step['kind']]
        required = required | {'id', 'kind', 'needs'}
        _need(required <= step.keys() <= required | optional, f'A {step["kind"]} step has missing or unknown fields')
        _need(isinstance(step['id'], str) and re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,39}', step['id']), 'A step id is a slug')
        needs = step['needs']
        _need(isinstance(needs, dict) and needs.keys() == set(KEYS) and all(map(delegation._amount, needs.values())),
              'needs gives every budget amount')
        _need(needs['wall_clock_minutes'] > 0, 'Every step has a time limit')
        _need(needs['api_usd'] == 0, 'The tick runs subscription routes only; it spends no API money')
        _need(step['kind'] != 'twin' or needs['worker_runs'] > 0, 'A replay needs worker runs')
        _need(step['kind'] in SPENDS or needs['worker_runs'] == needs['model_calls'] == 0,
              f'A {step["kind"]} step calls no model')
    _need(len({step['id'] for step in steps}) == len(steps), 'Step ids are distinct')
    registration = None
    if any(step['kind'] in ('arm', 'compare') for step in steps):
        _need('registration' in spec, 'A text experiment names its registration')
        registration = experiment.load(spec['registration'])
        _need(steps[-1]['kind'] == 'compare' and all(step['kind'] == 'arm' for step in steps[:-1]),
              'A text experiment is its arms and then one compare')
        roles = [step.get('role') for step in steps[:-1]]
        _need(roles.count('current') == roles.count('equal_retries') == 1 and 'candidate' in roles,
              'A comparison needs one current arm, one equal_retries arm and a candidate')
        for step in steps[:-1]:
            _check_arm(step, registration)
        _need(spec['paths'] == [registration['target_path']], 'paths is exactly the registered target text')
    else:
        _need('registration' not in spec, 'Only a text experiment has a registration')
        for step in steps:
            _check_commits(step)
        commits = {step['commit'] for step in steps}
        _need('base' in commits and len(commits) == 2, 'Run the base and exactly one candidate commit')
        _need({step.get('tests_from', 'base') for step in steps} <= commits, 'tests_from is the base or the candidate')
        _check_pairs(spec)
    _need(_sources(steps) <= set(spec['data_sources']),
          'data_sources leaves out what the steps read: ' + ', '.join(sorted(_sources(steps) - set(spec['data_sources']))))
    return registration


# --- checkpoints and the budget -------------------------------------------------------------------

def _home():
    return revise._outside_repo(eval_home() / 'research-ticks')


def _folder(ident):
    return _home() / 'work' / ident


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, suffix='.tmp', delete=False) as staged:
        staged.write(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
        staged.flush()
        os.fsync(staged.fileno())
    os.replace(staged.name, path)


def _read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None


def experiments():
    """Every checkpoint, oldest first. A damaged one raises: it may hold spent budget."""
    found = experiment._entries(_home() / 'experiments')
    _need(all(isinstance(item, dict) and item.get('schema') == STATE for item in found), 'Unreadable checkpoint')
    return sorted(found, key=lambda item: item['selected_at'])


def _save(state):
    _write(_home() / 'experiments' / f'{state["id"]}.json', state)


def usage(program):
    """What the program has used and holds reserved. ``None`` is unknown and stops further spending."""
    total = dict.fromkeys(KEYS, 0)
    for state in experiments():
        for attempt in state['attempts'] if state['program'] == program else ():
            charged = attempt['used'] or attempt['reserved']
            for key in KEYS:
                total[key] = None if None in (total[key], charged[key]) else round(total[key] + charged[key], 4)
    return total


def _settle(attempt, observed, minutes, floor=False):
    """Replace a reservation by what was observed. What was not observed keeps the worst case and is named.

    A twin replay is the one runner nothing holds to its reserved worker runs, so there an unseen number is unknown.
    With ``floor`` the runs and calls observed are only the least that were made.
    """
    observed = {'api_usd': 0, 'wall_clock_minutes': minutes, **observed}
    if attempt['kind'] not in SPENDS:
        observed.update(worker_runs=0, model_calls=0)
    elif floor:
        attempt['at_least'] = {key: observed.pop(key) for key in ('worker_runs', 'model_calls') if observed.get(key) is not None}
    attempt['unobserved'] = [key for key in KEYS if observed.get(key) is None]
    attempt['used'] = {key: attempt['reserved'][key] if key in attempt['unobserved'] else observed[key] for key in KEYS}
    for key, least in attempt.get('at_least', {}).items():
        attempt['used'][key] = max(attempt['used'][key], least)
    if attempt['kind'] == 'twin' and 'worker_runs' in attempt['unobserved']:
        attempt['used']['worker_runs'] = None


@contextmanager
def _owned(finding):
    """The one tick working on this candidate. The runner inherits the lock, so it outlives a killed tick."""
    folder = _home() / 'locks'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (folder / content_digest(intake._key(finding))[7:23]).open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('owned_by_another_tick') from None
        yield handle.fileno()


def _paused():
    return _read(_home() / 'paused.json')


def _capacity(setup):
    """Refuse a run that calls a subscription while its limit is reached, near, or not known."""
    limit, now = _read(_home() / 'limit.json'), setup.now()
    if limit:
        if limit['resets_at'] is None:
            raise Refused('subscription_limit_reset_unknown')
        if now < datetime.fromisoformat(limit['resets_at']):
            raise Refused('subscription_limit_until ' + limit['resets_at'])
    meter, now = setup.meter(), setup.now()     # in this order: a reading takes time and is stamped when it ends
    if not meter or not meter['windows'] or not timedelta(0) <= now - meter['read_at'] <= METER_MAX_AGE:
        raise Refused('capacity_unknown')
    for window in meter['windows']:
        if (window['resets_at'] is None or window['resets_at'] > now) and \
                window['used_percent'] >= 100 - LIVE_RESERVE.get(window['minutes'], max(LIVE_RESERVE.values())):
            raise Refused(f'live_reserve_{window["minutes"]}_minutes')


def _record_limit(setup, ident):
    now, meter = setup.now(), setup.meter()
    resets = [window['resets_at'] for window in (meter or {'windows': []})['windows']
              if window['used_percent'] >= 100 and window['resets_at'] and window['resets_at'] > now]
    _write(_home() / 'limit.json', {'hit_at': now.isoformat(), 'seen_in': ident,
                                    'resets_at': max(resets).isoformat() if resets else None})


# --- authority ------------------------------------------------------------------------------------

def _git(repo, *args):
    done = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise ValueError(f'git {args[0]} failed: {done.stderr.strip()[:200]}')
    return done.stdout.strip()


class Scope:
    """The reviewed plan as it is on main now, and the one check every transition goes through."""

    def __init__(self, setup):
        if setup.in_force is not True:
            raise Refused('not_adopted')
        self.setup = setup
        try:
            self.text, self.main = setup.main()
            self.item = self._plan(lambda path: DeliveryPlan(path).select({}))
        except (OSError, ValueError, DeliveryError, subprocess.SubprocessError) as exc:
            raise Refused('unreadable: ' + type(exc).__name__) from None
        if not self.item or not self.item.get('research_delegation'):
            raise Refused('no_delegation')
        self.program, self.record = self.item['id'], self.item['research_delegation']

    def _plan(self, use):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'delivery-plan.yaml'
            path.write_text(self.text, encoding='utf-8')
            return use(path)

    def refusals(self, request, used):
        return self._plan(lambda path: delegation.check_step(path, request, used=used, now=self.setup.now(),
                                                             in_force=self.setup.in_force))

    def checkout(self):
        """The reviewed commit this tick runs from; the evaluation must not hold a candidate's edits."""
        if _git(self.setup.repo, 'status', '--porcelain'):
            raise Refused('checkout_not_clean')
        head = _git(self.setup.repo, 'rev-parse', 'HEAD')
        if subprocess.run(['git', '-C', str(self.setup.repo), 'merge-base', '--is-ancestor', head, self.main],
                          capture_output=True).returncode:
            raise Refused('checkout_not_reviewed')
        return head


def _request(spec, step):
    return {'effect': 'experiment', 'paths': spec['paths'], 'data_sources': spec['data_sources'], 'needs': step['needs']}


def _idle(scope):
    """Why nothing runs when no experiment is given or open."""
    needs = {**dict.fromkeys(KEYS, 0), 'wall_clock_minutes': 0.001}
    request = {'effect': 'experiment', 'paths': [], 'data_sources': [], 'needs': needs}
    raise Refused(*(scope.refusals(request, usage(scope.program)) or ['no_input']))


def _check_changes(repo, spec, base):
    """The commits change nothing but the declared paths, which is what the delegation was asked about."""
    for commit in {step.get(key, 'base') for step in spec['steps'] for key in ('commit', 'tests_from')} - {'base'}:
        changed = _git(repo, 'diff', '--name-only', '--no-renames', '-z', base, commit).split('\0')
        if undeclared := sorted(set(changed) - {''} - set(spec['paths'])):
            raise Refused(f'undeclared_changes: {len(undeclared)} files, such as {undeclared[0]}')


# --- runners --------------------------------------------------------------------------------------

def _clone(setup, step, base, target):
    """A fresh clone of the exact commit, with no way back to the owner's remotes."""
    shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    commit = base if step.get('commit', 'base') == 'base' else step['commit']
    subprocess.run(['git', 'clone', '--quiet', '--shared', '--no-checkout', str(setup.repo), str(target)],
                   check=True, capture_output=True, timeout=600)
    _git(target, 'remote', 'remove', 'origin')
    _git(target, 'checkout', '--quiet', '--detach', commit)
    if 'tests_from' in step:
        _git(target, 'checkout', '--quiet', base if step['tests_from'] == 'base' else step['tests_from'], '--',
             *sorted({item.partition('::')[0] for item in step['tests']}))
    return commit


def _environment(clone):
    """No API key and no eval setting from outside: a billed route or another condition cannot slip in."""
    env = {key: value for key, value in os.environ.items()
           if not re.search(r'API_?KEY|TOKEN|SECRET|PASSWORD', key, re.I) and not key.startswith('AGENTOS_')}
    return {**env, 'AGENTOS_EVAL_HOME': str(eval_home()), 'PYTHONPATH': os.pathsep.join(
        (str(clone / 'src'), str(clone / 'evals'), str(clone))), 'PYTHONDONTWRITEBYTECODE': '1',
        bounded_run.RUN_PREFIX + 'TICK': '1'}


def _artifact(state, step, number):
    if step['kind'] == 'twin':
        return Path(step['data']).expanduser().resolve() / 'research-ticks' / f'{state["id"]}-{number}'
    return _folder(state['id']) / f'attempt-{number}.{"xml" if step["kind"] == "tests" else "json"}'


def _interpreter(kind):
    """The first of this Python and the evaluation venv (``scripts/dev/eval_env.sh``) that has the runner's module."""
    module = MODULES.get(kind, 'json')
    for python in (sys.executable, str(eval_home() / 'venv/bin/python')):
        if Path(python).exists() and subprocess.run([python, '-c', f'import {module}'], capture_output=True,
                                                    timeout=120).returncode == 0:
            return python
    return None


def _python(setup, step):
    python = setup.python(step['kind'])
    if not python:
        raise Refused(f'no_python_with_{MODULES[step["kind"]]}')
    return python


def _command(state, step, artifact, python):
    """The runner's own command line."""
    files = _folder(state['id']) / 'files'
    if step['kind'] == 'arm':
        chosen = (['--candidate', str(files / f'{step["id"]}.txt')] if step['role'] == 'candidate' else
                  ['--current', '--target', state['spec']['paths'][0],
                   *(['--lines', step['lines']] if step.get('lines') else []),
                   *(['--equal-retries'] if step['role'] == 'equal_retries' else [])])
        return [python, '-m', 'agentos_eval', 'revise', 'arm', *chosen, '--out', str(artifact), '--registration',
                str(files / 'registration.json'), '--', *step['sweep_args'], '--no-local']
    if step['kind'] == 'compare':
        done = {attempt['step']: attempt['artifact'] for attempt in state['attempts'] if attempt['state'] == 'done'}
        by_role = {role: [arm['id'] for arm in state['spec']['steps'] if arm.get('role') == role]
                   for role in ('current', 'candidate', 'equal_retries')}
        return [python, '-m', 'agentos_eval', 'revise', 'compare', '--baseline', done.get(by_role['current'][0], '<arm>'),
                *(word for ident in by_role['candidate'] for word in ('--candidate', f'{ident}={done.get(ident, "<arm>")}')),
                '--equal-retries', done.get(by_role['equal_retries'][0], '<arm>'),
                '--registration', str(files / 'registration.json'), '--out', str(artifact)]
    if step['kind'] == 'tests':
        return [python, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', f'--junitxml={artifact}', *step['tests']]
    return [python, '-m', 'evals.live_twin', '--data', step['data'], 'replay', step['live'], step['seed'],
            step['day'], str(artifact), '--window', step['window']]


def _arm_evidence(setup, state, step, artifact):
    arm = json.loads(artifact.read_text(encoding='utf-8'))
    registration = experiment.load(_folder(state['id']) / 'files' / 'registration.json')
    settled = {entry['run_id'] for entry in experiment._entries(experiment._ledger(registration))}
    expected = {'schema': 'revision-arm/1', 'role': step['role'], 'registration': registration['digest'],
                'git_head': state['base'], 'target_path': registration['target_path'],
                'sweep_args': [*step['sweep_args'], '--no-local']}
    if step['role'] == 'candidate':
        expected['text_digest'] = state['pins'][step['id']]
    wrong = [key for key, value in expected.items() if arm.get(key) != value]
    if (arm.get('pins') or {}).get('harness') != _git(setup.repo, 'rev-parse', f'{state["base"]}:evals/agentos_eval'):
        wrong.append('harness')
    if not arm.get('records') or arm.get('run_id') is None or arm['run_id'] not in settled:
        wrong.append('run ledger')
    cost = arm.get('cost') or {}
    return {'wrong': wrong, 'verdict': None, 'met': True, 'pins': {'text': arm.get('text_digest'), 'run_id': arm.get('run_id')},
            'observed': {'worker_runs': cost.get('worker_runs'),
                         'api_usd': cost.get('judge_usd', 0) + cost.get('worker_api_usd', 0)}}


def _compare_evidence(setup, state, step, artifact):
    result = json.loads(artifact.read_text(encoding='utf-8'))
    registration = experiment.load(_folder(state['id']) / 'files' / 'registration.json')
    rows = result.get('candidates') or {}
    wrong = [] if result.get('schema') == 'arm-compare/1' else ['schema']
    if result.get('registration') != registration['digest']:
        wrong.append('registration')
    if {label: row.get('text_digest') for label, row in rows.items()} != {
            arm['id']: state['pins'][arm['id']] for arm in state['spec']['steps'] if arm.get('role') == 'candidate'}:
        wrong.append('candidates')
    verdicts = {label: row.get('verdict') for label, row in rows.items()}
    verdict = ('preferred' if 'preferred' in verdicts.values() else
               'rejected' if set(verdicts.values()) == {'rejected'} else 'insufficient_evidence')
    return {'wrong': wrong, 'verdict': verdict, 'met': True, 'observed': {},
            'pins': {'candidates': verdicts, 'comparability': (result.get('comparability') or {}).get('status'),
                     'final_claim': {label: row.get('final_claim') for label, row in rows.items()}}}


def _tests_evidence(setup, state, step, artifact):
    totals = dict.fromkeys(('tests', 'failures', 'errors', 'skipped'), 0)
    for suite in ElementTree.parse(artifact).getroot().iter('testsuite'):
        for key in totals:
            totals[key] += int(suite.get(key, 0))
    ran = totals['tests'] - totals['skipped']
    # A test that could not start or was skipped shows neither behavior.
    wrong = ['errors'] if totals['errors'] else ['skipped'] if totals['skipped'] else [] if ran > 0 else ['no test ran']
    return {'wrong': wrong, 'verdict': None, 'met': (totals['failures'] == 0) == (step['expect'] == 'pass'), 'pins': totals,
            'observed': {}}


def _twin_jobs(folder):
    """Works the replay started, its continuations and retries included, or ``None`` when that cannot be read."""
    from evals.live_twin.config import readonly
    from evals.live_twin.score import read_log
    if not folder.exists():
        return 0        # the replay makes this folder before it starts any AI
    rows = read_log(folder, 'timeline.jsonl', [])
    if not {'judgment_ready', 'started'} & {row['kind'] for row in rows}:
        return 0        # Still was not started on the window yet
    begin = next((row.get('start') for row in rows if row['kind'] == 'window'), None)
    try:
        with closing(readonly(folder / 'twin.db')) as db:
            return db.execute('SELECT count(*) FROM jobs WHERE created>=?', (begin,)).fetchone()[0]
    except sqlite3.Error:
        return None


def _twin_evidence(setup, state, step, artifact):
    from evals.live_twin import acceptance
    result = acceptance.accept(artifact)
    wrong = [] if result['verdict'] in ('passed', 'failed') else ['no evidence: ' + '; '.join(result['reasons'])[:200]]
    commit = state['base'] if step['commit'] == 'base' else step['commit']
    if result['pins'].get('source') != commit:
        wrong.append('source')
    if not result['expected_before_run']:
        wrong.append('expectation')
    if _git(setup.repo, 'rev-parse', 'HEAD:evals') != _git(setup.repo, 'rev-parse', f'{state["base"]}:evals'):
        wrong.append('evaluator')
    steps = {item['id']: item for item in state['spec']['steps']}
    for earlier in state['attempts']:
        if earlier['kind'] == 'twin' and earlier['state'] == 'done':
            same = all(steps[earlier['step']][key] == step[key] for key in WINDOW)
            if any(earlier['evidence']['pins'][key] != result['pins'][key]
                   for key in ('simulator', *(('inputs',) if same else ()))):
                wrong.append('other simulator or inputs than ' + earlier['step'])
    return {'wrong': wrong, 'verdict': None, 'met': result['verdict'] == step['expect'],
            'pins': {**result['pins'], 'verdict': result['verdict']}, 'observed': {}}


_EVIDENCE = {'arm': _arm_evidence, 'compare': _compare_evidence, 'tests': _tests_evidence, 'twin': _twin_evidence}


def _limit_reached(step, artifact, log):
    if step['kind'] != 'twin':
        return step['kind'] == 'arm' and bool(_LIMIT.search(log))
    from evals.live_twin.score import score
    try:
        return any(work['failure_class'] == 'usage-limit' for work in score(artifact)['works'])
    except (OSError, ValueError):
        return False


def _collect(setup, state, attempt, *, ended, minutes=None):
    """Settle an attempt from what its runner recorded. ``ended`` is why it stopped; an exit code proves nothing."""
    step = next(item for item in state['spec']['steps'] if item['id'] == attempt['step'])
    artifact, log = Path(attempt['artifact']), _folder(state['id']) / f'attempt-{attempt["number"]}.log'
    if not _marker(state, attempt).exists() and ended != 'exit':
        # The command itself never began: it was still queueing for the machine, or was stopped before that.
        attempt.update(state='stopped', reason='not_started' if ended in ('crash', 'time_limit') else ended, unobserved=[],
                       used=dict.fromkeys(KEYS, 0), ended_at=setup.now().isoformat())
        _save(state)
        return
    evidence, found = None, artifact.exists()
    if found:
        try:
            evidence = _EVIDENCE[step['kind']](setup, state, step, artifact)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError) as exc:
            evidence = {'wrong': [f'unreadable: {type(exc).__name__}'], 'observed': {}}
    observed = dict(evidence['observed']) if evidence and not evidence['wrong'] else {}
    if step['kind'] == 'twin':
        observed['worker_runs'] = _twin_jobs(artifact)
    left = _marker(state, attempt).with_suffix('.left')
    left = set(left.read_text().split()) if left.exists() else set()
    loose = 'done' not in left or 'unplaced' in left        # something of it may still run
    # What ran on after the runner had counted makes its count the least it cost. A twin is counted after the clean-up.
    _settle(attempt, observed, minutes, floor=loose or 'stopped' in left and step['kind'] != 'twin')
    attempt['ended_at'] = setup.now().isoformat()
    text = log.read_text(encoding='utf-8', errors='replace') if log.is_file() else ''
    if evidence and not evidence['wrong']:
        attempt.update(state='done', reason=None, evidence=evidence, artifact_digest=_digest(artifact))
    elif _limit_reached(step, artifact, text):
        _record_limit(setup, state['id'])
        attempt.update(state='stopped', reason='subscription_limit')
    elif ended in ('paused', 'scope', 'crash'):
        attempt.update(state='stopped', reason=ended)
        crashes = [item for item in state['attempts'] if item['step'] == step['id'] and item['reason'] == 'crash'
                   and not item.get('answered')]
        if len(crashes) >= MAX_CRASHES:
            state.update(state='blocked', reason=f'{step["id"]} was cut off {len(crashes)} times')
    else:
        why = 'evidence does not match: ' + ', '.join(evidence['wrong']) if evidence else 'the runner recorded no result'
        attempt.update(state='failed', reason=ended if ended == 'time_limit' else why)
        state.update(state='blocked', reason=f'{step["id"]}: {attempt["reason"]}')
    if loose:
        # It may still spend, so nothing else of this experiment starts until somebody has looked.
        state.update(state='blocked', reason=f'{step["id"]}: a process that may have come from it may still run')
    _save(state)


def _marker(state, attempt):
    return _folder(state['id']) / f'attempt-{attempt["number"]}.started'


def _digest(path):
    if path.is_file():
        return file_digest(path)
    names = ('timeline.jsonl', 'broker.jsonl', 'briefs.jsonl', 'twin.db')
    return content_digest({name: file_digest(path / name) for name in names if (path / name).is_file()})


def _run(setup, state, step, lock):
    """Run one step in its own clone, which goes away however the step ends."""
    try:
        return _attempt(setup, state, step, lock)
    finally:
        shutil.rmtree(_folder(state['id']) / 'checkout', ignore_errors=True)


def _attempt(setup, state, step, lock):
    """Reserve, start the runner, watch it, settle. The reservation is on disk before anything can spend."""
    folder, number = _folder(state['id']), len(state['attempts']) + 1
    artifact = _artifact(state, step, number)
    if artifact.exists():
        raise Refused('artifact_exists_before_the_run')
    for name, digest in state['files'].items():
        if file_digest(folder / 'files' / name) != digest:
            raise Refused('inputs_changed')
    for earlier in state['attempts']:
        if earlier['state'] == 'done' and _digest(Path(earlier['artifact'])) != earlier['artifact_digest']:
            raise Refused('evidence_changed')
    clone = folder / 'checkout'
    commit = _clone(setup, step, state['base'], clone)
    artifact.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    command = _command(state, step, artifact, _python(setup, step))
    scope = Scope(setup)        # as it is on main now, not when this tick began
    with experiment._locked(_home()):
        if _paused():
            raise Refused('paused')
        if scope.program != state['program']:
            raise Refused('selected_under_another_program')
        if refused := scope.refusals(_request(state['spec'], step), usage(state['program'])):
            raise Refused(*refused)
        attempt = {'number': number, 'step': step['id'], 'kind': step['kind'], 'state': 'running', 'reason': None,
                   'commit': commit, 'command': command, 'artifact': str(artifact), 'reserved': step['needs'], 'used': None,
                   'authority': content_digest(scope.record), 'started_at': setup.now().isoformat()}
        state['attempts'].append(attempt)
        _save(state)
    left = delegation._moment(scope.record['expires_at']) - setup.now()
    seconds = min(step['needs']['wall_clock_minutes'] * 60, max(0.0, left.total_seconds()))
    marker, begun, ended = _marker(state, attempt), None, None
    checked = time.monotonic()
    here = [sys.executable, str(Path(__file__).with_name('bounded_run.py'))]
    inner = [*here, '--started', str(marker), '--left', str(marker.with_suffix('.left')), str(seconds), '--', *command]
    longest = min(seconds + QUEUE_SECONDS, max(0.0, left.total_seconds()))
    with (folder / f'attempt-{number}.log').open('w') as log:
        child = subprocess.Popen(
            [*here, str(longest), '--', *setup.machine_lock, *inner],
            cwd=clone, env=_environment(clone), stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
            pass_fds=(lock,), start_new_session=True)
        try:
            while child.poll() is None and ended is None:
                time.sleep(0.2)
                begun = begun or (time.monotonic() if marker.exists() else None)
                if _paused():
                    ended = 'paused'
                elif time.monotonic() - checked >= setup.recheck_seconds:
                    checked = time.monotonic()
                    ended = _withdrawn(setup, state, step)
        finally:
            child.stdin.close()     # the supervisor stops the runner when this closes
            child.wait()
    minutes = math.ceil((time.monotonic() - begun) / 0.6) / 100 if begun else None
    if ended is None:
        ended = {124: 'time_limit', 125: 'crash'}.get(child.returncode, 'exit')
    if marker.exists():
        scope.checkout()        # edited meanwhile: the next clean tick reads the result
    _collect(setup, state, attempt, ended=ended, minutes=minutes)
    return attempt


def _withdrawn(setup, state, step):
    """``scope`` when the delegation no longer covers the running step; a failed fetch alone does not stop it."""
    try:
        used = usage(state['program'])
        used = {key: None if used[key] is None else round(used[key] - step['needs'][key], 4) for key in KEYS}
        return 'scope' if Scope(setup).refusals(_request(state['spec'], step), used) else None
    except Refused as exc:
        return None if exc.reasons[0].startswith('unreadable') else 'scope'


# --- the experiment's life ------------------------------------------------------------------------

def _mark(ident):
    return f'research-tick:{ident}'


def _ours(entry, ident):
    return entry is not None and any(row['ref'] == _mark(ident) for row in entry['evidence'])


def _file(state, outcome, *, repo):
    """Append an intake outcome once, also when an earlier tick died right after filing it."""
    finding = state['spec']['finding']
    latest = intake.lookup(finding)
    if _ours(latest, state['id']) and latest['disposition'] == outcome['disposition']:
        return latest['record']
    if state.get('record') and (latest is None or latest['record'] != state['record']):
        raise Refused('another_record_was_added')
    try:
        return intake.record_outcome(intake.evaluate(finding, repo=repo), outcome, repo=repo).name
    except ValueError as exc:
        if 'evaluate again' in str(exc):
            raise Refused('evaluate_again') from None
        raise


def _outcome(state, disposition, reason, note, evidence):
    return {'disposition': disposition, 'reason': reason, 'implementation': state['spec']['implementation'], 'note': note,
            'evidence': [{'ref': _mark(state['id']), 'class': evidence}], 'recheck': state['spec']['recheck']}


def _prepare(spec, registration):
    """``(pins, files)``: the digests that identify the candidate, and the input files to copy."""
    pins, files = {}, {}
    if registration:
        files['registration.json'] = Path(spec['registration']).expanduser()
        pins['registration'] = registration['digest']
    for step in spec['steps']:
        if step.get('role') == 'candidate':
            source = Path(step['candidate']).expanduser()
            pins[step['id']] = text_digest(source.read_bytes().decode('utf-8'))
            files[f'{step["id"]}.txt'], files[f'{step["id"]}.json'] = source, source.with_suffix('.json')
    return pins, files


def _find(spec, pins):
    """``(checkpoint or None, id for a new one)`` for exactly these inputs."""
    inputs = content_digest({'spec': spec, 'pins': pins})
    same = [state for state in experiments() if state['inputs'] == inputs]
    if same and same[-1]['state'] != 'stale':
        return same[-1], None
    return None, f'{spec["finding"]["cause"]["id"][:40]}-{inputs[7:19]}-{len(same) + 1}'


def _consider(setup, spec):
    """Intake's answer for the experiment, or the reason there is nothing to do."""
    decision = intake.evaluate(spec['finding'], repo=setup.repo)
    if decision['action'] == 'no_op':
        raise Refused('unchanged: the earlier decision stands')
    kinds = {step['kind'] for step in spec['steps']}
    if not kinds <= ROUTES.get(decision['route']['path'], set()):
        raise Refused(f'route_{decision["route"]["path"]}: {decision["route"]["why"]}')
    return decision


def _select(setup, scope, spec, pins, files, ident):
    base = scope.checkout()
    _check_changes(setup.repo, spec, base)
    decision = _consider(setup, spec)
    mine = _ours(intake.lookup(spec['finding']), ident)     # recorded by a tick that died before its checkpoint
    if not mine:
        for other in experiments():
            if other['state'] in ('open', 'blocked', 'handoff') and \
                    intake._key(other['spec']['finding']) == intake._key(spec['finding']) and not _confirms(other, spec, pins, files):
                raise Refused('another_experiment_is_open: ' + other['id'])
    folder = _folder(ident) / 'files'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, source in files.items():
        shutil.copyfile(source, folder / name)
    state = {'schema': STATE, 'id': ident, 'program': scope.program, 'inputs': content_digest({'spec': spec, 'pins': pins}),
             'spec': spec, 'pins': pins, 'files': {name: file_digest(folder / name) for name in files}, 'base': base,
             'state': 'open', 'reason': None, 'selected_at': setup.now().isoformat(), 'changed': decision['changed'],
             'record': None, 'attempts': [], 'verdict': None, 'resumed': []}
    state['record'] = _file(state, _outcome(state, 'experiment', 'selected', spec['note'], 'design'), repo=setup.repo)
    # Before this experiment's own checkpoint, so a tick that dies here does it again.
    for other in experiments():
        if other['id'] != ident and _confirms(other, spec, pins, files):
            other.update(state='closed', reason=f'closed: its confirmation is {ident}')
            _save(other)
    _save(state)
    return state


def _stale(setup, state):
    """End the experiment when the conditions it was selected under no longer hold; ``None`` while they do."""
    decision, latest = intake.evaluate(state['spec']['finding'], repo=setup.repo), intake.lookup(state['spec']['finding'])
    if _ours(latest, state['id']) and latest['disposition'] != 'experiment':
        # A tick filed this and died before its checkpoint. Its verdict is worked out again; `close` had none.
        state['record'] = latest['record']
        if _next(state) is None:
            return None
        end, why = 'closed', 'closed: ' + latest['note']
    elif decision['latest'] != state['record']:
        end, why = 'stale', 'another record was added for this candidate'
    elif decision['changed']:
        end, why = 'stale', 'changed since it was selected: ' + ', '.join(row['part'] for row in decision['changed'])
    else:
        return None
    state.update(state=end, reason=why)
    _save(state)
    return {'did': 'ended', 'reasons': [f'{end}: {why}'], 'notice': f'{state["id"]} ended: {why}'}


def _next(state):
    done = {attempt['step']: attempt for attempt in state['attempts'] if attempt['state'] == 'done'}
    if any(not attempt['evidence']['met'] for attempt in done.values()):
        return None
    return next((step for step in state['spec']['steps'] if step['id'] not in done), None)


def _verdict(state):
    done = {attempt['step']: attempt for attempt in state['attempts'] if attempt['state'] == 'done'}
    for step in state['spec']['steps']:
        if step['id'] in done and not done[step['id']]['evidence']['met']:
            return 'not_reproduced' if step['commit'] == 'base' else 'rejected'
    return done[state['spec']['steps'][-1]['id']]['evidence']['verdict'] or 'preferred'


def _decide(setup, state):
    """All evidence is in. A turned-down candidate is filed; a preferred one is handed over, never applied."""
    verdict = _verdict(state)
    strongest = CLASSES[state['spec']['steps'][-1]['kind']]
    if verdict == 'preferred':
        path = _folder(state['id']) / 'handoff.json'
        _write(path, _handoff(state, verdict, strongest))
        state.update(state='handoff', reason=None, verdict=verdict, handoff=str(path))
    else:
        disposition = 'rejected' if verdict == 'rejected' else 'defer'
        note = f'{verdict}: {state["spec"]["note"]}'
        state['record'] = _file(state, _outcome(state, disposition, 'evaluated', note, strongest), repo=setup.repo)
        state.update(state='closed', reason=verdict, verdict=verdict)
    _save(state)
    lacks = _unconfirmed(state) if verdict == 'preferred' else None
    return {'did': 'decided', 'verdict': verdict,
            'notice': f'{state["id"]}: {verdict}' + (f', not to be applied before {lacks}' if lacks else '')}


def _unconfirmed(state):
    """What a preferred result still lacks before it may be applied, or ``None``.

    The same rule as ``application.evaluate``, which stops such a result: a text needs a final claim on held-out cases
    nobody looked at before, and a replay, being one run a side, needs a deterministic check beside it.
    """
    done = [attempt for attempt in state['attempts'] if attempt['state'] == 'done']
    if done[-1]['kind'] == 'compare':
        found = done[-1]['evidence']['pins']
        if any(verdict == 'preferred' and found['final_claim'].get(label) for label, verdict in found['candidates'].items()):
            return None
        return 'a comparison of the same text on held-out cases nobody has looked at'
    return None if any(attempt['kind'] == 'tests' for attempt in done) else 'a repository test of the same commit beside its replays'


def _confirms(other, spec, pins, files):
    """Whether ``spec`` tests again, on more evidence, the candidate an unconfirmed handoff left waiting."""
    if other['state'] != 'handoff' or intake._key(other['spec']['finding']) != intake._key(spec['finding']) or \
            other['spec']['paths'] != spec['paths'] or not _unconfirmed(other):
        return False
    if 'registration' not in spec:
        commits = [{step.get('commit') for step in item['steps']} - {'base'} for item in (other['spec'], spec)]
        return commits[0] == commits[1] and any(step['kind'] == 'tests' for step in spec['steps'])
    found = next((attempt['evidence']['pins'] for attempt in other['attempts']
                  if attempt['kind'] == 'compare' and attempt['state'] == 'done'), {'candidates': {}})
    # The same words in another place are another change.
    waiting = {(other['pins'][label], str(revise._read_json(_folder(other['id']) / 'files' / f'{label}.json').get('lines')))
               for label, verdict in found['candidates'].items() if verdict == 'preferred'}
    tested = {(pins[step['id']], str(revise._read_json(files[f'{step["id"]}.json']).get('lines')))
              for step in spec['steps'] if step.get('role') == 'candidate'}
    plan = experiment.load(spec['registration'])
    return bool(tested) and tested <= waiting and plan['splits'] == ['heldout'] and \
        not experiment.looked_at(plan['target_path'], plan['scenario_ids'])


def _handoff(state, verdict, strongest):
    lacks, done = _unconfirmed(state), [attempt for attempt in state['attempts'] if attempt['state'] == 'done']
    adopt = f'python3 -m scripts.dev.research_tick adopted {state["id"]} --merge <sha>'
    if state['spec']['finding']['kind'] == 'workaround':
        adopt += ' --retire'
    product = [path for path in state['spec']['paths'] if not path.startswith('tests/')]
    return {'schema': HANDOFF, 'experiment': state['id'], 'verdict': verdict, 'evidence_class': strongest,
            'candidate': {'paths': state['spec']['paths'], 'base': state['base'], 'digests': state['pins'],
                          'commits': sorted({attempt['commit'] for attempt in done} - {state['base']})},
            'evidence': [{'step': attempt['step'], 'artifact': attempt['artifact'], 'digest': attempt['artifact_digest'],
                          'class': CLASSES[attempt['kind']], 'commit': attempt['commit'], 'found': attempt['evidence']['pins']}
                         for attempt in done],
            'usage': {'program': usage(state['program']),
                      'attempts': [{key: attempt[key] for key in ('step', 'state', 'used', 'unobserved')}
                                   for attempt in state['attempts']]},
            'intake_record': state['record'],
            'missing_authority': {'what': 'merging; then installing or restarting the live Still; then observing it',
                                  'given_by': 'docs/goal-execution-contract.en.md, Five separate authorities'},
            'unconfirmed': lacks,
            'resume': f'Do not apply it yet: it still needs {lacks}. Run an experiment file for the same finding and candidate '
                      f'that adds it, or end this one: python3 -m scripts.dev.research_tick close {state["id"]} --note <why>'
                      if lacks else
                      'Read it with agentos_eval.application, then open one pull request with exactly this candidate. After it '
                      f'merges, from a clean checkout of main: {adopt}' if len(product) == 1 else
                      f'agentos_eval.application cannot read this one: it changes {len(product)} files beside its tests. Give the '
                      'evidence above in one pull request with exactly this commit. After it merges, from a clean checkout of '
                      f'main: {adopt}'}


def _take(setup, scope, state, lock):
    """One step of an existing experiment."""
    for attempt in state['attempts']:
        if attempt['state'] == 'running':       # its lock is free, so its runner is gone; read what it left
            scope.checkout()                    # an edited scorer must not read it
            _collect(setup, state, attempt, ended='crash')
            if attempt['state'] == 'done' or state['state'] == 'blocked':
                return _after(setup, state, attempt, 'recovered')
    if state['state'] != 'open':
        raise Refused(f'{state["state"]}: {state["reason"] or "waits for its next authority"}')
    step = _next(state)
    scope.checkout()                            # an edit in this checkout is not a changed condition
    if step is None:
        return _stale(setup, state) or _decide(setup, state)
    if refused := scope.refusals(_request(state['spec'], step), usage(scope.program)):
        raise Refused(*refused)
    if ended := _stale(setup, state):
        return ended
    if step['kind'] in SPENDS:
        _capacity(setup)
    return _after(setup, state, _run(setup, state, step, lock), 'ran')


def _after(setup, state, attempt, did):
    result = {'did': did, 'step': attempt['step'], 'attempt': attempt['state'], 'notice': None}
    if state['state'] == 'blocked':
        result.update(reasons=[attempt['reason'] or state['reason']], notice=f'{state["id"]} is blocked: {state["reason"]}')
    elif attempt['state'] != 'done':
        result['reasons'] = [attempt['reason']]
    elif _next(state) is None:
        return {**result, **_decide(setup, state), 'did': did}
    return result


def tick(setup, path=None):
    """Take one step. Returns what happened; ``notice`` is set only when there is a decision or a new blocker to tell."""
    ident = None
    try:
        if _paused():
            raise Refused('paused')
        scope = Scope(setup)
        if path is None:
            state = next((item for item in experiments() if item['state'] == 'open'), None)
            if state is None:
                _idle(scope)
        else:
            spec = revise._read_json(Path(path).expanduser())
            registration = check_spec(spec)
            pins, files = _prepare(spec, registration)
            state, ident = _find(spec, pins)
        if state is None:
            # Everything that can refuse is asked before the first write.
            if refused := scope.refusals(_request(spec, spec['steps'][0]), usage(scope.program)):
                raise Refused(*refused)
            scope.checkout()
            _consider(setup, spec)
            if spec['steps'][0]['kind'] in SPENDS:
                _capacity(setup)
            for step in spec['steps']:
                _python(setup, step)
            with _owned(spec['finding']) as lock:
                state, ident = _find(spec, pins)
                state = state or _select(setup, scope, spec, pins, files, ident)
                ident = state['id']
                return {**_take(setup, scope, state, lock), 'experiment': ident}
        ident = state['id']
        if state['state'] != 'open':
            raise Refused(f'{state["state"]}: {state["reason"] or "waits for its next authority"}')
        with _owned(state['spec']['finding']) as lock:
            state = _read(_home() / 'experiments' / f'{ident}.json')
            return {**_take(setup, scope, state, lock), 'experiment': ident}
    except Refused as exc:
        return {'did': 'nothing', 'reasons': exc.reasons, 'experiment': ident, 'notice': None}


def plan(setup, path=None):
    """The next step and everything that would refuse it now, without writing."""
    reasons, found = [], {'experiment': None, 'step': None, 'command': None}

    def ask(check, *args):
        try:
            return check(*args)
        except Refused as exc:
            reasons.extend(exc.reasons)
    if _paused():
        reasons.append('paused')
    scope = ask(Scope, setup)
    if path is None:
        state = next((item for item in experiments() if item['state'] == 'open'), None)
        spec = state and state['spec']
    else:
        spec = revise._read_json(Path(path).expanduser())
        pins, _ = _prepare(spec, check_spec(spec))
        state, ident = _find(spec, pins)
        state = state or {'id': ident, 'spec': spec, 'attempts': [], 'state': 'new', 'reason': None}
    if spec is None:
        if scope:
            ask(_idle, scope)
        return {'did': 'nothing', **found, 'reasons': reasons}
    if state['state'] not in ('new', 'open'):
        reasons.append(f'{state["state"]}: {state["reason"] or "waits for its next authority"}')
    step = _next(state)
    found.update(experiment=state['id'], step=step and step['id'])
    if state['state'] == 'new':
        ask(_consider, setup, spec)
    if step:
        found.update(needs=step['needs'], command=_command(state, step, _artifact(state, step, len(state['attempts']) + 1),
                                                           ask(_python, setup, step) or 'python3'))
        if scope:
            reasons += scope.refusals(_request(spec, step), usage(scope.program))
            ask(scope.checkout)
        if step['kind'] in SPENDS:
            ask(_capacity, setup)
    return {'did': 'nothing', **found, 'reasons': list(dict.fromkeys(reasons))}


def status(setup):
    limit, paused = _read(_home() / 'limit.json'), _paused()
    states = experiments()
    return {'in_force': setup.in_force, 'paused': paused, 'subscription_limit': limit,
            'usage': {program: usage(program) for program in sorted({state['program'] for state in states})},
            'experiments': [{**{key: state[key] for key in ('id', 'state', 'reason', 'verdict', 'base')},
                             'next': (step := _next(state)) and state['state'] == 'open' and step['id'] or None,
                             'attempts': [{key: attempt.get(key) for key in ('step', 'state', 'reason', 'used', 'reserved',
                                                                             'unobserved')} for attempt in state['attempts']]}
                            for state in states]}


def pause(setup, by, note):
    _need(note.strip(), 'Say why in --note')
    earlier = _paused()
    if earlier and earlier['by'] == 'owner':
        return {'did': 'nothing', 'reasons': ['already paused by the owner'], 'paused': earlier}
    _write(_home() / 'paused.json', {'by': by, 'note': note, 'at': setup.now().isoformat()})
    return {'did': 'paused', 'paused': _paused()}


def resume(setup, by, changed=None, ident=None):
    """Lift the local pause, and with ``changed`` make a blocked experiment or an unknown limit reset eligible again.

    It grants nothing: the next ``run`` asks for its authority as always.
    """
    paused, did = _paused(), []
    if paused:
        if paused['by'] == 'owner' and by != 'owner':
            return {'did': 'nothing', 'reasons': ['paused by the owner, who alone resumes it']}
        (_home() / 'paused.json').unlink()
        did.append('pause lifted')
    if changed is not None:
        _need(changed.strip(), 'Name what changed')
        limit = _read(_home() / 'limit.json')
        if ident is None and limit and limit['resets_at'] is None:
            (_home() / 'limit.json').unlink()
            did.append('subscription limit cleared')
    if ident is not None:
        state = _checkpoint(ident)
        with _owned(state['spec']['finding']):
            state = _checkpoint(ident)
            _need(changed, 'Name what changed with --changed')
            _need(state['state'] == 'blocked', f'{ident} is not blocked')
            _need(changed.strip() not in {row['changed'] for row in state['resumed']}, 'That change was already tried')
            for attempt in state['attempts']:
                attempt['answered'] = True
            state['resumed'].append({'changed': changed.strip(), 'at': setup.now().isoformat(), 'was': state['reason']})
            state.update(state='open', reason=None)
            _save(state)
            did.append(f'{ident} is open again')
    return {'did': ', '.join(did) or 'nothing'}


def _checkpoint(ident):
    state = next((item for item in experiments() if item['id'] == ident), None)
    _need(state, f'No experiment {ident}')
    return state


def close(setup, ident, note):
    """End an experiment without a verdict; the candidate is deferred until its recheck condition changes."""
    _need(note.strip(), 'Say why in --note')
    with _owned(_checkpoint(ident)['spec']['finding']):
        state = _checkpoint(ident)
        _need(state['state'] in ('open', 'blocked', 'handoff'), f'{ident} already ended')
        for attempt in state['attempts']:
            if attempt['state'] == 'running':
                _collect(setup, state, attempt, ended='crash')
        try:
            state['record'] = _file(state, _outcome(state, 'defer', 'no_new_evidence', note, 'design'), repo=setup.repo)
        except Refused:
            note += ' (a later record of this candidate stands)'
        state.update(state='closed', reason='closed: ' + note)
        _save(state)
    return {'did': 'closed', 'experiment': ident}


def settle(setup, ident, worker_runs, note):
    """State the worker runs of a replay that cannot be read back; never less than what was reserved for it."""
    _need(note.strip(), 'Say how the number is known in --note')
    with _owned(_checkpoint(ident)['spec']['finding']):
        state, settled = _checkpoint(ident), 0
        for attempt in state['attempts']:
            if attempt['used'] and attempt['used']['worker_runs'] is None:
                least = max(attempt['reserved']['worker_runs'], attempt.get('at_least', {}).get('worker_runs', 0))
                _need(worker_runs >= least, 'An unseen number is not less than its reservation or what was seen')
                attempt['used']['worker_runs'], attempt['stated'] = worker_runs, note
                settled += 1
        _need(settled, f'{ident} has no unknown worker runs')
        _save(state)
    return {'did': 'settled', 'experiment': ident}


def adopted(setup, ident, merge, *, retire=False):
    """File ``adopted`` or ``retire`` from a clean checkout that holds the merged candidate."""
    with _owned(_checkpoint(ident)['spec']['finding']):
        state = _checkpoint(ident)
        _need(state['state'] == 'handoff', f'{ident} was not handed over')
        _need(re.fullmatch(r'[0-9a-f]{40}', merge or ''), '--merge is a full commit id')
        if _git(setup.repo, 'status', '--porcelain'):
            raise Refused('checkout_not_clean')
        _, main_commit = setup.main()
        for later in (_git(setup.repo, 'rev-parse', 'HEAD'), main_commit):
            if subprocess.run(['git', '-C', str(setup.repo), 'merge-base', '--is-ancestor', merge, later],
                              capture_output=True).returncode:
                raise Refused('checkout_does_not_hold_the_merge')
        if not _holds(setup.repo, state, merge):
            raise Refused('the_merge_is_not_this_candidate')
        name = 'retire' if retire else 'adopted'
        outcome = _outcome(state, name, 'evaluated', f'Merged as {merge}: {state["spec"]["note"]}',
                           CLASSES[state['spec']['steps'][-1]['kind']])
        outcome['evidence'].append({'ref': f'commit:{merge}', 'class': 'static/schema'})
        state['record'] = _file(state, outcome, repo=setup.repo)
        state.update(state='closed', reason=f'{name} in {merge}')
        _save(state)
    return {'did': name, 'experiment': ident}


def _holds(repo, state, merge):
    """The merge commit carries the text or files that were tested."""
    paths, commits = state['spec']['paths'], {step.get('commit', 'base') for step in state['spec']['steps']} - {'base'}
    if commits:
        return not _git(repo, 'diff', '--name-only', commits.pop(), merge, '--', *paths)
    def held(commit):
        return subprocess.run(['git', '-C', str(repo), 'show', f'{commit}:{paths[0]}'], capture_output=True, check=True).stdout
    compared = next(attempt for attempt in state['attempts'] if attempt['kind'] == 'compare' and attempt['state'] == 'done')
    for label, verdict in compared['evidence']['pins']['candidates'].items():
        whole = (_folder(state['id']) / 'files' / f'{label}.txt').read_bytes()
        if lines := revise._read_json(_folder(state['id']) / 'files' / f'{label}.json').get('lines'):
            rows = held(state['base']).splitlines(keepends=True)
            whole = b''.join(rows[:lines[0] - 1]) + whole + b''.join(rows[lines[1]:])
        if verdict == 'preferred' and held(merge) == whole:
            return True
    return False


# --- command line ---------------------------------------------------------------------------------

def _reviewed_main():
    text = delegation.reviewed_plan(ROOT)
    return text, _git(ROOT, 'rev-parse', 'FETCH_HEAD')


def _codex_meter(command=('codex', 'app-server'), seconds=30):
    """The account's use now, asked of the official CLI without a model call; ``None`` when it does not answer."""
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                   start_new_session=True)
    except OSError:
        return None

    def end():
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)      # the CLI may be a wrapper around the process that answers
    watchdog = threading.Timer(seconds, end)
    watchdog.start()
    try:
        def ask(ident, method, params):
            process.stdin.write(json.dumps({'id': ident, 'method': method, 'params': params}) + '\n')
            process.stdin.flush()
            for line in process.stdout:     # notifications come between the answers
                answer = json.loads(line)
                if answer.get('id') == ident:
                    return answer['result']
            raise ValueError('no answer')
        ask(1, 'initialize', {'clientInfo': {'name': 'still_research_tick', 'version': '1'}})
        process.stdin.write('{"method": "initialized"}\n')
        account = ask(2, 'account/rateLimits/read', None)
        limits = account['rateLimits']
        # The provider's own word that a limit holds counts before any percentage or reset time.
        held = account.get('ordinaryUsageAllowed') is False or limits.get('rateLimitReachedType') or limits.get('spendControlReached')
        windows = [limits[key] for key in ('primary', 'secondary') if limits.get(key)]
        if any(type(window['usedPercent']) not in (int, float) for window in windows):
            return None
        now = datetime.now(timezone.utc)

        def reset(window):
            at = datetime.fromtimestamp(window['resetsAt'], timezone.utc) if window.get('resetsAt') else None
            return None if held and at and at <= now else at     # a limit that still holds has not reset
        return {'read_at': now, 'windows': [
            {'minutes': window.get('windowDurationMins'), 'used_percent': 100 if held else window['usedPercent'],
             'resets_at': reset(window)} for window in windows]}
    except (ArithmeticError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    finally:
        watchdog.cancel()
        end()
        process.wait()
        process.stdout.close()
        with suppress(OSError):
            process.stdin.close()


def real_setup():
    lock = MACHINE / 'testlock.py'
    return Setup(repo=ROOT, in_force=delegation.IN_FORCE, main=_reviewed_main, now=lambda: datetime.now(timezone.utc),
                 meter=_codex_meter, python=_interpreter, machine_lock=(sys.executable, str(lock), '--') if lock.is_file() else ())


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m scripts.dev.research_tick', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('status', help='local state only; no fetch')
    for name in ('plan', 'run'):
        actions.add_parser(name).add_argument('path', nargs='?', type=Path)
    for name in ('pause', 'resume'):
        actions.add_parser(name).add_argument('--by', choices=('owner', 'session'), required=True)
    actions.choices['pause'].add_argument('--note', required=True)
    actions.choices['resume'].add_argument('--changed')
    actions.choices['resume'].add_argument('ident', nargs='?')
    closing = actions.add_parser('close')
    closing.add_argument('ident')
    closing.add_argument('--note', required=True)
    settling = actions.add_parser('settle')
    settling.add_argument('ident')
    settling.add_argument('--worker-runs', type=int, required=True)
    settling.add_argument('--note', required=True)
    merged = actions.add_parser('adopted')
    merged.add_argument('ident')
    merged.add_argument('--merge', required=True)
    merged.add_argument('--retire', action='store_true')
    args = vars(parser.parse_args(argv))
    action = {'status': status, 'plan': plan, 'run': tick, 'pause': pause, 'resume': resume, 'close': close,
              'settle': settle, 'adopted': adopted}[args.pop('action')]
    try:
        result = action(real_setup(), **args)
    except Refused as exc:
        result = {'did': 'nothing', 'reasons': exc.reasons}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 3 if result.get('did') == 'nothing' and action is not plan else 0


if __name__ == '__main__':
    sys.exit(main())
