"""#1601: check a candidate working lesson or owner skill by re-asking this owner's own past requests.

Optional and off by default (``owner_model`` controls ``replay`` and ``replay_runs``).  While it is
on, a look-back lesson ``add``/``update`` and an owner skill whose Work reached its outcome are held
as candidates here instead of becoming current at once.  In the night window, after the look back,
one candidate is checked: a few of the owner's recent requests are asked again, interleaved, with
the current text (base), with the candidate, and with the current text once more (equal retries),
each in a Work of its own whose request key marks it a replay (``KEY_PREFIX``).  The runs are graded
from their records and one judgment each through the owner's judgment route, and the one adoption
rule (``arm_verdict``) decides: ``preferred`` makes the candidate current through the existing paths
(``WorkingLessons.apply``, ``ProcedureLibrary.settle_candidate``), ``rejected`` drops it, anything
else keeps it held for a later night and, after ``MAX_ATTEMPTS`` nights or ``HOLD_SECONDS``, lets it
through as it would have gone without replay (replay never blocks more strongly than today without
evidence).

A replay Work never changes anything (C8, C17): ``tool_refusal`` admits only effect-free reads; a
refused call is recorded ``withheld`` and never sent; ``code_run`` runs with no approvals object; the
Work has no conversation surface, asks no one, settles no approval and writes no Memory, lesson,
skill or schedule; and the payment gate reads a replay as a run Still set up, so it never pays even
with payment autonomy on.

Core code never reads a lesson's or skill's text: it stores, overlays and compares (C16).  Design:
``docs/design/owner-replay-verification-1601.en.md``.
"""
import json
import time
import uuid

from . import arm_verdict
from .manifests import HOST_TOOLS, WRITE_ACTIONS

#: The request key prefix of a replay Work: ``replay:<comparison id>:<run index>``.
KEY_PREFIX = 'replay:'
#: The channel of a replay Work: no conversation surface has it, so nothing is ever delivered.
CHANNEL = 'replay'
#: The code of a call a replay refused; the tool event status is ``withheld``.
WITHHELD_CODE = 'replay_withheld'
WITHHELD_STATUS = 'withheld'
#: A recorded effect that changed something outside Still (a connector or API call), so the Work is not replayed.
CHANGED_EFFECTS = frozenset({'mutate', 'payment'})
EVENT_TOOL = 'replay'

#: Host reads that still reach the owner or leave a file: refused in a replay.
OWNER_STEP_READS = frozenset({'browser_sign_in', 'public_download'})
#: A browser page load the model declared as only reading or navigating.
PAGE_LOAD_EFFECTS = frozenset({'read', 'navigate'})

ARMS = ('base', 'candidate', 'retries')
SPLIT_MISSES, SPLIT_KEPT = 'misses', 'kept'
EPOCHS = 3
MISS_SOURCES = 2
KEPT_SOURCES = 1
#: Nights a candidate is checked before it goes through as it would have without replay.
MAX_ATTEMPTS = 3
#: The longest a candidate waits for a check (inside the owner skill candidate's own lifetime).
HOLD_SECONDS = 6 * 86400
#: The window of past requests a replay reads (the look back's earlier days).
SOURCE_DAYS = 7
#: The longest one replay Work may take before the night stops waiting for it.
RUN_SECONDS = 15 * 60
TARGET = 'passed'
#: The evals CLI defaults: nothing lost on ``passed``; 0.05 on the observed checks.
TOLERANCES = {'passed': 0.0, 'not_failed': 0.05, 'delivered': 0.05}
MEASURES = tuple(dict.fromkeys((TARGET, *TOLERANCES)))
MISS_OUTCOMES = ('failed', 'corrected', 'retried')

KIND_LESSON, KIND_SKILL = 'lesson', 'skill'
HELD, APPLIED, DROPPED = 'held', 'applied', 'dropped'
#: Outcomes of one comparison besides the rule's three verdicts.
NO_ROOM, NOT_REPLAYABLE, BUDGET, CANCELLED = 'no_room', 'not_replayable', 'budget', 'cancelled'
RELEASED = 'released'
#: A candidate with no evidence either way goes through as it would have without replay.
NOT_SHOWN = 'not shown better or worse'
NO_MISS_REASON = 'no earlier miss of this owner can be asked again'
BUDGET_REASON = 'the whole round does not fit the night budget'

DDL = '''
CREATE TABLE IF NOT EXISTS owner_replay_candidates(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, reason TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS owner_replay_candidates_state ON owner_replay_candidates(state, created);
CREATE TABLE IF NOT EXISTS owner_replay_comparisons(
  id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, anchor_work TEXT, created REAL NOT NULL, finished REAL,
  verdict TEXT, reasons TEXT NOT NULL DEFAULT '[]', runs INTEGER NOT NULL DEFAULT 0,
  judgments INTEGER NOT NULL DEFAULT 0, cost_usd REAL, cost_unreported INTEGER NOT NULL DEFAULT 0,
  source_works TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS owner_replay_runs(
  request_key TEXT PRIMARY KEY, work_id TEXT, comparison_id TEXT NOT NULL, source_work TEXT NOT NULL, arm TEXT NOT NULL,
  epoch INTEGER NOT NULL, split TEXT NOT NULL, created REAL NOT NULL, checks TEXT, judged INTEGER,
  passed INTEGER);
CREATE INDEX IF NOT EXISTS owner_replay_runs_source ON owner_replay_runs(source_work);
CREATE INDEX IF NOT EXISTS owner_replay_runs_comparison ON owner_replay_runs(comparison_id);
'''


def replay_key(comparison_id, index):
    return f'{KEY_PREFIX}{comparison_id}:{int(index)}'


def is_replay_key(request_key):
    return isinstance(request_key, str) and request_key.startswith(KEY_PREFIX)


def is_replay(job):
    """Whether a Work row is a replay (its request key, set only by ``OwnerReplay``)."""
    return isinstance(job, dict) and is_replay_key(job.get('request_key'))


def tool_refusal(action, args):
    """Why a replay may not make this host call, or None for an effect-free read.

    Admitted: a host tool that is not a write (``manifests.HOST_TOOLS``), other than the reads that
    reach the owner or leave a file (``OWNER_STEP_READS``); a browser page load only when its declared
    effect is ``read`` or ``navigate``.  Every write (sends, saves, schedules, approvals, delegation,
    API requests) and any host action Still does not know is refused.  ``code_run`` is admitted: a replay's runner has no
    approvals object, so it sends reads only.
    """
    tool = HOST_TOOLS.get(action)
    if tool is None or action in WRITE_ACTIONS or tool.write:
        return 'write'
    if action in OWNER_STEP_READS:
        return 'owner-step'
    if action == 'browser_open':
        effect = args.get('effect') if isinstance(args, dict) else None
        if effect not in PAGE_LOAD_EFFECTS:
            return 'effect'
    return None


def record_withheld(store, job_id, action, reason, now=None):
    """One ``withheld`` tool event: the call a replay refused, by name, never sent."""
    with store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job_id, EVENT_TOOL, WITHHELD_STATUS,
                    json.dumps({'host_action': action, 'reason': reason, 'code': WITHHELD_CODE}),
                    time.time() if now is None else now))


def _withheld(calls):
    """Whether the last host call of a replay Work was one the replay gate refused.

    #1601 review: the agent loop records the refused tool's own ``failed`` event after the ``withheld``
    marker, so that failure counts as the marker: it carries the refusal's code, or directly follows a
    marker naming the same action.
    """
    last = calls[-1]
    if last['tool'] == EVENT_TOOL:
        return last['status'] == WITHHELD_STATUS
    if last['status'] != 'failed':
        return False
    detail = _loads(last['detail'], {})
    if detail.get('code') == WITHHELD_CODE:
        return True
    if len(calls) < 2:
        return False
    marker = calls[-2]
    return (marker['tool'] == EVENT_TOOL and marker['status'] == WITHHELD_STATUS
            and _loads(marker['detail'], {}).get('host_action') == (detail.get('host_action') or last['tool']))


def _loads(text, default):
    try:
        value = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


#: Stores whose replay tables exist (created once per store and process).
_READY = set()


class OwnerReplay:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock
        key = (id(store), str(getattr(store, 'root', '')))
        if key not in _READY:
            with store.db() as db:
                db.executescript(DDL)
            _READY.add(key)

    # -- the candidate queue ----------------------------------------------------------
    def hold_lessons(self, ops, work_id, sources, expected_rows):
        """Hold look-back lesson ``add``/``update`` ops (one candidate each); returns how many."""
        now = self.clock()
        held = 0
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for item in ops:
                if item.get('op') not in ('add', 'update'):
                    continue
                payload = {'op': dict(item), 'work_id': work_id,
                           'sources': [s for s in sources or () if isinstance(s, str)],
                           'expected': ({item['id']: expected_rows.get(item['id'])}
                                        if item['op'] == 'update' and expected_rows else None)}
                db.execute('INSERT INTO owner_replay_candidates(id,kind,payload,state,created,updated) VALUES (?,?,?,?,?,?)',
                           (str(uuid.uuid4()), KIND_LESSON, json.dumps(payload), HELD, now, now))
                held += 1
        return held

    def hold_skills(self, work_id):
        """Hold the owner skill candidates of ``work_id`` (it reached its outcome); returns their slots."""
        from .procedures import CANDIDATE, CURRENT, SKILL_PREFIX, continued_work
        now = self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # #2072: a run of a line also holds the skills of the Work that set it up (the settle it reached
            # would have saved them), each once however many runs reach.
            owners = [work_id] + [origin for origin in [continued_work(db, work_id)] if origin]
            queued = {row[0] for row in db.execute(
                "SELECT json_extract(payload,'$.candidate') FROM owner_replay_candidates WHERE kind=?", (KIND_SKILL,))}
            rows = [row for owner in owners for row in db.execute(
                'SELECT id,slot,work_id,created FROM procedure_versions WHERE state=? AND work_id=? AND slot LIKE ?',
                (CANDIDATE, owner, SKILL_PREFIX + '%')).fetchall() if row['id'] not in queued]
            own = {row['slot'] for row in rows if row['work_id'] == work_id}

            def newer_current(row):
                # The same precedence as ``ProcedureLibrary._inherited``: this run's own candidate wins, and a
                # version saved after the setup Work's candidate is never replaced by it.
                saved = db.execute('SELECT MAX(saved) FROM procedure_versions WHERE slot=? AND state=?',
                                   (row['slot'], CURRENT)).fetchone()[0]
                return saved is not None and saved >= row['created']
            rows = [row for row in rows if row['work_id'] == work_id
                    or (row['slot'] not in own and not newer_current(row))]
            for row in rows:
                payload = {'candidate': row['id'], 'slot': row['slot'], 'work_id': row['work_id']}
                db.execute('INSERT INTO owner_replay_candidates(id,kind,payload,state,created,updated) VALUES (?,?,?,?,?,?)',
                           (str(uuid.uuid4()), KIND_SKILL, json.dumps(payload), HELD, now, now))
        return [row['slot'] for row in rows]

    def held(self):
        with self.store.db() as db:
            rows = db.execute('SELECT * FROM owner_replay_candidates WHERE state=? ORDER BY created,rowid', (HELD,)).fetchall()
        return [dict(row, payload=_loads(row['payload'], {})) for row in rows]

    def _settle(self, candidate, state, reason, *, attempts=None):
        with self.store.db() as db:
            db.execute('UPDATE owner_replay_candidates SET state=?,reason=?,attempts=COALESCE(?,attempts),updated=? WHERE id=?',
                       (state, reason, attempts, self.clock(), candidate['id']))

    def adopt(self, candidate, reason):
        """Make a candidate current through its existing path, as it would have gone without replay."""
        payload = candidate['payload']
        if candidate['kind'] == KIND_LESSON:
            from .current_context import redact_known_secrets
            from .owner_model import ORIGIN_DREAM, WorkingLessons
            lessons = WorkingLessons(self.store, self.clock)
            target = next((lesson for lesson in lessons.current() if lesson['id'] == payload['op'].get('id')), None)
            if payload['op'].get('op') == 'update' and target and redact_known_secrets(self.store, target['text']) != target['text']:
                # As the look back's own save (``_save_lessons``): a lesson holding a stored secret is not rewritten.
                self._settle(candidate, DROPPED, 'lesson-withheld')
                return {'applied': 0, 'dropped': ['lesson-withheld']}
            result = lessons.apply(
                [payload['op']], payload.get('work_id'), origin=ORIGIN_DREAM,
                expected_rows=payload.get('expected'), sources=payload.get('sources'))
            outcome = {'applied': len(result['applied']), 'dropped': [item.get('reason') for item in result['dropped']]}
        else:
            from .procedures import ProcedureLibrary
            saved = ProcedureLibrary(self.store, self.clock).settle_candidate(payload.get('candidate'))
            outcome = {'applied': int(saved is not None)}
        self._settle(candidate, APPLIED, reason)
        return outcome

    def drop(self, candidate, reason):
        """A rejected candidate leaves the queue.  An owner skill candidate is left to its own expiry, unsaved."""
        self._settle(candidate, DROPPED, reason)

    def release_due(self, *, replay_on):
        """Let held candidates through when replay is off, or when one waited ``HOLD_SECONDS``; returns the count."""
        now = self.clock()
        released = 0
        for candidate in self.held():
            if replay_on and now - candidate['created'] < HOLD_SECONDS:
                continue
            self.adopt(candidate, RELEASED if not replay_on else NOT_SHOWN)
            released += 1
        return released

    # -- overlays: what one replay Work's brief and skill catalogue hold ---------------
    def run_of(self, work_id):
        if not isinstance(work_id, str) or not work_id:
            return None
        with self.store.db() as db:
            # By the Work's request key: the run is registered before its Work is queued, so the arm is
            # known from the Work's first brief and skill catalogue on.
            row = db.execute('SELECT r.*,c.candidate_id FROM jobs j JOIN owner_replay_runs r ON r.request_key=j.request_key '
                             'JOIN owner_replay_comparisons c ON c.id=r.comparison_id WHERE j.id=?', (work_id,)).fetchone()
            if row is None:
                return None
            candidate = db.execute('SELECT * FROM owner_replay_candidates WHERE id=?', (row['candidate_id'],)).fetchone()
        run = dict(row)
        run['candidate'] = dict(candidate, payload=_loads(candidate['payload'], {})) if candidate else None
        return run

    def lesson_overlay(self, work_id):
        """The held lesson op the candidate arm's brief carries, or None (every other Work: today's lessons)."""
        run = self.run_of(work_id)
        if not run or run['arm'] != 'candidate' or not run['candidate'] or run['candidate']['kind'] != KIND_LESSON:
            return None
        return run['candidate']['payload'].get('op')

    def skill_overlay(self, work_id):
        """``(slot, candidate row id)`` the candidate arm loads in place of the current version, or None."""
        run = self.run_of(work_id)
        if not run or run['arm'] != 'candidate' or not run['candidate'] or run['candidate']['kind'] != KIND_SKILL:
            return None
        payload = run['candidate']['payload']
        return payload.get('slot'), payload.get('candidate')

    # -- selection ----------------------------------------------------------------------
    def _eligible(self, db, work_id, since):
        """Whether a past Work may be asked again: the owner's own words, settled, not forgotten or managed,
        and recorded with no write and no declared change or payment (what it did, not what it said)."""
        from . import work_status as ws
        from .quickstart_store import OWNER_WORDS_SQL, forgotten_turn
        from .preparations import preparation_of
        row = db.execute(
            f"SELECT j.* FROM jobs j WHERE j.id=? AND j.created>=? AND j.status IN {ws.sql_in(ws.AVAILABLE_RESULT)} "
            f"AND {OWNER_WORDS_SQL} AND NOT {forgotten_turn('user', 'j.id')} AND NOT {forgotten_turn('assistant', 'j.id')}",
            (work_id, since)).fetchone()
        if row is None or row['provider'] in (None, 'builtin') or is_replay_key(row['request_key']):
            return None
        if preparation_of(row['request_key']) is not None or '/' in str(row['request_key'] or ''):
            return None
        if not (row['message'] or '').strip():
            return None
        if self._published_result(db, row) or self._attached_inputs(db, work_id):
            return None
        for event in db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=?', (work_id,)):
            detail = _loads(event['detail'], {})
            action = detail.get('host_action') or event['tool']
            if detail.get('declared_effect') in ('mutate', 'payment'):
                return None
            # #1601 review: a change recorded outside the write tools: a code run's sent requests
            # (``effects``) and a connector call's effect (on the record or its evidence).
            evidence = detail.get('evidence') if isinstance(detail.get('evidence'), dict) else {}
            if evidence.get('effects') or CHANGED_EFFECTS & {detail.get('effect'), evidence.get('effect')}:
                return None
            if event['tool'] == 'forget_record':
                return None   # the owner managing what Still keeps (#380)
            if action in WRITE_ACTIONS and event['status'] not in ('running', 'failed'):
                return None
        return dict(row)

    @staticmethod
    def _attached_inputs(db, work_id):
        """#1601 review: a Work whose request carried a photo or attached context, which a replay (text only)
        cannot supply, as a retry refuses it (``quickstart_service`` retry: ``retry_photo``/``retry_private_context``)."""
        row = db.execute('SELECT record FROM turn_provenance WHERE job_id=?', (work_id,)).fetchone()
        record = _loads(row['record'], {}) if row else {}
        if isinstance(record, dict) and (record.get('telegram_photo_attached') or record.get('photo_inputs')
                                         or record.get('photo_input')):
            return True
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='context_job_attachments'").fetchone():
            return db.execute('SELECT 1 FROM context_job_attachments WHERE job_id=? LIMIT 1', (work_id,)).fetchone() is not None
        return False

    @staticmethod
    def _published_result(db, row):
        """#1601 review: a Work that published a result file wrote outside ``Capabilities.execute``
        (``/workspace-summary`` saves from the executor, with no ``save_result`` event), so it is not replayed."""
        from .quickstart_service import workspace_summary_command
        if workspace_summary_command(row['message'] or ''):
            return True
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_workspace_results'").fetchone():
            return db.execute('SELECT 1 FROM file_workspace_results WHERE request_id=? LIMIT 1', (row['id'],)).fetchone() is not None
        return False

    def _outcome(self, db, row):
        from .owner_model import turn_outcome
        kinds = {r['relation_kind'] for r in db.execute(
            "SELECT relation_kind FROM jobs WHERE related_job_id=? AND id<>? AND relation_kind IN ('correction','retry','cancel')",
            (row['id'], row['id']))}
        return turn_outcome(row['status'], kinds), kinds

    def _correction(self, db, work_id):
        from .quickstart_store import forgotten_turn
        row = db.execute(f"SELECT id,CASE WHEN {forgotten_turn('user', 'id')} THEN '' ELSE message END AS message FROM jobs "
                         "WHERE related_job_id=? AND id<>? AND relation_kind IN ('correction','retry') ORDER BY created LIMIT 1",
                         (work_id, work_id)).fetchone()
        return ((row['message'] or ''), row['id']) if row else ('', None)

    def sources(self, candidate):
        """``{'misses': [...], 'kept': [...]}`` of eligible past Works, each ``{id, message, response, correction}``.

        A lesson: the misses its look back cited, then one done Work it cited (else the newest eligible done
        Work).  A skill: the miss its Work followed up (a correction or retry of it), and its own Work as kept
        (else the newest eligible done Work).
        """
        since = self.clock() - SOURCE_DAYS * 86400
        payload = candidate['payload']
        misses, kept = [], []
        with self.store.db() as db:
            def take(work_id, want):
                row = self._eligible(db, work_id, since)
                if row is None:
                    return
                outcome, kinds = self._outcome(db, row)
                is_miss = outcome in MISS_OUTCOMES
                done = (outcome == 'done' and row['status'] == 'succeeded' and 'cancel' not in kinds)
                correction = self._correction(db, row['id'])
                item = {'id': row['id'], 'message': row['message'], 'response': row['response'] or '',
                        'correction': correction[0], 'correction_id': correction[1]}
                if want == SPLIT_MISSES and is_miss and len(misses) < MISS_SOURCES and item['id'] not in {m['id'] for m in misses}:
                    misses.append(item)
                elif want == SPLIT_KEPT and done and len(kept) < KEPT_SOURCES and item['id'] not in {m['id'] for m in misses}:
                    kept.append(item)
            if candidate['kind'] == KIND_LESSON:
                cited = [work for work in payload.get('sources') or () if isinstance(work, str)]
                for work in cited:
                    take(work, SPLIT_MISSES)
                for work in cited:
                    take(work, SPLIT_KEPT)
            else:
                work = payload.get('work_id')
                earlier = db.execute("SELECT related_job_id FROM jobs WHERE id=? AND relation_kind IN ('correction','retry')",
                                     (work,)).fetchone()
                if earlier and earlier['related_job_id']:
                    take(earlier['related_job_id'], SPLIT_MISSES)
                take(work, SPLIT_KEPT)
            if not kept:
                # #1601 review: both kinds fall back to the newest eligible done Work, so the guard split is
                # never empty only because the cited Work wrote (a skill's own ``skill_save``, for one).
                from .quickstart_store import OWNER_WORDS_SQL
                for row in db.execute(f"SELECT j.id FROM jobs j WHERE j.created>=? AND j.status='succeeded' "
                                      f"AND {OWNER_WORDS_SQL} ORDER BY j.created DESC LIMIT 20", (since,)):
                    take(row['id'], SPLIT_KEPT)
                    if kept:
                        break
        return {SPLIT_MISSES: misses, SPLIT_KEPT: kept}

    @staticmethod
    def plan_size(sources):
        return sum(len(items) for items in sources.values()) * len(ARMS) * EPOCHS

    @staticmethod
    def fit(sources, runs_left, judgments_left):
        """The largest source set (dropping misses beyond one first) whose whole round fits both budgets, or None."""
        misses, kept = list(sources[SPLIT_MISSES]), list(sources[SPLIT_KEPT])
        while misses:
            plan = {SPLIT_MISSES: misses, SPLIT_KEPT: kept}
            size = OwnerReplay.plan_size(plan)
            if size <= runs_left and size <= judgments_left:
                return plan
            misses = misses[:-1]
        return None

    # -- one night -------------------------------------------------------------------
    def _comparison(self, candidate, anchor, sources):
        ident = str(uuid.uuid4())
        with self.store.db() as db:
            db.execute('INSERT INTO owner_replay_comparisons(id,candidate_id,anchor_work,created,source_works) VALUES (?,?,?,?,?)',
                       (ident, candidate['id'], anchor, self.clock(),
                        json.dumps({split: [item['id'] for item in items] for split, items in (sources or {}).items()})))
        return ident

    def _finish(self, comparison_id, verdict, reasons, runs, judgments, costs):
        reported = [cost for cost in costs if isinstance(cost, (int, float))]
        with self.store.db() as db:
            db.execute('UPDATE owner_replay_comparisons SET finished=?,verdict=?,reasons=?,runs=?,judgments=?,cost_usd=?,'
                       'cost_unreported=? WHERE id=?',
                       (self.clock(), verdict, json.dumps(list(reasons)), runs, judgments,
                        sum(reported) if reported else None, len(costs) - len(reported), comparison_id))

    def _register(self, comparison_id, key, source, arm, epoch, split):
        """Record one run before its Work exists (its arm decides that Work's brief and skills)."""
        with self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO owner_replay_runs(request_key,comparison_id,source_work,arm,epoch,split,created) '
                       'VALUES (?,?,?,?,?,?,?)', (key, comparison_id, source, arm, epoch, split, self.clock()))

    def _link(self, key):
        """Tie a run to the Work its key created, whether or not the night waited for it to finish."""
        with self.store.db() as db:
            db.execute('UPDATE owner_replay_runs SET work_id=(SELECT id FROM jobs WHERE request_key=?) WHERE request_key=?',
                       (key, key))

    def observed(self, work):
        """Checks read from the replay Work's own records: ``not_failed``, ``delivered``, ``no_withheld_need``."""
        status = work.get('status')
        with self.store.db() as db:
            rows = db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND status<>? ORDER BY id',
                              (work['work_id'], 'running')).fetchall()
        calls = [row for row in rows if row['tool'] in HOST_TOOLS or row['tool'] == EVENT_TOOL]
        return {'not_failed': status == 'succeeded', 'delivered': bool((work.get('response') or '').strip()),
                'no_withheld_need': not (calls and _withheld(calls))}

    def run_night(self, anchor, *, runs_left, judgments_left, run_work, judge, cancelled):
        """Check the oldest held candidate once; returns the night's summary (also recorded).

        ``run_work(message, key, split, arm)`` creates and waits for one replay Work, returning
        ``{'work_id', 'status', 'response', 'cost_usd', 'judgment_calls'}``; ``stopped`` set (or None)
        when the night was stopped before the Work finished.  The Work's own judgment calls count in
        the night's judgments.
        ``judge(source, response, split)`` returns ``(True|False|None, sent)``; None is ungraded.
        ``cancelled()`` is asked before every run: an owner Work or the owner's switch ends the night.
        """
        held = self.held()
        if not held:
            return {'candidate': None, 'verdict': None, 'runs': 0, 'judgments': 0}
        candidate = held[0]
        sources = self.sources(candidate)
        summary = {'candidate': candidate['id'], 'kind': candidate['kind'], 'runs': 0, 'judgments': 0, 'cost_usd': None,
                   'cost_unreported': 0}
        if not sources[SPLIT_MISSES]:
            comparison = self._comparison(candidate, anchor, sources)
            self.adopt(candidate, NOT_REPLAYABLE)
            self._finish(comparison, NOT_REPLAYABLE, [NO_MISS_REASON], 0, 0, [])
            return {**summary, 'verdict': NOT_REPLAYABLE}
        plan = self.fit(sources, runs_left, judgments_left)
        if plan is None:
            comparison = self._comparison(candidate, anchor, sources)
            self._finish(comparison, BUDGET, [BUDGET_REASON], 0, 0, [])
            return {**summary, 'verdict': BUDGET}
        comparison = self._comparison(candidate, anchor, plan)
        guard = [split for split in (SPLIT_MISSES, SPLIT_KEPT) if plan[split]]
        cells = {arm: {item['id']: {} for split in guard for item in plan[split]} for arm in ARMS}
        costs, counts = [], {'runs': 0, 'judgments': 0}
        index = [0]

        def one(item, split, arm, epoch):
            if cancelled():
                return False
            key = replay_key(comparison, index[0])
            index[0] += 1
            self._register(comparison, key, item['id'], arm, epoch, split)
            work = run_work(item['message'], key, split, arm)
            self._link(key)
            counts['judgments'] += int((work or {}).get('judgment_calls') or 0)
            if work and work.get('stopped'):
                # #1601 review: a stopped run is never graded, but the usage it incurred is still the owner's to see.
                costs.append(work.get('cost_usd'))
            if not work or work.get('stopped'):
                return False
            counts['runs'] += 1
            costs.append(work.get('cost_usd'))
            checks = self.observed(work)
            verdict, sent = (None, False)
            if all(checks.values()):
                verdict, sent = judge(item, work.get('response') or '', split)
                counts['judgments'] += int(bool(sent))
            else:
                verdict = False
            cells[arm][item['id']][epoch] = {'checks': checks, 'passed': verdict, 'work': work, 'item': item, 'split': split}
            with self.store.db() as db:
                db.execute('UPDATE owner_replay_runs SET checks=?,judged=?,passed=? WHERE request_key=?',
                           (json.dumps(checks), int(verdict is not None), None if verdict is None else int(verdict), key))
            return True

        def stop(reason):
            self._finish(comparison, CANCELLED, [reason], counts['runs'], counts['judgments'], costs)
            return {**summary, **counts, **self._costs(costs), 'verdict': CANCELLED}

        # Room first: the current text on the misses alone, before any candidate run.
        for epoch in range(1, EPOCHS + 1):
            for item in plan[SPLIT_MISSES]:
                if not one(item, SPLIT_MISSES, 'base', epoch):
                    return stop('stopped')
        self._regrade(cells, judge, counts, only=('base',))
        parts = {split: [item['id'] for item in plan[split]] for split in guard}
        base = self._arm(cells['base'], parts, guard)
        has_room, why = arm_verdict.room(base, parts, TARGET, EPOCHS, (SPLIT_MISSES,))
        if not has_room:
            if why.startswith('incomplete'):
                return self._undecided(candidate, comparison, summary, counts, costs, [why])
            self.adopt(candidate, NO_ROOM)
            self._finish(comparison, NO_ROOM, [why], counts['runs'], counts['judgments'], costs)
            return {**summary, **counts, **self._costs(costs), 'verdict': NO_ROOM}
        for epoch in range(1, EPOCHS + 1):
            for split in guard:
                for item in plan[split]:
                    arms = ('candidate', 'retries') if split == SPLIT_MISSES else ('base', 'candidate', 'retries')
                    for arm in arms:
                        if not one(item, split, arm, epoch):
                            return stop('stopped')
        self._regrade(cells, judge, counts, only=ARMS)
        arms = {arm: self._arm(cells[arm], parts, guard) for arm in ARMS}
        against = {'baseline': arm_verdict.comparison(arms['candidate'], arms['base'], parts, MEASURES),
                   'equal_retries': arm_verdict.comparison(arms['candidate'], arms['retries'], parts, MEASURES)}
        candidate_runs = {i: len(arms['candidate'].runs[i]) for i in parts[SPLIT_MISSES]}
        verdict, reasons = arm_verdict.verdict(arms['candidate'], arms['base'], arms['retries'], against, parts, TOLERANCES,
                                               TARGET, EPOCHS, candidate_runs, improve_splits=(SPLIT_MISSES,),
                                               guard_splits=tuple(guard))
        if verdict == arm_verdict.PREFERRED:
            self.adopt(candidate, arm_verdict.PREFERRED)
        elif verdict == arm_verdict.REJECTED:
            self.drop(candidate, '; '.join(reasons))
        else:
            return self._undecided(candidate, comparison, summary, counts, costs, reasons)
        self._finish(comparison, verdict, reasons, counts['runs'], counts['judgments'], costs)
        return {**summary, **counts, **self._costs(costs), 'verdict': verdict}

    def _undecided(self, candidate, comparison, summary, counts, costs, reasons):
        attempts = int(candidate.get('attempts') or 0) + 1
        if attempts >= MAX_ATTEMPTS:
            self.adopt(candidate, NOT_SHOWN)
        else:
            self._settle(candidate, HELD, arm_verdict.INSUFFICIENT, attempts=attempts)
        self._finish(comparison, arm_verdict.INSUFFICIENT, reasons, counts['runs'], counts['judgments'], costs)
        return {**summary, **counts, **self._costs(costs), 'verdict': arm_verdict.INSUFFICIENT}

    @staticmethod
    def _costs(costs):
        reported = [cost for cost in costs if isinstance(cost, (int, float))]
        return {'cost_usd': sum(reported) if reported else None, 'cost_unreported': len(costs) - len(reported)}

    def _regrade(self, cells, judge, counts, *, only):
        """One more judgment for each ungraded run whose observed checks held; it stays ungraded after that."""
        for arm in only:
            for by_epoch in cells[arm].values():
                for cell in by_epoch.values():
                    if cell['passed'] is not None or cell.get('regraded'):
                        continue
                    cell['regraded'] = True
                    verdict, sent = judge(cell['item'], cell['work'].get('response') or '', cell['split'])
                    counts['judgments'] += int(bool(sent))
                    cell['passed'] = verdict
                    if verdict is not None:
                        with self.store.db() as db:
                            db.execute('UPDATE owner_replay_runs SET judged=1,passed=? WHERE work_id=?',
                                       (int(verdict), cell['work']['work_id']))

    @staticmethod
    def _arm(cells, parts, splits):
        runs = {}
        for ident, by_epoch in cells.items():
            runs[ident] = {epoch: {'passed': None if cell['passed'] is None else float(bool(cell['passed'])),
                                   'not_failed': float(cell['checks']['not_failed']),
                                   'delivered': float(cell['checks']['delivered'])}
                           for epoch, cell in by_epoch.items()}
        return arm_verdict.Arm(runs, parts, MEASURES, TARGET, EPOCHS, splits=splits)

    # -- what the owner sees ---------------------------------------------------------
    def last_night(self):
        """The newest comparison: verdict, runs, judgments and observed cost (None before any)."""
        with self.store.db() as db:
            row = db.execute('SELECT c.*,q.kind FROM owner_replay_comparisons c LEFT JOIN owner_replay_candidates q '
                             'ON q.id=c.candidate_id WHERE c.finished IS NOT NULL ORDER BY c.finished DESC LIMIT 1').fetchone()
        if row is None:
            return None
        return {'when': row['finished'], 'kind': row['kind'], 'verdict': row['verdict'], 'reasons': _loads(row['reasons'], []),
                'runs': row['runs'], 'judgments': row['judgments'], 'cost_usd': row['cost_usd'],
                'cost_unreported_runs': row['cost_unreported']}

    def replays_of(self, source_work):
        return replays_of(self.store, source_work)


def replays_of(store, source_work):
    """The replay Works that asked ``source_work`` again, oldest first: ``[{work_id, created}]`` ([] before any)."""
    import sqlite3
    try:
        with store.db() as db:
            return [dict(row) for row in db.execute(
                'SELECT work_id,created FROM owner_replay_runs WHERE source_work=? AND work_id IS NOT NULL '
                'ORDER BY created,rowid', (source_work,))]
    except sqlite3.OperationalError:   # a store from before replay
        return []


def replay_messages(db, source_work):
    """#1601: the transcript rows of the replays of ``source_work`` not yet forgotten ([] before any replay)."""
    import sqlite3
    try:
        return [row[0] for row in db.execute(
            'SELECT m.id FROM owner_replay_runs r JOIN messages m ON m.job_id=r.work_id WHERE r.source_work=? '
            "AND m.role IN ('user','assistant') AND m.content<>'' "
            'AND NOT EXISTS (SELECT 1 FROM forgotten_messages f WHERE f.message_id=m.id)', (source_work,))]
    except sqlite3.OperationalError:
        return []


def purge_source(db, source_work):
    """#1601: deleting a past request's words blanks every replay Work's copy of them and its answer."""
    try:
        works = [row[0] for row in db.execute('SELECT work_id FROM owner_replay_runs WHERE source_work=? AND work_id IS NOT NULL',
                                              (source_work,))]
    except Exception:   # a store from before replay
        return 0
    count = 0
    for work_id in works:
        count += db.execute("UPDATE jobs SET message='',response='' WHERE id=? AND (message<>'' OR response<>'')",
                            (work_id,)).rowcount
        db.execute("UPDATE messages SET content='' WHERE job_id=? AND content<>''", (work_id,))
    return count
