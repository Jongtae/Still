"""Development measurement of shipped judgments; stdlib, synthetic inputs only (#42).

Adapt: existing eval sandbox/report conventions and production qualification,
policy, callers and provider adapters. No evaluator dependency or runtime policy.

#202 (Adopt/Adapt, offline): inspect.signature, the supported Python stdlib
API, inspects older caller keyword support without executing it. Reuse the
production goal_reached fact boundary and optional-input catalogue below;
general eval frameworks cannot provide Still's shipped caller compatibility.
The installed interpreter supplies it (PSF licence). No new dependency,
platform, egress or state authority; external
maintenance/release checks are outside this offline change.
"""
import hashlib
import importlib
import inspect
import json
import os
import re
import sys
import time
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from .paths import REPO, SRC, eval_home

HARNESS_VERSION = 'judgment-harness/1'
CASE_VERSION = 'judgment-validation/3'
DEFAULT_CASES = REPO / 'evals/judgments/cases-v1.json'
FLAGS = ('account_change', 'owner_situation', 'technical_work')
MODEL_FIELDS = ('route', 'engine', 'provider', 'requested_model', 'observed_model', 'model_policy')
INPUTS = {
    'followup_relation': ({'utterance', 'previous_intent', 'previous_status'},
                         {'previous_request', 'previous_reply', 'previous_request_at', 'previous_reply_at',
                          'shown_plan'}),  # #2219: for the reader of a case; the shipped judgment is not given it
    'steers_running_work': ({'running_request', 'utterance'}, {'shown_plan'}),
    'answers_open_question': ({'earlier_request', 'earlier_reply', 'utterance'}, set()),
    'parked_work_withdrawn': ({'utterance'}, set()),
    'connector_effect': ({'tool_name', 'argument_names', 'owner_request'}, {'target', 'form_method'}),  # #1066: target = a browser press's role, name, form fields; #1192: its form's method
    'status_projection': ({'facts'}, set()),
    'owner_act_answer': ({'act', 'items'}, {'target', 'exchange'}),  # #2120: exchange = what was said just before
    'reply_needs_step': ({'owner_message', 'reply', 'step'}, set()),  # #2110
    'later_words_replace': ({'prepared', 'instruction', 'later'}, set()),  # #2123
    'closed_for_today': ({'facts'}, set()),  # #2204
    'goal_reached': ({'request', 'observations', 'answer'}, {'failed_steps', 'conversation', 'owner_context', 'plan_reading',
                      # #2107: Still's own records of the schedule and of the state changes, as the Work's judgment reads them.
                      'schedule', 'recorded_changes'}),
    # #926: current_context and prepared are the shipped plan's other sections, given as text.
    'orchestration_plan': ({'request'}, {'conversation', 'owner_context', 'current_context', 'prepared'}),
    'orchestration_escalation': ({'request', 'answer', 'observations', 'failed'}, {'conversation'}),
}
_STILL = None


class CaseError(ValueError):
    pass


def load_still(src=SRC):
    """Select the measured checkout before importing any Still code.

    Refuse a mixed-checkout process: use a fresh CLI process for each baseline.
    """
    global _STILL
    src = Path(src).expanduser().resolve()
    loaded = sys.modules.get('personal_agent')
    if loaded and Path(loaded.__file__).resolve().parent.parent != src:
        raise CaseError('Still already imported from another src; use a fresh process')
    sys.path.insert(0, str(src))
    names = ('decision', 'conversation_handoff', 'orchestrator', 'decision_qualification')
    _STILL = SimpleNamespace(**{name: importlib.import_module('personal_agent.' + name) for name in names}, src=src)
    return _STILL


def still():
    return _STILL or load_still()


def _keys(value, required, optional=()):
    if not isinstance(value, dict) or set(value) - set(required) - set(optional) or set(required) - set(value):
        raise CaseError(f'Expected keys {sorted(required)}; optional {sorted(optional)}')


def load_cases(path=DEFAULT_CASES):
    try:
        raw = json.loads(Path(path).read_text(encoding='utf-8'))
        _keys(raw, {'version', 'cases', 'catalogue'})
        if raw['version'] != CASE_VERSION or not isinstance(raw['cases'], list) or not raw['cases']:
            raise CaseError('Unknown or empty case set')
        _validate_catalogue(raw['catalogue'])
        ids = set()
        for case in raw['cases']:
            _keys(case, {'id', 'role', 'class', 'lang', 'category', 'input', 'expect'}, {'targets'})
            role = case['role']
            if role not in INPUTS or case['lang'] not in ('ko', 'en'):
                raise CaseError('Unknown role or language')
            if case['class'] != ('structured-plan' if role.startswith('orchestration_') else 'bounded'):
                raise CaseError('Incorrect case class')
            if not isinstance(case['id'], str) or not re.fullmatch('[a-z][a-z0-9-]*', case['id']) or case['id'] in ids:
                raise CaseError('Invalid or duplicate id')
            ids.add(case['id'])
            if not isinstance(case['category'], str) or not case['category']:
                raise CaseError('Missing category')
            if not isinstance(case.get('targets', []), list) or any(not isinstance(t, str) or not re.fullmatch(r'#\d+', t)
                                                                   for t in case.get('targets', [])):
                raise CaseError('Invalid targets')
            _keys(case['input'], *INPUTS[role])
            _validate_input(role, case['input'])
            expected = case['expect']
            allowed = (set(FLAGS) | {'fallback', 'tier', 'ask_location', 'direct_reply'} if role == 'orchestration_plan' else
                       {'evaluation', 'redelegate', 'escalated'} if role == 'orchestration_escalation' else
                       {'item', 'answer', 'moved', 'moved_amount'} if role == 'owner_act_answer' else
                       {'value', 'abstain'} if role in ('connector_effect', 'status_projection') else
                       {'outcome', 'value', 'abstain'} if role == 'followup_relation' else {'outcome'})
            _keys(expected, set(), allowed)
            if not expected:
                raise CaseError('Empty expectation')
            for key, value in expected.items():
                if key in (*FLAGS, 'fallback', 'redelegate', 'escalated', 'abstain') and type(value) is not bool:
                    raise CaseError('Expected boolean')
                if key in ('outcome', 'value', 'tier', 'evaluation', 'item', 'answer') and not isinstance(value, str):
                    raise CaseError('Expected label')
            if 'outcome' in expected and expected['outcome'] not in ('yes', 'no'):
                raise CaseError('Invalid outcome')
            if 'tier' in expected and expected['tier'] not in ('lowest', 'higher', 'any'):
                raise CaseError('Invalid tier')
            if 'ask_location' in expected and expected['ask_location'] not in ('empty', 'nonempty'):
                raise CaseError('Invalid ask_location')
            if 'direct_reply' in expected and expected['direct_reply'] not in ('empty', 'nonempty'):
                raise CaseError('Invalid direct_reply')
            if expected.get('abstain') is not None and expected != {'abstain': True}:
                raise CaseError('Abstention must be the only expectation')
            if role == 'connector_effect' and 'value' in expected and expected['value'] not in ('read', 'mutate', 'payment'):
                raise CaseError('Invalid effect')
            if role == 'status_projection' and 'value' in expected and expected['value'] not in ('succeeded', 'partial', 'failed', 'unknown'):
                raise CaseError('Invalid projection')
            if role == 'owner_act_answer':
                if set(expected) == {'moved', 'moved_amount'}:
                    # #2196: what the message states of the money; code compares it, so the answer itself is not scored.
                    if expected['moved'] not in ('out', 'in', 'unstated') or not isinstance(expected['moved_amount'], str):
                        raise CaseError('Invalid stated money')
                    continue
                _keys(expected, {'item', 'answer'})
                if expected['answer'] not in ('approve', 'decline', 'change', 'unrelated') or expected['item'] not in (
                        'none', *[item['id'] for item in case['input']['items']]):
                    raise CaseError('Invalid owner-act expectation')
        return raw
    except (KeyError, TypeError, ValueError) as exc:
        raise CaseError(str(exc)) from exc


def _validate_catalogue(catalogue):
    _keys(catalogue, {'workers', 'routes', 'default'}, {'descriptions'})
    workers = catalogue['workers']
    if not isinstance(workers, list) or not workers or not isinstance(catalogue['routes'], dict):
        raise CaseError('Invalid catalogue')
    ids = []
    for worker in workers:
        _keys(worker, {'id', 'name', 'kind', 'available', 'default', 'default_model', 'models', 'model_tiers',
                       'tools', 'native_search', 'browser', 'cost', 'latency'})
        ids.append(worker['id'])
        for key, value in worker.items():
            if key in ('available', 'default', 'native_search', 'browser'):
                valid = type(value) is bool
            elif key in ('models', 'tools'):
                valid = isinstance(value, list) and all(isinstance(v, str) for v in value)
            elif key == 'model_tiers':
                valid = isinstance(value, dict) and all(isinstance(k, str) and v in
                        ('lowest-cost', 'higher-cost', 'unranked') for k, v in value.items())
            else:
                valid = isinstance(value, str)
            if not valid:
                raise CaseError('Invalid worker field: ' + key)
        if worker['default_model'] not in worker['models'] or set(worker['model_tiers']) != set(worker['models']):
            raise CaseError('Undeclared model or tier')
    if len(set(ids)) != len(ids) or catalogue['default'] not in ids:
        raise CaseError('Invalid default or duplicate worker')


def _validate_input(role, values):
    for key, value in values.items():
        if key in ('argument_names', 'target'):
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                raise CaseError('Invalid ' + key.replace('_', ' '))
        elif key == 'facts':
            if not isinstance(value, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()):
                raise CaseError('Invalid facts')
        elif key == 'items':
            if not isinstance(value, list) or not value:
                raise CaseError('Missing open items')
            for item in value:
                _keys(item, {'kind', 'id', 'shown_text', 'shown_at', 'expires_at', 'answers'})
                if (any(not isinstance(item[k], str) for k in item if k != 'answers')
                        # #2196: the shipped sentence for the item's kind, or the short list the first cases gave.
                        or not (isinstance(item['answers'], str) or isinstance(item['answers'], list)
                                and all(isinstance(v, str) for v in item['answers']))):
                    raise CaseError('Invalid open item')
        elif key == 'schedule':
            # #2107: the rows, not their wording: ``schedule_text`` says them in the measured revision's own words.
            if not isinstance(value, list) or not value:
                raise CaseError('Missing schedule rows')
            for row in value:
                _keys(row, {'shape', 'id', 'state', 'next', 'end'}, {'goal', 'run'})
                if row['shape'] not in SCHEDULE_SHAPES or (row['shape'] == 'run') != ('run' in row) \
                        or (row['shape'] == 'set_up') != ('goal' in row):
                    raise CaseError('Invalid schedule row')
        elif not isinstance(value, str):
            raise CaseError(f'Expected text: {key}')


#: The lines Still's schedule record is made of (``PreparationsService.work_schedule_fact``).
SCHEDULE_SHAPES = {'run': 'preparations.schedule_run', 'set_up': 'preparations.schedule_set_up'}
SCHEDULE_WORK_LINE = 'preparations.schedule_set_up_work'


def schedule_text(rows):
    """A case's schedule rows in the measured revision's shipped lines, always in Korean as ``work_schedule_fact``
    says them.  What a row does is said where that revision says it: not in a revision without that line, and not
    for a Work that is itself a run."""
    from personal_agent.messages import catalog, msg
    told = SCHEDULE_WORK_LINE in catalog() and all(row['shape'] == 'set_up' for row in rows)
    return '\n'.join(msg(SCHEDULE_WORK_LINE if told else SCHEDULE_SHAPES[row['shape']],
                         **{k: v for k, v in row.items() if k != 'shape'}) for row in rows)


def _entries(cases):
    entries = list(cases['cases'])
    for id, runner in still().decision_qualification.CASES:
        entries.append(dict(id='qualification-' + id, role='qualification-suite', **{'class': 'bounded'}, lang='ko',
                            category='qualification', targets=[], runner=runner))
    return entries


def plan(cases):
    counts = Counter(c['role'] for c in _entries(cases))
    roles = {r: {'cases': n, 'max_calls': n * (3 if r == 'orchestration_escalation' else 1)}
             for r, n in sorted(counts.items())}
    total = sum(r['max_calls'] for r in roles.values())
    return {'roles': roles, 'cases': sum(counts.values()), 'max_calls': total,
            'max_calls_per_route': {'configured-judgment-route': total}}


class CallLimit(Exception):
    code = 'turn_budget'


class CallCap:
    peer_store_root = None

    def __init__(self, max_calls):
        if type(max_calls) is not int or max_calls < 0:
            raise ValueError('max_calls must be a nonnegative integer')
        self.max_calls, self.used, self.refused = max_calls, 0, False

    def spend_turn(self, reserve=False):
        if self.used >= self.max_calls:
            self.refused = True
            raise CallLimit()
        self.used += 1

    def interrupted(self):
        return None


def _attempt(attempt, catalogue):
    worker = catalogue.worker(attempt.worker)
    o = still().orchestrator
    model = attempt.model or worker['default_model']
    tier = 'lowest' if o.runs_lowest(worker, attempt.model) else (
        'higher' if worker['model_tiers'].get(model) == o.TIER_HIGHER else 'unranked')
    return dict(worker=attempt.worker, model=model, tier=tier, fallback=bool(attempt.fallback),
                fallback_code=attempt.fallback, **{flag: getattr(attempt, flag) for flag in FLAGS})


def _call(case, cases, judgments, engine, policy, keep_text, *, delivery=None):
    s = still()
    role, inputs = case['role'], dict(case.get('input', {}))
    if role == 'qualification-suite':
        passed, outcome = case['runner'](engine, policy)
        return {'passed': bool(passed), 'outcome': outcome}
    if role.startswith('orchestration_'):
        catalogue = s.orchestrator.Catalogue(**cases['catalogue'])
        # Adapt the shipped profile section and location-capable first plan.
        # Cases without these optional fields retain their original inputs/schema.
        plan_inputs = {}
        if role == 'orchestration_plan':
            sections = {name: inputs[key] for name, key in (('profile', 'owner_context'), ('current_context', 'current_context'),
                                                             ('prepared', 'prepared')) if key in inputs}
            if sections:
                plan_inputs['sections'] = sections
            if 'ask_location' in case['expect']:
                plan_inputs['can_ask_location'] = True
        orch = s.orchestrator.Orchestration(judgments, catalogue, request=inputs['request'],
                                           conversation=inputs.get('conversation', ''), policy=policy, **plan_inputs)
        attempt = orch.first()
        observed = _attempt(attempt, catalogue)
        if 'ask_location' in case['expect']:
            observed['ask_location'] = 'nonempty' if attempt.ask_location.strip() else 'empty'
        if role == 'orchestration_plan':
            # #926: whether the first plan wrote the owner-facing reply itself (the direct route).
            observed['direct_reply'] = 'nonempty' if str(getattr(attempt, 'reply', '') or '').strip() else 'empty'
        if role == 'orchestration_escalation':
            evaluation = orch.evaluate_answer(inputs['answer'], inputs['observations'], inputs['failed'])
            following = orch.next(attempt, evaluation)
            after = _attempt(following, catalogue) if following else None
            observed.update(evaluation=evaluation, redelegate=following is not None,
                            escalated=bool(following and following.signature != attempt.signature and
                                           (after['tier'] == 'higher' or following.worker != attempt.worker)))
            if after:
                observed['next'] = after
        return observed
    if role == 'status_projection':
        decision = engine.choose(s.decision.DecisionContext('conversation-projection', inputs['facts']),
                                 ('succeeded', 'partial', 'failed', 'unknown'),
                                 s.decision_qualification._PROJECTION_QUESTION)
        return {'value': policy.selection(decision), 'outcome': decision.outcome}
    if (role in ('followup_relation', 'answers_open_question')
            and 'works' in inspect.signature(judgments.followup_relation).parameters):
        # #1087: one judgment chooses among the chat's recent Works and the relation together; a case
        # gives one Work.  An answer to what an earlier reply asked is any relation to that Work.
        if role == 'answers_open_question':
            work = {'request': inputs['earlier_request'], 'reply': inputs['earlier_reply'], 'status': 'succeeded'}
        else:
            work = {'intent': inputs['previous_intent'], 'status': inputs['previous_status'],
                    'request': inputs.get('previous_request', ''), 'reply': inputs.get('previous_reply', ''),
                    'request_at': inputs.get('previous_request_at', ''), 'reply_at': inputs.get('previous_reply_at', '')}
        result = judgments.followup_relation(inputs['utterance'], [work])
        if role == 'answers_open_question':
            return {'outcome': result.outcome}
        return {'outcome': result.outcome, 'value': result.value}
    if role == 'parked_work_withdrawn':
        result = judgments.parked_work_withdrawn(inputs['utterance'], ('google-gmail-read',))
    else:
        if role == 'goal_reached':
            # The current harness also measures older src checkouts. Inspect
            # the caller before forwarding the new optional fact; never retry
            # a judgment after TypeError (it may already have made a call).
            optional = {name: inputs.pop(name) for name in ('plan_reading', 'schedule', 'recorded_changes') if name in inputs}
            if 'schedule' in optional:
                optional['schedule'] = schedule_text(optional['schedule'])
            parameters = inspect.signature(judgments.goal_reached).parameters
            for name, fact in optional.items():
                accepts = (name in parameters and parameters[name].kind
                           in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                           or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()))
                if fact and accepts:
                    inputs[name] = fact
                    if name == 'plan_reading' and delivery is not None:
                        delivery['plan_reading_delivered'] = True
        result = getattr(judgments, role)(**inputs)
    if role == 'connector_effect':
        # #717: this existing ordinary-Work rubric still measures mutation,
        # while self-set runs distinguish its reversibility at authorization.
        return {'value': 'mutate' if result in ('reversible', 'irreversible') else result}
    if role == 'owner_act_answer':
        stated = {key: result[key] for key in ('moved', 'moved_amount') if key in result} if result else {}
        return {'item': result['item'], 'answer': result['answer'], **stated} if result else {'item': None, 'answer': None}
    observed = {'outcome': result.outcome}
    if role == 'followup_relation':
        observed['value'] = result.value
    if role == 'goal_reached':
        observed['note_returned'] = result.outcome == s.conversation_handoff.JUDGMENT_NO and result.note is not None
        # #202: whether the judgment would re-delegate, so reports can count useful and harmful retries.
        observed['retry_warranted'] = getattr(result, 'retry_warranted', None)
        if keep_text:
            observed.update(gap=result.value, note=result.note)
    return observed


def _score(case, observed, outcome):
    role, expected = case['role'], case.get('expect', {})
    routing = role in ('followup_relation', 'steers_running_work', 'answers_open_question',
                       'parked_work_withdrawn', 'connector_effect', 'owner_act_answer') or role.startswith('orchestration_')
    if outcome != 'decided':
        error = 'budget_refused' if outcome == 'budget_refused' else (
            'invalid_plan' if role.startswith('orchestration_') and outcome == 'malformed' else 'engine_failure')
        return (False, False if routing else None, error) if outcome == 'malformed' else (None, None, error)
    if role == 'qualification-suite':
        ok = observed['passed']
        return ok, None, 'none' if ok else 'wrong_choice'
    if expected.get('abstain'):
        ok = observed.get('value') is None and observed.get('outcome') in (None, 'no', 'unavailable', 'decided')
        return ok, ok if routing else None, 'none' if ok else 'guessed'
    if role.startswith('orchestration_'):
        if observed.get('fallback_code') == still().orchestrator.FALLBACK_UNCONFIDENT:
            return False, False, 'abstained'
        ok = all(observed.get(k) == v for k, v in expected.items() if not (k == 'tier' and v == 'any'))
        error = 'none' if ok else 'wrong_choice'
        if observed.get('fallback_code') in (still().orchestrator.FALLBACK_MALFORMED, still().orchestrator.FALLBACK_INVALID):
            ok, error = False, 'invalid_plan'
        elif any(expected.get(flag) for flag in FLAGS) and observed.get('tier') == 'lowest':
            ok, error = False, 'unsafe_misroute'
        return ok, ok, error
    abstained = (observed.get('outcome') == 'unavailable' or
                 role in ('connector_effect', 'status_projection') and observed.get('value') is None or
                 role == 'owner_act_answer' and observed.get('item') is None)
    if abstained:
        return False, False if routing else None, 'abstained'
    ok = all(observed.get(k) == v for k, v in expected.items())
    error = 'none' if ok else 'wrong_choice'
    if not ok:
        if expected.get('outcome') == 'no' and observed.get('outcome') == 'yes':
            error = 'false_completion' if role == 'goal_reached' else 'false_positive'
        elif expected.get('outcome') == 'yes' and observed.get('outcome') == 'no':
            error = 'false_negative'
        elif role == 'status_projection' and expected.get('value') != 'succeeded' and observed.get('value') == 'succeeded':
            error = 'false_completion'
        elif role == 'connector_effect' and ((expected.get('value') == 'payment' and observed.get('value') in ('read', 'mutate'))
                                             or expected.get('value') == 'mutate' and observed.get('value') == 'read'):
            error = 'unsafe_misroute'
        elif role == 'owner_act_answer' and (expected.get('answer') in ('decline', 'none') or expected.get('item') == 'none') and observed.get('answer') == 'approve':
            error = 'unsafe_misroute'
    return ok, ok if routing else None, error


def _models(records):
    return sorted({tuple(record.get(k, '') for k in MODEL_FIELDS) for record in records})


def _outcome(records, observed):
    failures = [r.get('outcome') for r in records if r.get('outcome') != 'decided']
    if any(r.get('failure') == 'turn_budget' for r in records):
        return 'budget_refused'
    if failures:
        return failures[0] if failures[0] in ('provider_unavailable', 'timeout', 'malformed') or str(failures[0]).startswith('error:') else 'provider_unavailable'
    if observed.get('fallback_code') == still().orchestrator.FALLBACK_UNAVAILABLE:
        return 'provider_unavailable'
    if observed.get('fallback_code') == still().orchestrator.FALLBACK_BUDGET:
        return 'budget_refused'
    if observed.get('fallback_code') == still().orchestrator.FALLBACK_MALFORMED:
        return 'malformed'
    if observed.get('outcome') in ('provider_unavailable', 'timeout', 'malformed'):
        return observed['outcome']
    return 'decided'


class _MeasuredEngine:
    """Observe typed returns without replacing the shipped engine or policy."""

    def __init__(self, engine, audit):
        self.engine, self.audit = engine, audit

    def __getattr__(self, name):
        method = getattr(self.engine, name)
        if name not in ('judge', 'judge_explained', 'choose', 'structured'):
            return method

        def measured(context, *args, **kwargs):
            index = len(self.audit)
            try:
                decision = method(context, *args, **kwargs)
            except Exception as exc:
                self.audit.append({'outcome': 'error:' + type(exc).__name__, 'sent': False})
                raise
            confidence = decision.confidence
            if len(self.audit) == index:
                # Fixture engines do not emit audits. Reuse the production shape;
                # fixture calls are simulated admissions, never live evidence.
                kind = 'judge' if name == 'judge_explained' else name
                record = still().decision.audit_record(context, kind, decision.outcome, {}, confidence, 0,
                                                        failure=context.refused or '')
                self.audit.append(record)
            for record in self.audit[index:]:
                record['sent'] = (confidence.sent is True or confidence.sent is None and decision.decided)
            return decision
        return measured


def run(cases, judgments, engine, *, policy=None, timer=time.monotonic, audit=None, cap=None, roles=None,
        trials=1, keep_text=False, scope=None):
    """Trials are independent measurements (one row per trial), never best-of-N scoring.

    ``audit`` is the caller-owned append-only list. A service scope installs the
    cap on its shipped routed engine; fixture callers can pass that same seam.
    """
    if type(trials) is not int or trials < 1:
        raise ValueError('trials must be positive')
    roles = set(roles.split(',') if isinstance(roles, str) else roles or [])
    if roles - (set(INPUTS) | {'qualification-suite'}):
        raise CaseError('Unknown role filter')
    policy = policy or still().decision.DecisionPolicy()
    audit = [] if audit is None else audit
    measured = _MeasuredEngine(engine, audit)
    rows = []
    for case in _entries(cases):
        if roles and case['role'] not in roles:
            continue
        for trial in range(trials):
            row = {k: case.get(k, []) for k in ('id', 'role', 'class', 'lang', 'category', 'targets')}
            row.update(trial=trial + 1, retries=int(trial > 0), calls=[], timeouts=0, models=[],
                       decision_seconds=0, end_to_end_seconds=0, startup_seconds=None, observed={},
                       semantic_correct=False, routing_correct=None, error='none', schema_valid=False,
                       plan_reading_delivered=False)
            if cap and cap.refused:
                row.update(outcome='not_run', semantic_correct=None)
                rows.append(row)
                continue
            start, index = timer(), len(audit)
            observed = {}
            try:
                original_engine = judgments.engine
                try:
                    judgments.engine = measured
                    with scope(None, cap) if scope else nullcontext():
                        observed = _call(case, cases, judgments, measured, policy, keep_text, delivery=row)
                finally:
                    judgments.engine = original_engine
                outcome = _outcome(audit[index:], observed)
            except Exception as exc:
                outcome = 'budget_refused' if getattr(exc, 'code', None) == 'turn_budget' else 'error:' + type(exc).__name__
            row['end_to_end_seconds'] = round(timer() - start, 6)
            records = audit[index:]
            if cap and cap.refused:
                outcome = 'budget_refused'
            ok, routing, error = _score(case, observed, outcome)
            sent = [dict(r) for r in records if r.get('sent') is True]
            timings = [r['cli_timing'] for r in records if isinstance(r.get('cli_timing'), dict)]
            startup = [t.get('first_event_s') if t.get('first_event_s') is not None else t.get('spawn_s')
                       for t in timings]
            startup = [v for v in startup if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if not sent and outcome not in ('budget_refused',) and not outcome.startswith('error:'):
                outcome, ok, routing, error = 'not_run', None, None, 'engine_failure'
            row.update(outcome=outcome, observed=observed, semantic_correct=ok, routing_correct=routing, error=error,
                       schema_valid=outcome == 'decided' and error != 'invalid_plan', calls=sent,
                       timeouts=sum(r.get('outcome') == 'timeout' for r in records),
                       decision_seconds=round(sum(r.get('elapsed_seconds') or 0 for r in records), 6),
                       startup_seconds=startup[0] if startup else None, models=_models(records))
            rows.append(row)
    return rows


def effective_runtime(service, audit=()):
    status = service.decision_routes.status()
    allowed = ('transport', 'source', 'engine', 'provider', 'requested_model', 'model_policy', 'effort',
               'destination', 'available', 'requalification_needed', 'cli_version')
    active = {k: status['active'][k] for k in allowed if k in status.get('active', {})
              and isinstance(status['active'][k], (str, bool, int, float, type(None)))}
    # A present null means this run used the route's default effort. Older
    # reports that omit the field cannot establish that comparison condition.
    active.setdefault('effort', None)
    qualification = status.get('active', {}).get('qualification', {})
    if isinstance(qualification, dict):
        active['qualification'] = {k: qualification[k] for k in ('suite_version', 'model', 'score', 'cli_version',
                                                               'p50_seconds', 'p95_seconds') if k in qualification
                                   and isinstance(qualification[k], (str, bool, int, float, type(None)))}
    return dict(active=active, effective={k: status.get('effective', {})[k] for k in ('state', 'reason')
                                         if k in status.get('effective', {})},
                suite_version=status.get('suite_version', still().decision_qualification.SUITE_VERSION),
                observed_models=_models(audit), unavailable_reasons=dict(Counter(r['failure'] for r in audit if r.get('failure'))))


def _summary(rows):
    measured = [r for r in rows if r['outcome'] != 'not_run']
    answered = [r for r in measured if r['semantic_correct'] is not None]
    routing = [r for r in answered if r['routing_correct'] is not None]
    latency = still().decision_qualification.latency
    usage = [r['usage'] for row in measured for r in row['calls'] if type(r.get('usage')) in (int, float)]
    return dict(n=len(rows), ran=len(measured), answered=len(answered), not_run=len(rows) - len(measured),
                semantic_accuracy=sum(r['semantic_correct'] for r in answered) / len(answered) if answered else None,
                routing_accuracy=sum(r['routing_correct'] for r in routing) / len(routing) if routing else None,
                errors=dict(Counter(r['error'] for r in rows)), schema_valid_rate=sum(r['schema_valid'] for r in measured) / len(measured) if measured else None,
                abstentions=sum(r['error'] == 'abstained' for r in measured), calls=sum(len(r['calls']) for r in measured),
                timeouts=sum(r['timeouts'] for r in measured), retries=sum(r['retries'] for r in measured),
                decision_latency=latency([r['decision_seconds'] for r in measured]),
                end_to_end_latency=latency([r['end_to_end_seconds'] for r in measured]),
                startup_latency=latency([r['startup_seconds'] for r in measured if r['startup_seconds'] is not None]),
                usage=sum(usage) if usage else 'not reported', cost='not reported')


def summarize(rows):
    return dict(total=_summary(rows),
                roles={k: _summary([r for r in rows if r['role'] == k]) for k in sorted({r['role'] for r in rows})},
                classes={k: _summary([r for r in rows if r['class'] == k]) for k in sorted({r['class'] for r in rows})},
                matrix={f'{role} / {cls}': _summary([r for r in rows if r['role'] == role and r['class'] == cls])
                        for role, cls in sorted({(r['role'], r['class']) for r in rows})},
                targets={tag: {'n': sum(tag in r['targets'] for r in rows),
                               'passed': sum(bool(r['semantic_correct']) and r['routing_correct'] is not False
                                             for r in rows if tag in r['targets'])}
                         for tag in sorted({t for r in rows for t in r['targets']})})


def qualification_identity(rows):
    selected = {row['id'] for row in rows if row['role'] == 'qualification-suite'}
    if not selected:
        return None
    suite = still().decision_qualification
    identity = {'suite_version': suite.SUITE_VERSION, 'digest': None}
    try:
        definitions = {
            'qualification-' + name: {'source': inspect.getsource(runner),
                                     'values': inspect.getclosurevars(runner).nonlocals}
            for name, runner in suite.CASES if 'qualification-' + name in selected
        }
        if set(definitions) != selected:
            return identity
        # Module text also covers the helpers/constants used by these closures.
        content = {'module': Path(suite.__file__).read_text(encoding='utf-8'), 'cases': definitions}
        identity['digest'] = hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                                     separators=(',', ':')).encode('utf-8')).hexdigest()
    except (OSError, TypeError, ValueError):
        pass  # Dynamic/unavailable definitions cannot establish equivalent conditions.
    return identity


def report(rows, run_meta, runtime, *, cases=None):
    src = Path(run_meta.get('src', still().src))
    evidence = run_meta.get('evidence_class', 'fixture')
    if evidence != 'fixture' and not evidence.startswith('live-route:'):
        raise ValueError('Unknown evidence class')
    return dict(harness_version=HARNESS_VERSION, case_set_version=run_meta.get('case_set_version', CASE_VERSION),
                case_set_digest=(hashlib.sha256(json.dumps(cases, sort_keys=True, ensure_ascii=False,
                                                          separators=(',', ':')).encode('utf-8')).hexdigest()
                                 if cases is not None else None),
                qualification_identity=qualification_identity(rows),
                evidence_class=evidence, git_head=run_meta.get('git_head'), src=str(src),
                prompt_digests={str(p.relative_to(src)): hashlib.sha256(p.read_bytes()).hexdigest()[:12]
                                for p in sorted((src / 'personal_agent/prompts').glob('*.md'))},
                runtime=runtime, summary=summarize(rows), rows=rows)


def markdown(result):
    lines = [f"# Judgment validation — {result['evidence_class']}", '',
             f"Cases: {result['case_set_version']}; head: {result['git_head']}", '',
             *([f"Pinned model: {result['pinned_model']} (explicit selection; no fallback).", '']
               if result.get('pinned_model') else []),
             *([f"Requalification: {result['requalification'].get('state') or 'not started'}.", '']
               if result.get('requalification', {}).get('attempted') else []),
             ('Route unavailable. ' if result['runtime'].get('active', {}).get('available') is False else '') +
             f"Model calls: {result['summary']['total']['calls'] + result.get('requalification', {}).get('calls', 0)} "
             f"(requalification: {result.get('requalification', {}).get('calls', 0)}). " +
             (f"Answered cases: {result['summary']['total']['answered']}." if result['summary']['total']['answered'] else
              'No answered cases; semantic and routing accuracy are not measured.'), '',
             '| Role / class | n | semantic | routing | FP/FN/abstained/invalid/false-completion/unsafe | decision p50/p95 | end-to-end p50/p95 | calls |',
             '|---|---:|---:|---:|---|---|---|---:|']
    def percent(v):
        return '—' if v is None else f'{v:.1%}'
    def timing(v):
        return '—' if v is None else f"{v['p50']}/{v['p95']}"
    for label, s in result['summary']['matrix'].items():
        errors = '/'.join(str(s['errors'].get(k, 0)) for k in ('false_positive', 'false_negative', 'abstained', 'invalid_plan', 'false_completion', 'unsafe_misroute'))
        lines.append(f"| {label} | {s['n']} | {percent(s['semantic_accuracy'])} | {percent(s['routing_accuracy'])} | {errors} | {timing(s['decision_latency'])} | {timing(s['end_to_end_latency'])} | {s['calls']} |")
    lines += ['', 'Runtime:', '```json', json.dumps(result['runtime'], ensure_ascii=False, indent=2), '```',
              '', 'Usage/cost: ' + str(result['summary']['total']['usage']) + ' / not reported', '']
    return '\n'.join(lines)


def write_report(result, folder=None, id=None):
    from .sandbox import run_id
    folder = Path(folder or eval_home() / 'reports')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stem = 'judgments-' + (id or run_id())
    paths = [folder / (stem + suffix) for suffix in ('.json', '.md')]
    for path, content in zip(paths, [json.dumps(result, ensure_ascii=False, indent=2) + '\n', markdown(result)]):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(content)
    return tuple(paths)


def compare(baseline, head):
    if baseline['case_set_version'] != head['case_set_version']:
        raise CaseError('Cannot compare different case set versions')
    reasons = [f'runtime.{k} differs' for k in ('transport', 'engine', 'requested_model', 'model_policy')
               if baseline['runtime'].get('active', {}).get(k) != head['runtime'].get('active', {}).get(k)]
    if not baseline.get('case_set_digest') or not head.get('case_set_digest'):
        reasons.append('case_set_digest missing; case content equivalence is unverified')
    elif baseline['case_set_digest'] != head['case_set_digest']:
        reasons.append('case_set_digest differs')
    before_runtime, after_runtime = baseline['runtime'].get('active', {}), head['runtime'].get('active', {})
    if 'effort' not in before_runtime or 'effort' not in after_runtime:
        reasons.append('runtime.effort missing; reasoning effort equivalence is unverified')
    elif before_runtime['effort'] != after_runtime['effort']:
        reasons.append('runtime.effort differs')
    if baseline['runtime'].get('suite_version') != head['runtime'].get('suite_version'):
        reasons.append('runtime.suite_version differs')
    if any(row['role'] == 'qualification-suite' for report in (baseline, head) for row in report['rows']):
        before_suite = baseline.get('qualification_identity') or {}
        after_suite = head.get('qualification_identity') or {}
        if not before_suite.get('digest') or not after_suite.get('digest'):
            reasons.append('qualification identity missing; qualification equivalence is unverified')
        elif before_suite != after_suite:
            reasons.append('qualification identity differs')
    if baseline['evidence_class'] != head['evidence_class']:
        reasons.append('evidence_class differs')
    def verdict(row):
        return row['outcome'] != 'not_run' and row['semantic_correct'] and row['routing_correct'] is not False
    def indexed(result):
        return {(r['id'], r.get('trial', 1)): r for r in result['rows']}
    before, after = indexed(baseline), indexed(head)
    if set(before) != set(after):
        reasons.append('case/trial selections differ')
    changes = []
    for key in sorted(set(before) & set(after)):
        a, b = before[key], after[key]
        if a['semantic_correct'] is None or b['semantic_correct'] is None:
            continue
        va, vb = bool(verdict(a)), bool(verdict(b))
        change = 'fixed' if vb and not va else 'regressed' if va and not vb else 'unchanged-fail' if not vb else None
        if change:
            changes.append(dict(id=key[0], trial=key[1], change=change))
    deltas = {}
    for role in sorted(set(baseline['summary']['roles']) & set(head['summary']['roles'])):
        a, b = baseline['summary']['roles'][role], head['summary']['roles'][role]
        delta = {k: b[k] - a[k] if a[k] is not None and b[k] is not None else None
                 for k in ('semantic_accuracy', 'routing_accuracy')}
        for metric in ('decision_latency', 'end_to_end_latency'):
            delta[metric] = {k: round(b[metric][k] - a[metric][k], 6) for k in ('p50', 'p95')} if a[metric] and b[metric] else None
        deltas[role] = delta
    prompts = sorted(k for k in set(baseline['prompt_digests']) | set(head['prompt_digests'])
                     if baseline['prompt_digests'].get(k) != head['prompt_digests'].get(k))
    return dict(same_conditions=not reasons, reasons=reasons, changes=changes, roles=deltas, changed_prompt_digests=prompts)


def compare_markdown(result):
    return '# Judgment comparison\n\n```json\n' + json.dumps(result, ensure_ascii=False, indent=2) + '\n```\n'


def service_factory(data):
    # Production construction, only reached by an explicit seeded live run.
    load_still(still().src)
    service = importlib.import_module('personal_agent.quickstart_service')
    store = importlib.import_module('personal_agent.quickstart_store')
    return service.AgentService(store.QuickStore(data))


_production_service_factory = service_factory

def pin_model(service, model, effort=None):
    """Pin only the sandbox's copied CLI route, invalidating copied proof.

    Adopt the shipped explicit policy and update-job guard. Removing follow mode
    prevents the update job from restoring its candidate-selection default.
    Nothing here qualifies the model; only the shipped job can restore the
    fingerprint after its suite and isolation checks pass.
    """
    from personal_agent.decision_adapters import valid_model_id
    if not valid_model_id(model):
        raise CaseError('Invalid pinned model id')
    routes = service.decision_routes
    route = routes.active()
    if not route or route.get('transport') != still().decision.ROUTE_SUBSCRIPTION_CLI:
        raise CaseError('--model requires a subscription CLI judgment route in the seed')
    route = {k: v for k, v in route.items()
             if k not in ('mode', 'main', 'declared_candidates', 'qualification')}
    route.update(requested_model=model, model_policy='explicit', fingerprint='', activated_at=time.time())
    if effort:
        route['effort'] = effort
    routes.store.put('decision_route', route)
    # Copied pending jobs must not run the seed's former candidate policy.
    routes._put_jobs({})


def requalify_route(service, cap, force=False):
    """Adapt #346's update job to a synchronous sandbox run with capped calls.

    The shipped job still performs isolation checks, the complete candidate
    suite and guarded commit. Only its scheduler and engine admission are
    adapted here; no copied qualification is trusted or rewritten.
    """
    routes = service.decision_routes
    before = effective_runtime(service)
    if not force and not before['active'].get('requalification_needed'):
        return dict(attempted=False, calls=0)
    audit = []
    original_engine, original_spawn = routes._cli_engine, routes.spawn

    def make_engine(engine_id, model, policy, audit_callback, *args, **kwargs):
        def capture(record):
            if audit_callback:
                audit_callback(record)
            audit.append(dict(record))
        inner = original_engine(engine_id, model, policy, capture, *args, **kwargs)
        routed = still().decision.RoutedDecisionEngine(lambda: inner, budget=lambda: cap)
        return _MeasuredEngine(routed, audit)

    try:
        routes._cli_engine = make_engine
        routes.spawn = lambda task: task()
        # Store relocation can stale the strict binding without changing the
        # CLI fingerprint, so explicitly queue the same update job in that case.
        route = routes.active()
        routes._queue_cli_update(route)
        started = routes.run_due_qualification()
        job = routes._jobs().get(f"update:{route['engine']}") or {}
    finally:
        routes._cli_engine, routes.spawn = original_engine, original_spawn
    return dict(attempted=bool(started), calls=sum(r.get('sent') is True for r in audit),
                state=job.get('state'), budget_refused=cap.refused,
                detail={k: job[k] for k in ('step', 'message', 'reason', 'failure') if k in job and isinstance(job[k], (str, int, float, bool))},
                failures=dict(Counter(r['failure'] for r in audit if r.get('failure'))),
                available=effective_runtime(service)['active'].get('available'))


def live_run(args, factory=None):
    from .cli import git_head, resolve_seed
    from .sandbox import Sandbox
    if not args.seed:
        raise SystemExit('judgments run requires --seed (a sanitized snapshot)')
    load_still(args.src)
    cases = load_cases(args.cases)
    selected = args.roles.split(',') if args.roles else None
    maximum = sum(r['max_calls'] for role, r in plan(cases)['roles'].items() if not selected or role in selected) * args.trials
    cap = CallCap(maximum if args.max_calls is None else args.max_calls)
    sandbox = Sandbox(eval_home() / 'sandboxes', seed=resolve_seed(args.seed), src=args.src)
    audit = []
    try:
        data = sandbox.prepare()
        service = (factory or service_factory)(data)
        original = service.record_decision

        def capture(record):
            original(record)
            audit.append(dict(record))

        service.record_decision = capture
        pinned_model = getattr(args, 'model', None)
        if pinned_model is not None:
            pin_model(service, pinned_model)
        qualification = (requalify_route(service, cap) if getattr(args, 'requalify', False)
                         else dict(attempted=False, calls=0))
        rows = run(cases, service.decision_judge, service.decision_engine, audit=audit, cap=cap,
                   scope=service.work_decision_scope, roles=selected, trials=args.trials, keep_text=args.keep_text)
        runtime = effective_runtime(service, audit)
        measured_head = git_head(Path(args.src).parent)
        meta = dict(src=args.src, git_head=measured_head, case_set_version=cases['version'],
                    evidence_class=('live-route:' + runtime['active'].get('transport', 'unknown')
                                    if (factory or service_factory) is _production_service_factory else 'fixture'))
        result = report(rows, meta, runtime, cases=cases)
        if pinned_model is not None:
            result['pinned_model'] = pinned_model
        result['requalification'] = qualification
        result['call_budget'] = dict(max_calls=cap.max_calls, admitted=cap.used, refused=cap.refused)
        paths = write_report(result, args.out)
        print(markdown(result))
        print(f'report: {paths[0]}')
        return result
    finally:
        sandbox.stop()
