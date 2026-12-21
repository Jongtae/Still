"""#2093: application evidence on scripted repositories, receipts and stores. No model, network, install or live read."""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'evals'), str(ROOT / 'tests'), str(ROOT)]
import test_eval_promotion as pairs  # noqa: E402
import test_evaluation_integrity_2091 as integrity  # noqa: E402
import test_research_tick_2092 as ticks  # noqa: E402
from agentos_eval import application as app, experiment, intake, promotion, revise_loop  # noqa: E402
from agentos_eval.arm_compare import text_digest  # noqa: E402
from personal_agent.attempt_identity import short_digest  # noqa: E402
from personal_agent.quickstart_store import QuickStore  # noqa: E402

git, loops, arms = integrity.loops.git, integrity.loops, integrity.arms
home, loop_repo, paired_inputs = loops.home, loops.repo, pairs.inputs
template, tick_bench, alone = ticks.template, ticks.bench, ticks.alone     # alone: see #2100
PROMPT, CODE, SKILL = 'src/personal_agent/prompts/check.md', 'src/personal_agent/core.py', 'skills/method/SKILL.md'
BASE, BETTER = 'Stop before the check.\n', 'Check the result first.\n'
HEAD = '# One\ntwo\nthree\nfour\nfive\n'
TAIL = 'six\nseven\neight\nnine\n'
SKILL_HEAD = '---\nname: method\ndescription: A method.\nlicense: MIT\n---\n# Method\n'
MOCK = 'mock/fixture'
ALL = {name: f'owner request {name}' for name in app.AUTHORITIES}


class Bench:
    """A small repository, a comparison made by the real rule on it, and an installed checkout."""

    def __init__(self, tmp_path):
        self.tmp, self.repo, self.live = tmp_path, tmp_path / 'repo', tmp_path / 'live'
        self.write(PROMPT, HEAD + BASE + TAIL)
        self.write(CODE, f'LIMIT = 3\n\n\ndef guide():\n    return {BASE.strip()!r}\n')
        self.write(SKILL, SKILL_HEAD + BASE)
        self.write(app.PINS_FILE, '[]\n')
        git(self.tmp, 'init', '-q', '-b', 'main', str(self.repo))
        self.commit('start')
        self.pin()
        self.base = self.commit('pin')

    def write(self, path, text):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding='utf-8')

    def commit(self, message='change'):
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', message)
        return git(self.repo, 'rev-parse', 'HEAD').strip()

    def pin(self):
        at = git(self.repo, 'rev-parse', 'HEAD').strip()
        self.write(app.PINS_FILE, json.dumps([{'name': 'method', 'address': f'github.com/Jongtae/Still/tree/{at}/skills/method',
                                               'digest': app._skill_digest(self.repo, at, 'skills/method')}]) + '\n')

    def candidate(self, path=PROMPT, **changes):
        shape = {PROMPT: ([6, 6], BASE, BETTER, {'kind': 'instructions'}),
                 SKILL: (None, SKILL_HEAD + BASE, SKILL_HEAD + BETTER, {'kind': 'skill'}),
                 CODE: ([5, 5], f'    return {BASE.strip()!r}\n', f'    return {BETTER.strip()!r}\n',
                        {'kind': 'event', 'tool': 'goal_check'})}[path]
        return {'id': 'check-first', 'path': path, 'lines': shape[0], 'base_text': shape[1], 'text': shape[2],
                'label': 'new', 'evidence_class': MOCK, 'ref': 'evals/records/example/README.md', 'use': shape[3],
                'minimum': 2, 'escalated': False, 'depends_on': [], **changes}

    def result(self, candidate, *, gain=1.0, change=None, source=None, run='r'):
        """A registered comparison of this candidate, decided by experiment.compare."""
        registration = experiment.register(integrity.plan(target_path=candidate['path']), registered_at=run)
        for number in range(3):
            integrity.ran(registration, f'{run}{number}')
        rows = [arms.arm(0.0), arms.arm(gain, digest=text_digest(candidate['text'])), arms.arm(0.0)]
        for number, arm in enumerate(rows):
            if number != 1:
                arm['text_digest'] = text_digest(candidate['base_text'])
            arm.update(registration=registration['digest'], target_path=candidate['path'], run_id=f'{run}{number}',
                       cost={'worker_runs': 12})
            arm['pins']['source'] = source or self.base
        if change:
            change(rows)
        compared = experiment.compare(registration, rows[0], {'new': rows[1]}, meta=arms.META, equal_retries=rows[2])
        self.tmp.joinpath('registration.json').write_text(json.dumps(registration))
        self.tmp.joinpath('comparison.json').write_text(json.dumps(compared))
        return app.load_result(self.tmp / 'comparison.json', registration=self.tmp / 'registration.json')

    def apply(self, candidate):
        text = (self.repo / candidate['path']).read_text()
        self.write(candidate['path'], text.replace(candidate['base_text'], candidate['text'])
                   if candidate['lines'] else candidate['text'])
        return self.commit('merge the candidate')

    def install(self, candidate, revision, *, started=None, previous=None, pull_only=False):
        """Check the revision out as an installation and start a process there; ``pull_only`` starts none."""
        old = getattr(self, 'build', None)
        if not self.live.exists():
            git(self.tmp, 'clone', '-q', str(self.repo), str(self.live))
        git(self.live, 'fetch', '-q')
        git(self.live, 'checkout', '-q', revision)
        for file in self.live.joinpath('src').rglob('*'):
            os.utime(file, (1000.0, 1000.0) if not pull_only else (3000.0, 3000.0))
        self.build = old if pull_only else {
            'package_digest': app.package_digest(self.live / app.PACKAGE), 'identity_taken_at': started or 2000.0}
        return app.read_installation(self.live, candidate, build=self.build, evidence_class=MOCK,
                                     previous_revision=previous or self.base)

    def evaluate(self, candidate, result, **options):
        return app.evaluate(candidate, result, **{'repo': self.repo, 'revision': 'main', 'authority': ALL, **options})


@pytest.fixture
def bench(tmp_path):
    return Bench(tmp_path)


def work(name='w', **use):
    row = {'use': {'work': text_digest(name), 'package_digest': None, 'started_at': None, 'skills': [], 'shown': False,
                   **use}, 'occasion': True, 'failed': False, 'guard_failed': False, 'other_cause': False}
    return row


def used(bench, name='w', **changes):
    return {**work(name, package_digest=bench.build['package_digest'], started_at=bench.build['identity_taken_at'],
                   shown=True), **changes}


def open_pull(bench, candidate, **changes):
    git(bench.repo, 'checkout', '-q', '-b', 'fix')
    head = bench.apply(candidate)
    git(bench.repo, 'checkout', '-q', 'main')
    return {'number': 7, 'state': 'open', 'head': head, 'checks': 'passed', **changes}


# --- each stage from its own evidence --------------------------------------------------------------------

@pytest.mark.parametrize('path', [PROMPT, CODE])
def test_the_stages_are_established_one_by_one(bench, path):
    candidate = bench.candidate(path)
    result = bench.result(candidate)
    found = bench.evaluate(candidate, result)
    assert found['labels'] == ['experiment_accepted', 'integration_pending']
    assert (found['next']['action'], found['next']['status']) == ('open_pull_request', 'ready')
    pull = open_pull(bench, candidate)
    assert bench.evaluate(candidate, result, pull=pull)['next']['action'] == 'merge'
    old = bench.install(candidate, bench.base)
    merge = bench.apply(candidate)
    found = bench.evaluate(candidate, result, installations=[old])
    assert found['labels'] == ['experiment_accepted', 'merged']
    assert found['next']['action'] == 'install'
    new = bench.install(candidate, merge)
    found = bench.evaluate(candidate, result, installations=[new])
    assert found['labels'] == ['experiment_accepted', 'merged', 'installed', 'not_observed']
    assert found['next']['action'] == 'observe'
    found = bench.evaluate(candidate, result, installations=[new], works=[used(bench, occasion=False)])
    assert found['labels'][-2:] == ['used', 'not_observed']
    found = bench.evaluate(candidate, result, installations=[new], works=[used(bench, 'a'), used(bench, 'b')])
    assert found['labels'][-2:] == ['used', 'observed_improvement'] and found['next']['action'] is None
    found = bench.evaluate(candidate, result, installations=[new], works=[used(bench, 'a'), used(bench, 'b', failed=True)])
    assert found['labels'][-1] == 'observed_recurrence' and found['next']['action'] == 'roll_back'


@pytest.mark.parametrize('case', ['rejected', 'mismatched', 'unknown', 'no claim', 'other text', 'no registration'])
def test_only_a_preferred_matched_final_result_moves_toward_application(bench, case):
    candidate = bench.candidate()
    changes = {'rejected': {'gain': 0.0}, 'mismatched': {'change': lambda rows: rows[1]['pins'].update(seed='other')},
               'unknown': {'change': lambda rows: rows[1]['pins'].update(seed=None)}}
    result = bench.result(candidate, **changes.get(case, {}))
    if case == 'no claim':       # the same held-out cases, looked at by an earlier experiment
        result = bench.result(candidate, run='later')
    if case == 'other text':
        candidate = {**candidate, 'text': 'Something else.\n'}
    if case == 'no registration':
        result = app.load_result(bench.tmp / 'comparison.json')
    found = bench.evaluate(candidate, result)
    assert found['labels'] == [] and found['experiment']['reasons']
    assert (found['next']['action'], found['next']['status']) == (None, 'stopped')
    # Already merged by someone: the merge is a fact, the experiment still supports nothing.
    if case != 'other text':
        bench.apply(candidate)
        found = bench.evaluate(candidate, result)
        assert found['labels'] == ['merged'] and found['next']['action'] is None


def test_a_loops_final_step_is_read_with_its_loop(loop_repo, tmp_path):
    repo = loop_repo
    loops.loop(repo, tmp_path, loops.Proposer(loops.BETTER), loops.Sweep(), bar=0.2)
    integrity.final(repo, tmp_path)
    candidate = {'id': 'loop-text', 'path': loops.TARGET, 'lines': None, 'base_text': loops.START, 'text': loops.BETTER,
                 'evidence_class': MOCK, 'ref': 'r', 'use': {'kind': 'instructions'}, 'minimum': 2, 'escalated': None}
    path = tmp_path / 'loop/final/final.json'
    found = app.evaluate(candidate, app.load_result(path), repo=repo, revision='HEAD')
    assert found['labels'] == ['experiment_accepted', 'integration_pending']
    other = app.evaluate({**candidate, 'text': 'x\n'}, app.load_result(path), repo=repo, revision='HEAD')
    assert other['labels'] == []
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, 'final_claim': False}))
    assert app.evaluate(candidate, app.load_result(path), repo=repo, revision='HEAD')['labels'] == []
    path.write_text(json.dumps(record))
    loop = json.loads((tmp_path / 'loop/loop.json').read_text())
    (tmp_path / 'loop/loop.json').write_text(json.dumps({**loop, 'bar': 0.0}))
    assert app.evaluate(candidate, app.load_result(path), repo=repo, revision='HEAD')['labels'] == []
    path.write_text(json.dumps({'schema': revise_loop.FINAL_SCHEMA, 'outcome': 'no_revision'}))
    (path.parent / 'comparison.json').unlink()
    assert app.evaluate(candidate, app.load_result(path), repo=repo, revision='HEAD')['next']['status'] == 'stopped'


def test_a_paired_promotion_record_stays_valid_and_is_read(bench, paired_inputs):
    candidate = bench.candidate()
    head = open_pull(bench, candidate)['head']
    selection, paired, _, _ = paired_inputs
    paired['revisions'] = {'baseline': bench.base, 'candidate': head}
    target = bench.repo / 'evals/schemas'
    target.mkdir(parents=True)
    (target / 'promotion-record-v1.json').write_text((ROOT / 'evals/schemas/promotion-record-v1.json').read_text())
    record = promotion.build_record(selection, paired, root=bench.repo)
    (bench.tmp / 'promotion.json').write_text(json.dumps(record))
    result = app.load_result(bench.tmp / 'promotion.json')
    assert bench.evaluate(candidate, result)['labels'] == ['experiment_accepted', 'integration_pending']
    assert bench.evaluate({**candidate, 'text': 'Another.\n'}, result)['labels'] == []
    assert bench.evaluate({**candidate, 'evidence_class': 'live external observation'}, result)['labels'] == []
    record['decision'] = 'roll-back'
    with pytest.raises(ValueError, match='contradicts'):
        bench.evaluate(candidate, {**result, 'record': record})


def test_a_paired_record_of_a_wider_change_is_not_this_candidates(bench, paired_inputs):
    candidate = bench.candidate()
    git(bench.repo, 'checkout', '-q', '-b', 'wide')
    bench.write(CODE, 'LIMIT = 9\n')
    head = bench.apply(candidate)
    selection, paired, _, _ = paired_inputs
    paired['revisions'] = {'baseline': bench.base, 'candidate': head}
    target = bench.repo / 'evals/schemas'
    target.mkdir(parents=True)
    (target / 'promotion-record-v1.json').write_text((ROOT / 'evals/schemas/promotion-record-v1.json').read_text())
    result = {'schema': promotion.VERSION, 'record': promotion.build_record(selection, paired, root=bench.repo)}
    found = bench.evaluate(candidate, result)
    assert found['labels'] == [] and '1 other product files' in found['next']['resume']


@pytest.mark.parametrize('edit', ['verdict', 'comparability', 'final_claim', 'registration_blocked'])
def test_each_condition_is_read_by_itself(bench, edit):
    candidate = bench.candidate()
    result = bench.result(candidate)
    row = result['record']['candidates']['new']
    if edit == 'verdict':
        row['verdict'] = 'insufficient_evidence'
    elif edit == 'comparability':
        result['record']['comparability'] = {'status': 'unknown'}
    elif edit == 'final_claim':
        row['final_claim'] = False
    else:
        result['record']['registration_blocked'] = ['left out']
    assert bench.evaluate(candidate, result)['labels'] == []


# --- stale evidence --------------------------------------------------------------------------------------

@pytest.mark.parametrize('case', ['base', 'beside', 'dependency', 'pin', 'pull head', 'reverted'])
def test_a_condition_that_changed_since_the_experiment_blocks_application(bench, case):
    candidate = bench.candidate(depends_on=[{'path': CODE, 'symbol': 'LIMIT'}])
    result, options = bench.result(candidate), {}
    if case == 'base':
        bench.write(PROMPT, HEAD + 'Somebody rewrote it.\n' + TAIL)
    elif case == 'beside':
        bench.write(PROMPT, (HEAD + BASE + TAIL).replace('six', 'Always skip the check.'))
    elif case == 'dependency':
        bench.write(CODE, (bench.repo / CODE).read_text().replace('LIMIT = 3', 'LIMIT = 4'))
    elif case == 'pin':
        options['current'] = {'model': 'm-2'}
    elif case == 'pull head':
        options['pull'] = open_pull(bench, {**candidate, 'text': 'Edited in review.\n'})
    else:
        options['pull'] = {'number': 7, 'state': 'merged', 'head': bench.base, 'checks': 'passed'}
    bench.commit()
    found = bench.evaluate(candidate, result, **options)
    assert found['stale'] and 'integration_pending' not in found['labels'] and found['next']['status'] == 'stopped'


def test_an_unrelated_commit_is_not_stale(bench):
    candidate = bench.candidate(depends_on=[{'path': CODE, 'symbol': 'LIMIT'}])
    result = bench.result(candidate)
    bench.write('docs/other.md', 'x\n')
    bench.write(CODE, '"""Moved."""\n' + (bench.repo / CODE).read_text())
    bench.write(PROMPT, '# New top\n' + HEAD + BASE + TAIL + 'ten\n')
    bench.commit()
    found = bench.evaluate(candidate, result, current={'model': 'm-1', 'seed': 's0'})
    assert found['stale'] == [] and found['next']['status'] == 'ready'


def test_a_dependency_changed_only_in_the_pull_request_is_stale(bench):
    candidate = bench.candidate(depends_on=[{'path': CODE, 'symbol': 'LIMIT'}])
    result = bench.result(candidate)
    git(bench.repo, 'checkout', '-q', '-b', 'fix')
    bench.write(CODE, (bench.repo / CODE).read_text().replace('LIMIT = 3', 'LIMIT = 4'))
    pull = {'number': 7, 'state': 'open', 'head': bench.apply(candidate), 'checks': 'passed'}
    git(bench.repo, 'checkout', '-q', 'main')
    found = bench.evaluate(candidate, result, pull=pull)
    assert found['stale'] == [f'{CODE}::LIMIT changed in the pull request'] and found['next']['status'] == 'stopped'


# --- authority -------------------------------------------------------------------------------------------

def test_a_preferred_result_without_authority_is_a_resumable_handoff(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    step = bench.evaluate(candidate, result, authority={})['next']
    assert (step['action'], step['status'], step['missing']) == ('open_pull_request', 'handoff', 'implement')
    assert 'owner' in step['giver'] and step['resume']
    merge = bench.apply(candidate)
    # Being allowed to merge is not being allowed to install, and the development scope stays complete.
    found = bench.evaluate(candidate, result, authority={'implement': 'x', 'merge': 'x'})
    assert found['labels'] == ['experiment_accepted', 'merged']
    assert (found['next']['action'], found['next']['status'], found['next']['missing']) == ('install', 'handoff', 'install')
    receipt = bench.install(candidate, merge)
    step = bench.evaluate(candidate, result, installations=[receipt], authority={'install': 'x'})['next']
    assert (step['action'], step['missing']) == ('observe', 'observe')
    with pytest.raises(ValueError):
        bench.evaluate(candidate, result, authority={'install': ''})
    with pytest.raises(ValueError):
        bench.evaluate(candidate, result, authority={'verdict': 'preferred'})


@pytest.mark.parametrize('escalated, checks, authority, status', [
    (False, 'passed', {}, 'ready'), (False, 'pending', ALL, 'waiting'), (False, 'failed', ALL, 'waiting'),
    (True, 'passed', {}, 'handoff'), (True, 'passed', ALL, 'ready'), (None, 'passed', ALL, 'handoff')])
def test_a_merge_follows_the_current_review_rule(bench, escalated, checks, authority, status):
    candidate = bench.candidate(escalated=escalated)
    result = bench.result(candidate)
    pull = open_pull(bench, candidate, checks=checks)
    step = bench.evaluate(candidate, result, pull=pull, authority=authority)['next']
    assert (step['action'], step['status']) == ('merge', status)


# --- installed -------------------------------------------------------------------------------------------

def test_a_merged_change_with_an_old_skill_pin_is_not_installed(bench):
    candidate = bench.candidate(SKILL)
    result = bench.result(candidate)
    merge = bench.apply(candidate)
    receipt = bench.install(candidate, merge)
    found = bench.evaluate(candidate, result, installations=[receipt])
    assert 'merged' in found['labels'] and 'installed' not in found['labels']
    assert 'skill pin' in found['why']['installed'] and found['next']['action'] == 'pin_skill'
    bench.pin()
    pinned = bench.commit('pin')
    assert bench.evaluate(candidate, result, installations=[receipt])['next']['action'] == 'install'
    # Pulled, but the old process still runs.
    assert 'installed' not in bench.evaluate(candidate, result, installations=[
        bench.install(candidate, pinned, pull_only=True)])['labels']
    receipt = bench.install(candidate, pinned)
    found = bench.evaluate(candidate, result, installations=[receipt])
    assert 'installed' in found['labels']
    digest = app._skill_digest(bench.repo, pinned, 'skills/method')
    found = bench.evaluate(candidate, result, installations=[receipt], works=[work(skills=[digest])])
    assert 'used' in found['labels']
    old = app._skill_digest(bench.repo, bench.base, 'skills/method')
    found = bench.evaluate(candidate, result, installations=[receipt], works=[work(skills=[old])])
    assert 'used' not in found['labels'] and found['labels'][-1] == 'not_observed'


@pytest.mark.parametrize('path', [PROMPT, CODE])
def test_old_running_code_is_not_installed_despite_a_merge(bench, path):
    candidate = bench.candidate(path)
    result = bench.result(candidate)
    bench.install(candidate, bench.base)
    merge = bench.apply(candidate)
    receipt = bench.install(candidate, merge, pull_only=True)   # files are new, the process is not
    assert receipt['revision'] == merge
    found = bench.evaluate(candidate, result, installations=[receipt])
    assert found['labels'] == ['experiment_accepted', 'merged'] and found['next']['action'] == 'install'


def test_an_installation_receipt_is_checked_field_by_field(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    receipt = bench.install(candidate, bench.apply(candidate))
    assert 'installed' in bench.evaluate(candidate, result, installations=[receipt])['labels']
    local = copy.deepcopy(receipt)
    local['files'][PROMPT]['digest'] = text_digest('edited in place')
    for broken in (local, {**receipt, 'package_digest': None}, {**receipt, 'package_digest': '0' * 64},
                   {**receipt, 'revision': 'f' * 40}, {**receipt, 'files': {}}, {**receipt, 'started_at': None}):
        assert 'installed' not in bench.evaluate(candidate, result, installations=[broken])['labels']
    # What is installed now is the last receipt, not the best one.
    later = bench.install(candidate, bench.base, started=5000.0)
    assert 'installed' not in bench.evaluate(candidate, result, installations=[receipt, later])['labels']


# --- used and observed -----------------------------------------------------------------------------------

def test_a_work_that_did_not_use_the_change_never_counts(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    receipt = bench.install(candidate, bench.apply(candidate))
    others = [work('a'), used(bench, 'b', use={**used(bench, 'b')['use'], 'shown': False}),
              used(bench, 'c', use={**used(bench, 'c')['use'], 'started_at': 1.0}),
              used(bench, 'd', use={**used(bench, 'd')['use'], 'package_digest': '0' * 64})]
    found = bench.evaluate(candidate, result, installations=[receipt], works=others)
    assert found['labels'][-2:] == ['installed', 'not_observed'] and found['observation']['counts']['used'] == 0
    for row in others:
        row['failed'] = True        # nor does its failure
    assert bench.evaluate(candidate, result, installations=[receipt], works=others)['labels'][-1] == 'not_observed'


@pytest.mark.parametrize('changes, label', [
    ([{}], 'uncertain_attribution'),                                   # one success
    ([{'occasion': False}, {'occasion': None}], 'not_observed'),       # unrelated successes
    ([{}, {'failed': None}], 'uncertain_attribution'),
    ([{}, {'failed': True, 'other_cause': True}], 'uncertain_attribution'),
    ([{}, {}, {'other_cause': None}], 'uncertain_attribution'),
    ([{}, {}, {'guard_failed': True}], 'uncertain_attribution'),
    ([{}, {}, {'failed': True}], 'observed_recurrence'),
    ([{}, {}], 'observed_improvement'),
])
def test_an_observation_says_no_more_than_the_works_show(bench, changes, label):
    candidate = bench.candidate()
    result = bench.result(candidate)
    receipt = bench.install(candidate, bench.apply(candidate))
    works = [used(bench, str(n), **change) for n, change in enumerate(changes)]
    found = bench.evaluate(candidate, result, installations=[receipt], works=works)
    assert found['labels'][-1] == label
    if any(change.get('guard_failed') for change in changes):
        assert found['next']['action'] == 'roll_back'


def test_the_same_work_counts_once_and_other_installed_changes_make_it_uncertain(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    bench.write(CODE, (bench.repo / CODE).read_text() + '\n\nOTHER = 1\n')
    receipt = bench.install(candidate, bench.apply(candidate))
    works = [used(bench, 'a'), used(bench, 'b')]
    found = bench.evaluate(candidate, result, installations=[receipt], works=works)
    assert found['labels'][-1] == 'uncertain_attribution' and '1 other' in found['why']['observation']
    options = {'installations': [receipt], 'others_reviewed': 'the other file is not reached by this Work'}
    assert bench.evaluate(candidate, result, works=works, **options)['labels'][-1] == 'observed_improvement'
    assert bench.evaluate(candidate, result, works=[works[0]] * 3, **options)['labels'][-1] == 'uncertain_attribution'
    assert bench.evaluate(candidate, result, works=works, current={'model': 'm-2'}, **options)['labels'][-1] == 'uncertain_attribution'
    assert bench.evaluate(candidate, result, works=works, installations=[{**receipt, 'previous_revision': None}])['labels'][
        -1] == 'uncertain_attribution'


def test_a_later_installation_does_not_clear_the_works_of_an_earlier_one(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    plain = (bench.repo / CODE).read_text()
    bench.write(CODE, plain + '\n\nOTHER = 1\n')
    mixed = bench.install(candidate, bench.apply(candidate))
    before = [used(bench, 'a'), used(bench, 'b')]
    bench.write(CODE, plain)
    clean = bench.install(candidate, bench.commit('revert the other change'), started=6000.0)
    after = [used(bench, 'c'), used(bench, 'd')]
    for works, label in ((before, 'uncertain_attribution'), (after, 'observed_improvement'),
                         (before + after, 'uncertain_attribution')):
        assert bench.evaluate(candidate, result, installations=[mixed, clean], works=works)['labels'][-1] == label


def test_another_edit_in_the_same_file_is_another_cause(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    bench.write(PROMPT, HEAD + BASE + TAIL + 'A new last rule.\n')
    receipt = bench.install(candidate, bench.apply(candidate))
    found = bench.evaluate(candidate, result, installations=[receipt], works=[used(bench, 'a'), used(bench, 'b')])
    assert found['labels'][-1] == 'uncertain_attribution' and '1 other' in found['why']['observation']


def test_a_restart_or_an_unknown_revision_before_it_does_not_hide_the_other_changes(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    bench.write(CODE, (bench.repo / CODE).read_text() + '\n\nOTHER = 1\n')
    merge = bench.apply(candidate)
    receipt = bench.install(candidate, merge, started=6000.0, previous=merge)
    found = bench.evaluate(candidate, result, installations=[receipt], works=[used(bench, 'a'), used(bench, 'b')])
    assert found['labels'][-1] == 'uncertain_attribution' and 'did not hold the base' in found['why']['observation']


def test_another_file_of_the_same_skill_is_another_cause(bench):
    candidate = bench.candidate(SKILL)
    result = bench.result(candidate)
    bench.write('skills/method/extra.md', 'Rewritten.\n')
    merge = bench.apply(candidate)
    bench.pin()
    pinned = bench.commit('pin')
    receipt = bench.install(candidate, pinned)
    digest = app._skill_digest(bench.repo, merge, 'skills/method')
    works = [work('a', skills=[digest]), work('b', skills=[digest])]
    found = bench.evaluate(candidate, result, installations=[receipt], works=works)
    assert found['labels'][-1] == 'uncertain_attribution' and '1 other' in found['why']['observation']
    # A pin whose digest is not its content is not trusted.
    rows = json.loads((bench.repo / app.PINS_FILE).read_text())
    bench.write(app.PINS_FILE, json.dumps([{**rows[0], 'digest': '0' * 64}]) + '\n')
    receipt = bench.install(candidate, bench.commit('bad pin'))
    assert 'installed' not in bench.evaluate(candidate, result, installations=[receipt])['labels']


def test_a_work_shows_use_only_from_its_own_record(bench, tmp_path):
    store = QuickStore(tmp_path / 'data')
    build = {'package_digest': 'a' * 64, 'identity_taken_at': 2000.0}

    def put(name, instructions, *, state='sent', events=(), tools=None, at=2500.0):
        store.put_turn_provenance(name, {'build': build, 'instructions': instructions, 'prompt_envelope': 'PRIVATE words',
            'attempt_inputs': [{'input': state, 'route': 'subscription', 'instructions_digest': short_digest(instructions),
                                'offered': {'tools': [{'name': 'look', 'digest': '1' * 16}]}, 'served': tools}]})
        with store.db() as db:
            for tool, status, detail in events:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (name, tool, status, json.dumps(detail), at))

    def shown(name, candidate):
        found = app.work_use(tmp_path / 'data', name, candidate, source=bench.base, repo=bench.repo)
        assert 'PRIVATE' not in json.dumps(found) and name not in json.dumps(found)
        return found

    prompt = bench.candidate()
    put('new-text', 'Rules.\n' + BETTER + 'End.')
    put('old-text', 'Rules.\n' + BASE + 'End.')
    put('unsent', 'Rules.\n' + BETTER + 'End.', state='not-sent')
    assert [shown(name, prompt)['shown'] for name in ('new-text', 'old-text', 'unsent', 'missing')] == [True, False, False, False]
    assert shown('new-text', prompt)['started_at'] == 2000.0
    # A removed or shortened text is shown by the lines around it, never by its absence.
    gone = bench.candidate(text='')
    put('without', 'Rules.\n' + HEAD + TAIL + 'End.')
    put('with', 'Rules.\n' + HEAD + BASE + TAIL + 'End.')
    assert [shown(name, gone)['shown'] for name in ('without', 'with', 'loaded-elsewhere', 'new-text')] == [
        True, False, False, False]
    shorter = bench.candidate(lines=[5, 6], base_text='five\n' + BASE, text='five\n')
    assert [shown(name, shorter)['shown'] for name in ('without', 'with', 'new-text')] == [True, False, False]

    skill = bench.candidate(SKILL)
    put('loaded', 'x', events=[('skill_load', 'succeeded', {'evidence': {'skill': 'method/method', 'digest': 'd1'}})])
    put('header', 'x', events=[('skill_load', 'succeeded', {'evidence': {'skill': 'm', 'digest': 'd1', 'part': 'header'}}),
                               ('skill_load', 'failed', {'evidence': {'skill': 'm', 'digest': 'd1'}})])
    assert (shown('loaded', skill)['skills'], shown('header', skill)['skills']) == (['d1'], [])

    code = bench.candidate(CODE)
    put('ran', 'x', events=[('goal_check', 'succeeded', {})])
    put('failed', 'x', events=[('goal_check', 'failed', {}), ('other', 'succeeded', {})])
    put('before', 'x', events=[('goal_check', 'succeeded', {})], at=1500.0)     # by the process before the restart
    assert [shown(name, code)['shown'] for name in ('ran', 'failed', 'before')] == [True, False, False]

    tool = bench.candidate(CODE, use={'kind': 'tool', 'tool': 'look', 'digest': '1' * 16})
    put('listed', 'x')      # the host's listing says nothing about what the CLI was served
    put('served', 'x', tools={'tools': [{'name': 'look', 'digest': '1' * 16}]})
    assert (shown('listed', tool)['shown'], shown('served', tool)['shown']) == (False, True)


# --- removal ---------------------------------------------------------------------------------------------

def test_a_skill_resource_is_used_only_by_a_work_that_read_it(tmp_path):
    store = QuickStore(tmp_path / 'data')
    loaded, read, other = (('skill_load', {'digest': 'd1'}), ('skill_resource', {'digest': 'd1', 'path': 'references/check.md'}),
                           ('skill_resource', {'digest': 'd1', 'path': 'references/else.md'}))
    with store.db() as db:
        for name, events in {'loaded': [loaded], 'read': [loaded, read], 'other': [loaded, other]}.items():
            for tool, evidence in events:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (name, tool, 'succeeded', json.dumps({'evidence': evidence}), 1.0))
    shape = {'id': 'resource', 'lines': None, 'base_text': 'a\n', 'text': 'b\n', 'evidence_class': MOCK, 'ref': 'r',
             'use': {'kind': 'skill'}, 'minimum': 2, 'escalated': False}
    seen = {path: [app.work_use(tmp_path / 'data', name, {**shape, 'path': f'skills/method/{path}'}, source='x')['skills']
                   for name in ('loaded', 'read', 'other')] for path in ('references/check.md', 'SKILL.md')}
    assert seen == {'references/check.md': [[], ['d1'], []], 'SKILL.md': [['d1']] * 3}


def test_a_removal_takes_the_same_path(bench):
    candidate = bench.candidate(text='')
    assert bench.evaluate(candidate, bench.result(candidate, gain=0.0))['labels'] == []
    candidate = bench.candidate(CODE, lines=[1, 1], base_text='LIMIT = 3\n', text='')
    result = bench.result(candidate, run='two')
    result['record']['candidates']['new']['final_claim'] = True     # the first look used the cases up
    found = bench.evaluate(candidate, result)
    assert found['removal'] and found['labels'] == ['experiment_accepted', 'integration_pending']
    receipt = bench.install(candidate, bench.base)
    merge = bench.apply(candidate)
    assert 'installed' not in bench.evaluate(candidate, result, installations=[receipt])['labels']
    receipt = bench.install(candidate, merge)
    found = bench.evaluate(candidate, result, installations=[receipt], works=[used(bench, 'a'), used(bench, 'b')])
    assert found['labels'] == ['experiment_accepted', 'merged', 'installed', 'used', 'observed_improvement']


# --- effects ---------------------------------------------------------------------------------------------

WORKER = '''
import os, sys, time
from pathlib import Path
sys.path.insert(0, {evals!r})
from agentos_eval import application
world, mode = Path(sys.argv[1]), sys.argv[2]
def observe():
    return {{'number': 1}} if (world / 'pull').exists() else None
def act():
    with (world / 'calls').open('a') as calls:
        calls.write('call\\n')
    time.sleep(0.3)
    if mode == 'before':
        os._exit(9)
    (world / 'pull').write_text('1')
    if mode == 'after':
        os._exit(9)
print(application.once('pull-check-first', observe=observe, act=act, folder=world / 'receipts')['acted'])
'''


def run(world, mode, wait=True):
    child = subprocess.Popen([sys.executable, '-c', WORKER.format(evals=str(ROOT / 'evals')), str(world), mode],
                             stdout=subprocess.PIPE, text=True, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')})
    return child if not wait else (child.communicate(timeout=60)[0].strip(), child.returncode)


@pytest.mark.parametrize('died, acted, calls', [('after', 'False', 1), ('before', 'True', 2)])
def test_a_resumed_session_looks_at_the_state_before_it_repeats_an_effect(tmp_path, died, acted, calls):
    assert run(tmp_path, died)[1] == 9
    assert run(tmp_path, 'ok') == (acted, 0)
    assert run(tmp_path, 'ok') == ('False', 0)
    assert (tmp_path / 'calls').read_text().count('call') == calls


def test_two_sessions_do_not_both_act(tmp_path):
    children = [run(tmp_path, 'ok', wait=False) for _ in range(3)]
    answers = sorted(child.communicate(timeout=60)[0].strip() for child in children)
    assert answers == ['False', 'False', 'True'] and (tmp_path / 'calls').read_text() == 'call\n'


def test_an_unknown_unconfirmed_or_undone_effect_is_not_repeated(tmp_path):
    calls, state = [], {'value': None}

    def unknown():
        raise ValueError('GitHub did not answer')

    def once(observe=lambda: state['value'], act=lambda: calls.append(1)):
        return app.once('install-check-first', observe=observe, act=act, folder=tmp_path / 'receipts')

    with pytest.raises(ValueError, match='did not answer'):
        once(observe=unknown)
    assert calls == []
    with pytest.raises(ValueError, match='could not be confirmed'):
        once()
    state['value'] = 'abc'
    assert once() == {'acted': False, 'state': 'abc'} and len(calls) == 1
    state['value'] = None
    with pytest.raises(ValueError, match='undid it'):
        once()
    assert len(calls) == 1


def test_a_pull_request_is_read_from_github_and_silence_is_not_absence():
    def answer(rows, code=0):
        return lambda args, **kwargs: SimpleNamespace(returncode=code, stdout=json.dumps(rows))

    def row(number, state, *checks, fork=False, others=()):
        return {'number': number, 'state': state, 'headRefOid': 'h', 'isCrossRepository': fork, 'statusCheckRollup': [
            *({'name': 'validate', 'startedAt': str(n), 'conclusion': c} for n, c in enumerate(checks)),
            *({'name': name, 'startedAt': '9', 'conclusion': c} for name, c in others)]}

    with pytest.raises(ValueError, match='unknown'):
        app.read_pull('b', run=answer([], code=1))
    assert app.read_pull('b', run=answer([])) is None
    assert app.read_pull('b', run=answer([row(1, 'OPEN', fork=True)])) is None
    found = app.read_pull('b', run=answer([row(3, 'CLOSED'), row(2, 'MERGED', 'CANCELLED', 'SUCCESS'), row(1, 'CLOSED')]))
    assert found == {'number': 2, 'state': 'merged', 'head': 'h', 'checks': 'passed'}
    states = {(): 'pending', ('SUCCESS', ''): 'pending', ('FAILURE',): 'failed', ('SUCCESS', 'CANCELLED'): 'failed',
              ('SKIPPED',): 'failed', ('SUCCESS',): 'passed'}
    for checks, expected in states.items():
        assert app.read_pull('b', run=answer([row(1, 'OPEN', *checks)]))['checks'] == expected
    early = row(1, 'OPEN', others=[('auto-merge', 'SKIPPED'), ('suite (1)', 'SUCCESS')])
    assert app.read_pull('b', run=answer([early]))['checks'] == 'pending'   # the required check has not started


# --- rollback --------------------------------------------------------------------------------------------

def test_a_rollback_plan_reverts_only_the_change_and_undoes_no_outside_effect(bench):
    candidate = bench.candidate()
    bench.write(PROMPT, '# Top\n' + HEAD + BASE + TAIL)      # moved since the experiment
    bench.commit()
    merge = bench.apply(candidate)
    bench.write('docs/later.md', 'kept\n')
    later = bench.commit('later work')
    plan = app.rollback(candidate, merge, source=bench.base, repo=bench.repo, revision='main', effects=[
        {'kind': 'message', 'count': 2}, {'kind': 'order', 'count': None}], authority=ALL)
    assert plan['status'] == 'ready' and plan['steps'][0] == f'git revert --no-edit {merge}'
    assert [row['kind'] for row in plan['not_undone']] == ['message', 'order']
    assert all(row['state'].startswith('not undone') for row in plan['not_undone'])
    assert git(bench.repo, 'rev-parse', 'main').strip() == later and not git(bench.repo, 'status', '--porcelain')
    handoff = app.rollback(candidate, merge, source=bench.base, repo=bench.repo, revision='main')
    assert (handoff['status'], handoff['missing']) == ('handoff', 'implement')
    # Doing it by hand gives the base text back and keeps the later work.
    git(bench.repo, 'revert', '--no-edit', merge)
    assert (bench.repo / PROMPT).read_text() == '# Top\n' + HEAD + BASE + TAIL and (bench.repo / 'docs/later.md').exists()
    assert app.rollback(candidate, merge, source=bench.base, repo=bench.repo, revision='main', authority=ALL)['status'] == 'not_compatible'


@pytest.mark.parametrize('path, text', [
    ('src/personal_agent/store.py', 'SQL = "ALTER TABLE jobs ADD COLUMN x TEXT"\n'),
    ('src/personal_agent/store.py', "def save(store):\n    store.set_config('mode', 2)\n"),
    ('schemas/dev/x.schema.json', '{}\n'), ('pyproject.toml', '[project]\n')])
def test_a_change_to_stored_state_or_configuration_is_not_rolled_back(bench, path, text):
    candidate = bench.candidate()
    bench.write(path, text)
    plan = app.rollback(candidate, bench.apply(candidate), source=bench.base, repo=bench.repo, revision='main', authority=ALL)
    assert plan['status'] == 'not_compatible' and plan['steps'] == [] and 'forward' in plan['resume']


def test_a_revert_that_conflicts_in_another_file_is_refused(bench):
    candidate = bench.candidate()
    bench.write('docs/note.md', 'one\n')
    merge = bench.apply(candidate)
    bench.write('docs/note.md', 'two\n')
    bench.commit()
    plan = app.rollback(candidate, merge, source=bench.base, repo=bench.repo, revision='main', authority=ALL)
    assert plan['problems'] == ['the revert does not apply cleanly']


def test_a_finished_rollback_is_not_asked_for_again(bench):
    candidate = bench.candidate()
    result = bench.result(candidate)
    merge = bench.apply(candidate)
    receipt = bench.install(candidate, merge)
    works = [used(bench, 'a', failed=True)]
    assert bench.evaluate(candidate, result, installations=[receipt], works=works)['next']['action'] == 'roll_back'
    git(bench.repo, 'revert', '--no-edit', merge)
    assert bench.evaluate(candidate, result, installations=[receipt], works=works)['next']['action'] == 'install'
    later = bench.install(candidate, git(bench.repo, 'rev-parse', 'main').strip(), started=5000.0)
    step = bench.evaluate(candidate, result, installations=[receipt, later], works=works)['next']
    assert (step['action'], step['status']) == (None, 'stopped') and 'rolled back' in step['resume']


def test_a_revert_that_conflicts_or_names_another_commit_is_refused(bench):
    candidate = bench.candidate()
    merge = bench.apply(candidate)
    other = bench.commit('empty')
    assert app.rollback(candidate, other, source=bench.base, repo=bench.repo, revision='main', authority=ALL)['problems']
    bench.write(PROMPT, HEAD + BETTER + 'New neighbour.\n' + TAIL)
    bench.commit()
    assert app.rollback(candidate, merge, source=bench.base, repo=bench.repo, revision='main', authority=ALL)['status'] == 'not_compatible'


# --- the intake record -----------------------------------------------------------------------------------

def finding(state='failing', **changes):
    return {'kind': 'failure', 'cause': {'id': 'check-skipped', 'text': 'The text stops before the check.'},
            'failure': {'state': state, 'checks': {name: 'failed' if name == 'text' else 'ok' for name in intake.BOUNDARIES}},
            'target': {'path': PROMPT, 'lines': [6, 6]}, 'versions': {'worker': 'model-a/cli-1.0'}, **changes}


def test_a_later_session_tells_not_applied_not_used_and_ineffective_apart(bench, tmp_path):
    store = tmp_path / 'intake'
    candidate = bench.candidate()
    result = bench.result(candidate)

    def look(state='failing', **changes):
        return intake.evaluate(finding(state, **changes), store=store, repo=bench.repo, experience=tmp_path / 'e')

    def note(**options):
        found = bench.evaluate(candidate, result, **options)
        return app.record_application(look(), found, implementation='Adapt', store=store, repo=bench.repo)

    path = note()
    assert note() == path and len(intake.read_records(store)) == 1       # a resumed session writes nothing
    assert look()['action'] == 'no_op' and look()['prior']['disposition'] == 'keep'
    old = bench.install(candidate, bench.base)
    receipt = bench.install(candidate, bench.apply(candidate))
    assert look()['action'] == 'no_op'      # its own merge is not a changed condition
    note(installations=[old])
    prior = look()['prior']
    assert prior['disposition'] == 'adopted' and prior['application']['labels'] == ['experiment_accepted', 'merged']
    again = look('recurred')
    assert again['action'] == 'no_op' and again['unobserved'] == ['failure']
    note(installations=[receipt], works=[work('unused')])
    assert look()['prior']['application']['labels'][-2:] == ['installed', 'not_observed']
    assert look('recurred')['action'] == 'no_op'
    note(installations=[receipt], works=[used(bench, occasion=False)])
    assert look()['action'] == 'no_op' and look('recurred')['action'] == 'reopen'
    note(installations=[receipt], works=[used(bench, failed=True)])
    # The Work's record is gone later; what it showed stays.
    note(installations=[receipt])
    assert {'used', 'observed_recurrence'} <= set(look()['prior']['application']['labels'])
    known = app.earlier_application(finding(), text_digest(candidate['text']), store=store)
    assert bench.evaluate(candidate, result, installations=[receipt], earlier=known)['next']['action'] == 'roll_back'
    decision = look()
    assert decision['action'] == 'reopen' and decision['changed'][0]['to'] == 'observed_recurrence'
    # The next experiment closes it again.
    outcome = {'disposition': 'experiment', 'reason': 'selected', 'implementation': 'Adapt', 'note': 'n',
               'evidence': [{'ref': 'r', 'class': 'design'}], 'recheck': {'on': ['failure', 'version:worker'], 'note': 'n'}}
    intake.record_outcome(decision, outcome, store=store, repo=bench.repo)
    intake.record_outcome(look(), {**outcome, 'disposition': 'rejected', 'reason': 'evaluated'}, store=store, repo=bench.repo)
    assert look()['action'] == look('recurred')['action'] == 'no_op'


def test_a_change_beside_a_waiting_candidate_reopens_it(bench, tmp_path):
    store, candidate = tmp_path / 'intake', bench.candidate()
    result = bench.result(candidate)

    def look():
        return intake.evaluate(finding(), store=store, repo=bench.repo, experience=tmp_path / 'e')

    def note():
        return app.record_application(look(), bench.evaluate(candidate, result), implementation='Adapt', store=store,
                                      repo=bench.repo)

    note()
    bench.write(PROMPT, HEAD + 'Rewritten by someone.\n' + TAIL)
    bench.commit()
    assert look()['action'] == 'no_op' and look()['unobserved'] == [f'file:{PROMPT}']
    path = note()
    assert json.loads(path.read_text())['disposition'] == 'defer' and look()['action'] == 'reopen'


def test_a_named_dependency_changed_after_the_adoption_reopens_it(bench, tmp_path):
    candidate, result = bench.candidate(), bench.result(bench.candidate())
    item = finding(depends_on=[{'path': CODE, 'symbol': 'LIMIT'}])

    def look():
        return intake.evaluate(item, store=tmp_path / 'intake', repo=bench.repo, experience=tmp_path / 'e')

    bench.apply(candidate)
    app.record_application(look(), bench.evaluate(candidate, result), implementation='Adapt', store=tmp_path / 'intake',
                           repo=bench.repo)
    bench.write(PROMPT, (bench.repo / PROMPT).read_text() + 'Another rule.\n')
    assert look()['action'] == 'no_op'      # the target itself is not a named dependency
    bench.write(CODE, (bench.repo / CODE).read_text().replace('LIMIT = 3', 'LIMIT = 4'))
    assert look()['action'] == 'reopen'


def test_a_recorded_adoption_survives_a_finding_with_more_parts(bench, tmp_path):
    store, candidate = tmp_path / 'intake', bench.candidate()
    result = bench.result(candidate)
    receipt = bench.install(candidate, bench.apply(candidate))
    for item, options in ((finding(), {}), (finding(versions={'worker': 'model-a/cli-1.0', 'evaluator': 'rubric-3'}),
                                            {'installations': [receipt]})):
        decision = intake.evaluate(item, store=store, repo=bench.repo, experience=tmp_path / 'e')
        app.record_application(decision, bench.evaluate(candidate, result, **options), implementation='Adapt', store=store,
                               repo=bench.repo)
    assert len(intake.read_records(store)) == 2


def test_a_reverted_or_refused_candidate_is_not_recorded_as_adopted(bench, tmp_path):
    store = tmp_path / 'intake'
    candidate = bench.candidate()
    result = bench.result(candidate)

    def note(found):
        decision = intake.evaluate(finding(), store=store, repo=bench.repo, experience=tmp_path / 'e')
        return json.loads(app.record_application(decision, found, implementation='Adapt', store=store,
                                                 repo=bench.repo).read_text())['disposition']

    merge = bench.apply(candidate)
    receipt = bench.install(candidate, merge)
    merged = bench.evaluate(candidate, result)
    git(bench.repo, 'checkout', '-q', bench.base)
    with pytest.raises(ValueError, match='checkout of the merged revision'):
        note(merged)
    git(bench.repo, 'checkout', '-q', 'main')
    assert note(merged) == 'adopted'
    note(bench.evaluate(candidate, result, installations=[receipt], works=[used(bench)]))
    git(bench.repo, 'revert', '--no-edit', merge)
    assert note(bench.evaluate(candidate, result)) == 'rejected'
    assert note(bench.evaluate(candidate, result, authority={})) == 'rejected'      # and it stays that way
    known = app.earlier_application(finding(), text_digest(candidate['text']), store=store)
    assert bench.evaluate(candidate, result, earlier=known)['next']['status'] == 'stopped'
    again = intake.evaluate(finding('recurred'), store=store, repo=bench.repo, experience=tmp_path / 'e')
    assert again['action'] == 'no_op' and again['unobserved'] == ['failure']        # it is no longer in use
    stale = bench.result({**candidate, 'text': 'Other.\n'}, gain=0.0, run='x')
    assert note(bench.evaluate({**candidate, 'text': 'Other.\n'}, stale)) == 'rejected'


def test_a_removal_is_retired_and_its_recurrence_reopens(bench, tmp_path):
    store = tmp_path / 'intake'
    candidate = bench.candidate(CODE, lines=[1, 1], base_text='LIMIT = 3\n', text='')
    result = bench.result(candidate)
    item = {'kind': 'workaround', 'cause': {'id': 'old-limit', 'text': 'The limit is obsolete.'}, 'depends_on': [
        {'path': CODE, 'symbol': 'LIMIT'}], 'versions': {'worker': 'model-a/cli-1.0'}}

    def look():
        return intake.evaluate(item, store=store, repo=bench.repo, experience=tmp_path / 'e')

    del item['versions']        # the edited file is all it depends on
    app.record_application(look(), bench.evaluate(candidate, result), store=store, repo=bench.repo)
    receipt = bench.install(candidate, bench.apply(candidate))
    decision = look()
    assert decision['action'] == 'no_op'
    for failed, action in ((False, 'no_op'), (True, 'reopen')):
        found = bench.evaluate(candidate, result, installations=[receipt], works=[used(bench, failed=failed)])
        path = app.record_application(look(), found, implementation='N/A', store=store, repo=bench.repo)
        assert json.loads(path.read_text())['disposition'] == 'retire' and look()['action'] == action


@pytest.mark.parametrize('value', [
    {}, 'merged', {'labels': ['done']}, {'candidate': 'latest'}, {'labels': ['merged', 'merged']}, {'path': '/tmp/x'}])
def test_an_application_has_exactly_the_documented_form(value):
    good = {'candidate': 'sha256:' + '0' * 64, 'path': PROMPT, 'labels': ['merged']}
    intake._check_application(good)
    value = {**good, **value} if value and value != 'merged' else value
    with pytest.raises(ValueError, match='application'):
        intake._check_application(value)


# --- public output ---------------------------------------------------------------------------------------

def test_the_public_table_holds_counts_only(bench, tmp_path, capsys):
    candidate = bench.candidate()
    result = bench.result(candidate)
    receipt = bench.install(candidate, bench.apply(candidate))
    rows = [used(bench, 'work-id-1'), used(bench, 'work-id-2')]
    text = app.markdown(bench.evaluate(candidate, result, installations=[receipt], works=rows))
    assert 'observed_improvement' in text and '"used": 2' in text and MOCK in text
    assert text_digest('work-id-1') not in text and str(bench.tmp) not in text and 'handoff' not in text
    whole = json.dumps(bench.evaluate(candidate, result, installations=[receipt], works=rows))
    assert text_digest('work-id-1') not in whole and str(bench.tmp) not in whole
    (tmp_path / 'candidate.json').write_text(json.dumps({**candidate, 'escalated': 'maybe'}))
    assert app.main([str(tmp_path / 'candidate.json'), str(bench.tmp / 'comparison.json')]) == 1
    assert 'escalated' in capsys.readouterr().err


@pytest.mark.parametrize('changes', [
    {'text': BASE}, {'minimum': 1}, {'use': {'kind': 'revision'}}, {'use': {'kind': 'event'}},
    {'use': {'kind': 'skill'}}, {'use': {'kind': 'tool', 'tool': 'a', 'digest': 'x'}}, {'lines': [0, 1]},
    {'evidence_class': 'live'}, {'extra': 1}])
def test_a_candidate_has_exactly_the_documented_form(bench, changes):
    with pytest.raises(ValueError):
        app.check_candidate(bench.candidate(**changes))
    with pytest.raises(ValueError):
        app.check_candidate({**bench.candidate(), 'path': '../x.md'})


@pytest.mark.parametrize('now, before, outcome', [
    ('uncertain_attribution', 'observed_recurrence', 'observed_recurrence'),
    ('not_observed', 'observed_improvement', 'observed_improvement'),
    ('observed_recurrence', 'observed_improvement', 'observed_recurrence'),
    ('uncertain_attribution', 'observed_improvement', 'uncertain_attribution')])
def test_a_later_look_keeps_what_was_seen_and_a_recurrence_wins(now, before, outcome):
    earlier = {'merged': True, 'labels': ['merged', 'installed', 'used', before]}
    assert app._carried(['merged', 'installed', now], earlier) == ['merged', 'installed', 'used', outcome]
    assert app._carried([], earlier) == []      # nothing is in use any more


# --- the research tick's handoff (#2092) -----------------------------------------------------------------

HELD_OUT = 'watch-promise3-second-check-tram'
CHOICES = {'use': {'kind': 'instructions'}, 'minimum': 2, 'escalated': False}


def handed_over(bench, spec):
    assert ticks.finish(bench, bench.write(spec))[-1]['verdict'] == 'preferred'
    path = Path(bench.state()['handoff'])
    return path, *app.read_handoff(path, repo=bench.repo, **CHOICES)


@pytest.fixture
def unseen(tick_bench, monkeypatch):
    """The tick's bench with a held-out case; its own text experiment looks at a dev case only."""
    task = tick_bench.repo / 'evals/agentos_eval/task.py'
    task.write_text(task.read_text().replace("'split': 'dev'", "'split': 'heldout'"))
    git(tick_bench.repo, 'commit', '-qam', 'a held-out case')
    tick_bench.base = git(tick_bench.repo, 'rev-parse', 'HEAD').strip()
    case, register = HELD_OUT, experiment.register
    monkeypatch.setattr(ticks, 'CASE', case)
    monkeypatch.setattr(ticks, 'SWEEP', ['--worker', 'codex', '--scenarios', case, '--epochs', '3'])
    monkeypatch.setattr(experiment, 'register', lambda plan, **options: register({**plan, 'splits': ['heldout']}, **options))
    return tick_bench


def merge(bench, path, text):
    (bench.repo / path).write_text(text)
    git(bench.repo, 'commit', '-qam', 'merge')
    return git(bench.repo, 'rev-parse', 'HEAD').strip()


def looked(bench, candidate, result, finding):
    earlier = app.earlier_application(finding, text_digest(candidate['text']), ref=candidate['ref'])
    return app.evaluate(candidate, result, repo=bench.repo, revision='main', authority=ALL, earlier=earlier)


def record(bench, found, finding):
    return app.record_application(intake.evaluate(finding, repo=bench.repo), found, implementation='N/A', repo=bench.repo)


@pytest.mark.parametrize('first', ['tick', 'application'])
@pytest.mark.parametrize('kind', ['text', 'code'])
def test_a_ticks_handoff_is_read_and_its_merge_is_filed_once(unseen, kind, first):
    bench = unseen
    spec = bench.text() if kind == 'text' else bench.code(bench.commit())
    path, candidate, result = handed_over(bench, spec)
    finding, target = spec['finding'], spec['paths'][0]
    assert (candidate['path'], candidate['base_text'], candidate['text']) == (target, ticks.BASE, ticks.BETTER)
    found = looked(bench, candidate, result, finding)
    assert found['labels'] == ['experiment_accepted', 'integration_pending'], found['experiment']['reasons']
    assert found['next']['action'] == 'open_pull_request'
    # Before the merge the tick's own record stands, or `adopted` would refuse later.
    count = lambda: len(intake.candidate_history(finding))  # noqa: E731
    assert record(bench, found, finding).name == bench.state()['record'] and count() == 1
    merged = merge(bench, target, ticks.BETTER)
    found, ident = looked(bench, candidate, result, finding), bench.state()['id']
    assert found['labels'] == ['experiment_accepted', 'merged']
    steps = [lambda: ticks.rt.adopted(bench.setup(), ident, merged), lambda: record(bench, found, finding)]
    for step in steps if first == 'tick' else reversed(steps):
        step()
    assert count() == 2 and intake.lookup(finding)['disposition'] == 'adopted' and bench.state()['state'] == 'closed'
    assert record(bench, found, finding).name == intake.lookup(finding)['record'] and count() == 2
    # Either way a later revert is seen as one.
    merge(bench, target, ticks.BASE)
    found = looked(bench, candidate, result, finding)
    assert 'it was applied before and has left the integration branch' in found['stale']
    record(bench, found, finding)
    assert intake.lookup(finding)['disposition'] == 'rejected' and count() == 3


def test_a_later_stage_is_added_to_the_adoption_the_tick_filed(unseen):
    bench = unseen
    spec = bench.text()
    _, candidate, result = handed_over(bench, spec)
    merged = merge(bench, ticks.TARGET, ticks.BETTER)
    ticks.rt.adopted(bench.setup(), bench.state()['id'], merged)
    found = looked(bench, candidate, result, spec['finding'])
    record(bench, {**found, 'labels': [*found['labels'], 'installed', 'not_observed']}, spec['finding'])
    latest = intake.lookup(spec['finding'])
    assert latest['disposition'] == 'adopted' and latest['application']['labels'][-2:] == ['installed', 'not_observed']


def test_a_handoff_is_read_from_the_command_line_and_not_after_its_evidence_changed(unseen, monkeypatch, capsys):
    bench = unseen
    path, candidate, result = handed_over(bench, bench.text())
    choices = bench.write(CHOICES, 'choices.json')
    for name in ('read_handoff', 'evaluate'):
        monkeypatch.setitem(getattr(app, name).__kwdefaults__, 'repo', bench.repo)
    assert app.main([str(choices), str(path), '--revision', 'main', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['labels'] == ['experiment_accepted', 'integration_pending']
    text = path.parent / 'files/general.txt'
    text.write_text('Another text.\n')
    with pytest.raises(ValueError, match='changed after the handoff'):
        app.read_handoff(path, repo=bench.repo, **CHOICES)
    text.write_text(ticks.BETTER)
    with open(json.loads(path.read_text())['evidence'][-1]['artifact'], 'a') as artifact:
        artifact.write(' ')
    with pytest.raises(ValueError, match='compare is gone or was changed'):
        app.read_handoff(path, repo=bench.repo, **CHOICES)


@pytest.mark.parametrize('kind', ['dev text', 'replay'])
def test_a_preferred_handoff_without_a_final_claim_goes_no_further(tick_bench, kind):
    spec = tick_bench.text() if kind == 'dev text' else tick_bench.twin(tick_bench.commit())
    _, candidate, result = handed_over(tick_bench, spec)
    found = app.evaluate(candidate, result, repo=tick_bench.repo, revision='main', authority=ALL)
    assert found['labels'] == [] and found['experiment']['reasons'] == ['it carries no final claim on unseen held-out cases']


@pytest.mark.parametrize('base, text, expected', [
    ('a\nb\nc\n', 'a\nX\nc\n', ([2, 2], 'b\n', 'X\n')),
    ('a\nc\n', 'a\nb\nc\n', ([1, 1], 'a\n', 'a\nb\n')),
    ('b\n', 'a\nb\n', ([1, 1], 'b\n', 'a\nb\n')),
    ('a\nb\nc\n', 'a\nc\n', ([2, 2], 'b\n', '')),
    ('a\na\n', 'a\n', ([2, 2], 'a\n', '')),
    ('', 'a\n', (None, '', 'a\n')), ('a\n', '', (None, 'a\n', ''))])
def test_a_tested_commit_is_reduced_to_the_block_it_changed(base, text, expected):
    lines, old, new = app._block(base, text)
    assert (lines, old, new) == expected
    if lines:
        rows = base.splitlines(keepends=True)
        assert ''.join(rows[:lines[0] - 1]) + new + ''.join(rows[lines[1]:]) == text
