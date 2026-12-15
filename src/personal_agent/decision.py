"""Provider-neutral decision layer (PRESENCE-DEC-01 / #417).

Still owns this contract; providers only implement it.  A decision is a
bounded *judgment* - "does this turn withdraw the parked request?", "which
of these declared candidates fits?" - together with an explicit account of
how sure the provider was.  It is never authority: what may happen next is
decided by deterministic Still policy (`DecisionPolicy` here, Grants,
approvals and effect rules elsewhere), which a provider cannot bypass no
matter how confident it is.

Every engine answers with an *outcome*.  Only ``decided`` carries an
answer; every other outcome is an explicit non-answer that callers must
handle.  Nothing in this module falls back to phrase or regex rules when a
provider cannot answer; the declared fallback is to say so.

See docs/decision-layer.en.md.  Vendor SDK types and vocabulary stay out of
this module: the model adapter is reached only through the repository's
existing ``ModelAdapter`` tool-call shape.
#673 owner decision: a peer Work's budget carries its CLI isolation binding
to judgments; the binding is never rendered as model context.
"""
import json
import time
from urllib.parse import urlsplit

from .prompt_files import prompt
from .providers import (DELIVERIES, DELIVERY_NOT_SENT, DELIVERY_RECEIVED, DELIVERY_UNKNOWN, NOT_REPORTED,
                        STATIC_PREFIX_KEY, ProviderError, delivery_of, validate_model)

class StructuredSchema(dict):
    """A wire schema with locally optional response fields.

    Strict transports require every property in ``required``. ``optional`` is
    Python-only validation metadata, never an unsupported JSON schema keyword.
    Callers still validate types and choose defaults for these fields.
    """
    def __init__(self, *args, optional=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.optional = frozenset(optional)


def strict_schema_gap(schema, at='$'):
    """Where a strict structured-output transport refuses ``schema``, or None (#1935).

    OpenAI structured outputs (Codex ``--output-schema`` too) answer HTTP 400 unless every object lists all its
    properties in ``required`` and closes ``additionalProperties``; an optional field is a nullable one.
    """
    if isinstance(schema, list):
        return next(filter(None, (strict_schema_gap(item, f'{at}[{index}]') for index, item in enumerate(schema))), None)
    if not isinstance(schema, dict):
        return None
    properties = schema.get('properties')
    if isinstance(properties, dict):
        if set(schema.get('required') or ()) != set(properties) or schema.get('additionalProperties') is not False:
            return at
        return next(filter(None, (strict_schema_gap(item, f'{at}.{name}') for name, item in properties.items())), None)
    return next(filter(None, (strict_schema_gap(schema[key], f'{at}.{key}') for key in ('items', 'anyOf')
                              if key in schema)), None)


#: #1093: what a model writes when a prompt's in-band "" (none) is copied as text.
QUOTED_EMPTY = frozenset({'""', "''", '\u201c\u201d', '\u2018\u2019'})


def unquoted_empty(value):
    """``value`` with every string that is only a pair of quote marks read as "" (#1093).

    Prompts describe an unused text field as ``""``; a model sometimes writes
    those two characters as the value, which a caller would otherwise take as
    text (a location question, a reply) and show the owner.
    """
    if isinstance(value, str):
        return '' if value.strip() in QUOTED_EMPTY else value
    if isinstance(value, dict):
        return {key: unquoted_empty(item) for key, item in value.items()}
    if isinstance(value, list):
        return [unquoted_empty(item) for item in value]
    return value


# --- outcomes ----------------------------------------------------------------
OUTCOME_DECIDED = 'decided'
OUTCOME_UNAVAILABLE = 'provider_unavailable'
OUTCOME_TIMEOUT = 'timeout'
OUTCOME_MALFORMED = 'malformed'
OUTCOME_REJECTED = 'context_rejected'
OUTCOME_CANCELLED = 'cancelled'

#: Low confidence is not an engine outcome: a provider answers and reports
#: its probability, and `DecisionPolicy` decides that the answer is unknown.
NON_ANSWERS = frozenset({OUTCOME_UNAVAILABLE, OUTCOME_TIMEOUT, OUTCOME_MALFORMED,
                         OUTCOME_REJECTED, OUTCOME_CANCELLED})

#: A DecisionContext larger than this is rejected before any provider call.
#: Decisions are bounded questions over a few attributable facts, not a
#: channel for history, Memory or documents.
MAX_CONTEXT_CHARS = 6000

#: #1451: what ``judge_explained`` asks besides the verdict.  Generic: it names no request or task.
# #1459: the owner reads only this one; the gap stays internal.
# #631: the same judgment owns the closing line on either verdict.
# #155: the owner typed the approval and was asked for it again.
# #674: the shortfalls the gap and note report, as handles on Still's typed record.
GAP_INSTRUCTION = prompt('gap_instruction')

#: ``DecisionConfidence.engine`` of a route that cannot answer ``choose_many``
#: (the Jev API has no multi-selection type), so callers can say so truthfully.
MULTI_SELECTION_UNSUPPORTED = 'multi-selection-unsupported'

#: The selection candidate a provider may pick to say "none of these".
NO_CANDIDATE = 'none-of-these'

#: ``DecisionConfidence.engine`` of a route that cannot answer ``structured``
#: (#710: the Jev API has no free-form structured answer type).
STRUCTURED_UNSUPPORTED = 'structured-unsupported'


class DecisionContext:
    """The minimal, attributable facts one bounded question is asked over.

    ``facts`` maps short labels to short strings supplied by the caller.  The
    caller decides what is covered for the decision provider; this class
    only bounds the size and renders it.  ``cancelled`` is an optional
    callable consulted before a provider is contacted. Host admission, when
    attached by the routed engine, is checked at the adapter dispatch boundary.
    """

    __slots__ = ('purpose', 'facts', 'work_id', 'cancelled', 'max_chars', 'admission', 'reserve', 'context_messages',
                 'strongest', 'timeout', 'refused', 'peer_store_root', 'qualified_strongest', 'host')

    def __init__(self, purpose, facts=None, *, work_id=None, cancelled=None, max_chars=MAX_CONTEXT_CHARS,
                 reserve=False, context_messages=None, strongest=False, timeout=None, qualified_strongest=False,
                 host=False):
        self.context_messages = context_messages
        self.peer_store_root = None
        # A judgment that asks for the route engine's strongest model (the newest top model its own
        # catalogue lists, never a pinned name) and the longer bound that model may need; an engine
        # that cannot choose one answers with its route model as usual.
        self.strongest = bool(strongest)
        # #1071: a judgment that asks for the most capable model that passed this route's qualification
        # (owner decision 2026-11-21: the outcome judgment); an engine without one uses its route model.
        self.qualified_strongest = bool(qualified_strongest)
        self.timeout = timeout
        self.purpose = str(purpose)
        self.facts = {str(k): str(v) for k, v in (facts or {}).items()}
        self.work_id = work_id
        self.cancelled = cancelled
        self.admission = None
        #: #627: why the Work refused this call's turn - the budget code (#617) its admission or Stop/deadline
        #: check gave - so a refusal is never read as an unavailable engine; None when not refused.
        self.refused = None
        # #1418: the outcome judgment may spend the turn the Work holds for it.
        self.reserve = bool(reserve)
        # #1760: one of Still's own authority/bookkeeping judgments made while serving a tool call; it
        # spends the Work's host-judgment counter, never the turns plans, workers and the outcome need.
        self.host = bool(host)
        # The size bound adapters enforce before any provider call.  A caller
        # may widen it for one context whose owner-authored fact must not be
        # cut (#657: the owner's whole request); every other fact stays bounded.
        self.max_chars = int(max_chars)

    def too_large(self, rendered=None):
        """Whether the rendered facts exceed this context's bound."""
        return len(self.render() if rendered is None else rendered) > self.max_chars

    def render(self):
        return '\n'.join(f'{label}: {value}' for label, value in self.facts.items())

    def is_cancelled(self):
        return bool(self.cancelled and self.cancelled())

    def admit(self):
        """Called once by an adapter immediately before its provider request.

        Configuration/shape refusal costs no model call. A transport attempt,
        including failure, spends the host allowance before leaving the process.
        """
        try:
            if self.is_cancelled():return False
            if self.admission is not None:self.admission()
            return True
        except Exception as exc:
            # #627: the Work budget's refusal keeps its code (``ToolError.code``) for the caller.
            code = getattr(exc, 'code', None)
            if isinstance(code, str) and code:self.refused = code
            return False


class DecisionConfidence:
    """How sure the provider said it was, and which route/provider that was.

    ``probability`` is the provider's own number; calibration is a property
    measured per provider, never assumed here.  ``model`` is the requested /
    configured identity and ``observed_model`` what the provider reported
    (empty when it reported nothing), kept apart so neither is presented as
    the other.  ``route``, ``engine`` and ``model_policy`` name the
    DecisionEngine route (#580) - never the Work-execution route.
    """

    __slots__ = ('probability', 'provider', 'model', 'observed_model', 'elapsed_seconds',
                 'route', 'engine', 'model_policy', 'sent', 'destination', 'cloud_profile', 'effort', 'delivery', 'failure')

    def __init__(self, probability=None, *, provider='', model='', observed_model='', elapsed_seconds=None,
                 route='', engine='', model_policy='', sent=None, destination='', cloud_profile='', effort=None,
                 failure=''):
        self.probability = probability
        #: #211: a CLI judgment on a cloud provider profile names where it went and which
        #: profile revision; empty on the subscription and for other routes.
        self.destination, self.cloud_profile = destination, cloud_profile
        self.provider, self.model, self.observed_model = provider, model, observed_model
        self.elapsed_seconds = elapsed_seconds
        self.route, self.engine, self.model_policy = route, engine, model_policy
        self.effort = effort
        #: #805 review: whether the adapter started a call on its transport (an HTTP
        #: request, a CLI process).  False when it answered before one; None when
        #: the engine does not report it (a caller counting calls counts it).
        self.sent = sent
        #: #1425: whether the provider received the request (``providers.DELIVERIES``): ``received``
        #: only on response evidence.  None: not known beyond ``sent`` (read as ``unknown`` when sent).
        self.delivery = None
        # #1502: the fixed failure label of a non-answer, never provider or CLI text.
        self.failure = failure


# NOT_REPORTED (imported from ``providers``) is recorded when a provider/CLI
# did not report the model it used; the requested model is never copied into
# the observed field.


class _Decision:
    __slots__ = ('outcome', 'confidence')

    def __init__(self, outcome, confidence=None):
        self.outcome = outcome
        self.confidence = confidence or DecisionConfidence()

    @property
    def decided(self):
        return self.outcome == OUTCOME_DECIDED


class BinaryDecision(_Decision):
    __slots__ = ('answer', 'gap', 'note', 'dimensions', 'retry_warranted', 'not_done', 'abstains')

    def __init__(self, outcome, answer=None, confidence=None, gap='', note=None, dimensions=None, retry_warranted=None,
                 not_done=None, abstains=False):
        super().__init__(outcome, confidence)
        #: #1124: the question offered an explicit undecided answer (``answer: null``), so a decided
        #: true/false is the engine's verdict rather than a forced choice (``DecisionPolicy.binary``).
        self.abstains = bool(abstains)
        #: #674: from ``judge_explained`` only: what the gap and note report as not done (``recorded_effects``
        #: ids and ``other``); None when the engine did not answer it.
        self.not_done = (tuple(str(item) for item in not_done) if isinstance(not_done, (list, tuple)) else None) \
            if outcome == OUTCOME_DECIDED and isinstance(answer, bool) else None
        self.answer = answer if outcome == OUTCOME_DECIDED else None
        self.dimensions = dict(dimensions or {}) if outcome == OUTCOME_DECIDED else {}
        self.retry_warranted = retry_warranted if outcome == OUTCOME_DECIDED and answer is False else False
        #: #1451: from ``judge_explained`` only: what makes the proposition false, in owner words.
        self.gap = str(gap or '') if outcome == OUTCOME_DECIDED and answer is False else ''
        #: #1459: from ``judge_explained`` only: the line the owner reads about what stays open ('' when the
        #: reply already says it); None when the engine did not answer it.
        # #631: the owner line survives either decided verdict.
        self.note = (str(note or '') if note is not None else None) if outcome == OUTCOME_DECIDED and isinstance(answer, bool) else None


class SelectionDecision(_Decision):
    __slots__ = ('choice', 'candidates')

    def __init__(self, outcome, choice=None, candidates=(), confidence=None):
        super().__init__(outcome, confidence)
        self.candidates = tuple(candidates)
        self.choice = choice if outcome == OUTCOME_DECIDED else None


class SelectionSetDecision(_Decision):
    """Which of the declared candidates apply (zero or more)."""
    __slots__ = ('choices', 'candidates')

    def __init__(self, outcome, choices=None, candidates=(), confidence=None):
        super().__init__(outcome, confidence)
        self.candidates = tuple(candidates)
        self.choices = frozenset(choices or ()) if outcome == OUTCOME_DECIDED else None


class StructuredDecision(_Decision):
    """One answer shaped by a caller-declared JSON schema (#710).

    ``data`` is the parsed object without the provider's ``confidence``;
    only a ``decided`` outcome carries it.  What the fields mean, and whether
    they may be acted on, is the caller's deterministic validation.
    """
    __slots__ = ('data',)

    def __init__(self, outcome, data=None, confidence=None):
        super().__init__(outcome, confidence)
        self.data = dict(data) if outcome == OUTCOME_DECIDED and isinstance(data, dict) else None


class ScoreDecision(_Decision):
    __slots__ = ('score', 'scale')

    def __init__(self, outcome, score=None, scale=(0, 1), confidence=None):
        super().__init__(outcome, confidence)
        self.scale = tuple(scale)
        self.score = score if outcome == OUTCOME_DECIDED else None


# --- the contract ------------------------------------------------------------
class DecisionEngine:
    """Provider-independent judgment interface.  Implementations answer;
    they never act."""

    def judge(self, context, proposition):
        """Is ``proposition`` true of ``context``?  -> BinaryDecision"""
        raise NotImplementedError

    def judge_explained(self, context, proposition):
        """``judge``, and when false, what makes it false (``BinaryDecision.gap``, #1451).

        One call, the same kind and allowance as ``judge``.  An engine that
        cannot state the gap answers the bare verdict (an empty gap).
        """
        return self.judge(context, proposition)

    def choose(self, context, candidates, question):
        """Which of ``candidates`` answers ``question``?  -> SelectionDecision.
        ``NO_CANDIDATE`` is always an admissible choice."""
        raise NotImplementedError

    def score(self, context, question, scale=(0, 1)):
        """Rate ``context`` against ``question`` on ``scale``.  -> ScoreDecision"""
        raise NotImplementedError

    def choose_many(self, context, candidates, question):
        """Which of ``candidates`` (zero or more) answer ``question``?
        -> SelectionSetDecision.  An engine that cannot answer a multi-selection
        says so: the default is an explicit non-answer marked
        ``MULTI_SELECTION_UNSUPPORTED``, never a guess."""
        return SelectionSetDecision(OUTCOME_UNAVAILABLE, candidates=candidates,
                                    confidence=DecisionConfidence(engine=MULTI_SELECTION_UNSUPPORTED))

    def structured(self, context, question, schema, valid=None):
        """One answer shaped by ``schema`` (a JSON-schema object whose
        properties the caller declares; ``confidence`` is added by the
        adapter).  -> StructuredDecision.  ``valid`` is an optional shape
        check over the parsed object.  An engine that cannot answer says so:
        the default is an explicit non-answer marked ``STRUCTURED_UNSUPPORTED``.
        """
        return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(engine=STRUCTURED_UNSUPPORTED,
                                                                                     sent=False))


class UnavailableDecisionEngine(DecisionEngine):
    """No provider: every judgment is explicitly unavailable."""

    def __init__(self, reason='not-configured'):
        self.reason = reason

    def judge(self, context, proposition):
        return BinaryDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(failure=self.reason, sent=False))

    def choose(self, context, candidates, question):
        return SelectionDecision(OUTCOME_UNAVAILABLE, candidates=candidates,
                                 confidence=DecisionConfidence(failure=self.reason, sent=False))

    def score(self, context, question, scale=(0, 1)):
        return ScoreDecision(OUTCOME_UNAVAILABLE, scale=scale,
                             confidence=DecisionConfidence(failure=self.reason, sent=False))

    def choose_many(self, context, candidates, question):
        return SelectionSetDecision(OUTCOME_UNAVAILABLE, candidates=candidates,
                                    confidence=DecisionConfidence(engine=MULTI_SELECTION_UNSUPPORTED, sent=False,
                                                                  failure=self.reason))

    def structured(self, context, question, schema, valid=None):
        return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(engine=STRUCTURED_UNSUPPORTED,
                                                                                     sent=False, failure=self.reason))


class RoutedDecisionEngine(DecisionEngine):
    """Delegates each judgment to the engine of the currently active route.

    ``resolve`` returns a ``DecisionEngine`` and is consulted per judgment,
    so an owner route change applies to the next judgment without a
    restart.  Callers keep depending on this one contract (#580); they never
    branch on the route.
    """

    def __init__(self, resolve, *, budget=None):
        self.resolve = resolve
        self._budget = budget

    @property
    def work_budget(self):
        """The host's current execution scope, not the audited source Work."""
        return self._budget() if self._budget is not None else None

    def _engine(self, context):
        budget = self.work_budget
        if budget is not None:
            # #673 owner decision: a peer's planning/judgment CLI must also
            # exclude ambient instructions before it can write a worker brief.
            context.peer_store_root = getattr(budget, 'peer_store_root', None)
            host = getattr(budget, 'spend_host_judgment', None) if context.host else None
            context.admission = (host if host is not None else
                                 (lambda: budget.spend_turn(reserve=True)) if context.reserve else budget.spend_turn)
            cancelled = context.cancelled

            def stopped():
                if cancelled and cancelled():
                    return True
                # #627: a Stop, deadline or lapsed budget keeps its code for the caller.
                reason = budget.interrupted()
                if reason:
                    context.refused = str(reason)
                return bool(reason)
            context.cancelled = stopped
        return self.resolve()

    def judge(self, context, proposition):
        return self._engine(context).judge(context, proposition)

    def judge_explained(self, context, proposition):
        engine = self._engine(context)
        method = getattr(engine, 'judge_explained', None)
        return (method or engine.judge)(context, proposition)

    def choose(self, context, candidates, question):
        return self._engine(context).choose(context, candidates, question)

    def score(self, context, question, scale=(0, 1)):
        return self._engine(context).score(context, question, scale)

    def choose_many(self, context, candidates, question):
        return self._engine(context).choose_many(context, candidates, question)

    def structured(self, context, question, schema, valid=None):
        engine = self._engine(context)
        method = getattr(engine, 'structured', None)
        if method is None:
            return DecisionEngine.structured(self, context, question, schema, valid)
        return method(context, question, schema, valid)


class FixtureDecisionEngine(DecisionEngine):
    """Scripted answers for tests and fixture-backed acceptance.

    Each script is a callable receiving the same arguments as the contract
    method and returning a decision, or ``None`` for unavailable.  It is a
    test double for a provider, not a production fallback.

    A ``structured`` schema the strict transports refuse is refused here too (#1935), so a test never passes on a
    request the owner's route answers with HTTP 400.
    """

    def __init__(self, judge=None, choose=None, score=None, choose_many=None, structured=None):
        self._judge, self._choose, self._score, self._choose_many = judge, choose, score, choose_many
        self._structured = structured
        self.asked = []

    def judge(self, context, proposition):
        if not context.admit():return UnavailableDecisionEngine().judge(context, proposition)
        self.asked.append(('judge', context, proposition))
        result = self._judge(context, proposition) if self._judge else None
        return result if result is not None else BinaryDecision(OUTCOME_UNAVAILABLE)

    def choose(self, context, candidates, question):
        if not context.admit():return UnavailableDecisionEngine().choose(context, candidates, question)
        self.asked.append(('choose', context, tuple(candidates), question))
        result = self._choose(context, candidates, question) if self._choose else None
        return result if result is not None else SelectionDecision(OUTCOME_UNAVAILABLE, candidates=candidates)

    def score(self, context, question, scale=(0, 1)):
        if not context.admit():return UnavailableDecisionEngine().score(context, question, scale)
        self.asked.append(('score', context, question, scale))
        result = self._score(context, question, scale) if self._score else None
        return result if result is not None else ScoreDecision(OUTCOME_UNAVAILABLE, scale=scale)

    def choose_many(self, context, candidates, question):
        if not context.admit():return UnavailableDecisionEngine().choose_many(context, candidates, question)
        self.asked.append(('choose_many', context, tuple(candidates), question))
        result = self._choose_many(context, candidates, question) if self._choose_many else None
        return result if result is not None else SelectionSetDecision(OUTCOME_UNAVAILABLE, candidates=candidates)

    def structured(self, context, question, schema, valid=None):
        # A fixture without a structured script is an engine that cannot
        # answer one; it is not recorded in ``asked`` (#710), so scripts
        # written for the other judgments see exactly the calls they did.
        # #1757: like the contract's default it sends nothing, so it spends no
        # Work turn either.
        if self._structured is None:
            return DecisionEngine.structured(self, context, question, schema, valid)
        if not context.admit():return UnavailableDecisionEngine().structured(context, question, schema, valid)
        gap = strict_schema_gap(schema)
        if gap:
            raise ValueError(f'{context.purpose}: a strict route refuses this schema at {gap} (list every property in required)')
        self.asked.append(('structured', context, question, schema))
        result = self._structured(context, question, schema)
        return result if result is not None else StructuredDecision(OUTCOME_UNAVAILABLE)


def fixture_confidence(probability=1.0):
    return DecisionConfidence(probability, provider='fixture', model='fixture', observed_model='fixture')


# --- deterministic policy ----------------------------------------------------
class DecisionPolicy:
    """Still-owned thresholds.  Turns a decision into what policy may act on.

    Thresholds live here, in configuration Still controls, never in a
    provider adapter.  A missing probability counts as not confident.
    """

    def __init__(self, binary_threshold=0.75, selection_threshold=0.6):
        self.binary_threshold = float(binary_threshold)
        self.selection_threshold = float(selection_threshold)

    @staticmethod
    def _confident(decision, threshold):
        probability = decision.confidence.probability
        return (isinstance(probability, (int, float)) and not isinstance(probability, bool)
                and probability >= threshold)

    def confident_selection(self, decision):
        """True when a decided selection met the threshold (whatever was chosen)."""
        return decision.decided and self._confident(decision, self.selection_threshold)

    def _binary_decided(self, decision):
        """Whether a binary answer is a verdict policy may act on (#1124).

        A judgment whose answer space has an explicit undecided answer (``decision.abstains``)
        says undecided itself, so its decided true/false is taken at its word: the verbalized
        confidence is the model's own number, not calibrated across routes, and one fixed
        threshold discarded one route's decided answers.  Only an answer its own number does
        not favour (one half or less) is not a verdict.  A judgment forced to pick true or
        false has no other way to abstain, so it keeps ``binary_threshold``.
        """
        if not decision.decided or decision.answer is None:
            return False
        if getattr(decision, 'abstains', False):
            probability = decision.confidence.probability
            return (isinstance(probability, (int, float)) and not isinstance(probability, bool)
                    and probability > 0.5)
        return self._confident(decision, self.binary_threshold)

    def binary(self, decision):
        """'yes' / 'no' when the answer is a verdict (``_binary_decided``), else 'unknown'."""
        if not self._binary_decided(decision):
            return 'unknown'
        return 'yes' if decision.answer else 'no'

    def selection_set(self, decision):
        """The chosen subset (possibly empty) when decided with enough
        confidence and every choice is a declared candidate, else None."""
        if not decision.decided or decision.choices is None or not self._confident(decision, self.selection_threshold):
            return None
        if not decision.choices <= set(decision.candidates):
            return None
        return frozenset(decision.choices)

    def confident_binary(self, decision):
        """True when a decided answer met the binary threshold."""
        return decision.decided and self._confident(decision, self.binary_threshold)

    def structured(self, decision):
        """The answered object when decided with enough confidence, else None (#710).

        Uses the selection threshold: a structured answer is a choice among
        declared options plus text the caller validates.
        """
        if not decision.decided or decision.data is None or not self._confident(decision, self.selection_threshold):
            return None
        return dict(decision.data)

    def selection(self, decision):
        """The chosen candidate, or None (including an explicit none-of-these)."""
        if not decision.decided or not self._confident(decision, self.selection_threshold):
            return None
        if decision.choice == NO_CANDIDATE or decision.choice not in decision.candidates:
            return None
        return decision.choice


# --- the model-backed adapters ----------------------------------------------
DEFAULT_DECISION_MODEL = 'gpt-6-luna'
DEFAULT_DECISION_PROVIDER = {'provider': 'openai', 'endpoint': 'https://api.openai.com/v1',
                             'model': DEFAULT_DECISION_MODEL}

DECISION_SYSTEM = prompt('decision_system')
_SYSTEM = DECISION_SYSTEM

_DECIDE_TOOL = 'decide'

#: The route labels an adapter reports in provenance (#580).
ROUTE_DIRECT_API = 'direct_api'
ROUTE_JEV = 'jev'
ROUTE_SUBSCRIPTION_CLI = 'subscription_cli'


class SchemaDecisionEngine(DecisionEngine):
    """The contract mapped onto one JSON-schema-shaped answer per judgment.

    ``judge``/``choose``/``score`` declare the answer schema and a shape
    check; a subclass's ``_ask`` obtains one structured answer from its
    transport (a model tool call, a subscription CLI's structured output).
    Every adapter therefore returns the same Still-owned typed envelopes,
    and provider vocabulary stays inside ``_ask``.
    """

    route_label = ''

    def __init__(self, *, audit=None, now=time.time):
        self.audit, self.now = audit, now

    # -- contract -----------------------------------------------------------
    def judge(self, context, proposition):
        schema = {'type': 'object', 'additionalProperties': False,
                  'properties': {'answer': {'type': 'boolean'},
                                 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}},
                  'required': ['answer', 'confidence']}
        outcome, data, confidence = self._ask(context, 'judge', f'Proposition: {proposition}', schema,
                                              lambda d: isinstance(d.get('answer'), bool))
        return BinaryDecision(outcome, data.get('answer'), confidence)

    def judge_explained(self, context, proposition):
        dimensions = ('purpose', 'fulfillment', 'claims', 'continuity', 'retry_value')
        schema = {'type': 'object', 'additionalProperties': False,
                  'properties': {'answer': {'type': ['boolean', 'null']}, 'gap': {'type': 'string'}, 'note': {'type': 'string'},
                                 'dimensions': {'type': 'object', 'additionalProperties': False,
                                                'properties': {key: {'type': 'string'} for key in dimensions},
                                                'required': list(dimensions)},
                                 'retry_warranted': {'type': 'boolean'},
                                 'not_done': {'type': 'array', 'items': {'type': 'string'}},
                                 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}},
                  'required': ['answer', 'gap', 'note', 'dimensions', 'retry_warranted', 'not_done', 'confidence']}
        # Older engines can still supply the bare explained verdict (#1451). When supplied,
        # dimension and retry fields must have their declared shapes; no extra judgment follows.
        def valid(data):
            return ('answer' in data and (data['answer'] is None or isinstance(data['answer'], bool))
                    and isinstance(data.get('gap'), str)
                    and ('dimensions' not in data or isinstance(data['dimensions'], dict)
                         and set(data['dimensions']) == set(dimensions)
                         and all(isinstance(value, str) for value in data['dimensions'].values()))
                    and ('retry_warranted' not in data or isinstance(data['retry_warranted'], bool))
                    and ('not_done' not in data or isinstance(data['not_done'], list)
                         and all(isinstance(item, str) for item in data['not_done'])))
        outcome, data, confidence = self._ask(context, 'judge', f'Proposition: {proposition}\n{GAP_INSTRUCTION}\n\n'+prompt('voice'),
                                              schema, valid)
        note = data.get('note')
        return BinaryDecision(outcome, data.get('answer'), confidence, gap=' '.join(str(data.get('gap') or '').split()),
                              note=' '.join(note.split()) if isinstance(note, str) else None,
                              dimensions=data.get('dimensions'), retry_warranted=data.get('retry_warranted'),
                              not_done=data.get('not_done'), abstains=True)

    def choose(self, context, candidates, question):
        options = [*dict.fromkeys(str(c) for c in candidates), NO_CANDIDATE]
        schema = {'type': 'object', 'additionalProperties': False,
                  'properties': {'choice': {'type': 'string', 'enum': options},
                                 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}},
                  'required': ['choice', 'confidence']}
        outcome, data, confidence = self._ask(
            context, 'choose', f'Question: {question}\nChoose exactly one of: {", ".join(options)}', schema,
            lambda d: d.get('choice') in options)
        return SelectionDecision(outcome, data.get('choice'), candidates, confidence)

    def score(self, context, question, scale=(0, 1)):
        low, high = float(scale[0]), float(scale[1])
        schema = {'type': 'object', 'additionalProperties': False,
                  'properties': {'score': {'type': 'number', 'minimum': low, 'maximum': high},
                                 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}},
                  'required': ['score', 'confidence']}
        outcome, data, confidence = self._ask(
            context, 'score', f'Question: {question}\nScore from {low:g} to {high:g}.', schema,
            lambda d: isinstance(d.get('score'), (int, float)) and not isinstance(d.get('score'), bool)
            and low <= d.get('score') <= high)
        return ScoreDecision(outcome, data.get('score'), (low, high), confidence)

    def choose_many(self, context, candidates, question):
        options = [*dict.fromkeys(str(c) for c in candidates)]
        schema = {'type': 'object', 'additionalProperties': False,
                  # No `uniqueItems`: not every structured-output transport
                  # accepts it; uniqueness is checked after parsing below.
                  'properties': {'choices': {'type': 'array', 'items': {'type': 'string', 'enum': options},
                                             'maxItems': len(options)},
                                 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}},
                  'required': ['choices', 'confidence']}
        outcome, data, confidence = self._ask(
            context, 'choose_many',
            f'Question: {question}\nList every candidate that applies (possibly none) from: {", ".join(options)}',
            schema, lambda d: isinstance(d.get('choices'), list) and all(c in options for c in d['choices'])
            and len(set(d['choices'])) == len(d['choices']))
        return SelectionSetDecision(outcome, data.get('choices'), candidates, confidence)

    def structured(self, context, question, schema, valid=None):
        # The caller's object schema plus the confidence every answer carries.
        properties = dict(schema.get('properties') or {})
        properties['confidence'] = {'type': 'number', 'minimum': 0, 'maximum': 1}
        required = [*[name for name in schema.get('required') or () if name != 'confidence'], 'confidence']
        declared = {'type': 'object', 'additionalProperties': False, 'properties': properties, 'required': required}
        names = set(properties)
        response_required = (set(required) - (getattr(schema, 'optional', frozenset()) & set(schema.get('properties') or {}))) | {'confidence'}

        def shape(data):
            if set(data) - names or any(name not in data for name in response_required):
                return False
            answer = {key: unquoted_empty(value) for key, value in data.items() if key != 'confidence'}
            return bool(valid(answer)) if valid else True
        outcome, data, confidence = self._ask(context, 'structured', f'Question: {question}', declared, shape)
        answer = {key: unquoted_empty(value) for key, value in data.items() if key != 'confidence'}
        return StructuredDecision(outcome, answer, confidence)

    def _ask(self, context, kind, question, schema, valid):  # pragma: no cover - interface
        raise NotImplementedError

    # -- shared checks and the audit record -----------------------------------
    @staticmethod
    def _checked(data, confidence, valid):
        """``decided`` only when the answer fits the schema and carries a probability."""
        probability = confidence.probability
        if not isinstance(data, dict) or not isinstance(probability, (int, float)) \
                or isinstance(probability, bool) or not 0 <= probability <= 1 or not valid(data):
            return OUTCOME_MALFORMED
        return OUTCOME_DECIDED

    #: The decided value an audit record keeps.  A ``structured`` answer
    #: (#710) may carry owner-derived text, so none of it is kept.
    _ANSWER_FIELD = {'judge': 'answer', 'choose': 'choice', 'score': 'score', 'choose_many': 'choices',
                     'structured': None}

    def _done(self, context, kind, outcome, data, confidence, started, failure='', diagnostics=None, sent=False,
              timing=None, usage=None, delivery=None):
        confidence.elapsed_seconds = round(self.now() - started, 3)
        confidence.sent = bool(sent)
        confidence.delivery = delivery if sent else DELIVERY_NOT_SENT
        confidence.failure = failure if outcome != OUTCOME_DECIDED else ''
        if self.audit:
            record = audit_record(context, kind, outcome, data, confidence, self.now(), failure, diagnostics)
            # #309 L3: process moments of a CLI judgment, numbers or None only, never content.
            if timing is not None:
                record['cli_timing'] = {key: value for key, value in timing.items()
                                        if value is None or isinstance(value, (int, float)) and not isinstance(value, bool)}
            # #1139: the provider's reported token counts for this call, numbers only.
            if usage:
                record['api_usage'] = {key: value for key, value in usage.items()
                                       if isinstance(value, (int, float)) and not isinstance(value, bool)}
            self.audit(record)
        return outcome, data if isinstance(data, dict) else {}, confidence


_ANSWER_FIELD = SchemaDecisionEngine._ANSWER_FIELD


#: #797: content-free failure diagnostics an adapter may add to its record:
#: the CLI exit code, the provider's structured HTTP-like status and where the
#: last error came from.  Numbers and fixed labels only, never text.
AUDIT_DIAGNOSTIC_FIELDS = ('exit_code', 'provider_status', 'error_source')
ERROR_SOURCES = frozenset({'provider-error', 'stderr', 'none'})


def audit_record(context, kind, outcome, data, confidence, at, failure='', diagnostics=None):
    """One small, content-free record of a judgment (shared by every adapter).

    The decided value is a bool, a declared candidate name or a number -
    never owner content.  #580: which DecisionEngine route answered, under
    which model policy; the requested and observed model stay separate and
    an unreported model is recorded as ``not reported``.  #797: a failed call
    may add ``AUDIT_DIAGNOSTIC_FIELDS`` (integers and a fixed label, never
    provider or CLI text); any other key or value is dropped.
    """
    field = _ANSWER_FIELD.get(kind)
    answer = data.get(field) if field and outcome == OUTCOME_DECIDED and isinstance(data, dict) else None
    record = {'at': at, 'kind': kind, 'purpose': context.purpose, 'outcome': outcome,
              'answer': answer,
              'confidence': confidence.probability, 'provider': confidence.provider,
              'model': confidence.model, 'observed_model': confidence.observed_model or NOT_REPORTED,
              'elapsed_seconds': confidence.elapsed_seconds,
              'route': confidence.route, 'engine': confidence.engine,
              'model_policy': confidence.model_policy, 'requested_model': confidence.model or ''}
    # #1745: the size of what this call sent (its rendered facts), a number only.
    if confidence.sent is True:
        record['context_chars'] = len(context.render())
    if confidence.sent is True and isinstance(context.context_messages, int):
        record['context_messages'] = context.context_messages
    # #1425: whether the provider received it (``received`` only on response evidence), so the
    # information-use record names a recipient only when it did.
    record['delivery'] = (confidence.delivery if confidence.delivery in DELIVERIES
                          else DELIVERY_UNKNOWN if confidence.sent else DELIVERY_NOT_SENT)
    if confidence.sent is True:
        from .memory_service import conversation_block_refs
        refs=[]
        for value in context.facts.values():
            for ref in conversation_block_refs(value):
                if ref not in refs:refs.append(ref)
        if refs:record['earlier_exchanges']=refs
    # #211: the cloud provider destination and profile revision of a CLI judgment, never a credential.
    if getattr(confidence, 'destination', ''):
        record['destination'] = confidence.destination
    if getattr(confidence, 'cloud_profile', ''):
        record['cloud_profile'] = confidence.cloud_profile
    if confidence.sent and getattr(confidence, 'effort', None):
        record['effort'] = confidence.effort
    if failure:
        record['failure'] = failure
    for name in AUDIT_DIAGNOSTIC_FIELDS:
        value = (diagnostics or {}).get(name)
        if name == 'error_source' and value in ERROR_SOURCES \
                or name != 'error_source' and isinstance(value, int) and not isinstance(value, bool):
            record[name] = value
    return record


def valid_api_effort(value):
    """An effort the shared model adapter sends (``providers.validate_model`` keeps only these)."""
    from .decision_adapters import valid_effort

    return isinstance(value, str) and valid_effort(value)


class ModelDecisionEngine(SchemaDecisionEngine):
    """The direct-API adapter: one model tool call per judgment.

    ``adapter`` is the repository's ``ModelAdapter``; ``route`` returns
    ``(config, key)`` for the configured decision provider, or ``None`` when
    no provider is configured - in which case no call is made and the
    decision is unavailable.  ``audit`` receives one small record per
    judgment (outcome, confidence, route/provider identity, timing); no
    reasoning text is ever recorded.
    """

    route_label = ROUTE_DIRECT_API

    def __init__(self, adapter, route, *, timeout=20.0, audit=None, now=time.time, strongest_model=None):
        super().__init__(audit=audit, now=now)
        self.adapter, self.route, self.timeout = adapter, route, timeout
        #: #1071: the route's most capable qualified model, for a context that asks for it.
        self.strongest_model = strongest_model

    def _ask(self, context, kind, question, schema, valid):
        """Return (outcome, parsed arguments, confidence) for one judgment.

        ``valid`` checks the answer's shape; a provider answer that does not
        fit the declared schema is ``malformed`` and carries no answer.
        """
        started = self.now()
        resolved = self.route() if self.route else None
        if not resolved:
            return self._done(context, kind, OUTCOME_UNAVAILABLE, {}, DecisionConfidence(route=self.route_label),
                              started, 'not-configured')
        config, key = resolved
        stronger = bool(getattr(context, 'qualified_strongest', False) and isinstance(config, dict)
                        and isinstance(self.strongest_model, str) and self.strongest_model
                        and self.strongest_model != config.get('model'))
        if stronger:
            config = {**config, 'model': self.strongest_model}
        effort = config.get('effort') if isinstance(config, dict) else None
        try:
            config = validate_model(config)
        except ValueError:
            return self._done(context, kind, OUTCOME_UNAVAILABLE, {}, DecisionConfidence(route=self.route_label),
                              started, 'invalid-configuration')
        identity = dict(provider=config['provider'], model=config['model'], route=self.route_label,
                        engine=config['provider'],
                        # #1425: the host the judgment is sent to, so the information-use record names
                        # its provider even when ``provider`` is a compatible endpoint.
                        destination=urlsplit(str(config.get('endpoint') or '')).hostname or '')
        effort_options = {}
        if valid_api_effort(effort):
            effort_options['effort'] = identity['effort'] = effort
        if context.is_cancelled():
            return self._done(context, kind, OUTCOME_CANCELLED, {}, DecisionConfidence(**identity), started)
        rendered = context.render()
        if context.too_large(rendered):
            return self._done(context, kind, OUTCOME_REJECTED, {}, DecisionConfidence(**identity), started)
        # #1139: the judgment instructions are fixed, so the Anthropic request caches them (and the
        # tool before them) for an hour.
        messages = [{'role': 'system', 'content': _SYSTEM, STATIC_PREFIX_KEY: len(_SYSTEM)},
                    {'role': 'user', 'content': f'Purpose: {context.purpose}\n{rendered}\n\n{question}'}]
        tools = [{'type': 'function', 'function': {'name': _DECIDE_TOOL, 'description': 'Record the judgment.',
                                                   'parameters': schema}}]
        if not context.admit():
            return self._done(context, kind, OUTCOME_CANCELLED, {}, DecisionConfidence(**identity), started,
                              context.refused or '', sent=False)
        try:
            # The effort rides in the config; the shared adapter sends it in each provider's own field (#1051).
            message, observed = self.adapter.tool_turn({**config, **effort_options}, key, messages, tools,
                                                       tool_choice='required', timeout=self.timeout,
                                                       report_observed=True)
        except ProviderError as exc:
            if stronger and exc.status in (400, 404):
                # The qualification passed this model; a provider that now refuses it leaves the route model.
                context.qualified_strongest = False
                return self._ask(context, kind, question, schema, valid)
            outcome = OUTCOME_TIMEOUT if exc.status == 'timeout' else OUTCOME_REJECTED if exc.status in (400, 413) else OUTCOME_UNAVAILABLE
            failure = 'auth' if exc.status in (401, 403) else 'usage-limit' if exc.status == 429 else ''
            return self._done(context, kind, outcome, {}, DecisionConfidence(**identity), started, failure, sent=True,
                              delivery=delivery_of(exc))
        except ValueError:
            # The adapter refuses a configuration it cannot call (for example
            # a provider that requires a key).  Nothing was sent.
            return self._done(context, kind, OUTCOME_UNAVAILABLE, {}, DecisionConfidence(**identity), started,
                              'not-configured')
        data = self._arguments(message)
        confidence = DecisionConfidence(data.get('confidence') if isinstance(data, dict) else None,
                                        observed_model=observed if isinstance(observed, str) else '', **identity)
        outcome = self._checked(data, confidence, valid)
        usage = getattr(self.adapter, 'last_usage', None)
        return self._done(context, kind, outcome, data if outcome == OUTCOME_DECIDED else {}, confidence, started,
                          sent=True, usage=usage if isinstance(usage, dict) else None, delivery=DELIVERY_RECEIVED)

    @staticmethod
    def _arguments(message):
        """The `decide` call's arguments, or None when the provider did not make one."""
        calls = message.get('tool_calls') if isinstance(message, dict) else None
        if not isinstance(calls, list) or not calls:
            return None
        call = calls[0]
        try:
            if call['function']['name'] != _DECIDE_TOOL:
                return None
            return json.loads(call['function']['arguments'])
        except (KeyError, TypeError, ValueError):
            return None
