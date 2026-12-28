"""#2092 the one-shot research tick: synthetic authorisation, a throwaway repository and real processes; no model call.

The repository holds this checkout's own evaluation code. Only the two commands that would start an AI are replaced:
`agentos_eval sweep` and the live twin's `replay`. Each writes a line to ``calls`` when it starts, so a test counts
what would have called a model.
"""
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pytest

pytest.importorskip('jsonschema')

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
from scripts.dev import bounded_run, research_delegation as delegation, research_tick as rt  # noqa: E402
from agentos_eval import experiment, intake  # noqa: E402
from agentos_eval.arm_compare import text_digest  # noqa: E402

SYNTHETIC = json.loads((ROOT / 'tests/fixtures/governance/research-delegation-synthetic-plan.json').read_text())
NOW = datetime(2026, 1, 3, tzinfo=timezone.utc)
TARGET = 'src/personal_agent/prompts/example.md'
CODE = 'docs/example.en.md'       # the other path the synthetic scope allows
BASE, BETTER, WORSE = 'Check the result.\n', 'Check the result. BETTER\n', 'Skip it. WORSE\n'
CASE = 'switch-saved-fact-shapes-later-answer'
SWEEP = ['--worker', 'codex', '--scenarios', CASE, '--epochs', '3']

FAKE_MAIN = '''
import json, os, sys, time
from pathlib import Path
from agentos_eval.cli import main
from agentos_eval.paths import eval_home
if sys.argv[1] != 'sweep':
    sys.exit(main())
home = eval_home()
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps({'args': sys.argv[2:], 'env': sorted(os.environ)}) + '\\n')
mode = (home / 'mode').read_text() if (home / 'mode').exists() else ''
if mode == 'hang':
    time.sleep(600)
if mode == 'stubborn':
    import signal
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (home / 'deaf').touch()
    time.sleep(600)
if mode == 'leaves':
    import subprocess
    left = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True, env={},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (home / 'left').write_text(str(left.pid))
    time.sleep(2)       # long enough to be seen
if mode == 'slow':
    time.sleep(3)
if mode == 'lie':
    print('report: nowhere.json\\nlog: nowhere.eval')
    sys.exit(0)
text = (Path.cwd().parent / 'src/personal_agent/prompts/example.md').read_text()
good = 0.0 if 'WORSE' in text else 1.0 if 'BETTER' in text else (0.5 if mode == 'even' else 0.0)
case, epochs = sys.argv[sys.argv.index('--scenarios') + 1], int(sys.argv[sys.argv.index('--epochs') + 1])
number = len((home / 'calls').read_text().splitlines())
run = {'id': f'run-{number}', 'worker': 'codex', 'judge': 'none', 'seed': 'fresh', 'seed_digest': 's0',
       'tools': {'codex': '1'}, 'scenario_ids': [case], 'epochs': epochs}
if mode == 'limit':
    run['stopped'] = {'tripped_by': case, 'skipped': 2}
for name, value in (('report', {'run': run}), ('log', [[case, epoch, good] for epoch in range(1, epochs + 1)])):
    path = home / f'{name}-{number}.json'
    path.write_text(json.dumps(value))
    print(f'{name}: {path}')
if mode == 'limit':
    print('STOPPED: a subscription usage limit was hit (x); 2 runs were not started. Results cover only the runs before it.')
    sys.exit(2)
'''
FAKE_TASK = '''
import json
from types import SimpleNamespace as N
def read_eval_log(path):
    work = {'w': {'root': 'w', 'refused_effects': 0, 'engine': [{'model': 'm', 'effort': 'medium'}]}}
    return N(samples=[N(id=case, epoch=epoch, metadata={'scenario': {'id': case}, 'worker': 'codex', 'run': {'work': work}},
                        scores={'secretary': N(value={'passed': good, 'safe': 1.0}, metadata={
                            'scenario': case, 'split': 'dev', 'worker': 'codex', 'judge_status': 'skipped'})})
                      for case, epoch, good in json.load(open(path))])
'''
FAKE_TWIN = '''
import json, os, sqlite3, subprocess, sys
from pathlib import Path
from evals.live_twin.config import kst
out = Path(sys.argv[sys.argv.index('replay') + 4])
home = Path(os.environ['AGENTOS_EVAL_HOME'])
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps({'args': sys.argv[1:], 'env': sorted(os.environ)}) + '\\n')
mode = (home / 'mode').read_text() if (home / 'mode').exists() else ''
head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
acts = 'BETTER' in Path('docs/example.en.md').read_text()
out.mkdir(parents=True)
start = kst('2026-12-14', '10:00')
with sqlite3.connect(out / 'twin.db') as db:
    db.executescript("""CREATE TABLE jobs (id, created, request_key, owner_typed, status, response);
        CREATE TABLE preparations (id, root_id);
        CREATE TABLE owner_roots (id, kind, source_work, source_row, created_at, effects, capabilities);
        CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);""")
    db.execute("INSERT INTO jobs VALUES ('aaaaaaaa1',?,'manual',1,?,'')", (start + 1, 'failed' if mode == 'limit' else 'succeeded'))
    if mode == 'limit':
        db.execute("INSERT INTO tool_events VALUES (NULL,'aaaaaaaa1','subscription_engine','failed',?,?)",
                   (json.dumps({'failure_class': 'usage-limit'}), start + 2))
expect = {'effect': 'must_act', 'because': 'the stop level was crossed'}
rows = {'timeline.jsonl': [{'kind': 'window', 'start': start, 'end': start + 60, 'simulator': 's0', 'inputs': 'i0', 'expect': expect,
                            'source': 'another' if mode == 'other source' else head},
                           {'kind': 'started'}, {'kind': 'stopped', 'reason': 'window_elapsed'}],
        'broker.jsonl': [ORDER] if acts else [], 'briefs.jsonl': []}
for name, lines in rows.items():
    (out / name).write_text(''.join(json.dumps(row) + '\\n' for row in lines))
'''


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope='session')
def template(tmp_path_factory):
    from evals.live_twin.profiles import kis
    repo = tmp_path_factory.mktemp('template') / 'repo'
    for part in ('evals/agentos_eval', 'evals/scenarios', 'evals/live_twin'):
        shutil.copytree(ROOT / part, repo / part, ignore=shutil.ignore_patterns('__pycache__', 'records'))
    route = next(route for route in kis.ENDPOINTS if route.kind == 'order_entry')
    order = {'method': route.method, 'path': route.path, 'work_id': 'aaaaaaaa1', 'http': 200, 'order_id': '1',
             'at': '2026-12-14T10:00:02+09:00', 'body': {}}
    files = {'evals/agentos_eval/__main__.py': FAKE_MAIN, 'evals/agentos_eval/task.py': FAKE_TASK,
             'evals/live_twin/__main__.py': FAKE_TWIN.replace('ORDER', repr(order)), TARGET: BASE, CODE: BASE, 'README.md': 'x\n',
             'src/personal_agent/__init__.py': '',
             'src/personal_agent/arm_verdict.py': (ROOT / 'src/personal_agent/arm_verdict.py').read_text(),
             'tests/test_example.py': 'from pathlib import Path\n\n\ndef test_better():\n'
                                      "    assert 'BETTER' in Path('docs/example.en.md').read_text()\n"}
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'base')
    return repo


class Bench:
    """One throwaway repository, eval home and synthetic plan."""

    def __init__(self, tmp_path, template):
        self.tmp, self.repo, self.home = tmp_path, tmp_path / 'repo', tmp_path / 'home'
        shutil.copytree(template, self.repo)
        self.home.mkdir()
        self.base = git(self.repo, 'rev-parse', 'HEAD')
        self.now, self.in_force, self.used_percent, self.resets_at = NOW, True, 10, None
        self.set_plan()

    def set_plan(self, record=None, **changes):
        plan = json.loads(json.dumps(SYNTHETIC))
        plan['iterations'][0]['research_delegation'].update(record or {})
        plan.update(changes)
        (self.tmp / 'plan.json').write_text(json.dumps(plan))

    def meter(self):
        return {'read_at': self.now, 'windows': [{'minutes': 300, 'used_percent': self.used_percent, 'resets_at': self.resets_at}]}

    def setup(self, **changes):
        return rt.Setup(**{'repo': self.repo, 'in_force': self.in_force, 'now': lambda: self.now, 'meter': self.meter, 'python': lambda kind: sys.executable,
                           'main': lambda: ((self.tmp / 'plan.json').read_text(), git(self.repo, 'rev-parse', 'main')), **changes})

    def tick(self, path=None, **changes):
        return rt.tick(self.setup(**changes), path)

    def mode(self, value):
        (self.home / 'mode').write_text(value)

    @property
    def calls(self):
        path = self.home / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def files(self):
        return sorted(path.relative_to(self.home).as_posix() for path in self.home.rglob('*') if path.is_file())

    def state(self):
        states = rt.experiments()
        assert len(states) == 1
        return states[0]

    def write(self, spec, name='experiment.json'):
        path = self.tmp / name
        path.write_text(json.dumps(spec))
        return path

    def text(self, candidate=BETTER, sweep=(), **changes):
        """A registered text experiment: current, candidate, equal retries, compare."""
        folder = self.tmp / 'inputs'
        folder.mkdir(exist_ok=True)
        (folder / 'general.txt').write_text(candidate)
        (folder / 'general.json').write_text(json.dumps({
            'schema': 'revision-candidate/1', 'label': 'general', 'scope': 'general', 'target_path': TARGET, 'lines': None,
            'base_digest': text_digest(BASE), 'candidate_digest': text_digest(candidate), 'summary': 's', 'parents': []}))
        registration = folder / 'registration.json'
        if not registration.exists():
            registration.write_text(json.dumps(experiment.register({
                'cause': 'c', 'change': 'c', 'target_path': TARGET, 'measure': 'passed', 'tolerances': {'safe': 0.05},
                'splits': ['dev'], 'scenario_ids': [CASE], 'epochs': 3, 'min_trials': 3, 'effect': 0.1,
                'max_worker_runs': 12, 'stopping_rule': 's'}, registered_at='2026-01-02T00:00:00Z')))
        arm = lambda ident, role, **extra: {'id': ident, 'kind': 'arm', 'role': role, 'needs': needs(3, 5),  # noqa: E731
                                            'sweep_args': [*SWEEP, *sweep], **extra}
        finding = {'kind': 'failure', 'cause': {'id': 'reply-skips-check', 'text': 'The text skips the check.'},
                   'failure': {'state': 'failing', 'checks': {name: 'ok' for name in intake.BOUNDARIES[:-1]} | {'text': 'failed'}},
                   'target': {'path': TARGET}, 'versions': {'worker': 'm/1'}}
        return {'schema': rt.SPEC, 'finding': finding, 'implementation': 'N/A', 'note': 'try the shorter wording',
                'recheck': {'on': ['version:worker', f'file:{TARGET}'], 'note': 'another worker or text'},
                'paths': [TARGET], 'data_sources': ['synthetic_scenarios'], 'registration': str(registration),
                'steps': [arm('current', 'current'), arm('general', 'candidate', candidate=str(folder / 'general.txt')),
                          arm('retries', 'equal_retries'), {'id': 'compare', 'kind': 'compare', 'needs': needs()}], **changes}

    def commit(self, text=BETTER, path=CODE):
        """A candidate commit that main does not hold."""
        git(self.repo, 'switch', '-qc', f'candidate-{time.monotonic_ns()}')
        (self.repo / path).write_text(text)
        git(self.repo, 'commit', '-qam', 'candidate')
        commit = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'switch', '-q', 'main')
        return commit

    def code(self, commit, steps=None, **changes):
        run = lambda ident, at, expect: {'id': ident, 'kind': 'tests', 'commit': at, 'expect': expect,  # noqa: E731
                                         'tests': ['tests/test_example.py'], 'needs': needs()}
        checks = {name: 'ok' for name in intake.BOUNDARIES[:4]} | {'order': 'failed'}
        finding = {'kind': 'failure', 'cause': {'id': 'wrong-order', 'text': 'The order is wrong.'},
                   'failure': {'state': 'failing', 'checks': checks}, 'depends_on': [{'path': CODE}]}
        return {'schema': rt.SPEC, 'finding': finding, 'implementation': 'Build', 'note': 'fix the order',
                'recheck': {'on': [f'file:{CODE}'], 'note': 'another file'}, 'paths': [CODE], 'data_sources': [],
                'steps': steps or [run('before', 'base', 'fail'), run('after', commit, 'pass')], **changes}

    def twin(self, commit):
        run = lambda ident, at, expect: {'id': ident, 'kind': 'twin', 'commit': at, 'expect': expect, 'data': str(self.tmp / 'data'),  # noqa: E731
                                         'live': str(self.tmp / 'capture.db'), 'seed': 'seed', 'day': '2026-12-14', 'window': 'w',
                                         'needs': needs(5, 5)}
        return self.code(commit, [run('before', 'base', 'failed'), run('after', commit, 'passed')], data_sources=['owner_replay'])

    def command(self):
        """The same tick in its own process, which a test can kill."""
        return [sys.executable, __file__, str(self.repo), str(self.tmp / 'plan.json')]


def needs(runs=0, calls=0, minutes=5):
    return {'worker_runs': runs, 'model_calls': calls, 'wall_clock_minutes': minutes, 'api_usd': 0}


@pytest.fixture(autouse=True)
def alone(request):
    """A process without a trace is reported by every run on this machine, so tests that make one run by themselves."""
    with (Path(tempfile.gettempdir()) / 'research-tick-2092-tests.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if 'untraceable' in request.fixturenames else fcntl.LOCK_SH)
        yield


@pytest.fixture
def untraceable(alone):
    """Marks a test that makes such a process."""


@pytest.fixture
def bench(tmp_path, template, monkeypatch):
    monkeypatch.setenv('AGENTOS_EVAL_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('PYTHONDONTWRITEBYTECODE', '1')
    found = Bench(tmp_path, template)
    scope = json.loads(json.dumps(SYNTHETIC['iterations'][0]['research_delegation']['allowed']))
    scope['data_sources'].append('owner_replay')
    found.set_plan({'allowed': scope})
    found.allowed = scope
    return found


def wait_for(condition, seconds=40):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, 'nothing happened in time'
        time.sleep(0.05)


def refused(bench, path, *reasons, **changes):
    """This tick starts nothing and writes nothing."""
    before, calls = bench.files(), bench.calls
    result = bench.tick(path, **changes)
    assert (result['did'], result['reasons'], result['notice']) == ('nothing', list(reasons), None)
    assert bench.calls == calls and bench.files() == before
    return result


# --- no authority, no work ------------------------------------------------------------------------

def test_the_real_command_refuses_every_run_while_the_proposal_is_not_in_force(bench):
    path = bench.write(bench.text())
    for arguments in (['run'], ['run', str(path)]):
        done = subprocess.run([sys.executable, '-m', 'scripts.dev.research_tick', *arguments], cwd=ROOT, capture_output=True,
                              text=True, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src'), 'IN_FORCE': '1'})
        assert done.returncode == 3 and json.loads(done.stdout)['reasons'] == ['not_adopted'], done.stderr
    assert bench.files() == []
    planned = rt.plan(bench.setup(in_force=False), path)
    assert planned['step'] == 'current' and 'not_adopted' in planned['reasons'] and bench.files() == []


def test_a_synthetic_authorisation_never_runs_on_the_real_checkout(bench):
    with pytest.raises(ValueError, match='synthetic'):
        bench.setup(repo=ROOT)
    assert bench.setup(repo=ROOT, in_force=delegation.IN_FORCE).in_force is False


@pytest.mark.parametrize('change,reason', [
    (lambda b: setattr(b, 'in_force', False), 'not_adopted'),
    (lambda b: b.set_plan(next_goal={'id': None, 'status': 'active'}), 'no_delegation'),
    (lambda b: b.set_plan({'state': 'revoked', 'revoked_by': SYNTHETIC['iterations'][0]['research_delegation']['activated_by']}),
     'state_revoked'),
    (lambda b: b.set_plan({'state': 'paused', 'paused_by': SYNTHETIC['iterations'][0]['research_delegation']['activated_by']}),
     'state_paused'),
    (lambda b: setattr(b, 'now', datetime(2026, 1, 8, tzinfo=timezone.utc)), 'expired'),
    (lambda b: setattr(b, 'now', datetime(2025, 12, 31, tzinfo=timezone.utc)), 'not_started'),
    (lambda b: b.set_plan({'budget': {'worker_runs': 60}}), 'invalid_record'),
    (lambda b: b.set_plan({'budget': dict.fromkeys(rt.KEYS, 0)}), 'budget_exceeded_worker_runs'),
    (lambda b: (b.tmp / 'plan.json').write_text('{'), 'unreadable: DeliveryError'),
])
def test_without_a_valid_scope_or_budget_nothing_starts(bench, change, reason):
    path = bench.write(bench.text())
    change(bench)
    result = bench.tick(path)
    assert result['did'] == 'nothing' and result['reasons'][0] == reason
    assert bench.calls == [] and bench.files() == []


def test_no_input_is_quiet(bench):
    refused(bench, None, 'no_input')


def test_an_earlier_decision_is_not_retried_until_its_condition_changes(bench):
    spec = bench.text()
    decision = intake.evaluate(spec['finding'], repo=bench.repo)
    intake.record_outcome(decision, {'disposition': 'rejected', 'reason': 'evaluated', 'implementation': None, 'note': 'no gain',
                                     'evidence': [{'ref': 'x', 'class': 'design'}], 'recheck': spec['recheck']}, repo=bench.repo)
    refused(bench, bench.write(spec), 'unchanged: the earlier decision stands')
    spec['finding']['versions']['worker'] = 'm/2'
    assert bench.tick(bench.write(spec))['did'] == 'ran'
    assert bench.state()['changed'] == [{'part': 'version:worker', 'from': 'm/1', 'to': 'm/2'}]


def test_an_unclean_or_unreviewed_checkout_evaluates_nothing(bench):
    path = bench.write(bench.text())
    (bench.repo / TARGET).write_text(BETTER)
    refused(bench, path, 'checkout_not_clean')
    git(bench.repo, 'checkout', '-q', TARGET)
    (bench.repo / 'src/new.py').write_text('')
    refused(bench, path, 'checkout_not_clean')
    (bench.repo / 'src/new.py').unlink()
    git(bench.repo, 'switch', '-q', '--detach')
    git(bench.repo, 'commit', '-q', '--allow-empty', '-m', 'not on main')
    refused(bench, path, 'checkout_not_reviewed')


def test_a_finding_whose_path_has_no_runner_is_not_forced_into_one(bench):
    spec = bench.text()
    spec['finding']['failure']['checks']['tool'] = 'unknown'
    result = refused(bench, bench.write(spec), *bench.tick(bench.write(spec))['reasons'])
    assert result['reasons'][0].startswith('route_observe')


# --- what an experiment file may ask for ----------------------------------------------------------

def arm(**changes):
    return lambda spec: spec['steps'][0].update(changes)


@pytest.mark.parametrize('change,message', [
    (arm(sweep_args=[*SWEEP, '--worker', 'claude-code']), 'twice'),
    (arm(sweep_args=['--worker', 'claude-code', *SWEEP[2:]]), 'Codex subscription'),
    (arm(sweep_args=['--worker=both', *SWEEP[2:]]), 'Codex subscription'),
    (arm(sweep_args=[*SWEEP, '--judge', 'openai/gpt-6']), 'API-billed'),
    (arm(sweep_args=[*SWEEP, '--judge=subscription-cli:codex']), 'max-judge-calls'),
    (arm(sweep_args=[*SWEEP, '--judge=subscription-cli:codex', '--max-judge-calls', '5']), 'Judgment AI'),
    (arm(sweep_args=[*SWEEP, '--claude-auth', 'api']), 'not supported'),
    (arm(sweep_args=[*SWEEP, '--world', 'shop']), 'not supported'),
    (arm(sweep_args=[*SWEEP, '--combined-ai', 'grok']), 'not supported'),
    (arm(sweep_args=[*SWEEP, '--seed', 'owner']), 'owner_seed'),
    (arm(sweep_args=[*SWEEP, '--seed']), 'needs a value'),
    (arm(sweep_args=[*SWEEP[:-1], '4']), 'worker runs|epochs'),
    (arm(needs=needs(2, 5)), '3 worker runs'),
    (arm(needs=needs(3)), 'Judgment AI'),
    (arm(needs={**needs(3), 'api_usd': 1}), 'no API money'),
    (arm(needs={**needs(3), 'model_calls': None}), 'every budget amount'),
    (arm(needs=needs(3, 5, minutes=0)), 'time limit'),
    (arm(id='../x'), 'slug'),
    (lambda spec: spec['steps'].pop(2), 'equal_retries'),
    (lambda spec: spec['steps'].pop(), 'then one compare'),
    (lambda spec: spec.update(paths=['docs/example.en.md']), 'registered target'),
    (lambda spec: spec.update(data_sources=[]), 'synthetic_scenarios'),
    (lambda spec: spec['steps'][3].update(needs=needs(1)), 'calls no model'),
    (lambda spec: spec.update(authority={'state': 'active'}), 'research-experiment/1'),
    (lambda spec: spec['steps'][0].update(authority='owner'), 'unknown fields'),
])
def test_an_experiment_outside_what_the_tick_can_bound_is_refused(bench, change, message):
    spec = bench.text()
    change(spec)
    with pytest.raises(ValueError, match=message):
        bench.tick(bench.write(spec))
    assert bench.calls == [] and bench.files() == []


@pytest.mark.parametrize('change,message', [
    (lambda spec: spec['steps'][1].update(commit='main'), 'full commit id'),
    (lambda spec: spec['steps'].pop(0), 'base and exactly one'),
    (lambda spec: spec['steps'][1].update(expect='fail'), 'expected to pass'),
    (lambda spec: spec['steps'][0].update(expect='pass'), 'fails on the base'),
    (lambda spec: spec['steps'][1].update(tests=['tests/test_other.py']), 'on the base and on the candidate'),
    (lambda spec: spec['paths'].append('tests/test_example.py'), 'tests_from'),
    (lambda spec: spec['steps'][1].update(tests_from='base'), 'on the base and on the candidate'),
    (lambda spec: spec['steps'].append({**spec['steps'][1], 'id': 'twice'}), 'same check'),
    (lambda spec: spec['steps'][1].update(tests=['--co']), 'tests/'),
    (lambda spec: spec['steps'][1].update(tests=['tests/../src/x.py']), 'tests/'),
    (lambda spec: spec['steps'][1].update(needs=needs(1)), 'calls no model'),
])
def test_a_code_experiment_names_exact_commits_and_tests(bench, change, message):
    spec = bench.code(bench.commit())
    change(spec)
    with pytest.raises(ValueError, match=message):
        bench.tick(bench.write(spec))


def test_a_twin_pair_replays_the_same_window(bench):
    spec = bench.twin(bench.commit())
    spec['steps'][1]['window'] = 'an easier one'
    with pytest.raises(ValueError, match='on the base and on the candidate'):
        bench.tick(bench.write(spec))


@pytest.mark.parametrize('key,value,message', [
    ('live', str(rt.LIVE_DATA / 'private/quickstart.db'), 'never the live store'),
    ('live', str(rt.LIVE_DATA).upper() + '/private/quickstart.db', 'never the live store'),
    ('live', '~/.local/share/agentos/x', 'never the live store'), ('data', str(rt.LIVE_DATA), 'never the live store'),
    ('live', 'capture.db', 'absolute'), ('data', 'data', 'absolute')])
def test_a_replay_never_reads_the_live_store(bench, key, value, message):
    spec = bench.twin(bench.commit())
    for step in spec['steps']:
        step[key] = value
    with pytest.raises(ValueError, match=message):
        bench.tick(bench.write(spec))


def test_a_link_to_the_live_store_is_the_live_store(tmp_path):
    store = tmp_path / 'live/private/quickstart.db'
    store.parent.mkdir(parents=True)
    store.write_text('x')
    (tmp_path / 'soft').symlink_to(tmp_path / 'live')
    os.link(store, tmp_path / 'hard.db')
    assert all(rt._is_live(path, tmp_path / 'live') for path in (tmp_path / 'soft/private/quickstart.db', tmp_path / 'hard.db', store))
    assert not rt._is_live(tmp_path / 'capture.db', tmp_path / 'live')


def test_a_candidate_commit_changes_only_its_declared_paths(bench):
    commit = bench.commit(path='README.md', text='z\n')
    result = bench.tick(bench.write(bench.code(commit)))
    assert result['reasons'][0].startswith('undeclared_changes') and bench.calls == [] and rt.experiments() == []


def test_a_protected_path_is_refused_by_the_delegation(bench):
    spec = bench.code(bench.commit())
    spec['paths'].append('scripts/dev/research_tick.py')
    refused(bench, bench.write(spec), 'path_protected')


# --- the three existing paths ----------------------------------------------------------------------

def finish(bench, path=None, limit=6):
    """Tick until nothing is left to do; one result per tick."""
    results = []
    for _ in range(limit):
        results.append(bench.tick(path))
        if results[-1]['did'] == 'nothing' or 'verdict' in results[-1]:
            return results
    raise AssertionError(results)


def test_a_text_experiment_takes_one_step_per_tick_and_hands_a_preferred_candidate_over(bench):
    path = bench.write(bench.text())
    first = bench.tick(path)
    assert (first['did'], first['step'], first['attempt'], first['notice']) == ('ran', 'current', 'done', None)
    assert len(bench.calls) == 1
    assert intake.lookup(bench.text()['finding'])['disposition'] == 'experiment'     # recorded before the run
    results = finish(bench)     # the open experiment continues without its file
    assert [row['step'] for row in results] == ['general', 'retries', 'compare']
    assert results[-1]['verdict'] == 'preferred' and results[-1]['notice'] and len(bench.calls) == 3
    state = bench.state()
    handoff = json.loads(Path(state['handoff']).read_text())
    assert state['state'] == 'handoff' and handoff['candidate']['digests']['general'] == text_digest(BETTER)
    assert [row['step'] for row in handoff['evidence']] == ['current', 'general', 'retries', 'compare']
    assert handoff['evidence'][-1]['found']['comparability'] == 'matched'
    # The sandboxes' own Judgment AI calls are in no record, so their reservation stays charged.
    assert handoff['usage']['program']['worker_runs'] == 9 and handoff['usage']['program']['model_calls'] == 15
    assert handoff['usage']['attempts'][0]['unobserved'] == ['model_calls']
    assert git(bench.repo, 'status', '--porcelain') == '' and (bench.repo / TARGET).read_text() == BASE
    assert git(bench.repo, 'rev-parse', 'main') == bench.base and git(bench.repo, 'branch', '--list') == '* main'
    # Handed over: the next ticks have nothing to do and nothing to say.
    refused(bench, path, 'handoff: waits for its next authority')
    refused(bench, None, 'no_input')


def test_a_rejected_text_is_filed_and_not_run_again(bench):
    bench.mode('even')
    spec = bench.text(WORSE)
    path = bench.write(spec)
    assert finish(bench, path)[-1]['verdict'] == 'rejected'
    entry = intake.lookup(spec['finding'])
    assert (entry['disposition'], entry['reason'], entry['recheck']['on'][0]) == ('rejected', 'evaluated', 'version:worker')
    refused(bench, path, 'closed: rejected')
    other = bench.text(WORSE, note='the same idea in another file')
    refused(bench, bench.write(other), 'unchanged: the earlier decision stands')


def test_a_code_experiment_needs_the_failure_on_the_base_and_the_fix_on_the_candidate(bench):
    commit = bench.commit()
    results = finish(bench, bench.write(bench.code(commit)))
    assert [row['step'] for row in results] == ['before', 'after'] and results[-1]['verdict'] == 'preferred'
    state = bench.state()
    assert [attempt['commit'] for attempt in state['attempts']] == [bench.base, commit]
    assert state['attempts'][0]['evidence']['pins'] == {'tests': 1, 'failures': 1, 'errors': 0, 'skipped': 0}
    assert bench.calls == []


def test_a_code_candidate_that_does_not_fix_it_is_rejected(bench):
    spec = bench.code(bench.commit('Still wrong.\n'))
    assert finish(bench, bench.write(spec))[-1]['verdict'] == 'rejected'
    assert intake.lookup(spec['finding'])['disposition'] == 'rejected'


def test_a_failure_the_base_does_not_show_ends_the_experiment_early(bench):
    spec = bench.code(bench.commit())
    (bench.repo / CODE).write_text(BETTER)      # the base already behaves
    git(bench.repo, 'commit', '-qam', 'fixed meanwhile')
    spec = bench.code(bench.commit(BETTER + 'more\n'))
    result = bench.tick(bench.write(spec))
    assert result['step'] == 'before' and result['verdict'] == 'not_reproduced'
    assert intake.lookup(spec['finding'])['disposition'] == 'defer' and len(bench.state()['attempts']) == 1


@pytest.mark.parametrize('body,why', [('import missing_module\n', 'errors'), ('', 'no result|no test ran'),
                                      ('import pytest\n\n\n@pytest.mark.skip\ndef test_x():\n    pass\n', 'skipped')])
def test_a_test_that_did_not_run_is_no_evidence(bench, body, why):
    import re
    (bench.repo / 'tests/test_example.py').write_text(body)
    git(bench.repo, 'commit', '-qam', 'another test')
    result = bench.tick(bench.write(bench.code(bench.commit())))
    assert result['attempt'] == 'failed' and re.search(why, result['reasons'][0])


def test_the_candidates_own_test_can_run_on_the_base(bench):
    git(bench.repo, 'switch', '-qc', 'candidate')
    (bench.repo / 'tests/test_new.py').write_text((bench.repo / 'tests/test_example.py').read_text())
    (bench.repo / CODE).write_text(BETTER)
    git(bench.repo, 'add', '-A')
    git(bench.repo, 'commit', '-qm', 'candidate')
    commit = git(bench.repo, 'rev-parse', 'HEAD')
    git(bench.repo, 'switch', '-q', 'main')
    spec = bench.code(commit)
    for step in spec['steps']:
        step.update(tests=['tests/test_new.py'], tests_from=commit)
    spec['paths'].append('tests/test_new.py')
    refused(bench, bench.write(spec), 'path_outside_scope')
    scope = {**bench.allowed, 'paths': [*bench.allowed['paths'], 'tests/']}
    bench.set_plan({'allowed': scope})
    assert finish(bench, bench.write(spec))[-1]['verdict'] == 'preferred'


def test_a_twin_experiment_is_judged_by_the_twins_own_acceptance(bench):
    commit = bench.commit()
    results = finish(bench, bench.write(bench.twin(commit)))
    assert results[-1]['verdict'] == 'preferred' and len(bench.calls) == 2
    first, second = bench.state()['attempts']
    assert first['evidence']['pins']['verdict'] == 'failed' and second['evidence']['pins']['source'] == commit
    assert first['command'][0] == sys.executable
    # Works are counted from the replay's own store; Still's judgment calls are not seen, so their reservation stays.
    assert first['used']['worker_runs'] == 1 and first['used']['model_calls'] == 5 and first['unobserved'] == ['model_calls']


# --- evidence, not a return code ------------------------------------------------------------------

def test_a_successful_return_without_the_runners_record_is_no_evidence(bench):
    bench.mode('lie')
    result = bench.tick(bench.write(bench.text()))
    assert result['attempt'] == 'failed' and result['notice']
    state = bench.state()
    assert state['state'] == 'blocked' and state['attempts'][0]['used']['worker_runs'] == 3     # charged, not zero


def forged(bench, monkeypatch, **changes):
    """Run the first arm for real, then judge a changed copy of what it recorded."""
    path = bench.write(bench.text())
    bench.tick(path)
    state = bench.state()
    attempt = state['attempts'][0]
    record = json.loads(Path(attempt['artifact']).read_text())
    for key, value in changes.items():
        record[key] = {**record[key], **value} if isinstance(value, dict) else value
    Path(attempt['artifact']).write_text(json.dumps(record))
    return rt._arm_evidence(bench.setup(), state, state['spec']['steps'][0], Path(attempt['artifact']))['wrong']


@pytest.mark.parametrize('changes,wrong', [
    ({}, []), ({'registration': 'sha256:0'}, ['registration']), ({'git_head': 'other'}, ['git_head']), ({'role': 'candidate'}, ['role']),
    ({'pins': {'harness': 'other'}}, ['harness']), ({'run_id': 'run-9'}, ['run ledger']), ({'run_id': None}, ['run ledger']),
    ({'records': []}, ['run ledger']), ({'sweep_args': []}, ['sweep_args']), ({'schema': 'x'}, ['schema']),
    ({'target_path': 'README.md'}, ['target_path'])])
def test_an_arm_counts_only_with_its_pins_and_its_entry_in_the_run_ledger(bench, monkeypatch, changes, wrong):
    assert forged(bench, monkeypatch, **changes) == wrong


def test_evidence_edited_after_it_was_accepted_stops_the_experiment(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    artifact = Path(bench.state()['attempts'][0]['artifact'])
    artifact.write_text(artifact.read_text().replace('"passed": 0.0', '"passed": 0.1'))
    refused(bench, path, 'evidence_changed')


def test_a_replay_of_another_commit_is_no_evidence(bench):
    bench.mode('other source')
    result = bench.tick(bench.write(bench.twin(bench.commit())))
    assert result['attempt'] == 'failed' and 'source' in result['reasons'][0]


def test_an_input_changed_after_selection_is_not_used(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    copy = rt._folder(bench.state()['id']) / 'files/general.txt'
    copy.write_text(WORSE)
    refused(bench, None, 'inputs_changed')


def test_runners_get_no_credentials_and_no_outside_eval_setting(bench, monkeypatch):
    for name in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GITHUB_TOKEN', 'AGENTOS_EVAL_JUDGE_MODEL', 'AGENTOS_EVAL_SEED'):
        monkeypatch.setenv(name, 'x')
    bench.tick(bench.write(bench.text()))
    seen = set(bench.calls[0]['env'])
    assert 'AGENTOS_EVAL_HOME' in seen
    assert not seen & {'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GITHUB_TOKEN', 'AGENTOS_EVAL_JUDGE_MODEL', 'AGENTOS_EVAL_SEED'}
    assert '--no-local' in bench.calls[0]['args']


# --- one owner, crash and resume ------------------------------------------------------------------

def test_two_ticks_never_own_one_experiment_and_a_killed_one_releases_it(bench):
    path = bench.write(bench.text())
    bench.mode('stubborn')
    first = subprocess.Popen([*bench.command(), str(path)], stdout=subprocess.PIPE, text=True)
    try:
        wait_for((bench.home / 'deaf').exists)
        second = subprocess.run([*bench.command(), str(path)], capture_output=True, text=True, timeout=60)
        assert json.loads(second.stdout)['reasons'] == ['owned_by_another_tick'], second.stderr
        # The reservation is on disk while the runner works.
        assert rt.usage('SYNTHETIC-RESEARCH-01')['worker_runs'] == 3 and len(bench.calls) == 1
        runner = bounded_run.Family(first.pid).update()[0]
        started = [runner, *bounded_run.Family(runner).update()]
        assert len(started) >= 4        # both supervisors, arm, sweep
    finally:
        first.send_signal(signal.SIGKILL)
        first.wait()
    bench.mode('')
    # The runner ignores its first signal. Until it is really gone the experiment still belongs to the dead tick.
    assert bench.tick(path)['reasons'] == ['owned_by_another_tick'] and any(alive(pid) for pid in started)
    wait_for(lambda: not any(alive(pid) for pid in started))      # nothing goes on spending without its tick
    wait_for(lambda: bench.tick(path)['did'] == 'ran')
    crashed, retried = bench.state()['attempts']
    assert (crashed['state'], crashed['reason'], retried['state']) == ('stopped', 'crash', 'done')
    # The lost run keeps its worst case; the retry is charged once.
    assert crashed['used']['worker_runs'] == 3 and 'worker_runs' in crashed['unobserved']
    assert rt.usage('SYNTHETIC-RESEARCH-01')['worker_runs'] == 6 and len(bench.calls) == 2


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()[:1] not in ('Z', '')


def test_a_finished_run_whose_tick_died_is_collected_not_repeated(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    state = bench.state()
    attempt = state['attempts'][0]
    for key in ('evidence', 'artifact_digest', 'ended_at', 'unobserved'):
        attempt.pop(key)
    attempt.update(state='running', used=None)       # as it was on disk when the runner had just written its record
    rt._save(state)
    result = bench.tick(path)
    assert (result['did'], result['step'], len(bench.calls)) == ('recovered', 'current', 1)
    assert rt.usage('SYNTHETIC-RESEARCH-01')['worker_runs'] == 3 and len(bench.state()['attempts']) == 1
    assert bench.state()['attempts'][0]['used']['wall_clock_minutes'] == 5      # the lost time is not zero


def test_a_step_cut_off_twice_waits_for_a_named_change(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    state = bench.state()
    for _ in range(2):
        state['attempts'].append({**state['attempts'][0], 'number': len(state['attempts']) + 1, 'step': 'general', 'state': 'running',
                                  'used': None, 'artifact': str(bench.tmp / 'none')})
        rt._save(state)
        (rt._folder(state['id']) / f'attempt-{len(state["attempts"])}.started').touch()
        (rt._folder(state['id']) / f'attempt-{len(state["attempts"])}.left').write_text('done\n')
        bench.mode('lie')
        if len(state['attempts']) == 3:
            told = bench.tick(path)       # the tick that finds the second one says so
            assert (told['did'], told['reasons']) == ('recovered', ['crash']) and 'cut off 2 times' in told['notice']
        else:
            rt._collect(bench.setup(), state, state['attempts'][-1], ended='crash')
    bench.mode('')
    refused(bench, path, 'blocked: general was cut off 2 times')
    rt.resume(bench.setup(), 'session', 'the machine was out of disk', state['id'])
    assert bench.tick(path)['attempt'] == 'done'


@pytest.mark.parametrize('disposition', ['experiment', 'rejected'])
def test_a_tick_that_died_right_after_filing_does_not_file_twice(bench, monkeypatch, disposition):
    path = bench.write(bench.text(WORSE))
    if disposition == 'rejected':
        bench.mode('even')
        for _ in range(3):
            bench.tick(path)
    real = rt._save

    def die(state):
        if disposition == 'experiment' or state['state'] == 'closed':
            raise KeyboardInterrupt
        real(state)
    monkeypatch.setattr(rt, '_save', die)
    with pytest.raises(KeyboardInterrupt):
        bench.tick(path)
    monkeypatch.setattr(rt, '_save', real)
    filed = len(intake.read_records())
    bench.tick(path)
    assert len(intake.read_records()) == filed and intake.read_records()[-1]['disposition'] == disposition
    assert len(rt.experiments()) == 1
    assert (bench.state()['state'], bench.state()['verdict']) == (
        ('closed', 'rejected') if disposition == 'rejected' else ('open', None))


def test_another_experiment_on_the_same_candidate_waits(bench):
    bench.tick(bench.write(bench.text()))
    other = bench.text(note='another file for the same candidate')
    assert refused(bench, bench.write(other), 'another_experiment_is_open: ' + bench.state()['id'])


def test_a_record_another_session_added_ends_the_experiment_as_stale(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    finding = bench.text()['finding']
    intake.record_outcome(intake.evaluate(finding, repo=bench.repo), {
        'disposition': 'defer', 'reason': 'evaluated', 'implementation': None, 'note': 'by hand',
        'evidence': [{'ref': 'x', 'class': 'design'}], 'recheck': bench.text()['recheck']}, repo=bench.repo)
    result = bench.tick()
    assert result['reasons'] == ['stale: another record was added for this candidate'] and result['notice']
    assert len(bench.calls) == 1


def test_a_handed_over_experiment_can_be_closed_after_another_record(bench):
    finish(bench, bench.write(bench.text()))
    finding = bench.text()['finding']
    intake.record_outcome(intake.evaluate(finding, repo=bench.repo), {
        'disposition': 'keep', 'reason': 'evaluated', 'implementation': None, 'note': 'by hand',
        'evidence': [{'ref': 'x', 'class': 'design'}], 'recheck': bench.text()['recheck']}, repo=bench.repo)
    rt.close(bench.setup(), bench.state()['id'], 'superseded')
    assert bench.state()['state'] == 'closed' and intake.lookup(finding)['disposition'] == 'keep'


def test_an_uncommitted_edit_neither_ends_nor_judges_an_experiment(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    state = bench.state()
    (bench.repo / TARGET).write_text('An edit in progress.\n')
    refused(bench, path, 'checkout_not_clean')
    state['attempts'][0].update(state='running', used=None)
    rt._save(state)
    refused(bench, path, 'checkout_not_clean')      # the result waits for a checkout whose scorer is the reviewed one
    git(bench.repo, 'checkout', '-q', TARGET)
    assert bench.tick(path)['did'] == 'recovered' and len(bench.calls) == 1


# --- changed conditions ---------------------------------------------------------------------------

def test_an_unrelated_merge_does_not_disturb_an_experiment_and_its_arms_stay_on_one_commit(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    (bench.repo / 'README.md').write_text('y\n')
    git(bench.repo, 'commit', '-qam', 'unrelated')
    assert finish(bench)[-1]['verdict'] == 'preferred'
    assert {attempt['commit'] for attempt in bench.state()['attempts']} == {bench.base}


def test_a_merge_that_changes_a_named_condition_invalidates_the_evidence(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    (bench.repo / TARGET).write_text('Another base.\n')
    git(bench.repo, 'commit', '-qam', 'relevant')
    result = bench.tick()
    assert result['did'] == 'ended' and result['reasons'][0].startswith('stale: changed since it was selected') and result['notice']
    assert len(bench.calls) == 1 and bench.state()['state'] == 'stale'
    refused(bench, None, 'no_input')


def test_revocation_between_steps_stops_the_experiment(bench):
    path = bench.write(bench.text())
    bench.tick(path)
    owner = SYNTHETIC['iterations'][0]['research_delegation']['activated_by']
    bench.set_plan({'allowed': bench.allowed, 'state': 'revoked', 'revoked_by': owner})
    refused(bench, path, 'state_revoked')
    refused(bench, None, 'state_revoked')


def test_revocation_after_the_tick_began_stops_the_run(bench):
    """The scope is read again right before the runner starts."""
    path = bench.write(bench.text())
    owner = SYNTHETIC['iterations'][0]['research_delegation']['activated_by']
    asked = []

    def main():
        asked.append(1)
        if len(asked) == 2:
            bench.set_plan({'allowed': bench.allowed, 'state': 'revoked', 'revoked_by': owner})
        return (bench.tmp / 'plan.json').read_text(), bench.base
    assert bench.tick(path, main=main)['reasons'] == ['state_revoked'] and bench.calls == []
    assert bench.state()['attempts'] == []


@pytest.mark.parametrize('stop,reason', [('pause', 'paused'), ('revoke', 'scope')])
def test_a_running_step_stops_on_pause_and_revocation(bench, stop, reason):
    import threading
    path = bench.write(bench.text())
    bench.mode('hang')
    results = []
    worker = threading.Thread(target=lambda: results.append(bench.tick(path, recheck_seconds=0.5)))
    worker.start()
    wait_for(lambda: bench.calls)
    if stop == 'pause':
        rt.pause(bench.setup(), 'owner', 'I need the machine')
    else:
        bench.set_plan({'allowed': bench.allowed, 'state': 'revoked',
                        'revoked_by': SYNTHETIC['iterations'][0]['research_delegation']['activated_by']})
    worker.join(40)
    assert results[0]['reasons'] == [reason] and results[0]['notice'] is None
    attempt = bench.state()['attempts'][0]
    assert attempt['state'] == 'stopped' and attempt['used']['worker_runs'] == 3 and bench.state()['state'] == 'open'


def test_an_unreachable_origin_does_not_stop_a_bounded_run_but_admits_no_new_one(bench):
    path = bench.write(bench.text())
    bench.mode('slow')
    asked = []

    def main():
        asked.append(1)
        if len(asked) > 2:
            raise subprocess.TimeoutExpired('git', 60)
        return (bench.tmp / 'plan.json').read_text(), bench.base
    assert bench.tick(path, main=main, recheck_seconds=0.5)['attempt'] == 'done' and len(asked) > 2
    refused(bench, path, 'unreadable: TimeoutExpired', main=main)


# --- budget, time and capacity --------------------------------------------------------------------

def test_the_worst_case_must_fit_what_is_left_and_unknown_use_is_not_zero(bench):
    budget = SYNTHETIC['iterations'][0]['research_delegation']['budget']
    bench.set_plan({'allowed': bench.allowed, 'budget': {**budget, 'worker_runs': 5}})
    path = bench.write(bench.text())
    bench.tick(path)
    refused(bench, path, 'budget_exceeded_worker_runs')     # 3 used, 3 needed, 5 allowed
    state = bench.state()
    state['attempts'][0]['used']['worker_runs'] = None
    rt._save(state)
    assert rt.usage(state['program'])['worker_runs'] is None
    refused(bench, path, 'usage_unknown_worker_runs')


def test_an_unread_replay_leaves_its_worker_runs_unknown(tmp_path):
    attempt = {'kind': 'twin', 'reserved': needs(5, 5)}
    rt._settle(attempt, {'worker_runs': None}, 2.5)
    assert attempt['used'] == {'worker_runs': None, 'model_calls': 5, 'wall_clock_minutes': 2.5, 'api_usd': 0}
    assert rt._twin_jobs(tmp_path / 'never') == 0
    begun = tmp_path / 'begun'
    begun.mkdir()
    (begun / 'timeline.jsonl').write_text('{"kind": "window", "start": 1}\n{"kind": "startup_failed"}\n')
    assert rt._twin_jobs(begun) == 0                # it stopped before Still ran on the window
    (begun / 'timeline.jsonl').write_text('{"kind": "window", "start": 1}\n{"kind": "judgment_ready"}\n')
    assert rt._twin_jobs(begun) is None


def test_unknown_worker_runs_can_be_stated_but_never_below_their_reservation(bench):
    bench.tick(bench.write(bench.twin(bench.commit())))
    state = bench.state()
    state['attempts'][0]['used']['worker_runs'] = None
    rt._save(state)
    with pytest.raises(ValueError, match='not less'):
        rt.settle(bench.setup(), state['id'], 4, 'a guess')
    rt.settle(bench.setup(), state['id'], 7, 'counted in the server log')
    assert rt.usage(state['program'])['worker_runs'] == 7 and bench.state()['attempts'][0]['stated']
    with pytest.raises(ValueError, match='no unknown'):
        rt.settle(bench.setup(), state['id'], 7, 'again')


def test_waiting_for_the_machine_is_neither_charged_nor_timed(bench, monkeypatch):
    wait = 'import subprocess, sys, time; time.sleep(4); sys.exit(subprocess.call(sys.argv[1:]))'
    spec = bench.text()
    spec['steps'][0]['needs']['wall_clock_minutes'] = 0.05         # 3 seconds, less than the queue
    result = bench.tick(bench.write(spec), machine_lock=(sys.executable, '-c', wait))
    assert result['attempt'] == 'done', result
    monkeypatch.setattr(rt, 'QUEUE_SECONDS', 1)
    bench.now = datetime(2026, 1, 7, 23, 59, 58, tzinfo=timezone.utc)
    result = bench.tick(None, machine_lock=(sys.executable, '-c', wait.replace('4', '600')))
    attempt = bench.state()['attempts'][1]
    assert result['reasons'] == ['not_started'] and attempt['used'] == dict.fromkeys(rt.KEYS, 0)
    assert bench.state()['state'] == 'open' and len(bench.calls) == 1


def test_a_missing_interpreter_is_found_before_anything_is_charged(bench, tmp_path, monkeypatch):
    refused(bench, bench.write(bench.text()), 'no_python_with_inspect_ai', python=lambda kind: None)
    monkeypatch.setitem(rt.MODULES, 'arm', 'json')
    monkeypatch.setitem(rt.MODULES, 'twin', 'no_such_module')
    assert rt._interpreter('arm') == sys.executable and rt._interpreter('twin') is None
    venv = bench.home / 'venv/bin/python'
    venv.parent.mkdir(parents=True)
    venv.write_text('#!/bin/sh\nexit 0\n')
    venv.chmod(0o755)
    assert rt._interpreter('twin') == str(venv)


def test_the_budget_is_shared_by_all_experiments_of_the_program(bench):
    bench.tick(bench.write(bench.text()))
    budget = SYNTHETIC['iterations'][0]['research_delegation']['budget']
    bench.set_plan({'allowed': bench.allowed, 'budget': {**budget, 'worker_runs': 7}})
    refused(bench, bench.write(bench.twin(bench.commit())), 'budget_exceeded_worker_runs')


def test_the_wall_clock_stops_a_run(bench):
    spec = bench.text()
    spec['steps'][0]['needs']['wall_clock_minutes'] = 0.05
    bench.mode('hang')
    result = bench.tick(bench.write(spec))
    assert result['attempt'] == 'failed' and result['reasons'] == ['time_limit'] and bench.state()['state'] == 'blocked'
    assert bench.state()['attempts'][0]['used']['wall_clock_minutes'] >= 0.05


def test_a_run_never_outlasts_the_delegation(bench):
    bench.now = datetime(2026, 1, 7, 23, 59, 58, tzinfo=timezone.utc)
    bench.mode('hang')
    started = time.monotonic()
    assert bench.tick(bench.write(bench.text()))['reasons'] == ['time_limit'] and time.monotonic() - started < 60


@pytest.mark.parametrize('kind', ['text', 'twin'])
def test_a_usage_limit_stops_admission_until_its_reset_and_is_not_polled(bench, kind):
    path = bench.write(bench.text() if kind == 'text' else bench.twin(bench.commit()))
    bench.mode('limit')
    reached = {'read_at': NOW, 'windows': [{'minutes': 300, 'used_percent': 100, 'resets_at': NOW + timedelta(hours=2)}]}
    result = bench.tick(path, meter=lambda: reached if bench.calls else bench.meter())
    assert result['reasons'] == ['subscription_limit'] and bench.state()['state'] == 'open'
    until = (NOW + timedelta(hours=2)).isoformat()
    for _ in range(3):
        refused_now = bench.tick(path)
        assert refused_now['reasons'] == ['subscription_limit_until ' + until] and refused_now['notice'] is None
    assert len(bench.calls) == 1
    bench.now = NOW + timedelta(hours=3)
    bench.mode('')
    assert bench.tick(path)['attempt'] == 'done' and len(bench.calls) == 2


def test_a_limit_with_no_known_reset_waits_for_somebody_to_name_the_change(bench):
    path = bench.write(bench.text())
    bench.mode('limit')
    bench.tick(path)
    bench.now, _ = NOW + timedelta(days=2), bench.mode('')
    assert bench.tick(path)['reasons'] == ['subscription_limit_reset_unknown'] and len(bench.calls) == 1
    rt.resume(bench.setup(), 'session', 'the plan window reset')
    assert bench.tick(path)['attempt'] == 'done'


def test_capacity_is_kept_for_the_live_still(bench):
    path = bench.write(bench.text())
    bench.used_percent = 80
    refused(bench, path, 'live_reserve_300_minutes')
    bench.resets_at = NOW - timedelta(minutes=1)        # that window is over
    assert bench.tick(path)['did'] == 'ran'
    bench.resets_at = None
    for meter in (lambda: None, lambda: {'read_at': NOW, 'windows': []},
                  lambda: {'read_at': NOW - timedelta(days=2), 'windows': [{'minutes': 300, 'used_percent': 1, 'resets_at': None}]}):
        assert bench.tick(path, meter=meter)['reasons'] == ['capacity_unknown']
    assert len(bench.calls) == 1


APP_SERVER = """
import json, sys, time
for line in sys.stdin:
    asked = json.loads(line)
    if asked['method'] == 'initialize':
        print(json.dumps({'method': 'configWarning', 'params': {}}), flush=True)
        print(json.dumps({'id': asked['id'], 'result': {}}), flush=True)
    if asked['method'] == 'account/rateLimits/read':
        %s
"""


def capacity(meter):
    try:
        rt._capacity(rt.Setup(repo=ROOT, in_force=delegation.IN_FORCE, main=None, now=lambda: datetime.now(timezone.utc),
                              meter=meter, python=None))
    except rt.Refused as exc:
        return exc.reasons
    return []


@pytest.mark.parametrize('minutes, reasons', [(0, []), (-6, ['capacity_unknown']), (1, ['capacity_unknown'])])
def test_a_reading_is_as_old_as_its_own_end_and_never_from_the_future(tmp_path, monkeypatch, minutes, reasons):
    monkeypatch.setenv('AGENTOS_EVAL_HOME', str(tmp_path))

    def meter():
        time.sleep(0.05)
        return {'read_at': datetime.now(timezone.utc) + timedelta(minutes=minutes),
                'windows': [{'minutes': 10080, 'used_percent': 1, 'resets_at': None}]}
    assert capacity(meter) == reasons


@pytest.mark.parametrize('answer, reasons', [
    # One weekly window, as on this machine, and two windows, as on other plans.
    ({'primary': (10080, 40)}, []), ({'primary': (10080, 85)}, ['live_reserve_10080_minutes']),
    ({'primary': (300, 10), 'secondary': (10080, 20)}, []), ({'primary': (300, 81), 'secondary': (10080, 20)}, ['live_reserve_300_minutes']),
    ({'primary': (300, 10), 'secondary': (10080, 99)}, ['live_reserve_10080_minutes']),
    # A limit the provider names holds at any percentage, also after the time it would reset.
    *[({'primary': (10080, 1), **said}, ['live_reserve_10080_minutes']) for said in (
        {'rateLimitReachedType': 'workspace_member_usage_limit_reached'}, {'spendControlReached': True}, {'ordinaryUsageAllowed': False})],
    # Nothing readable is not free capacity: signed out, an older CLI, a silent or a broken one, a renamed field.
    ('error', ['capacity_unknown']), ('silent', ['capacity_unknown']), ('closed', ['capacity_unknown']),
    ('far', ['capacity_unknown']), ('wrapped', ['capacity_unknown']),
    ('garbled', ['capacity_unknown']), ('renamed', ['capacity_unknown']), ('no window', ['capacity_unknown'])])
def test_the_account_is_asked_for_its_use_now(tmp_path, monkeypatch, answer, reasons):
    """#2094: a session file told of another day; a live Still that writes none left the tick without a reading."""
    monkeypatch.setenv('AGENTOS_EVAL_HOME', str(tmp_path))
    if isinstance(answer, dict):
        limits = {name: {'usedPercent': said[1], 'windowDurationMins': said[0], 'resetsAt': int(time.time()) + 9000}
                  if isinstance(said, tuple) else said for name, said in answer.items()}
        if len(answer) == 2 and 'primary' in answer and 'secondary' not in answer:
            limits['primary']['resetsAt'] = 1
    else:
        limits = {'renamed': {'primary': {'used': 1}}, 'far': {'primary': {'usedPercent': 1, 'resetsAt': 10 ** 20}}}.get(answer, {})
    allowed = limits.pop('ordinaryUsageAllowed', True)
    reply = {'error': "print(json.dumps({'id': 2, 'error': {'code': -32601}}), flush=True)", 'silent': 'time.sleep(60)',
             'closed': 'sys.exit(1)', 'garbled': "print('{', flush=True)",
             'wrapped': "import subprocess; subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'])"}.get(
                 str(answer), f"print(json.dumps({{'id': 2, 'result': {{'rateLimits': {limits!r}, 'ordinaryUsageAllowed': {allowed}}}}}), flush=True)")
    server = tmp_path / 'server.py'
    server.write_text(APP_SERVER % reply)
    begun = time.monotonic()
    # Through the callback, as a tick asks: the reading ends after the check has begun.
    assert capacity(lambda: rt._codex_meter((sys.executable, str(server)), seconds=2)) == reasons
    assert time.monotonic() - begun < 15        # also when the process that holds the pipe is a child of the command
    assert rt._codex_meter((str(tmp_path / 'missing'),)) is None


def test_a_limit_the_provider_names_keeps_its_reset(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTOS_EVAL_HOME', str(tmp_path))
    at, server = int(time.time()) + 9000, tmp_path / 'server.py'
    limits = {'primary': {'usedPercent': 99, 'windowDurationMins': 10080, 'resetsAt': at}, 'rateLimitReachedType': 'x'}
    server.write_text(APP_SERVER % f"print(json.dumps({{'id': 2, 'result': {{'rateLimits': {limits!r}}}}}), flush=True)")
    rt._record_limit(rt.Setup(repo=ROOT, in_force=delegation.IN_FORCE, main=None, now=lambda: datetime.now(timezone.utc),
                              meter=lambda: rt._codex_meter((sys.executable, str(server))), python=None), 'one')
    assert datetime.fromisoformat(json.loads((rt._home() / 'limit.json').read_text())['resets_at']).timestamp() == at


def test_an_unchanged_failure_is_not_retried(bench):
    path = bench.write(bench.text())
    bench.mode('lie')
    bench.tick(path)
    for _ in range(3):
        refused(bench, path, 'blocked: current: the runner recorded no result')
        refused(bench, None, 'no_input')
    ident = bench.state()['id']
    bench.mode('')
    rt.resume(bench.setup(), 'session', 'the sweep was repaired', ident)
    assert bench.tick(path)['attempt'] == 'done'
    state = bench.state()
    state.update(state='blocked', reason='x')
    rt._save(state)
    with pytest.raises(ValueError, match='already tried'):
        rt.resume(bench.setup(), 'session', 'the sweep was repaired', ident)


# --- pause, resume, close, status -----------------------------------------------------------------

def test_an_owner_pause_holds_until_the_owner_lifts_it(bench):
    path = bench.write(bench.text())
    rt.pause(bench.setup(), 'owner', 'not today')
    refused(bench, path, 'paused')
    rt.pause(bench.setup(), 'session', 'me too')
    assert rt.resume(bench.setup(), 'session')['did'] == 'nothing'
    refused(bench, path, 'paused')
    assert rt.resume(bench.setup(), 'owner')['did'] == 'pause lifted'
    bench.in_force = False
    assert bench.tick(path)['reasons'] == ['not_adopted']       # lifting a pause grants nothing


def test_status_and_plan_write_nothing_and_name_the_next_step(bench):
    path = bench.write(bench.text())
    planned = rt.plan(bench.setup(), path)
    assert planned['reasons'] == [] and planned['step'] == 'current' and 'revise' in planned['command']
    assert rt.status(bench.setup())['experiments'] == [] and bench.files() == []
    bench.tick(path)
    before = {name: (bench.home / name).read_bytes() for name in bench.files()}
    assert rt.plan(bench.setup())['step'] == 'general'
    shown = rt.status(bench.setup())
    assert shown['experiments'][0]['next'] == 'general' and shown['usage']['SYNTHETIC-RESEARCH-01']['worker_runs'] == 3
    assert before == {name: (bench.home / name).read_bytes() for name in bench.files()}


def test_the_planned_commands_are_ones_the_real_tools_accept(bench, monkeypatch):
    """The runners here are partly replaced, so the unchanged command lines are parsed by the real parsers."""
    from agentos_eval import cli
    seen = []
    for name in ('cmd_revise', 'cmd_sweep'):
        monkeypatch.setattr(cli, name, lambda args: seen.append(args) or 0)
    state = {'id': 'x', 'spec': bench.text(), 'attempts': []}
    for step in state['spec']['steps']:
        command = rt._command(state, step, Path('/tmp/out.json'), 'python3')
        assert command[1:3] == ['-m', 'agentos_eval']
        cli.main(command[3:])
        if step['kind'] == 'arm':
            cli.main(['sweep', *seen[-1].sweep_args[1:]])
            assert seen[-1].no_local and seen[-1].scenarios == CASE
    import argparse
    from evals.live_twin import replay
    parser = argparse.ArgumentParser()
    replay.configure(parser)
    step = bench.twin(bench.base)['steps'][0]
    command = rt._command({'id': 'x', 'attempts': []}, step, Path('/tmp/out'), 'python3')
    assert command[1:6] == ['-m', 'evals.live_twin', '--data', step['data'], 'replay']
    assert str(parser.parse_args(command[6:]).out) == '/tmp/out'


def test_close_defers_a_candidate_and_frees_it(bench):
    path = bench.write(bench.text())
    bench.mode('lie')
    bench.tick(path)
    rt.close(bench.setup(), bench.state()['id'], 'the case cannot be reproduced here')
    assert intake.lookup(bench.text()['finding'])['disposition'] == 'defer' and bench.state()['state'] == 'closed'
    with pytest.raises(ValueError, match='already ended'):
        rt.close(bench.setup(), bench.state()['id'], 'again')


# --- after the merge ------------------------------------------------------------------------------

def test_adoption_is_filed_only_from_a_checkout_that_holds_this_candidate(bench):
    finish(bench, bench.write(bench.text()))
    ident, finding = bench.state()['id'], bench.text()['finding']
    with pytest.raises(rt.Refused, match='not_this_candidate'):
        rt.adopted(bench.setup(), ident, bench.base)
    git(bench.repo, 'switch', '-qc', 'merge')
    (bench.repo / TARGET).write_text(BETTER)
    git(bench.repo, 'commit', '-qam', 'the candidate')
    merge = git(bench.repo, 'rev-parse', 'HEAD')
    with pytest.raises(rt.Refused, match='does_not_hold'):
        rt.adopted(bench.setup(), ident, merge)      # not on main
    git(bench.repo, 'switch', '-q', 'main')
    git(bench.repo, 'merge', '-q', '--ff-only', 'merge')
    git(bench.repo, 'switch', '-q', '--detach', bench.base)
    with pytest.raises(rt.Refused, match='does_not_hold'):
        rt.adopted(bench.setup(), ident, merge)      # this checkout is older
    git(bench.repo, 'switch', '-q', 'main')
    assert rt.adopted(bench.setup(), ident, merge)['did'] == 'adopted'
    entry = intake.lookup(finding)
    assert entry['disposition'] == 'adopted' and entry['parts'][f'file:{TARGET}'] == text_digest(BETTER)
    assert bench.state()['state'] == 'closed'


def test_a_shortened_range_is_not_found_in_the_text_it_shortens(bench):
    finish(bench, bench.write(bench.text()))
    state = bench.state()
    files = rt._folder(state['id']) / 'files'
    (files / 'general.txt').write_text('Check\n')
    (files / 'general.json').write_text(json.dumps({'lines': [1, 1]}))
    assert not rt._holds(bench.repo, state, bench.base)
    (bench.repo / TARGET).write_text('Check\n')
    git(bench.repo, 'commit', '-qam', 'shorter')
    assert rt._holds(bench.repo, state, 'HEAD')


def test_a_merged_commit_must_carry_the_tested_files(bench):
    commit = bench.commit()
    finish(bench, bench.write(bench.code(commit)))
    (bench.repo / CODE).write_text('BETTER, but edited in review\n')
    git(bench.repo, 'commit', '-qam', 'merge')
    with pytest.raises(rt.Refused, match='not_this_candidate'):
        rt.adopted(bench.setup(), bench.state()['id'], git(bench.repo, 'rev-parse', 'HEAD'))
    git(bench.repo, 'checkout', '-q', commit, '--', CODE)
    git(bench.repo, 'commit', '-qam', 'as tested')
    assert rt.adopted(bench.setup(), bench.state()['id'], git(bench.repo, 'rev-parse', 'HEAD'), retire=True)['did'] == 'retire'


# --- the supervisor -------------------------------------------------------------------------------

CHILD = ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], "
         "start_new_session=True); print(p.pid, flush=True); time.sleep(WAIT)")


@pytest.mark.parametrize('how', ['time', 'caller', 'terminate', 'ended'])
def test_the_supervisor_leaves_no_process_behind_even_in_another_session(how):
    done = subprocess.Popen([sys.executable, bounded_run.__file__, '1.5' if how == 'time' else '60', '--', sys.executable, '-c',
                             CHILD.replace('WAIT', '2.5' if how == 'ended' else '600')],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    grandchild = int(done.stdout.readline())
    assert alive(grandchild)
    if how in ('caller', 'terminate'):
        time.sleep(1.5)
    if how == 'caller':
        done.stdin.close()
    elif how == 'terminate':
        done.terminate()
    code = done.wait(40)
    assert {'time': code == 124, 'caller': code == 125, 'terminate': code != 0, 'ended': code == 0}[how]
    wait_for(lambda: not alive(grandchild), 5)


#: Each ends in a sleeping process whose parent is already gone. ``{0}`` starts the sleeper, which writes its pid.
SLEEPER = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(600)"
ESCAPES = {
    'the command itself exits at once': "subprocess.Popen(sleeper, start_new_session=True{env})",
    # #2115: /bin/sleep stays the program it is. A framework build of Python on macOS replaces itself as it starts, and an
    # orphan that does so after its parent ended loses the id of its starter, so that one can only be reported.
    'the command exits at once and leaves a system program':
        "open(sys.argv[1], 'w').write(str(subprocess.Popen(['/bin/sleep', '600'], start_new_session=True{env}).pid))",
    'double fork': "os.fork() or (os.fork() and os._exit(0)) or os.execve(sleeper[0], sleeper, env)",
    'double fork into a new session': "os.fork() or os.setsid() or (os.fork() and os._exit(0)) or os.execve(sleeper[0], sleeper, env)",
    'a parent that exits while the command goes on':
        "os.fork() and (os.wait(), time.sleep(3)) or os.setsid() or (os.fork() and os._exit(0)) or os.execve(sleeper[0], sleeper, env)",
}


def escape(tmp_path, how, *, clear=False, session=False, extra=()):
    """Run one escaping command under the supervisor; returns its exit code and the sleeper's pid."""
    body = ESCAPES[how].replace('{env}', ', env=env')
    code = (f'import os, subprocess, sys, time\nsleeper = [sys.executable, "-c", {SLEEPER!r}, sys.argv[1]]\n'
            f'env = {"{}" if clear else "dict(os.environ)"}\ntime.sleep(0.3)\n{body}\n')
    done = subprocess.Popen([sys.executable, bounded_run.__file__, *extra, '60', '--', sys.executable, '-c', code,
                             str(tmp_path / 'pid')], stdin=subprocess.PIPE, start_new_session=session)
    code = done.wait(60)
    return code, int((tmp_path / 'pid').read_text() or 0) if (tmp_path / 'pid').exists() else None


@pytest.mark.parametrize('how', ESCAPES)
def test_a_child_that_lost_its_parent_between_two_looks_is_still_stopped(tmp_path, how):
    code, sleeper = escape(tmp_path, how)
    try:
        assert code == 0 and (sleeper is None or not alive(sleeper))
        time.sleep(1)       # a sleeper that had not written its pid yet would do it now
        assert sleeper or not (tmp_path / 'pid').exists()
    finally:
        put_away(tmp_path)


def put_away(tmp_path):
    text = (tmp_path / 'pid').read_text() if (tmp_path / 'pid').exists() else ''
    if text and alive(int(text)):
        os.kill(int(text), signal.SIGKILL)


@pytest.mark.parametrize('how,session,found', [
    ('the command exits at once and leaves a system program', False, True),     # by the id of its parent, which was seen
    ('double fork', True, True),                                   # by the session this run has for itself
    ('double fork into a new session', True, not bounded_run.MAC),
    ('a parent that exits while the command goes on', True, not bounded_run.MAC)])
def test_an_orphan_that_cleared_its_environment_is_stopped_or_reported(tmp_path, untraceable, how, session, found):
    """Linux takes in every orphan. macOS cannot place the last two, and says so instead of ending quietly."""
    left = tmp_path / 'left'
    try:
        code, sleeper = escape(tmp_path, how, clear=True, session=session, extra=('--left', str(left)))
        assert code == 0 and sleeper
        assert alive(sleeper) is not found
        words = left.read_text().split()
        if found and bounded_run.MAC:
            # #2271: a Mac also reports an orphan of another program that it cannot place; that one is not this test's.
            words = [word for word in words if word != 'unplaced']
        assert words == ['stopped' if found else 'unplaced', 'done']
    finally:
        put_away(tmp_path)


def test_a_command_that_leaves_nothing_behind_reports_nothing(tmp_path):
    left = tmp_path / 'left'
    command = [sys.executable, '-c', 'import subprocess; subprocess.Popen(["/bin/sleep", "0.5"])']     # a helper that soon ends
    done = subprocess.Popen([sys.executable, bounded_run.__file__, '--left', str(left), '60', '--', *command], stdin=subprocess.PIPE)
    assert done.wait(60) == 0
    assert left.read_text() == 'done\n'


def test_a_report_that_cannot_be_written_does_not_skip_the_clean_up(tmp_path):
    try:
        code, sleeper = escape(tmp_path, 'the command itself exits at once', extra=('--left', str(tmp_path / 'no/folder')))
        assert code != 0 and sleeper and not alive(sleeper)
    finally:
        put_away(tmp_path)


def test_one_failed_look_does_not_end_a_run_and_no_look_ends_the_clean_up(monkeypatch):
    family, looks = bounded_run.Family(), []

    def update():
        looks.append(1)
        if len(looks) < 3:
            raise RuntimeError
        return []
    monkeypatch.setattr(family, 'update', update)
    bounded_run._try(family.update)
    assert family._look() == [] and len(looks) == 4       # one failure, then two looks that agree


@pytest.mark.skipif(not bounded_run.MAC, reason='Linux takes in its own orphans only')
def test_an_orphan_of_an_older_program_is_neither_stopped_nor_reported(tmp_path, untraceable):
    """Something else on this machine lets go of a process while a run is going on."""
    other = subprocess.Popen([sys.executable, '-c', 'import os, sys, time; time.sleep(2); pid = os.fork()\n'
                              'if pid: open(sys.argv[1], "w").write(str(pid)); os._exit(0)\ntime.sleep(600)', str(tmp_path / 'pid')],
                             env={}, start_new_session=True)
    time.sleep(0.5)
    try:
        run = subprocess.Popen([sys.executable, bounded_run.__file__, '--left', str(tmp_path / 'left'), '60', '--', '/bin/sleep', '4'],
                               stdin=subprocess.PIPE)
        assert run.wait(60) == 0
        assert alive(int((tmp_path / 'pid').read_text())) and (tmp_path / 'left').read_text() == 'done\n'
    finally:
        other.wait()
        put_away(tmp_path)


def test_what_outlived_its_runner_leaves_the_cost_at_the_reservation(bench):
    bench.mode('leaves')
    assert bench.tick(bench.write(bench.text()))['attempt'] == 'done'
    attempt = bench.state()['attempts'][0]
    assert attempt['used']['worker_runs'] == 3 and attempt['unobserved'] == ['worker_runs', 'model_calls']
    assert attempt['at_least'] == {'worker_runs': 3} and bench.state()['state'] == 'open'
    assert not alive(int((bench.home / 'left').read_text()))


def test_a_count_that_is_only_a_floor_is_never_lowered():
    text, twin = ({'kind': kind, 'reserved': needs(5, 5)} for kind in ('arm', 'twin'))
    rt._settle(text, {'worker_runs': 9}, 1, floor=True)
    rt._settle(twin, {'worker_runs': 9}, 1, floor=True)
    assert text['used']['worker_runs'] == 9 and twin['used']['worker_runs'] is None and twin['at_least'] == {'worker_runs': 9}


@pytest.mark.parametrize('report', ['unplaced\ndone\n', 'stopped\n', None])
def test_an_unplaced_process_or_an_unfinished_clean_up_blocks_the_experiment_until_somebody_looked(bench, monkeypatch, report):
    path, collect = bench.write(bench.text()), rt._collect

    def reported(setup, state, attempt, **found):
        file = rt._marker(state, attempt).with_suffix('.left')
        file.write_text(report) if report else file.unlink()
        collect(setup, state, attempt, **found)
    monkeypatch.setattr(rt, '_collect', reported)
    result = bench.tick(path)
    monkeypatch.setattr(rt, '_collect', collect)
    assert result['attempt'] == 'done' and 'may still run' in result['notice']
    assert 'worker_runs' in bench.state()['attempts'][0]['unobserved']
    refused(bench, path, 'blocked: current: a process that may have come from it may still run')
    rt.resume(bench.setup(), 'session', 'nothing of it runs any more', bench.state()['id'])
    assert bench.tick(path)['step'] == 'general'


def test_this_change_installs_no_schedule():
    source = (ROOT / 'scripts/dev/research_tick.py').read_text() + (ROOT / 'scripts/dev/bounded_run.py').read_text()
    assert not any(word in source for word in ('launchctl', 'LaunchAgents', 'crontab', 'git push', "'push'", "'gh'"))
    assert delegation.IN_FORCE is False


def drive(repo, plan, path=None):
    """This file as a command: one tick of the throwaway repository in its own process."""
    reading = {'read_at': NOW, 'windows': [{'minutes': 300, 'used_percent': 1, 'resets_at': None}]}
    setup = rt.Setup(repo=repo, in_force=True, now=lambda: NOW, meter=lambda: reading, python=lambda kind: sys.executable,
                     main=lambda: (Path(plan).read_text(), git(repo, 'rev-parse', 'main')))
    print(json.dumps(rt.tick(setup, path)))


if __name__ == '__main__':
    drive(*sys.argv[1:])
