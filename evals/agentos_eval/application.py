"""How far a validated change got, each stage from its own evidence (#2093).

Model-free development tooling. It reads Git, a comparison and receipts and says what they show. It never merges,
installs, restarts, reverts or decides an authority: those are *Five separate authorities* in
docs/goal-execution-contract.en.md, and a verdict is none of them. ``promotion.py`` stays the receipt of a paired
judgment comparison; this module also reads that receipt.

Interface (used by #2092 and #2094)::

    result = load_result(path, registration=None)          # arm-compare/1, a loop's final.json, or promotion-record/1
    candidate, result = read_handoff(path, use=…, minimum=…, escalated=…)   # a research tick's handoff.json
    found = evaluate(candidate, result, ...)               # stage, evidence and one next action; writes nothing
    text = markdown(found)                                 # aggregates only, for the issue or pull request
    record_application(decision, found, implementation=…)  # intake.record_outcome, once per state
    earlier = earlier_application(finding, digest, ref=…)  # what those records already established, for evaluate()

    pull = read_pull(branch)                               # GitHub's own answer, never stored
    receipt = read_installation(checkout, candidate, build=…, evidence_class=…)
    use = work_use(store, work_id, candidate, source=…)    # one Work, read-only; keep the result local
    once(name, observe=…, act=…)                           # an effect that a resumed session does not repeat
    plan = rollback(candidate, commit, source=…)             # a checked plan; executes nothing

A candidate::

    {"id": "stable-slug", "path": "src/...", "lines": [1, 9] or None, "base_text": "...", "text": "...",
     "label": "general",                          # the arm in an arm-compare/1 result
     "evidence_class": <intake.EVIDENCE_CLASSES>, # of the experiment
     "ref": "evals/records/...",                  # where the public record is
     "use": {"kind": "skill"} | {"kind": "instructions"} | {"kind": "tool", "tool": "...", "digest": "16 hex"}
            | {"kind": "event", "tool": "..."},
     "minimum": 3,                                # Works an improvement needs, fixed before the first is read
     "escalated": true | false | None,            # whether the change triggers *Escalated review*
     "depends_on": [{"path": "src/x.py", "symbol": "f"}]}

``text`` is empty when the change removes the lines or the file; a removal takes the same checks as an addition.
``use`` names what in a Work's own record shows the change: the skill's exact digest at ``skill_load`` (``skill_resource`` for another file of it), the revised text
in the instructions that were sent, the digest of the offered tool, or a tool event of the changed code path. Planner and
judgment prompts are not part of the instructions a Work records, so those need the event of their step. Except for
a skill, the Work must also have run in a process whose installation was verified. Running on the revision alone is not
use.

Labels (``found['labels']``) are developer evidence, not Work states: ``experiment_accepted``, ``integration_pending``,
``merged``, ``installed``, ``used``, ``observed_improvement``, ``observed_recurrence``, ``not_observed``,
``uncertain_attribution``. One is never derived from an earlier one, so ``merged`` without ``installed`` is normal.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile

from . import experiment, intake, promotion, revise, revise_loop
from .arm_compare import text_digest
from .paths import REPO, SRC, eval_home
from .report import content_digest, file_digest

if str(SRC) not in sys.path:
    sys.path.append(str(SRC))
from personal_agent.attempt_identity import short_digest  # noqa: E402
from personal_agent.service_control import package_digest, shipped_file  # noqa: E402

SCHEMA = 'application-evidence/1'
#: The research tick's handoff and the mark it leaves in intake (scripts/dev/research_tick.py, #2092).
HANDOFF, TICK = 'research-tick-handoff/1', 'research-tick:'
PACKAGE = 'src/personal_agent'
PINS_FILE = PACKAGE + '/skill_references.json'
BUNDLED = PACKAGE + '/bundled_skills/'
AUTHORITIES = {
    'implement': 'the owner, by a direct request or the active goal',
    'merge': 'GOVERNANCE decision rights: required CI, and the owner when escalated review was triggered',
    'install': "the owner's own permission for this step",
    'observe': 'the owner, as allowed use of the running product',
}
OUTCOMES = ('observed_improvement', 'observed_recurrence', 'not_observed', 'uncertain_attribution')
#: The one check the repository requires for a merge (docs/goal-execution-contract.en.md, *No redundant gate work*).
REQUIRED_CHECK = 'validate'
#: Lines on each side that place a revised block; the block alone could stand elsewhere in the file.
CONTEXT = 3
_PAIRED_CLASSES = {'fixture': 'mock/fixture', 'actual-cli-synthetic': 'sandbox world',
                   'owner-live': 'local operating observation'}
_USES = {'skill': set(), 'instructions': set(), 'tool': {'tool', 'digest'}, 'event': {'tool'}}
_CANDIDATE = {'id', 'path', 'lines', 'base_text', 'text', 'label', 'evidence_class', 'ref', 'use', 'minimum', 'escalated',
              'depends_on'}
_need = intake._need


# -- Git ------------------------------------------------------------------------------

def _git(repo, *args, codes=(0,)):
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, timeout=60)
    if result.returncode not in codes:
        raise ValueError(f'git {args[0]} failed: {result.stderr.decode(errors="replace").strip()[:300]}')
    return result


def resolve(repo, revision):
    """The exact commit, or ``ValueError`` when this repository does not hold it."""
    _need(isinstance(revision, str) and revision and not revision.startswith('-'), 'Expected a Git revision')
    return _git(repo, 'rev-parse', '--verify', '--quiet', revision + '^{commit}').stdout.decode().strip()


def _content(repo, commit, path):
    """A file's exact text at a commit, or None when the commit does not hold it."""
    if not _git(repo, 'ls-tree', commit, '--', path).stdout.strip():
        return None
    return _git(repo, 'cat-file', 'blob', f'{commit}:{path}').stdout.decode('utf-8')


@contextmanager
def _export(repo, commit, path):
    with TemporaryDirectory() as folder, TemporaryFile() as archive:
        subprocess.run(['git', '-C', str(repo), 'archive', '--format=tar', commit, path], stdout=archive, check=True,
                       timeout=60)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tree:
            tree.extractall(folder, filter='data')
        yield Path(folder, path)


@lru_cache(maxsize=32)
def _package(repo, commit):
    with _export(repo, commit, PACKAGE) as folder:
        return package_digest(folder)


def _skill_digest(repo, commit, folder):
    """The digest an install computes, as scripts/pin_skill_references.py does."""
    from personal_agent.skills import inspect_skill
    if not _git(repo, 'ls-tree', commit, '--', folder).stdout.strip():
        return None
    with _export(repo, commit, folder) as path:
        return inspect_skill(path)['digest']


# -- the candidate --------------------------------------------------------------------

def check_candidate(candidate):
    """Raise ``ValueError`` for a candidate that does not have exactly the documented form."""
    _need(intake._keys(candidate, _CANDIDATE, _CANDIDATE - {'label', 'depends_on'}),
          'Candidate has missing or unknown fields')
    _need(isinstance(candidate['id'], str) and re.fullmatch(r'[a-z0-9][a-z0-9-]{2,79}', candidate['id']),
          'Candidate needs a slug id')
    path, lines = candidate['path'], candidate['lines']
    _need(intake._text(path) and intake._plain(path), 'Candidate needs a plain repository path')
    _need(lines is None or isinstance(lines, list) and len(lines) == 2 and all(type(n) is int for n in lines)
          and 1 <= lines[0] <= lines[1], 'lines is None or [first, last]')
    _need(isinstance(candidate['base_text'], str) and isinstance(candidate['text'], str)
          and candidate['text'] != candidate['base_text'], 'Candidate needs its base text and another text')
    _need(candidate['evidence_class'] in intake.EVIDENCE_CLASSES, 'Unknown evidence class')
    _need(intake._text(candidate['ref']), 'Candidate names its public record')
    use = candidate['use']
    _need(isinstance(use, dict) and use.get('kind') in _USES and use.keys() == {'kind', *_USES[use['kind']]}
          and all(map(intake._text, use.values())), 'use names what shows the change in a Work')
    _need(use['kind'] != 'tool' or re.fullmatch(r'[0-9a-f]{16}', use['digest']), 'A tool digest is 16 hex digits')
    _need((use['kind'] == 'skill') <= (_skill_folder(path) is not None and candidate['text'] != ''),
          'Only text a skill still holds can be shown by its load')
    _need(use['kind'] != 'instructions' or candidate['text'] or lines, 'A removed file is not shown by instructions')
    _need(type(candidate['minimum']) is int and candidate['minimum'] >= 2, 'One Work never shows an improvement')
    _need(candidate['escalated'] in (True, False, None), 'escalated is true, false or None')
    _need(all(intake._keys(item, ('path', 'symbol'), ('path',)) and intake._plain(item['path'])
              for item in candidate.get('depends_on', [])), 'depends_on lists plain repository paths')


def _skill_folder(path):
    match = re.match(r'(skills/[^/]+|' + re.escape(BUNDLED) + r'[^/]+)/.', path)
    return match.group(1) if match else None


def _count(text, part):
    return sum(text.startswith(part, at) for at in range(len(text))) if part else 0


def _frame(candidate, source):
    """The lines around the revised place, with NUL at an end of the file so that an end is only found there."""
    rows = source.splitlines(keepends=True)
    first, last = candidate['lines']
    _need(''.join(rows[first - 1:last]) == candidate['base_text'],
          'The base text is not at these lines in the tested revision')
    left = ('\n' if first - 1 > CONTEXT else '\0') + ''.join(rows[max(0, first - 1 - CONTEXT):first - 1])
    return left, ''.join(rows[last:last + CONTEXT]) + ('' if len(rows) > last + CONTEXT else '\0')


def _state(content, candidate, source):
    """``candidate``, ``base`` or ``other``: which exact text a file holds at the revised place.

    ``source`` is the file as the experiment had it. A line range is found by the lines around it, so an edit
    elsewhere in the file does not matter and an edit beside it reads as ``other``.
    """
    base, text, lines = candidate['base_text'], candidate['text'], candidate['lines']
    if lines is None:
        content = content or ''
        return 'candidate' if content == text else 'base' if content == base else 'other'
    left, right = _frame(candidate, source)

    def count(whole, part):
        return _count(f'\0{whole}\0', left + part + right)

    _need(count(source, base) == 1 and count(source, text) == 0,
          'These lines are not unique in the file; name the whole file instead')
    found = count(content or '', base), count(content or '', text)
    return {(1, 0): 'base', (0, 1): 'candidate'}.get(found, 'other')


# -- the experiment -------------------------------------------------------------------

def load_result(path, *, registration=None):
    """One accepted form of the three results, with the evidence that decides whether it may be applied."""
    path = Path(path).expanduser()
    record = revise._read_json(path)
    _need(isinstance(record, dict), 'Expected a comparison result')
    if record.get('schema') == revise_loop.FINAL_SCHEMA:
        loop = revise._read_json(path.parent.parent / 'loop.json')
        compared = path.parent / 'comparison.json'
        return {'schema': record['schema'], 'record': record, 'loop': loop,
                'comparison': revise._read_json(compared) if compared.is_file() else None}
    if record.get('version') == promotion.VERSION:
        return {'schema': promotion.VERSION, 'record': record}
    _need(record.get('schema') == 'arm-compare/1', 'Expected arm-compare/1, revision-loop-final/1 or promotion-record/1')
    return {'schema': 'arm-compare/1', 'record': record,
            'registration': experiment.load(registration) if registration is not None else None}


def _block(base, text):
    """``(lines, base text, text)`` of the one block in which two versions of a file differ; no lines for a whole file."""
    old, new = base.splitlines(keepends=True), text.splitlines(keepends=True)
    if not old or not new:
        return None, base, text
    first = next((n for n, pair in enumerate(zip(old, new)) if pair[0] != pair[1]), min(len(old), len(new)))
    most = min(len(old), len(new)) - first
    same = next((n for n in range(most) if old[-1 - n] != new[-1 - n]), most)
    if first == len(old) - same:        # only added lines: name one that was there, so that the place exists
        first, same = (first - 1, same) if first else (first, same - 1)
    return [first + 1, len(old) - same], ''.join(old[first:len(old) - same]), ''.join(new[first:len(new) - same])


def read_handoff(path, *, use, minimum, escalated, label=None, depends_on=(), repo=REPO):
    """``(candidate, result)`` for ``evaluate`` from the ``handoff.json`` of a research tick.

    The caller states what the tick does not know: what shows the use, how many Works an improvement needs, the review
    class and the named code. ``label`` chooses the text to apply when several were preferred.
    """
    path = Path(path).expanduser()
    record = revise._read_json(path)
    _need(isinstance(record, dict) and record.get('schema') == HANDOFF, f'Expected {HANDOFF}')
    for row in record['evidence']:      # a replay's artifact is a folder; the tick alone checked that one
        artifact = Path(row['artifact'])
        _need(artifact.is_dir() or artifact.is_file() and file_digest(artifact) == row['digest'],
              f'The evidence of step {row["step"]} is gone or was changed after the handoff')
    tested, files, last = record['candidate'], path.parent / 'files', record['evidence'][-1]
    if 'registration' in tested['digests']:
        preferred = [name for name, verdict in last['found']['candidates'].items() if verdict == 'preferred']
        _need(label in preferred if label else len(preferred) == 1, 'Name one preferred text: ' + ', '.join(preferred))
        label, target = label or preferred[0], tested['paths'][0]
        text = (files / f'{label}.txt').read_bytes().decode('utf-8')
        _need(text_digest(text) == tested['digests'][label], 'The text was changed after the handoff')
        lines, base = revise._read_json(files / f'{label}.json').get('lines'), _content(repo, tested['base'], target) or ''
        if lines:
            base = ''.join(base.splitlines(keepends=True)[lines[0] - 1:lines[1]])
        result = load_result(last['artifact'], registration=files / 'registration.json')
    else:
        targets = [name for name in tested['paths'] if not name.startswith('tests/')]
        _need(len(targets) == 1 and len(tested['commits']) == 1,
              'Only a change of one file beside its tests has a candidate form')
        target, result = targets[0], {'schema': HANDOFF, 'record': record}
        lines, base, text = _block(*(_content(repo, at, target) or '' for at in (tested['base'], tested['commits'][0])))
    candidate = {'id': record['experiment'], 'path': target, 'lines': lines, 'base_text': base, 'text': text,
                 'evidence_class': record['evidence_class'], 'ref': TICK + record['experiment'], 'use': use, 'minimum': minimum,
                 'escalated': escalated, 'depends_on': list(depends_on), **({'label': label} if label else {})}
    check_candidate(candidate)
    return candidate, result


def _experiment(candidate, result, repo):
    """What the experiment showed: its verdict, the reasons it cannot be applied, and the commit it ran on."""
    record, schema, reasons = result['record'], result['schema'], []
    base, text = text_digest(candidate['base_text']), text_digest(candidate['text'])
    if schema == promotion.VERSION:
        promotion.validate_record(record, root=repo)
        source, head = record['change_identity']['base_sha'], record['change_identity']['head_sha']
        verdict = {'promote': 'preferred', 'roll-back': 'rejected'}.get(record['decision'], 'insufficient_evidence')
        same = {'status': 'matched' if record['comparable'] else 'mismatched'}
        final, pins, cost = verdict == 'preferred', {}, record['cost']
        before = _content(repo, source, candidate['path'])
        if _state(before, candidate, before or '') != 'base' or \
                _state(_content(repo, head, candidate['path']), candidate, before or '') != 'candidate':
            reasons.append('the comparison ran on other texts than this candidate')
        elif others := _besides(repo, source, head, candidate, before or '', 'src', 'skills'):
            reasons.append(f'the comparison also changed {len(others)} other product files')
        if candidate['evidence_class'] != _PAIRED_CLASSES[record['evidence_class']]:
            reasons.append(f'the record holds {record["evidence_class"]} evidence, not {candidate["evidence_class"]}')
    elif schema == HANDOFF:
        source, (head,) = record['candidate']['base'], record['candidate']['commits']
        verdict, pins, cost = record['verdict'], {}, record['usage']['attempts']
        same = {'status': 'matched' if {row['commit'] for row in record['evidence']} == {source, head} else 'unknown'}
        # A deterministic check samples nothing, so it has no held-out claim to make; one replay a side makes none.
        final = None if any(row['class'] == 'local deterministic' for row in record['evidence']) else False
        before = _content(repo, source, candidate['path']) or ''
        if _state(before, candidate, before) != 'base' or \
                _state(_content(repo, head, candidate['path']), candidate, before) != 'candidate':
            reasons.append('the checks ran on other texts than this candidate')
        elif others := _besides(repo, source, head, candidate, before, 'src', 'skills'):
            reasons.append(f'the tested commit also changed {len(others)} other product files')
    else:
        final_step = schema == revise_loop.FINAL_SCHEMA
        compared = result['comparison'] if final_step else record
        if compared is None:
            return {'verdict': record.get('outcome', 'not compared'), 'source': None, 'pins': {}, 'cost': None,
                    'reasons': ['the experiment compared no candidate'], 'comparability': None, 'final_claim': False}
        _need(compared.get('schema') == 'arm-compare/1', 'Expected an arm-compare/1 comparison')
        label = 'final' if final_step else candidate.get('label')
        row = compared['candidates'].get(label)
        _need(row is not None, f'The comparison has no candidate {label!r}')
        verdict, same = row['verdict'], compared.get('comparability') or {'status': 'unknown'}
        pins = {**(compared.get('pins') or {}), **{key: compared['settings'].get(key) for key in ('worker', 'model', 'effort')}}
        source, cost = pins.get('source'), row.get('cost')
        if (compared['baseline']['text_digest'], row['text_digest']) != (base, text):
            reasons.append('the comparison ran on other texts than this candidate')
        if final_step:
            loop, final, cost = result['loop'], record.get('final_claim') is True, record.get('cost')
            target = loop['target_path'], loop['lines']
            if loop.get('plan_digest') != revise_loop._plan_digest(loop):
                reasons.append('the loop plan was changed after it was made')
            if record.get('verdict') != verdict or (loop['start_digest'], loop['final_digest']) != (base, text):
                reasons.append('the final record does not belong to this comparison')
        else:
            plan, final = result.get('registration'), row.get('final_claim') is True
            target = (plan['target_path'], candidate['lines']) if plan else None
            if plan is None or compared.get('registration') != plan['digest'] or compared.get('registration_blocked') != []:
                reasons.append('the comparison is not one its registration allows')
        if target is not None and target != (candidate['path'], candidate['lines']):
            reasons.append('the comparison revised another place than this candidate')
    if verdict != 'preferred':
        reasons.append(f'the verdict is {verdict}')
    if same.get('status') != 'matched':
        reasons.append(f'the arms are {same.get("status")}, not matched')
    if final is False:
        reasons.append('it carries no final claim on unseen held-out cases')
    return {'verdict': verdict, 'source': source, 'pins': pins, 'cost': cost, 'reasons': reasons,
            'comparability': same.get('status'), 'final_claim': final}


def _dependencies(candidate, repo, source, commit):
    """Named code the experiment depended on that reads differently at ``commit``."""
    changed = []
    for item in candidate.get('depends_on', []):
        values = []
        for at in (source, commit):
            text = _content(repo, at, item['path'])
            values.append(intake.ABSENT if text is None else intake.part_digest(text, item.get('symbol'), item['path']))
        if values[0] != values[1]:
            changed.append(item['path'] + (f'::{item["symbol"]}' if item.get('symbol') else ''))
    return changed


def _besides(repo, before, after, candidate, source, *folders):
    """Files that differ between two commits by more than the candidate's own change."""
    path = candidate['path']
    names = _git(repo, 'diff', '--name-only', '-z', before, after, '--', *folders).stdout.decode().split('\0')
    others = [name for name in names if name and name != path]
    if candidate['lines'] and path in names:
        left, right = _frame(candidate, source)
        old, new = (f'\0{_content(repo, at, path) or ""}\0' for at in (before, after))
        if old.replace(left + candidate['base_text'] + right, left + candidate['text'] + right) != new:
            others.append(path)
    return others


# -- installation ---------------------------------------------------------------------

def _loose_files(path):
    """Files that carry the change but that the running package digest does not cover."""
    if path.startswith('skills/'):
        return [PINS_FILE]
    return [] if shipped_file(Path(PACKAGE), Path(PACKAGE, os.path.relpath(path, PACKAGE))) else [path]


def _moment(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def read_installation(checkout, candidate, *, build, evidence_class, previous_revision=None):
    """What an installed checkout and its running process hold; reads files and Git only.

    ``build`` is the running process's ``build_identity()``, as every Work's turn record keeps it. It covers modules
    and web files only, so prompts, bundled skills and skill pins are read from the installed files.
    """
    check_candidate(candidate)
    root, files = Path(checkout), {}
    for name in _loose_files(candidate['path']):
        file = root / name
        files[name] = {'digest': 'sha256:' + hashlib.sha256(file.read_bytes()).hexdigest(),
                       'modified_at': file.stat().st_mtime} if file.is_file() else None
    return {'revision': resolve(root, 'HEAD'), 'package_digest': build.get('package_digest'),
            'started_at': build.get('identity_taken_at'), 'files': files, 'evidence_class': evidence_class,
            'previous_revision': previous_revision}


def _pin(repo, commit, folder):
    """``(row, pinned commit)`` of a reference skill at ``commit``; the commit is None when it cannot be checked."""
    from personal_agent.skills import GITHUB_TREE
    for row in json.loads(_content(repo, commit, PINS_FILE) or '[]'):
        match = GITHUB_TREE.match(row['address'])
        if match and match.group(4) == folder:
            try:
                pin = resolve(repo, match.group(3))
            except ValueError:
                return row, None
            return row, pin if row.get('digest') and _skill_digest(repo, pin, folder) == row['digest'] else None
    return None, None


def _pinned(repo, commit, candidate, source):
    """``(state, skill digest)`` of the reference skill the pins at ``commit`` name."""
    row, pin = _pin(repo, commit, _skill_folder(candidate['path']))
    if row is None:
        # A removed skill leaves no pin; a whole-file removal is the only change that means this.
        return ('candidate' if candidate['text'] == '' and candidate['lines'] is None else 'other'), None
    if pin is None:
        return 'other', None
    return _state(_content(repo, pin, candidate['path']), candidate, source), row['digest']


def _held(repo, commit, candidate, source):
    """``(state, skill digest)`` of what an installation at ``commit`` runs."""
    if candidate['path'].startswith('skills/'):
        return _pinned(repo, commit, candidate, source)
    state, folder = _state(_content(repo, commit, candidate['path']), candidate, source), _skill_folder(candidate['path'])
    return state, _skill_digest(repo, commit, folder) if folder and state == 'candidate' else None


def _installation(repo, receipt, candidate, source):
    """Whether one receipt shows the candidate running: ``{'ok', 'why', 'skill', 'commit'}``."""
    def answer(ok, why, commit=None, skill=None):
        return {'ok': ok, 'why': why, 'commit': commit, 'skill': skill, 'receipt': receipt}

    _need(receipt.get('evidence_class') in intake.EVIDENCE_CLASSES, 'An installation receipt needs its evidence class')
    try:
        commit = resolve(repo, receipt.get('revision'))
    except ValueError:
        return answer(False, 'the installed revision is unknown here')
    if not receipt.get('package_digest') or receipt['package_digest'] != _package(repo, commit):
        return answer(False, 'the running code is not the installed revision', commit)
    state, skill = _held(repo, commit, candidate, source)
    if state != 'candidate':
        what = 'the skill pin of the installed revision' if candidate['path'].startswith('skills/') else 'the installed revision'
        return answer(False, f'{what} does not hold the candidate', commit)
    for name in _loose_files(candidate['path']):
        seen, text = (receipt.get('files') or {}).get(name), _content(repo, commit, name)
        if (seen or {}).get('digest') != (text_digest(text) if text is not None else None) or \
                name not in (receipt.get('files') or {}):
            return answer(False, f'the installed copy of {name} is not the one of the installed revision', commit)
        if type(receipt.get('started_at')) not in (int, float) or seen and seen['modified_at'] > receipt['started_at']:
            return answer(False, f'{name} was changed after the running process started', commit)
    return answer(True, 'the running code and files are a revision that holds the candidate', commit, skill)


# -- use and observation --------------------------------------------------------------

def _shows(instructions, candidate, source):
    """Whether sent instructions hold the revised text where it belongs.

    A shortened or removed text could be missing for many reasons, so it is only shown by the lines around it: a Work
    that was never given this file shows nothing.
    """
    text = candidate['text']
    if candidate['lines'] and text.strip() in candidate['base_text']:
        left, right = (part.strip('\0') for part in _frame(candidate, source))
        text = left + text + right
    return bool(text.strip()) and text.strip() in instructions


def work_use(store, work_id, candidate, *, source, repo=REPO):
    """What one Work's own record shows about the change. One read-only look at the store, by Work id.

    ``source`` is the tested commit (``found['experiment']['source']``).

    The result holds digests and a yes or no, no text. ``work`` only tells two Works apart; keep it local.
    """
    from .blockers import connect, store_path
    check_candidate(candidate)
    use = candidate['use']
    with closing(connect(store_path(store))) as db:
        row = db.execute('SELECT record FROM turn_provenance WHERE job_id=?', (work_id,)).fetchone()
        # `skill_load` returns SKILL.md alone; another file of the skill is read by its own call.
        part = candidate['path'].removeprefix((_skill_folder(candidate['path']) or '') + '/')
        name = {'skill': 'skill_load' if part == 'SKILL.md' else 'skill_resource', 'event': use.get('tool')}.get(use['kind'])
        events = [tuple(event) for event in db.execute(
            "SELECT detail,created FROM tool_events WHERE job_id=? AND tool=? AND status='succeeded'", (work_id, name))] if name else []
    try:
        record = json.loads(row[0]) if row else {}
    except ValueError:
        record = {}
    record = record if isinstance(record, dict) else {}
    build = record.get('build') if isinstance(record.get('build'), dict) else {}
    found = {'work': text_digest(str(work_id)), 'package_digest': build.get('package_digest'),
             'started_at': build.get('identity_taken_at'), 'skills': [], 'shown': False}
    sent = [item for item in record.get('attempt_inputs') or [] if isinstance(item, dict) and item.get('input') == 'sent']
    if use['kind'] == 'skill':
        from personal_agent.line_pace import evidence
        loads = [evidence(detail) for detail, _ in events]
        found['skills'] = sorted({item['digest'] for item in loads
                                  if isinstance(item.get('digest'), str) and item.get('part') != 'header'
                                  and (part == 'SKILL.md' or item.get('path') == part)})
    elif use['kind'] == 'event':
        # A Work that a restart interrupted keeps the events of the old process; the build is the last one's.
        found['shown'] = type(found['started_at']) in (int, float) and any(
            created >= found['started_at'] for _, created in events)
    elif use['kind'] == 'tool':
        # What the CLI was served, or the exact list of a direct call. The host's own listing for a CLI is not that.
        offered = [item.get('offered' if item.get('route') == 'direct-api' else 'served') or {} for item in sent]
        found['shown'] = any({'name': use['tool'], 'digest': use['digest']} == tool
                             for tools in offered for tool in tools.get('tools') or [])
    else:
        text = record.get('instructions')
        found['shown'] = (isinstance(text, str) and _shows(
            text, candidate, _content(repo, resolve(repo, source), candidate['path']) or '')
                          and any(item.get('instructions_digest') == short_digest(text) for item in sent))
    return found


def _used(use, candidate, installs, skills):
    if candidate['use']['kind'] == 'skill':
        return bool(set(use['skills']) & skills)
    # A package digest does not cover prompts and pins, so those need the very process that was verified.
    exact = bool(_loose_files(candidate['path']))
    return use['shown'] is True and use['package_digest'] is not None and any(
        use['package_digest'] == item['receipt']['package_digest']
        and (not exact or use['started_at'] == item['receipt']['started_at']) for item in installs)


def _ran_on(use, candidate, installs):
    """The verified installations a Work may have run on; all of them when its process matches none."""
    return [item for item in installs if _used({**use, 'shown': True}, {**candidate, 'use': {'kind': 'event'}}, [item], ())
            ] or installs


def _observe(candidate, works, installs, skills, mixed):
    """The outcome of the Works that used the change, as counts and one label."""
    seen, rows = set(), []
    for work in works:
        _need(intake._keys(work, ('use', 'occasion', 'failed', 'guard_failed', 'other_cause'),
                           ('use', 'occasion', 'failed', 'guard_failed', 'other_cause'))
              and all(work[key] in (True, False, None) for key in ('occasion', 'failed', 'guard_failed', 'other_cause')),
              'A Work needs its use, occasion, failed, guard_failed and other_cause')
        if work['use']['work'] not in seen:
            seen.add(work['use']['work'])
            rows.append(work)
    used = [work for work in rows if _used(work['use'], candidate, installs, skills)]
    eligible = [work for work in used if work['occasion'] is True]
    failed = [work for work in eligible if work['failed'] is True]
    recurred = [work for work in failed if work['other_cause'] is False]
    guard = [work for work in used if work['guard_failed'] is True]
    clean = [work for work in eligible if work['failed'] is False and work['guard_failed'] is False
             and work['other_cause'] is False]
    counts = {'looked_at': len(rows), 'used': len(used), 'eligible': len(eligible), 'failed': len(failed),
              'recurred': len(recurred), 'guard_failed': len(guard), 'clean': len(clean)}
    if recurred:
        label, why = 'observed_recurrence', 'the original failure returned in a Work that used the change'
    elif guard:
        label, why = 'uncertain_attribution', 'a guard failed in a Work that used the change'
    elif not eligible:
        label = 'not_observed'
        why = ('no Work met the original situation while using the change' if used
               else 'no Work looked at used the change' if rows else 'no Work was looked at')
    elif len(clean) < len(eligible):
        label, why = 'uncertain_attribution', 'a Work failed for another cause, or its outcome or cause is not known'
    elif len(clean) < candidate['minimum']:
        label, why = 'uncertain_attribution', f'{len(clean)} of the {candidate["minimum"]} Works an improvement needs'
    elif mixed:
        label, why = 'uncertain_attribution', mixed
    else:
        label, why = 'observed_improvement', 'the original failure did not return and no guard failed'
    return {'label': label, 'why': why, 'counts': counts, 'stop': bool(recurred or guard)}


def _others(candidate, repo, source, before, after):
    """Files and skills that one installed revision changed beside the candidate."""
    others = [name for name in _besides(repo, before, after, candidate, source, 'src') if name != PINS_FILE]
    folder = _skill_folder(candidate['path']) if candidate['path'].startswith('skills/') else None
    pins = [{row['address'].rpartition('/tree/')[2].partition('/')[2]: row.get('digest')
             for row in json.loads(_content(repo, at, PINS_FILE) or '[]')} for at in (before, after)]
    others += [name for name in pins[0].keys() | pins[1].keys() if name != folder and pins[0].get(name) != pins[1].get(name)]
    if folder:
        (_, old), (row, new) = _pin(repo, before, folder), _pin(repo, after, folder)
        if row is not None:
            others += _besides(repo, old, new, candidate, source, folder)
    return others


def _mixed(candidate, repo, source, installs, stale, reviewed, used):
    """Why a good outcome cannot be put down to this change alone, or None."""
    if stale:
        return 'the conditions differ from the experiment: ' + '; '.join(stale)
    previous = next((item['receipt'].get('previous_revision') for item in installs), None)
    unknown = 'what else was installed with it is not known'
    if not installs or not previous:
        return unknown
    try:
        before = resolve(repo, previous)
    except ValueError:
        return unknown
    if _held(repo, before, candidate, source)[0] != 'base':
        return unknown + ': the revision before it did not hold the base text'
    # Every installation a counted Work ran on; a later one without the other change does not clear those Works.
    ran = {item['commit'] for work in used for item in _ran_on(work['use'], candidate, installs)}
    others = {name for after in ran for name in _others(candidate, repo, source, before, after)}
    if others and not intake._text(reviewed):
        return f'{len(others)} other changed files or skills were installed with it and nobody ruled them out'
    return None


# -- the stage ------------------------------------------------------------------------

def _next(candidate, labels, reasons, stale, pull_state, pull, pin_pending, observation, authority):
    """One next action, whether it may be taken now, and who gives what is missing."""
    def step(action, needs, resume, **extra):
        held = authority.get(needs)
        return {'action': action, 'status': 'ready' if held else 'handoff', 'authority': needs, 'held_by': held,
                'missing': None if held else needs, 'giver': None if held else AUTHORITIES[needs], 'resume': resume, **extra}

    def stop(why):
        return {'action': None, 'status': 'stopped', 'authority': None, 'held_by': None, 'missing': None, 'giver': None,
                'resume': why}

    if 'observed_recurrence' in labels or observation and observation['stop']:
        if 'merged' in labels:
            return step('roll_back', 'implement', 'stop further promotion, record the outcome, then use rollback()')
        if 'installed' in labels:
            return step('install', 'install', 'the integration branch no longer holds it: install that revision')
        return stop('it is rolled back: record the outcome')
    if observation and observation['label'] == 'observed_improvement':
        return stop('nothing to apply: record the outcome')
    if reasons or stale and 'installed' not in labels:
        return stop('do not apply it: ' + '; '.join([*reasons, *stale]))
    if 'installed' in labels:
        return step('observe', 'observe', 'read later Works that meet the original situation, then evaluate again')
    if 'merged' in labels:
        if pin_pending:
            return step('pin_skill', 'implement',
                        'merge a pull request that runs scripts/pin_skill_references.py on the merged commit')
        return step('install', 'install', 'check the installed revision first, then use the existing restart procedure '
                    'and read_installation()')
    if pull_state == 'open':
        if candidate['escalated'] is None:
            return {**stop('decide whether escalated review is triggered'), 'action': 'merge', 'status': 'handoff',
                    'missing': 'the escalated-review decision', 'giver': 'the author, by the Constitution\'s list'}
        if pull.get('checks') != 'passed':
            return {**stop(f'required checks are {pull.get("checks") or "unknown"}; read the pull request again'),
                    'action': 'merge', 'status': 'waiting'}
        if candidate['escalated']:
            return step('merge', 'merge', 'the owner merges after the Codex review of this exact head')
        return {**stop('merge under GOVERNANCE decision rights'), 'action': 'merge', 'status': 'ready', 'authority': 'merge',
                'held_by': 'required CI on this head'}
    if pull_state == 'closed':
        return stop('the pull request was closed without merging; read why before opening another')
    return step('open_pull_request', 'implement', 'look for an existing pull request, then open one with this evidence')


def _carried(labels, earlier):
    """The labels with what an earlier look at the same applied change already showed."""
    if not {'merged', 'installed'} & set(labels):
        return labels
    kept, outcome = (earlier or {}).get('labels', []), set(OUTCOMES) & set(labels)
    if 'observed_recurrence' in kept:
        outcome = {'observed_recurrence'}
    elif outcome <= {'not_observed'}:
        outcome = set(OUTCOMES) & set(kept) or outcome
    use = {'used'} & {*kept, *labels}
    return [name for name in intake.APPLICATION if name in {*set(labels) - set(OUTCOMES), *use, *outcome}]


def _ticks(entry, ref):
    """Whether the research tick filed this record, without labels, for the experiment ``ref`` names."""
    return bool(ref) and ref.startswith(TICK) and not entry.get('application') and \
        any(row['ref'] == ref for row in entry['evidence'])


def earlier_application(finding, candidate_digest, *, store=None, ref=None):
    """What intake records already say about this change since the last experiment: ``{'merged', 'labels'}``.

    With the candidate's ``ref``, an adoption the research tick filed for it counts too; that one holds no labels.
    """
    merged, labels = False, []
    for entry in intake.candidate_history(finding, store=store):
        if entry['disposition'] == 'experiment':
            merged, labels = False, []
        elif (entry.get('application') or {}).get('candidate') == candidate_digest:
            merged = merged or 'merged' in entry['application']['labels']
            labels = entry['application']['labels']
        elif entry['disposition'] in ('adopted', 'retire') and _ticks(entry, ref):
            merged, labels = True, ['merged']
    return {'merged': merged, 'labels': labels}


def evaluate(candidate, result, *, repo=REPO, revision='origin/main', pull=None, installations=(), works=(),
             current=None, others_reviewed=None, authority=None, earlier=None):
    """What the evidence shows for this candidate now. Reads Git; writes nothing and starts nothing else.

    ``revision`` is the fetched integration branch. ``pull`` is ``read_pull``'s answer. ``installations`` are
    receipts of ``read_installation``, oldest first; the last one is what is installed now. ``works`` are rows
    ``{'use': work_use(...), 'occasion', 'failed', 'guard_failed', 'other_cause'}``, each true, false or None for not
    known, one per Work family. ``current`` holds versions known now, by the name the comparison recorded them under
    (its pins, and ``worker``, ``model``, ``effort``). ``others_reviewed`` says why the other files installed with the
    change cannot explain the outcome. ``earlier`` is ``earlier_application``'s answer: a Work's record is not kept for
    ever, so what an earlier look established stays. ``authority`` maps a name in ``AUTHORITIES`` to where it was given.
    """
    check_candidate(candidate)
    authority = authority or {}
    _need(authority.keys() <= AUTHORITIES.keys() and all(map(intake._text, authority.values())),
          'authority maps ' + ', '.join(AUTHORITIES) + ' to where it was given')
    shown = _experiment(candidate, result, repo)
    main, reasons, stale = resolve(repo, revision), list(shown['reasons']), []
    state = pull_state = None
    try:
        source = resolve(repo, shown['source'])
        text = _content(repo, source, candidate['path']) or ''
        _need(_state(text, candidate, text) == 'base', 'The tested revision does not hold the base text')
        state = _state(_content(repo, main, candidate['path']), candidate, text)
    except ValueError as exc:
        source = text = None
        reasons.append(f'the tested revision cannot be read: {exc}')
    merged = state == 'candidate'
    checked = [_installation(repo, receipt, candidate, text) for receipt in installations] if source else []
    verified = [item for item in checked if item['ok']]
    installed = bool(checked) and checked[-1]['ok']
    if source:
        if state == 'base' and (pull or {}).get('state') == 'merged':
            stale.append('the pull request merged but the fetched branch does not hold the candidate: fetch it, or it was reverted')
        if not merged and (earlier or {}).get('merged'):
            stale.append('it was applied before and has left the integration branch')
        if state == 'other':
            stale.append('the text on the integration branch is no longer the tested base or the candidate')
        at = checked[-1]['commit'] if installed else main
        stale += [f'{name} changed since the experiment' for name in _dependencies(candidate, repo, source, at)]
    for name, value in (current or {}).items():
        _need(name != 'source', 'The tested commit is compared by content, not by name')
        if name not in shown['pins']:
            stale.append(f'{name} was not recorded by the experiment')
        elif value != shown['pins'][name]:
            stale.append(f'{name} changed since the experiment')
    if pull:
        pull_state = pull['state']
        if pull_state == 'open' and source and not merged:
            try:
                proposed = resolve(repo, pull['head'])
                head = _state(_content(repo, proposed, candidate['path']), candidate, text)
                stale += [f'{name} changed in the pull request' for name in _dependencies(candidate, repo, source, proposed)]
            except ValueError:
                head = None
            if head != 'candidate':
                stale.append('the pull request head is not available here' if head is None
                             else 'the pull request carries another text than the tested one')
    pin_pending = False
    skills = {item['skill'] for item in verified} - {None}
    if source and merged:
        if candidate['path'].startswith('skills/'):
            pin_pending = _pinned(repo, main, candidate, text)[0] != 'candidate'
        if candidate['use']['kind'] == 'skill':
            skills.add(_skill_digest(repo, main, _skill_folder(candidate['path'])))
    observation = _observe(candidate, works, verified, skills,
                           _mixed(candidate, repo, text, verified, stale, others_reviewed,
                                  [work for work in works if _used(work['use'], candidate, verified, skills)])) if installed or works else None
    accepted = not reasons
    labels = [name for name, holds in (
        ('experiment_accepted', accepted), ('integration_pending', accepted and not stale and not merged),
        ('merged', merged), ('installed', installed), ('used', observation and observation['counts']['used'] > 0),
        (observation['label'] if observation else None, observation)) if holds]
    labels = _carried(labels, earlier)
    why = {'merged': f'the integration branch holds the {state or "unknown"} text',
           'installed': checked[-1]['why'] if checked else 'no installation receipt',
           'observation': observation['why'] if observation else 'nothing is installed or looked at'}
    classes = {'experiment': candidate['evidence_class'], 'merged': 'local deterministic' if merged else None,
               'installed': checked[-1]['receipt']['evidence_class'] if checked else None}
    return {'schema': SCHEMA, 'candidate': candidate['id'], 'ref': candidate['ref'], 'path': candidate['path'],
            'lines': candidate['lines'], 'base_digest': text_digest(candidate['base_text']),
            'candidate_digest': text_digest(candidate['text']), 'removal': candidate['text'] == '',
            'experiment': {**{key: shown[key] for key in ('verdict', 'final_claim', 'comparability', 'reasons', 'source',
                                                          'pins', 'cost')}, 'schema': result['schema'],
                           'digest': content_digest(result['record'])},
            'labels': labels, 'stale': stale, 'why': why, 'evidence_class': classes, 'revision': main,
            'installed_revision': checked[-1]['commit'] if checked else None,
            'pull': {key: pull.get(key) for key in ('number', 'state', 'head', 'checks')} if pull else None,
            'observation': observation,
            'next': _next(candidate, labels, reasons, stale, pull_state, pull or {}, pin_pending, observation, authority)}


def markdown(found):
    """The evidence for an issue or pull request. It holds no Work id, text or account."""
    shown, step = found['experiment'], found['next']
    rows = [('Candidate', f'`{found["path"]}` {found["lines"] or ""} `{found["base_digest"]}` → `{found["candidate_digest"]}`'),
            ('Experiment', f'{shown["schema"]}: {shown["verdict"]}, {shown["comparability"]}, final claim '
             f'{str(shown["final_claim"]).lower()} ({found["evidence_class"]["experiment"]}); {found["ref"]}'),
            ('Cost', json.dumps(shown['cost'], sort_keys=True)),
            ('Established', ', '.join(found['labels']) or 'nothing'),
            ('Installed', f'{found["why"]["installed"]} ({found["evidence_class"]["installed"] or "not observed"})'),
            ('Observed', found['why']['observation'] + (
                ' ' + json.dumps(found['observation']['counts'], sort_keys=True) if found['observation'] else '')),
            ('Stale', '; '.join(found['stale']) or 'no'),
            ('Next', f'{step["action"] or "none"}: {step["status"]}. ' + (
                f'Missing: {step["missing"]}, from {step["giver"]}. ' if step['missing'] else '') + f'{step["resume"]}')]
    return '\n'.join(['| | |', '| --- | --- |', *(f'| {name} | {promotion._cell(value).replace("&#96;", "`")} |'
                                                  for name, value in rows)]) + '\n'


# -- the intake record ----------------------------------------------------------------

def record_application(decision, found, *, implementation=None, recheck=None, store=None, repo=REPO, now=None):
    """Store how far the candidate got as the outcome of its ``intake`` decision; returns the file.

    A resumed session that finds the same state recorded gets that file back and writes nothing. The same holds for a
    research tick's candidate: until it is merged its record is the tick's own, and a merge is filed once, by
    ``research_tick adopted`` or here, whichever comes first.
    """
    _need(found.get('schema') == SCHEMA, 'Expected an application-evidence/1')
    finding, latest = decision['finding'], intake.lookup(decision['finding'], store=store)
    earlier = earlier_application(finding, found['candidate_digest'], store=store, ref=found['ref'])
    labels = _carried(found['labels'], earlier)
    if 'merged' in labels:
        disposition = 'retire' if finding['kind'] == 'workaround' else 'adopted'
    elif earlier['merged']:
        disposition = 'rejected'    # it was on the integration branch and is not any more
    elif 'integration_pending' in labels:
        disposition = 'keep'        # wanted, not on the integration branch: nothing to research again
    else:
        disposition = 'rejected' if found['experiment']['verdict'] == 'rejected' else 'defer'
    if latest and _ticks(latest, found['ref']) and (
            latest['disposition'] == 'experiment' and 'merged' not in labels or
            latest['disposition'] == disposition and set(labels) <= {'experiment_accepted', 'merged'}):
        return intake._store(store) / latest['record']
    application = {'candidate': found['candidate_digest'], 'path': found['path'], 'labels': labels}
    note = (f'{", ".join(labels) or "nothing established"}; next: {found["next"]["action"] or "none"} '
            f'({found["next"]["resume"]})')
    evidence = [{'ref': found['ref'], 'class': found['evidence_class']['experiment']}]
    if 'merged' in labels:
        evidence.append({'ref': f'{found["path"]} at {found["revision"]}', 'class': 'local deterministic'})
    if found['evidence_class']['installed'] and 'installed' in labels:
        evidence.append({'ref': f'installed revision {found["installed_revision"]}', 'class': found['evidence_class']['installed']})
    if latest and (latest['disposition'], latest.get('application'), latest['note']) == (disposition, application, note):
        return intake._store(store) / latest['record']
    parts, kept = intake.outcome_parts(decision, disposition, application, latest, repo=repo)
    if recheck is None:
        names = [name for name, value in parts.items() if value != intake.ABSENT]
        if disposition in ('adopted', 'retire'):
            # The parts were read after the merge, so a named dependency differs only when someone changes it later.
            named = {f'file:{item["path"]}' + (f'::{item["symbol"]}' if item.get('symbol') else '')
                     for item in finding.get('depends_on', [])}
            names = [name for name in names if not name.startswith('file:') or name in named]
        recheck = {'on': names or list(parts), 'note': 'The failure in a Work that used the change, or a named version.'}
    if disposition in ('adopted', 'retire') and not kept:
        here = Path(repo, found['path'])
        there = _content(repo, found['revision'], found['path'])
        _need((here.read_bytes().decode('utf-8') if here.is_file() else None) == there,
              'Record an adoption from a checkout of the merged revision')
    outcome = {'disposition': disposition, 'reason': 'evaluated', 'note': note, 'evidence': evidence, 'recheck': recheck,
               'implementation': implementation or (latest or {}).get('implementation'), 'application': application}
    return intake.record_outcome(decision, outcome, store=store, repo=repo, now=now)


# -- effects --------------------------------------------------------------------------

def read_pull(branch, *, run=subprocess.run):
    """GitHub's current answer for this branch: ``{'number', 'state', 'head', 'checks'}``, or None without one."""
    fields = 'number,state,headRefOid,isCrossRepository,statusCheckRollup'
    reply = run(['gh', 'pr', 'list', '--head', branch, '--state', 'all', '--limit', '50', '--json', fields],
                capture_output=True, text=True, timeout=60)
    if reply.returncode:
        raise ValueError('GitHub did not answer; whether a pull request exists is unknown')
    rows = [row for row in json.loads(reply.stdout) if not row['isCrossRepository']]
    if not rows:
        return None
    row = min(rows, key=lambda item: (['OPEN', 'MERGED', 'CLOSED'].index(item['state']), -item['number']))
    # The required check starts only after the suites, so the others passing says nothing about it.
    runs = sorted((check for check in row.get('statusCheckRollup') or [] if check.get('name') == REQUIRED_CHECK),
                  key=lambda check: check.get('startedAt') or '')
    ended = (runs[-1].get('conclusion') or '').upper() if runs else ''
    checks = 'passed' if ended == 'SUCCESS' else 'failed' if ended else 'pending'
    return {'number': row['number'], 'state': row['state'].lower(), 'head': row['headRefOid'], 'checks': checks}


def once(name, *, observe, act, folder=None):
    """Run ``act`` only when its effect is not there, and say whether this call did it.

    ``observe`` reads the actual state: a JSON value when the effect exists, None when it certainly does not, and an
    exception when it cannot tell, which stops here. One process at a time; a receipt is written before and after, so
    an effect that was confirmed and is now gone was undone by someone and is not repeated.
    """
    _need(isinstance(name, str) and re.fullmatch(r'[a-z0-9][a-z0-9.-]{2,119}', name), 'An effect needs a plain name')
    folder = revise._outside_repo(folder if folder is not None else eval_home() / 'applications')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f'{name}.json'

    def write(status, state=None):
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, suffix='.tmp', delete=False) as staged:
            staged.write(json.dumps({'name': name, 'status': status, 'state': state, 'at': _moment(
                datetime.now(timezone.utc).timestamp())}, indent=2) + '\n')
            staged.flush()
            os.fsync(staged.fileno())
        os.replace(staged.name, path)

    with (folder / f'{name}.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        receipt = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        state = observe()
        if state is not None:
            if receipt is None or receipt['status'] != 'confirmed':
                write('confirmed', state)
            return {'acted': False, 'state': state}
        _need(receipt is None or receipt['status'] != 'confirmed',
              'This effect was confirmed before and is gone now: someone undid it, so it is not repeated')
        write('started')
        act()
        state = observe()
        _need(state is not None, 'The effect could not be confirmed; look at its actual state before trying again')
        write('confirmed', state)
        return {'acted': True, 'state': state}


# -- rollback -------------------------------------------------------------------------

#: A reverted line like these changes what stored state means, so old code may not read what new code wrote.
_STORED = re.compile(r'\b(?:CREATE|ALTER|DROP)\s+(?:UNIQUE\s+|VIRTUAL\s+|TEMP\s+)?(?:TABLE|INDEX|TRIGGER|VIEW)\b|\bPRAGMA\s+\w|'
                     r'schema_version|SETTINGS_KEY|\.(?:set_)?config\(', re.I)
_CONFIG = re.compile(r'(?:^|/)schemas/|(?:^|/)(?:pyproject\.toml|uv\.lock|package(?:-lock)?\.json)$')


def rollback(candidate, commit, *, source, repo=REPO, revision='origin/main', effects=(), authority=None):
    """Whether reverting the candidate's merge is possible and compatible, and what it leaves alone. Executes nothing.

    ``source`` is the tested commit (``found['experiment']['source']``). ``effects`` names the external effects of Works that used the change, such as ``{'kind': 'message', 'count': 2}``.
    """
    check_candidate(candidate)
    merge, main, authority = resolve(repo, commit), resolve(repo, revision), authority or {}
    parents = _git(repo, 'rev-list', '--parents', '-n', '1', merge).stdout.decode().split()[1:]
    problems = []
    if len(parents) != 1:
        problems.append('the commit is not a single squash commit')
    elif _git(repo, 'merge-base', '--is-ancestor', merge, main, codes=(0, 1)).returncode:
        problems.append('the commit is not on the integration branch')
    else:
        parent = parents[0]
        text = _content(repo, resolve(repo, source), candidate['path']) or ''
        if _state(_content(repo, parent, candidate['path']), candidate, text) != 'base' or \
                _state(_content(repo, merge, candidate['path']), candidate, text) != 'candidate':
            problems.append('the commit did not make this change')
        if _state(_content(repo, main, candidate['path']), candidate, text) != 'candidate':
            problems.append('the integration branch no longer holds the candidate')
        names = _git(repo, 'diff', '--name-only', '-z', parent, merge).stdout.decode().split('\0')
        problems += [f'{name} holds a schema or dependency configuration' for name in names if _CONFIG.search(name)]
        lines = _git(repo, 'diff', '-U0', '--no-color', '--no-ext-diff', parent, merge, '--', 'src').stdout.decode(
            errors='replace').splitlines()
        if any(line[:1] in '+-' and line[:3] not in ('+++', '---') and _STORED.search(line) for line in lines):
            problems.append('the commit changed how stored state or settings are kept')
        if not problems:
            merged = _git(repo, 'merge-tree', '--write-tree', f'--merge-base={merge}', main, parent, codes=(0, 1))
            tree = merged.stdout.decode().split('\n', 1)[0]
            if merged.returncode or _state(_content(repo, tree, candidate['path']), candidate, text) != 'base':
                problems.append('the revert does not apply cleanly')
    steps = [f'git revert --no-edit {merge}', 'merge it under the same review rule',
             *(['pin the restored skill with scripts/pin_skill_references.py, or the old pin keeps loading the change']
               if candidate['path'].startswith('skills/') else []),
             'install it with the permission for that step', 'check the running revision with read_installation()']
    held = authority.get('implement')
    status = 'not_compatible' if problems else 'ready' if held else 'handoff'
    return {'schema': 'rollback-plan/1', 'candidate': candidate['id'], 'commit': merge, 'status': status, 'problems': problems,
            'steps': [] if problems else steps,
            'missing': 'implement' if status == 'handoff' else None,
            'giver': AUTHORITIES['implement'] if status == 'handoff' else None,
            'resume': 'fix it forward with a reviewed change' if problems else steps[0],
            'keeps': 'owner state, artifacts and evidence stay as they are',
            'not_undone': [{'kind': item['kind'], 'count': item.get('count'),
                            'state': 'not undone; reconcile it through its own path'} for item in effects]}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='agentos_eval.application', description='Application evidence (#2093); no effect')
    parser.add_argument('candidate', type=Path, help='for a handoff only use, minimum, escalated, label and depends_on')
    parser.add_argument('result', type=Path,
                        help='comparison.json, a loop\'s final/final.json, a promotion record or a tick\'s handoff.json')
    parser.add_argument('--registration', type=Path, help='the registration of an arm-compare/1 comparison')
    parser.add_argument('--evidence', type=Path, help='JSON with evaluate()\'s other arguments; keep it local')
    parser.add_argument('--revision', default='origin/main', help='fetch it first')
    parser.add_argument('--json', action='store_true', help='the whole result instead of the public table')
    args = parser.parse_args(argv)
    try:
        extra = revise._read_json(args.evidence) if args.evidence else {}
        candidate, handed = revise._read_json(args.candidate), revise._read_json(args.result)
        if isinstance(handed, dict) and handed.get('schema') == HANDOFF:
            candidate, result = read_handoff(args.result, **candidate)
        else:
            result = load_result(args.result, registration=args.registration)
        found = evaluate(candidate, result, revision=args.revision, **extra)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2, ensure_ascii=False) if args.json else markdown(found), end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
