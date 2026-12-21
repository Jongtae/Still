"""Research intake: reuse an earlier decision about a finding, or name the smallest existing path for it (#2090).

Model-free development tooling. It starts nothing, installs nothing and decides no authority: whether a step may
run is ``scripts/dev/research_delegation.py`` or a direct owner request. What counts as the same attempt is defined
in docs/goal-execution-contract.en.md, *Proposed: bounded research delegation*, *Trying again*.

Interface (used by the resumable tick, #2092)::

    decision = evaluate(finding)            # reads only; never writes, never calls a model
    record_outcome(decision, outcome)       # appends one JSON file and returns its path
    lookup(finding)                         # newest record for the same cause and source, or None

``decision['action']`` is one of

- ``consider``: never decided; take ``decision['route']``;
- ``resume``: an experiment was selected and has no outcome yet. ``parts`` are the ones it was selected with;
- ``reopen``: a condition the last record named has changed; ``decision['changed']`` says which, from and to;
- ``no_op``: the last decision stands. ``route`` is ``None``: open no issue and run no experiment or model.

A finding (``tests/fixtures/research_intake.json`` holds synthetic ones)::

    {"kind": "failure" | "implementation" | "workaround",
     "cause": {"id": "stable-slug", "text": "one sentence"},
     "failure": {"state": <FAILURE_STATES>, "checks": {<boundary>: "ok" | "failed" | "unknown"}},   # kind failure
     "source": {<SOURCE_KEYS>},                        # required for kind implementation
     "target": {"path": "src/...", "lines": [1, 9]},   # the misleading text, when the text boundary failed
     "case": "bundled" | "world" | "owner_replay",     # what is needed to reproduce it
     "depends_on": [{"path": "src/x.py", "symbol": "Class.method"}],
     "versions": {"worker": "...", "evaluator": "..."},
     "external_text": "..."}                           # retained as data, never read for a decision

The cause id and source URL say which candidate it is, so keep the id when the wording changes (``latest_records``
lists the known ones). The parts that can change are ``failure`` (its state), ``boundary`` (the first failed one),
``source`` (its revision), ``version:<name>`` and ``file:<path>[::<symbol>]``. No part is the repository revision, so
an unrelated commit changes nothing; name a ``symbol`` to depend on one definition of a large module. Not knowing a
part, or not reproducing a failure, is never a change. ``recurred`` means the failure was seen again while the
adopted change was in use; before any adoption it reads as ``failing``. When no adopted change that is still
applied shows a Work that used it, ``recurred`` is listed in ``unobserved`` and changes nothing: establish the use first
(``application.evaluate``, #2093). An ``application`` that holds ``observed_recurrence`` reopens the finding by itself.
While an accepted change waits for its merge, a change of its own file is ``unobserved`` too: evaluate it again.

An outcome::

    {"disposition": <DISPOSITIONS>, "reason": <REASONS>, "implementation": <IMPLEMENTATIONS> or None,
     "note": "why", "evidence": [{"ref": "...", "class": <EVIDENCE_CLASSES>}],
     "recheck": {"on": [<part names>], "note": "what change would matter"},
     "application": {"candidate": "sha256:...", "path": "...", "labels": [<APPLICATION>]}}   # optional, by application.py

``disposition`` is what happens to the research candidate; ``implementation`` is the C15 decision. Neither implies
the other. ``application`` says how far an accepted change got, so a later session can tell a change that was never
installed, one no Work used and one that did not help apart. Evaluate from a checkout without the candidate's edits. An experiment's outcome is stored with the parts
it was selected with, so its own edits are not a changed condition. When it is to run under changed ones, record
``experiment`` again before running: only the caller knows which conditions a run had. After a merge
record ``adopted`` or ``retire`` from a checkout that holds the change: its files are read again.

Records live under ``$AGENTOS_EVAL_HOME/intake/``, outside the repository. Text experiments stay in ``revise``'s
experience records; ``decision['experiments']`` shows those run on exactly this text.
"""
import argparse
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from tempfile import NamedTemporaryFile

from . import revise
from .arm_compare import text_digest
from .paths import REPO, eval_home

DECISION = 'research-decision/1'
RECORD = 'research-disposition/1'
KINDS = ('failure', 'implementation', 'workaround')
#: In the order they are ruled out: the first one that is not ``ok`` decides the path.
BOUNDARIES = ('evaluator', 'installation', 'tool', 'state', 'order', 'routing', 'text')
FAILURE_STATES = ('failing', 'recurred', 'not_reproduced')
CASES = ('bundled', 'world', 'owner_replay')
SOURCE_KEYS = ('url', 'revision', 'published_at', 'retrieved_at', 'artifact', 'licence', 'maintenance',
               'local_fit', 'data_destination')
_SOURCE_REQUIRED = ('url', 'revision', 'retrieved_at', 'artifact')
#: C7: a moving name identifies nothing.
_MOVING = {'latest', 'main', 'master', 'head', 'stable', 'nightly'}
DISPOSITIONS = ('keep', 'defer', 'retire', 'experiment', 'adopted', 'rejected')
REASONS = ('selected', 'evaluated', 'already_adopted', 'irrelevant', 'unsupported', 'no_new_evidence', 'obsolete')
#: The C15 words, as scripts/verify_reuse_review.py reads them.
IMPLEMENTATIONS = ('Adopt', 'Adapt', 'Build', 'N/A')
#: C6, docs/development-constitution.en.md.
EVIDENCE_CLASSES = ('design', 'static/schema', 'mock/fixture', 'local deterministic', 'connection check',
                    'sandbox world', 'local operating observation', 'live external observation')
#: Existing paths and where each is described.
ROUTES = {
    'worktree_tests': 'docs/development-governance.en.md#verification-depth',
    'revise': '.agents/skills/prompt-text-revision/SKILL.md',
    'integration_spike': 'docs/development-constitution.en.md#c15-reuse-first-adopt--adapt--build',
    'removal_comparison': 'docs/development-governance.en.md#verification-depth',
    'observe': '.agents/skills/research-intake/SKILL.md',
    'evaluator_change': 'evals/README.md',
    'live_twin': 'evals/live_twin/README.md',
}
#: How far an accepted change got (#2093): evidence labels, not Work states. ``application.py`` establishes each one.
APPLICATION = ('experiment_accepted', 'integration_pending', 'merged', 'installed', 'used', 'observed_improvement',
               'observed_recurrence', 'not_observed', 'uncertain_attribution')
ABSENT = 'absent'
_FINDING_KEYS = {'kind', 'cause', 'failure', 'source', 'target', 'case', 'depends_on', 'versions', 'external_text'}
_OUTCOME_KEYS = {'disposition', 'reason', 'implementation', 'note', 'evidence', 'recheck'}


def _need(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _exact(value):
    return _text(value) and re.split(r'[/@:\s]', value.strip().casefold())[-1] not in _MOVING


def _plain(path):
    """One spelling per file, so a part keeps its name."""
    return str(PurePosixPath(path)) == path and not path.startswith('/') and '..' not in path.split('/')


def _keys(value, allowed, required=()):
    return isinstance(value, dict) and set(required) <= value.keys() <= set(allowed)


def check_finding(finding):
    """Raise ``ValueError`` for a finding that does not have exactly the documented form."""
    _need(_keys(finding, _FINDING_KEYS, ('kind', 'cause')), 'Finding has missing or unknown fields')
    kind, cause = finding['kind'], finding['cause']
    _need(kind in KINDS, 'Unknown finding kind')
    _need(_keys(cause, ('id', 'text'), ('id', 'text')) and _text(cause['text']) and isinstance(cause['id'], str)
          and re.fullmatch(r'[a-z0-9][a-z0-9-]{2,79}', cause['id']), 'Cause needs a slug id and a text')
    failure, source, target = finding.get('failure'), finding.get('source'), finding.get('target')
    if kind == 'failure':
        _need(_keys(failure, ('state', 'checks'), ('state', 'checks')) and failure['state'] in FAILURE_STATES
              and _keys(failure['checks'], BOUNDARIES)
              and all(value in ('ok', 'failed', 'unknown') for value in failure['checks'].values()),
              'A failure needs a state and boundary checks')
    else:
        _need(failure is None and target is None, 'Only a failure has a failure state or a text target')
    if source is not None:
        _need(_keys(source, SOURCE_KEYS, _SOURCE_REQUIRED) and all(_text(source[key]) for key in _SOURCE_REQUIRED)
              and source['artifact'] in ('runnable', 'descriptive')
              and _exact(source['revision']),
              'Source needs a URL, an exact revision or digest, a retrieval date and an artifact kind')
    _need(source is not None or kind != 'implementation', 'A public implementation needs its source')
    _need(finding.get('case', 'bundled') in CASES, 'Unknown reproduction case')
    if target is not None:
        _need(_keys(target, ('path', 'lines'), ('path',)) and _text(target['path']) and _plain(target['path'])
              and (target.get('lines') is None or isinstance(target['lines'], list) and len(target['lines']) == 2),
              'Target needs a plain repository path and optional [first, last] lines')
    _need(kind != 'failure' or first_failed(failure['checks']) != 'text' or target is not None,
          'A text failure names its target')
    depends = finding.get('depends_on', [])
    _need(isinstance(depends, list) and all(_keys(item, ('path', 'symbol'), ('path',)) and all(
        map(_text, item.values())) and _plain(item['path']) for item in depends),
          'depends_on lists plain repository paths with an optional symbol')
    _need(depends or kind != 'workaround', 'A workaround names the code or text it would remove')
    versions = finding.get('versions', {})
    _need(isinstance(versions, dict) and all(_text(name) and _exact(value) for name, value in versions.items()),
          'versions maps names to exact versions')
    _need(finding.get('external_text') is None or isinstance(finding['external_text'], str),
          'external_text is plain text')


def _definitions(node, names):
    """Definitions or assignments at a dotted name, also inside a module-level ``if`` or ``try``."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if child.name == names[0]:
                yield from _definitions(child, names[1:]) if names[1:] else (child,)
        elif isinstance(child, (ast.Assign, ast.AnnAssign)):
            targets = child.targets if isinstance(child, ast.Assign) else [child.target]
            if not names[1:] and any(isinstance(item, ast.Name) and item.id == names[0] for item in targets):
                yield child
        elif isinstance(child, (ast.If, ast.Try, ast.ExceptHandler, ast.With)):
            yield from _definitions(child, names)


def _digest(path, symbol, repo):
    root = Path(repo).resolve()
    full = (root / path).resolve()
    _need(full.is_relative_to(root) and not full.is_dir(), f'Not a file inside the repository: {path}')
    if not full.is_file():
        return ABSENT
    return part_digest(full.read_bytes().decode('utf-8'), symbol, path)


def part_digest(text, symbol, path):
    """The digest of a file's text, or of one definition in it."""
    if symbol is None:
        return text_digest(text)
    rows = text.splitlines(keepends=True)
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        raise ValueError(f'A symbol needs a Python file that parses: {path}') from exc
    found = [''.join(rows[min([node.lineno, *(item.lineno for item in getattr(node, 'decorator_list', ()))]) - 1:
                          node.end_lineno]) for node in _definitions(tree, symbol.split('.'))]
    return text_digest('\0'.join(found)) if found else ABSENT


def _items(finding):
    items = [(item['path'], item.get('symbol')) for item in finding.get('depends_on', [])]
    target = finding.get('target')
    if target and all(path != target['path'] for path, _ in items):
        items.append((target['path'], None))
    return items


def _carry(finding, earlier):
    """The finding with the files the earlier record depended on, so a shorter finding does not lose them."""
    missing = [item for item in _items(earlier) if item not in _items(finding)]
    if not missing:
        return finding
    return dict(finding, depends_on=[*finding.get('depends_on', []), *(
        {'path': path, 'symbol': symbol} if symbol else {'path': path} for path, symbol in missing)])


def _files(finding, repo):
    return {f'file:{path}' + (f'::{symbol}' if symbol else ''): _digest(path, symbol, repo)
            for path, symbol in _items(finding)}


def first_failed(checks):
    """The first boundary that is not ``ok``; ``unknown`` when that one was not established as failed."""
    for name in BOUNDARIES:
        if checks.get(name) != 'ok':
            return name if checks.get(name) == 'failed' else 'unknown'
    return 'unknown'


def snapshot(finding, *, repo=REPO):
    """The parts of a finding that can change, as ``{name: value}``."""
    parts = {}
    if finding['kind'] == 'failure':
        failure = finding['failure']
        parts['failure'], parts['boundary'] = failure['state'], first_failed(failure['checks'])
    if finding.get('source'):
        parts['source'] = finding['source']['revision']
    parts.update((f'version:{name}', value) for name, value in finding.get('versions', {}).items())
    parts.update(_files(finding, repo))
    return parts


def _key(finding):
    source = finding.get('source')
    return finding['cause']['id'], source['url'].strip().rstrip('/') if source else None


def fingerprint(finding, parts):
    return text_digest(json.dumps([_key(finding), parts], sort_keys=True, ensure_ascii=False))


def route(finding, *, repo=REPO):
    """``{'path', 'why', 'where'}``: the existing experiment path for the first failed boundary."""
    name, why = _route(finding, repo)
    return {'path': name, 'why': why, 'where': ROUTES[name]}


def _route(finding, repo):
    if finding['kind'] == 'workaround':
        return 'removal_comparison', 'Compare the default behavior without it before adding anything'
    if finding['kind'] == 'implementation':
        if finding['source']['artifact'] != 'runnable':
            return 'observe', 'The source only describes a result; find a runnable artifact first'
        return 'integration_spike', 'A runnable public implementation is tried at its smallest seam'
    if finding['failure']['state'] == 'not_reproduced':
        return 'observe', 'The failure has not been reproduced'
    boundary = first_failed(finding['failure']['checks'])
    if boundary == 'unknown':
        return 'observe', 'The first failed boundary is not established'
    if boundary == 'evaluator':
        return 'evaluator_change', 'The evaluation is wrong; fix it as its own reviewed change, never with a candidate'
    if boundary != 'text':
        return 'worktree_tests', f'The {boundary} boundary failed before any text could matter'
    target = finding['target']
    try:
        revise.load_target(target['path'], target.get('lines'), repo=repo)
    except ValueError as exc:
        path = (Path(repo).resolve() / target['path']).resolve()
        rules = (Path(repo).resolve() / revise.ADOPTION_RULE, Path(repo).resolve() / 'evals')
        name = 'evaluator_change' if any(path.is_relative_to(rule) for rule in rules) else 'worktree_tests'
        return name, f'revise cannot take this target: {exc}'
    if reason := revise.not_text(target['path']):
        return 'worktree_tests', f'revise cannot take this target: {reason}'
    case = finding.get('case', 'bundled')
    if case == 'world':
        return 'worktree_tests', 'revise refuses world sweeps; compare branches with `sweep --world`'
    if case == 'owner_replay':
        return 'live_twin', 'revise runs bundled scenarios only; owner replay stays in the private twin'
    return 'revise', 'Capability and facts were present and the text misled'


def _name(finding, sequence):
    return f"{finding['cause']['id']}-{text_digest(json.dumps(_key(finding)))[7:15]}-{sequence:04d}.json"


def _store(store):
    return revise._outside_repo(store if store is not None else eval_home() / 'intake')


def read_records(store=None):
    """Every record, oldest first for each candidate. A damaged one raises.

    Skipping it could retry something already rejected.
    """
    records = []
    for path in _store(store).glob('*.json'):
        try:
            entry = json.loads(path.read_text(encoding='utf-8'))
            _need(entry['schema'] == RECORD, 'schema')
            check_finding(entry['finding'])
            _check_outcome(entry, entry['parts'])
            _need(datetime.fromisoformat(entry['recorded_at']).tzinfo is not None, 'time')
            _need(type(entry['sequence']) is int
                  and path.name == _name(entry['finding'], entry['sequence']), 'name')
            _need(entry['fingerprint'] == fingerprint(entry['finding'], entry['parts']), 'fingerprint')
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise ValueError(f'Unreadable intake record: {path}') from exc
        records.append(dict(entry, record=path.name))
    return sorted(records, key=lambda entry: entry['sequence'])


def latest_records(store=None):
    """The newest record of each candidate, for finding an existing cause id and its recheck condition."""
    return list({_key(entry['finding']): entry for entry in read_records(store)}.values())


def lookup(finding, *, store=None):
    """The newest record for the same cause and source, or ``None``."""
    check_finding(finding)
    return next((entry for entry in latest_records(store) if _key(entry['finding']) == _key(finding)), None)


def candidate_history(finding, *, store=None):
    """Every record for the same cause and source, oldest first."""
    check_finding(finding)
    return [entry for entry in read_records(store) if _key(entry['finding']) == _key(finding)]


def _in_use(entries):
    """Whether an adopted change that is still applied may have been in use: None when nothing is adopted."""
    applied = {}
    for entry in entries:
        application = entry.get('application')
        if application:
            applied.pop(None, None)     # the same adoption, now with how far it got
            applied[application['candidate']] = entry
        elif entry['disposition'] in ('adopted', 'retire'):
            applied[None] = entry
    adopted = [entry for entry in applied.values() if entry['disposition'] in ('adopted', 'retire')]
    return any('used' in entry['application']['labels'] if entry.get('application') else True
               for entry in adopted) if adopted else None


def _summary(entry):
    return {**{key: entry[key] for key in ('record', 'recorded_at', 'disposition', 'reason', 'implementation', 'note',
                                           'evidence', 'recheck')}, 'application': entry.get('application')}


def _experiments(finding, repo, folder):
    """Recorded ``revise`` experiments on exactly this text."""
    text = finding['target']
    digest = revise.load_target(text['path'], text.get('lines'), repo=repo)['digest']
    entries = revise.read_experience(folder if folder is not None else eval_home() / 'experience', text['path'],
                                      limit=10 ** 6)
    return [{'recorded_at': entry['recorded_at'], 'cause': entry['cause']['text'],
             'candidates': [{key: item[key] for key in ('candidate_digest', 'summary', 'verdict')}
                            for item in entry['candidates']]}
            for entry in entries if entry.get('base_digest') == digest]


def _differs(name, parts, now):
    """Whether a recorded part is known to differ now; unknown is ``None``, never a change."""
    if name not in now or now[name] != parts.get(name) and (
            (name, now[name]) in (('boundary', 'unknown'), ('failure', 'not_reproduced'))
            or (name, parts.get(name), now[name]) == ('failure', 'recurred', 'failing')):
        return None
    return now[name] != parts.get(name)


def evaluate(finding, *, store=None, repo=REPO, experience=None):
    """Decide whether this finding needs work now. See the module docstring for the result."""
    check_finding(finding)
    records = read_records(store)
    history = [entry for entry in records if _key(entry['finding']) == _key(finding)]
    prior = latest = history[-1] if history else None
    if latest:
        finding = _carry(finding, latest['finding'])
    parts = snapshot(finding, repo=repo)
    changed, unobserved, action = [], [], 'consider'
    application = (latest or {}).get('application') or {}
    if parts.get('failure') == 'recurred' and not _in_use(history):
        parts['failure'] = 'failing'        # no change is known to have been in use, so none can have failed
        if any(entry['disposition'] in ('adopted', 'retire') for entry in history):
            unobserved.append('failure')
    if (latest and latest['disposition'] in ('adopted', 'retire') and parts.get('failure') != 'not_reproduced'
            and 'observed_recurrence' in application.get('labels', ())):
        changed.append({'part': 'application', 'from': latest['disposition'], 'to': 'observed_recurrence'})
        if 'failure' in parts:
            parts['failure'] = 'recurred'       # whichever word was used, so the next decision covers both
    if latest:
        for name in latest['recheck']['on']:
            differs = _differs(name, latest['parts'], parts)
            if differs and latest['disposition'] == 'keep' and name.split('::')[0] == f"file:{application.get('path')}":
                differs = None      # probably its own merge; ``application.evaluate`` tells
            if differs is None:
                unobserved += [name] * (name not in unobserved)
            elif differs:
                changed.append({'part': name, 'from': latest['parts'][name], 'to': parts[name]})
        action = 'reopen' if changed else 'resume' if latest['disposition'] == 'experiment' else 'no_op'
        if changed and latest['disposition'] not in ('adopted', 'retire'):
            # Going back to conditions that were already turned down is not new evidence.
            same = [entry for entry in history if entry['disposition'] in ('keep', 'defer', 'rejected')
                    and all(entry['parts'].get(row['part']) == row['to'] for row in changed)
                    and not any(_differs(name, entry['parts'], parts)
                                for name in {*entry['recheck']['on'], *latest['recheck']['on']})]
            if same:
                prior, changed, action = same[-1], [], 'no_op'
        if action == 'resume':
            parts = latest['parts']
    chosen = None if action == 'no_op' else route(finding, repo=repo)
    cause, url = _key(finding)
    related = [dict(_summary(entry), cause=entry['finding']['cause'], source=_key(entry['finding'])[1])
               for entry in {_key(entry['finding']): entry for entry in records}.values()
               if _key(entry['finding']) != (cause, url)
               and (_key(entry['finding'])[0] == cause or url and _key(entry['finding'])[1] == url)]
    return {'schema': DECISION, 'action': action, 'finding': finding, 'parts': parts, 'route': chosen,
            'changed': changed, 'unobserved': unobserved,
            'absent': [name for name, value in parts.items() if value == ABSENT],
            'prior': _summary(prior) if prior else None, 'latest': latest['record'] if latest else None,
            'related': related,
            'experiments': _experiments(finding, repo, experience) if chosen and chosen['path'] == 'revise' else []}


def _check_application(value):
    _need(value is None or _keys(value, ('candidate', 'path', 'labels'), ('candidate', 'path', 'labels'))
          and _text(value['path']) and _plain(value['path'])
          and isinstance(value['candidate'], str) and re.fullmatch(r'sha256:[0-9a-f]{64}', value['candidate'])
          and isinstance(value['labels'], list) and len(set(value['labels'])) == len(value['labels'])
          and set(value['labels']) <= set(APPLICATION), 'application needs the candidate digest, its path and known labels')


def _check_outcome(outcome, parts):
    _check_application(outcome.get('application'))
    _need(outcome['disposition'] in DISPOSITIONS, 'Unknown disposition')
    _need(outcome['reason'] in REASONS, 'Unknown reason')
    implementation = outcome['implementation']
    _need(implementation in IMPLEMENTATIONS
          or implementation is None and outcome['disposition'] not in ('experiment', 'adopted'),
          'An experiment or adoption states its C15 decision')
    _need(_text(outcome['note']), 'Say why in note')
    evidence, recheck = outcome['evidence'], outcome['recheck']
    _need(isinstance(evidence, list) and evidence and all(
        _keys(item, ('ref', 'class'), ('ref', 'class')) and _text(item['ref'])
        and item['class'] in EVIDENCE_CLASSES for item in evidence), 'Evidence needs a reference and its C6 class')
    _need(_keys(recheck, ('on', 'note'), ('on', 'note')) and _text(recheck['note'])
          and isinstance(recheck['on'], list) and recheck['on'] and all(
              isinstance(name, str) and name in parts for name in recheck['on']),
          'recheck names at least one recorded part and what change would matter')
    _need(outcome['disposition'] in ('adopted', 'retire') or all(parts[name] != ABSENT for name in recheck['on']),
          'recheck names a file or symbol that does not exist')


def outcome_parts(decision, disposition, application, latest, *, repo=REPO):
    """``(parts, kept)``: the parts an outcome is stored with, and whether they are an earlier adoption's."""
    adoption, before = disposition in ('adopted', 'retire'), (latest or {}).get('application')
    same = latest and application and (before is None or before['candidate'] == application['candidate'])
    if adoption and same and disposition == latest['disposition']:
        # News about how far the same change got; what it was adopted against stays, so no later edit is absorbed.
        return latest['parts'], True
    if adoption:
        parts = snapshot(decision['finding'], repo=repo)
        if 'failure' in parts:
            parts['failure'] = 'failing'        # what was adopted against; the next recurrence is news again
        return parts, False
    if latest and latest['disposition'] == 'experiment' and disposition != 'experiment' or (
            disposition == 'defer' and same and before):    # what made the evidence stale is news to the next look
        return latest['parts'], False
    return decision['parts'], False


def record_outcome(decision, outcome, *, store=None, repo=REPO, now=None):
    """Append one disposition for an evaluated finding and return the file.

    Refuses to select an experiment a standing decision rules out, and a decision made before another session's
    record for the same candidate.
    """
    _need(isinstance(decision, dict) and decision.get('schema') == DECISION, 'Expected a research-decision/1')
    finding = decision['finding']
    check_finding(finding)
    _need(_keys(outcome, _OUTCOME_KEYS | {'application'}, _OUTCOME_KEYS), 'Outcome has missing or unknown fields')
    _need(decision['action'] != 'no_op' or outcome['disposition'] != 'experiment',
          'The earlier decision stands: no relevant condition changed')
    latest = lookup(finding, store=store)
    _need((latest['record'] if latest else None) == decision['latest'],
          'Another record was added since this decision: evaluate again')
    parts, _ = outcome_parts(decision, outcome['disposition'], outcome.get('application'), latest, repo=repo)
    _check_outcome(outcome, parts)
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sequence = latest['sequence'] + 1 if latest else 1
    entry = dict(outcome, schema=RECORD, sequence=sequence, recorded_at=moment.isoformat(), finding=finding,
                 parts=parts, fingerprint=fingerprint(finding, parts), route=decision['route'],
                 changed=decision['changed'], prior=decision['latest'])
    folder = _store(store)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / _name(finding, sequence)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, suffix='.tmp') as staged:
        staged.write(json.dumps(entry, indent=2, ensure_ascii=False) + '\n')
        staged.flush()
        try:
            os.link(staged.name, path)      # whole or not at all, and only for the first of two sessions
        except FileExistsError:
            raise ValueError('Another record was added since this decision: evaluate again') from None
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(prog='agentos_eval.intake', description='Research intake (#2090); no model call')
    parser.add_argument('--store', type=Path, help='default $AGENTOS_EVAL_HOME/intake')
    actions = parser.add_subparsers(dest='action', required=True)
    check = actions.add_parser('check', help='decide one finding; exit 3 when nothing needs doing')
    check.add_argument('finding', type=Path)
    check.add_argument('--out', type=Path, help='write the decision for `record`')
    record = actions.add_parser('record', help='append the outcome of a decision')
    record.add_argument('decision', type=Path)
    record.add_argument('outcome', type=Path)
    actions.add_parser('list', help='newest record of every candidate')
    args = parser.parse_args(argv)
    try:
        if args.action == 'record':
            print(record_outcome(revise._read_json(args.decision), revise._read_json(args.outcome), store=args.store))
        elif args.action == 'list':
            print(json.dumps([dict(_summary(entry), cause=entry['finding']['cause'], source=_key(entry['finding'])[1])
                              for entry in latest_records(args.store)], indent=2, ensure_ascii=False))
        else:
            decision = evaluate(revise._read_json(args.finding), store=args.store)
            if args.out:
                revise._outside_repo(args.out).write_text(revise._json(decision), encoding='utf-8')
            # The finding, with any external text, stays in the file.
            print(json.dumps({key: value for key, value in decision.items() if key != 'finding'}, indent=2,
                             ensure_ascii=False))
            return 3 if decision['action'] == 'no_op' else 0
    except (OSError, ValueError, KeyError) as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
