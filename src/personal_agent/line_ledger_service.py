"""The service side of an entrusted line's ledger (#1831; Secretary Agency Contract, *Line ledger*).

- **Settlement time.** The daily cut is the time of day of the line's review (its periodic account, which the
  terms' review cadence sets, #1838), in that row's zone; a line without one settles at the owner's midnight.
  Settlement is computed from the recorded reads whenever the ledger is read (a run, a line read, ``losses``), so
  it needs no row of its own and a restart or rerun settles each day once (``LineLedger.settle``).
- **Progress.** Runs of the line read the settled days and the cumulative change; an account run (the review)
  reports progress against the running terms.  Numbers are compared with the terms only where their words state a
  single percentage; otherwise the text says so and shows the figures beside the owner's words.
- **MANDATE (#1832).** ``losses`` is the day's and the cumulative loss measured from the ledger.  No cap is
  enforced here.

Destination reads and the owner's explicitly supplied daily opening value have separate provenance.
"""
from datetime import datetime
from decimal import Decimal
import json
import logging
import re

from . import api_input, api_requests
from . import entrusted_lines as el
from . import line_ledger as ll
from . import owner_roots
from . import preparations as prep
from .api_credentials import fingerprint
from .current_context import redact_known_secrets
from .messages import msg
from .quickstart_store import HOST_LEDGER_RESULT_CHARS, owner_words_work


LOG = logging.getLogger(__name__)

#: #2196: how long after a step in the balance the owner's words can still say it was money they moved.  A step of a line
#: whose loss limit holds stays open: there the answer decides whether its orders go.
FLOW_ASK_SECONDS = 7 * 86400
#: The newest steps one message is read against.
FLOW_ITEMS = 3

def draft_slot(row):
    """The connection an API-connection draft changes, or None."""
    if row.get('category') != 'api_connections':
        return None
    try:
        return json.loads(row.get('after') or '{}').get('name')
    except (TypeError, ValueError, AttributeError):
        return None


class LedgerService:
    def __init__(self, preparations_service):
        self.ps = preparations_service
        self.service = preparations_service.service

    @property
    def ledger(self):
        service = self.service
        return ll.LineLedger(service.store, lambda: service.preparations.clock())

    def cut(self, line_id):
        """``(tzinfo, hour, minute)`` of the line's daily settlement."""
        account = self.ps.line_account_row(line_id)
        if account is not None:
            zone = prep.zone(account.get('timezone'))
            anchor = account.get('rule_start') or account.get('due_at')
            if zone is not None and anchor:
                local = datetime.fromtimestamp(anchor, zone)
                return zone, local.hour, local.minute
        return self.service.preparations._owner_zone(), 0, 0

    def reviewed_reads(self):
        """Every code-run set's owner-reviewed ledger reads, as ``GET host/path`` (no values)."""
        return [f"{name}: GET {read['host']}{read['path']}" for name, slot in sorted(api_requests.slots(self.service.store).items())
                for read in slot.get('ledger_reads') or ()]

    def cap_map_status(self, root, observed_sources, *, db):
        '''Read-only check of reviewed maps. A usable map still needs a recorded, comparable response.'''
        share = any(root.get(key) is not None for key in owner_roots.LOSS_PCTS)
        maps = []
        for name, slot in api_requests.slots(self.service.store, db=db).items():
            if name in observed_sources or owner_roots.account_covers(root, name, db=db):
                maps.extend(read['values'] for read in slot.get('ledger_reads') or ())
        if not maps:
            return 'no_map'
        if any(ll.VALUE in values or not share and {ll.REALISED, ll.OPEN_PNL} <= values.keys() for values in maps):
            return 'mapped'
        return 'value_missing' if share else 'loss_fields_missing'

    def since(self, line_id, db=None):
        """``(start, running terms)``: cumulative progress starts when the line was entrusted (#2138).

        Owner decision 2026-12-22: confirming or changing the terms, or entrusting the same line again, does not move
        it; a new line starts its own.  The start is the line's first brief version, which is never pruned; None for
        a forgotten or unreadable line, which leaves every cumulative cap unmeasured (fail closed).
        """
        status = self.ps.terms_service.status(line_id, db)
        return self.service.lines.first_saved(line_id, db), (status and status.get('running'))

    def settle(self, line_id):
        ledger = self.ledger
        ledger.settle(line_id, self.cut(line_id))
        return ledger

    def losses(self, line_id):
        """MANDATE's read (#1832): ``LineLedger.losses`` for the line, measured from the running terms' start."""
        since, _running = self.since(line_id)
        ledger = self.settle(line_id)
        return ledger.losses(line_id, self.cut(line_id), since=since)

    def _setup_roots(self, db, line, connection):
        now = self.service.preparations.clock()
        if not line or prep.line_refusal(db, line):
            return []
        if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_reads'").fetchone()
                and db.execute('SELECT 1 FROM line_ledger_reads WHERE line_id=? LIMIT 1', (line,)).fetchone()):
            return []
        return [root for root in owner_roots.account_delegations(db, now, connection)
                if root['line_id'] == line]

    def account_lines(self, connection):
        """The lines whose ledger the caps on ``connection`` are measured on now.

        #2021: a stopped line too.  Its delegation's caps still hold the account (``account_caps_refusal``), so without
        its reads every later order through the account, another line's included, would be refused as unmeasured.
        """
        with self.service.store.db() as db:
            roots = owner_roots.account_delegations(db, self.service.preparations.clock(), connection)
            return list(dict.fromkeys(root['line_id'] for root in roots if root['line_id']))

    def capture_needed(self, line, connection):
        with self.service.store.db() as db:
            return bool(self._setup_roots(db, line, connection))

    def keep_observation(self, job, line, sample):
        """Keep a complete, redacted sample under a host-only read-result kind."""
        service = self.service
        if not self.capture_needed(line, sample['slot']):
            return None
        text = json.dumps({**sample, 'line': line}, ensure_ascii=False, sort_keys=True)
        # #1926: the endpoint is what the owner reviews; a run state that also names it does not make it a secret.
        public = (sample['endpoint']['host'], sample['endpoint']['path'])
        if (len(text) > HOST_LEDGER_RESULT_CHARS
                or redact_known_secrets(service.store, text, public=public) != text):
            return None
        return service.store.record_read_result(job['id'], tool='ledger_observation', text=text,
                                                source_kind='host-ledger', now=service.preparations.clock(), public=public)

    def _observations(self, db, line, *, row_id=None):
        now = self.service.preparations.clock()
        start = ll.cut_at_or_before(now, self.cut(line))
        return db.execute(
            "SELECT * FROM work_read_results WHERE source_kind='host-ledger' AND tool='ledger_observation' "
            "AND created BETWEEN ? AND ? AND (? IS NULL OR id=?) AND json_valid(excerpt) "
            "AND json_extract(excerpt, '$.line')=? ORDER BY created DESC, id DESC LIMIT 12",
            (start, now, row_id, row_id, line)).fetchall()

    def offer_setup(self, job, line):
        """Ask the judgment AI for paths. The host reads all preview values from the stored response."""
        service = self.service
        settings = service.settings_orchestrator
        with service.store.db() as db:
            slots = api_requests.slots(service.store, db=db)
            observations = self._observations(db, line)
            eligible = []
            for row in observations:
                sample = json.loads(row['excerpt'])
                slot = slots.get(sample['slot']) or {}
                roots = self._setup_roots(db, line, sample['slot'])
                if roots and slot and fingerprint(slot['name'], slot) == sample['connection'] and not slot.get('ledger_reads'):
                    eligible.append((row, sample, roots[0]))
        pending = settings._drafts().values()
        # #1935: one connection change waits at a time in one Work; applying the first makes a second one stale.
        waiting = {draft_slot(row) for row in settings.pending_for_work(job['id'])}
        eligible = [item for item in eligible if item[1]['slot'] not in waiting]
        # Responses judged to hold no account total, by shape: not asked again while this process runs.
        others = self.ps.__dict__.setdefault('_ledger_map_not_balances', set())
        seen = set()
        for row, sample, root in eligible:
            # #1935: a run often reads prices after the balance, so each kind of response is looked at, newest first.
            paths = sorted(numeric_paths(sample['data']), key=lambda path: path.count(".") + path.count("["))[:80]
            kind = (line, sample['connection'], sample['endpoint']['host'], sample['endpoint']['path'],
                    frozenset(re.sub(r'\[\d+\]', '[]', path) for path in paths))
            if not paths or kind in seen or kind in others:
                continue
            seen.add(kind)
            if any(d.get('state') == 'awaiting-confirmation' and
                   (d.get('ledger_observation') or {}).get('row') == row['id'] and
                   not settings.expired(d) for d in pending):
                return None
            decision = service.decision_judge.ledger_map(job['id'], sample['endpoint']['path'], paths)
            if decision is None:
                return None
            if not decision:
                others.add(kind)
                continue
            offered = self._offer_map(job, line, row, sample, root, decision)
            if offered:
                return offered
        return None

    def _offer_map(self, job, line, row, sample, root, decision):
        """The owner's draft for one judged balance response, or None when its figures do not read as one."""
        from .draft_formats import LedgerRead, validate
        data = sample['data']
        if ll.NET_EXTERNAL_FLOW not in decision and not {ll.REALISED, ll.OPEN_PNL} <= decision.keys():
            decision = {key: path for key, path in decision.items() if key not in (ll.REALISED, ll.OPEN_PNL)}
        read = validate(LedgerRead, {**sample['endpoint'], 'values': decision}).model_dump()
        figures = ll.figures(read, data)
        value = api_requests.decimal_of(figures.get(ll.VALUE))
        if value is None or value <= 0 or any(number is None for number in figures.values()):
            return None
        return api_input.propose_observed_ledger_read(
            self.service, job, sample['slot'], read,
            {'line': line, 'row': row['id'], 'root': root['id'], 'connection': sample['connection'],
             'figures': figures, 'snapshot': api_requests.content_digest(row['excerpt'])})

    def prepare_setup(self, job, line):
        """Use today's observations first, or try a single owner-reviewed balance lookup."""
        service = self.service
        if service.work_stopped(job['id']):
            return None
        with service.store.db() as db:
            slots = api_requests.slots(service.store, db=db)
            names = {name for name, slot in slots.items()
                     if not slot.get('ledger_reads') and self._setup_roots(db, line, name)}
            if not names:
                return None
            rows = self._observations(db, line)
            have_sample = any((sample := json.loads(row['excerpt']))['slot'] in names
                              and fingerprint(sample['slot'], slots[sample['slot']]) == sample['connection'] for row in rows)
        if have_sample:
            return self.offer_setup(job, line)
        try:
            sample = api_requests.reviewed_balance_sample(
                service.store, job['id'], (slots[name] for name in names),
                eligible=lambda name: not service.work_stopped(job['id']) and self.capture_needed(line, name))
        except api_requests.ApiError as exc:
            LOG.info('reviewed balance lookup refused code=%s', exc.code)
            return None
        if sample and self.keep_observation(job, line, sample):
            return self.offer_setup(job, line)
        return None

    def observation_work_stopped(self, draft, job):
        """A run can finish before the owner reviews its reading. An explicit stop still withdraws it."""
        from .agent_runtime import work_stop_requested
        if not job or job['status'] == 'cancelled' or work_stop_requested(self.service.store, job['id']):
            return True
        with self.service.store.db() as db:
            return bool(prep.line_refusal(db, draft['ledger_observation']['line']))

    def record_confirmed_setup(self, db, draft, candidate, read):
        """Recheck and record the precise sample inside the connection publication transaction."""
        receipt = draft['ledger_observation']
        line = receipt['line']
        rows = self._observations(db, line, row_id=receipt['row'])
        roots = self._setup_roots(db, line, candidate['name'])
        if not rows or not any(receipt['root'] in owner_roots.lineage(db, root['id']) for root in roots):
            raise ValueError(msg('owner_roots.ledger_sample_expired'))
        row = rows[0]
        sample = json.loads(row['excerpt'])
        if (sample['slot'] != candidate['name'] or sample['connection'] != receipt['connection']
                or sample['endpoint'] != {key: read[key] for key in ('host', 'path', 'params')}
                or api_requests.content_digest(row['excerpt']) != receipt['snapshot']
                or ll.figures(read, sample['data']) != receipt['figures']):
            raise ValueError(msg('owner_roots.ledger_sample_expired'))
        ledger = ll.LineLedger(self.service.store, self.service.preparations.clock, ensure=False)
        ledger.record(line, candidate['name'], read, sample['data'], sample, work_id=row['job_id'],
                      read_at=row['created'], db=db)

    def _baseline_owner(self, job):
        service = self.service
        return (owner_words_work(job) and service.owner_typed_work(job)
                and not service.store.work_request_forgotten(job['id'])
                and (job['channel'] == prep.CHANNEL_WEB or service.surface_of(job) is not None))

    @staticmethod
    def _baseline_notice(db, root_id, window):
        reference = f'{root_id}-{window:.0f}'
        notice = f'cap:{root_id}:{owner_roots.LOSS_UNKNOWN}:day:{window:.0f}'
        # The host includes this opaque reference only when the notice asks for an opening value.
        row = db.execute("SELECT content, created FROM messages WHERE job_id=? AND channel=? "
                         "AND role='assistant' AND instr(content, ?) > 0",
                         (notice, prep.CHANNEL_WEB, reference)).fetchone()
        return notice, reference, row

    def baseline_items(self, job, act, target):
        """Open amount prompts bound to a current notice by reply-to or its displayed reference."""
        from .payment_authority import cap_notice_id

        service = self.service
        if not self._baseline_owner(job):
            return []
        surface = service.surface_of(job) if target is not None else None
        sent = {}
        if surface is not None:
            sent = {cap_notice_id(note): note for note in service.store.telegram.sent_of_kinds(
                job['chat_id'], (prep.LOSS_CAP_NOTICE_KIND,), message_id=target, surface=surface.name)
                if note['generation'] == surface.owner_generation()}
        if target is not None and not sent:
            return []
        now = service.preparations.clock()
        items = []
        with service.store.db() as db:
            for root in owner_roots.capped_delegations(db, now):
                line = root['line_id']
                cut = self.cut(line)
                window = ll.cut_at_or_before(now, cut)
                for notice_root in owner_roots.lineage(db, root['id']):
                    notice, reference, row = self._baseline_notice(db, notice_root, window)
                    note = sent.get(notice)
                    if not row or (target is not None and not note) or (target is None and reference not in act):
                        continue
                    losses, measured_window = self.losses_in(line, db, root_id=root['id'])
                    if losses or measured_window != window or prep.line_refusal(db, line):
                        break
                    # Retain the account heading and question within the judgment's excerpt.
                    lines = row['content'].splitlines()
                    items.append({
                        'shown_text': f'{lines[0]}\n{lines[-1]}',
                        'message_id': target,
                        'shown_at': (note['sent_at'] or note['created']) if note else row['created'],
                        'expires_at': ll.cut_after(now, cut),
                        'ref': {'root': notice_root, 'line': line, 'window': window},
                    })
                    break
        return items

    def record_owner_baseline(self, job, ref, supplied):
        """Record the judged amount once, for the active delegation lineage and settlement day."""
        service = self.service
        if not self._baseline_owner(job):
            return None
        # Validate the structured field and corroborate the exact number in the owner's message.
        # Only decimal syntax is checked here. The owner-act judgment interprets the reply.
        if (not isinstance(supplied, str) or len(supplied) > 27
                or not re.fullmatch(r'[0-9]{1,18}(?:\.[0-9]{1,8})?', supplied)
                or not re.search(r'(?<![A-Za-z0-9.,+−-])' + re.escape(supplied) + r'(?![A-Za-z0-9]|[.,][0-9])', job['message'])):
            return msg('owner_roots.baseline_unavailable')
        value = Decimal(supplied)
        if value <= 0:
            return msg('owner_roots.baseline_unavailable')
        self.ledger  # Ensure the ledger tables before taking the dispatch write lock.
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            now = service.preparations.clock()
            notice_root, line = ref['root'], ref['line']
            root = next((r for r in owner_roots.capped_delegations(db, now)
                         if r['line_id'] == line and notice_root in owner_roots.lineage(db, r['id'])), None)
            if not root or prep.line_refusal(db, line):
                return msg('owner_roots.baseline_unavailable')
            losses, window = self.losses_in(line, db, root_id=root['id'])
            if (window != ref['window'] or losses or not self._baseline_notice(db, notice_root, window)[2]
                    or db.execute('SELECT 1 FROM line_ledger_owner_baselines WHERE work_id=?', (job['id'],)).fetchone()):
                return msg('owner_roots.baseline_unavailable')
            db.execute('INSERT INTO line_ledger_owner_baselines VALUES (?,?,?,?)',
                       (root['id'], window, job['id'], str(value)))
        return msg('owner_roots.baseline_saved', value=ll.amount(value))

    # -- money the owner moved (#2196) ---------------------------------------------------------------------------

    @staticmethod
    def _sent_between(db, source, start, end):
        """Whether Still sent a state change through ``source`` between two reads: that step may be a trade's."""
        return db.execute("SELECT 1 FROM tool_events WHERE tool='api_dispatch' AND created>=? AND created<=? "
                          "AND json_extract(detail,'$.evidence.identity')=? "
                          "AND status NOT IN ('cancelled','rejected') "
                          "AND COALESCE(json_extract(detail,'$.evidence.resolution'),'')!='not-applied' AND COALESCE(json_extract(detail,'$.evidence.effect'),'')!='read' LIMIT 1",
                          (start, end, source)).fetchone() is not None

    def open_steps(self, db):
        """The steps in the capped lines' balances the owner has said nothing of, newest first.

        One account's step is recorded once per line whose caps read it; those are one item, answered together.
        """
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_reads'").fetchone() is None:
            return []
        now = self.service.preparations.clock()
        ledger = ll.LineLedger(self.service.store, self.service.preparations.clock, ensure=False)
        found = []
        for line in dict.fromkeys(root['line_id'] for root in owner_roots.capped_delegations(db, now) if root['line_id']):
            holds = bool(self.service.payment_authority.cap_hold(db, line_id=line)[0])
            # A "no" closes the question while nothing hangs on it; the owner may have been wrong, or misread.
            answered = {flow['after_read'] for flow in ledger.owner_flows(line, db)
                        if flow['state'] == ll.FLOW_OWNER or not holds}
            since = self.since(line, db)[0] if holds else now - FLOW_ASK_SECONDS
            for source in ledger.sources(line, db):
                for before, after, moved in ll.LineLedger.money_steps(
                        ledger.reads(line, db, source=source, since=since)):
                    if after['id'] in answered or self._sent_between(db, source, before['read_at'], after['read_at']):
                        continue
                    ref = {'line': line, 'before': before['id'], 'after': after['id']}
                    # The same movement read twice: the same amount and values on both sides, over intervals that share time.
                    same = next((step for step in found if step['source'] == source and step['amount'] == moved
                                 and (step['before'], step['after']) == (before['figures'][ll.VALUE], after['figures'][ll.VALUE])
                                 and step['since'] < after['read_at'] and before['read_at'] < step['until']
                                 and all(item['line'] != line for item in step['refs'])), None)
                    if same:
                        same['refs'].append(ref)
                    else:
                        found.append({'source': source, 'amount': moved, 'since': before['read_at'], 'until': after['read_at'],
                                      'before': before['figures'][ll.VALUE], 'after': after['figures'][ll.VALUE], 'refs': [ref]})
        return sorted(found, key=lambda step: step['until'], reverse=True)

    def step_text(self, step, key, lang='ko'):
        """One step in the owner's words: ``key`` is the message for it."""
        def when(moment):
            home = self.service.home_zone()
            return prep.local_text(moment, home, home) if home else (
                datetime.fromtimestamp(moment, self.service.preparations._owner_zone()).strftime('%Y-%m-%d %H:%M'))

        def shown(value):
            return f'{Decimal(value):,f}'
        return msg(f"{key}_{'out' if step['amount'] < 0 else 'in'}", lang, source=self.service._redact_known_secrets(step['source']),
                   amount=shown(abs(step['amount'])), before=shown(step['before']), after=shown(step['after']),
                   since=when(step['since']), until=when(step['until']))

    def flow_items(self, job, lang='ko'):
        """What the owner's typed message can say of an unexplained step: that they moved the money, or did not."""
        if not self._baseline_owner(job):
            return []
        with self.service.store.db() as db:
            steps = self.open_steps(db)
        return [{'shown_text': self.step_text(step, 'owner_roots.flow_question', lang), 'message_id': None,
                 'shown_at': step['until'], 'expires_at': None, 'ref': {'refs': step['refs'], 'amount': step['amount']}}
                for step in steps[:FLOW_ITEMS]]

    def record_owner_flow(self, job, ref, moved, lang='ko'):
        """Record the owner's answer to one step; the amount is the ledger's, never the message's or the AI's.

        Returns what the owner is told.  A latch that would not have been set without the moved money ends with it.
        """
        service = self.service
        if not self._baseline_owner(job):
            return None
        self.ledger   # Ensure the ledger tables before taking the write lock.
        service.payment_authority.flush_cap_trips()
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            step = next((step for step in self.open_steps(db) if step['refs'] == ref['refs']), None)
            if step is None:
                return msg('owner_roots.flow_stale', lang)
            for item in step['refs']:
                db.execute('INSERT OR REPLACE INTO line_ledger_owner_flows(line_id,source,before_read,after_read,amount,state,work_id,created) '
                           'VALUES (?,?,?,?,?,?,?,?)',
                           (item['line'], step['source'], item['before'], item['after'], str(step['amount']),
                            ll.FLOW_OWNER if moved else ll.FLOW_NOT_OWNER, job['id'], service.preparations.clock()))
                if moved:
                    self.release_latches(db, item['line'])
            if not moved:
                return msg('owner_roots.flow_not_owner', lang)
            return self.step_text(step, 'owner_roots.flow_saved', lang) + ' ' + self._caps_now(
                db, step['source'], [item['line'] for item in step['refs']], lang)

    def _caps_now(self, db, source, lines, lang):
        """Whether a cap on the account still refuses: one of any line's is enough to hold its orders."""
        roots = owner_roots.account_delegations(db, self.service.preparations.clock(), source)
        codes = {code for line in dict.fromkeys([*lines, *(root['line_id'] for root in roots)])
                 for _root, code, _text in self.service.payment_authority.cap_hold(db, line_id=line)[0]}
        if codes == {owner_roots.LOSS_UNKNOWN}:
            return msg('owner_roots.flow_caps_unknown', lang)
        held = bool(codes)
        return msg('owner_roots.flow_caps_held' if held else 'owner_roots.flow_caps_free', lang)

    def release_latches(self, db, line):
        """End each latch of ``line``'s delegations that no read of its window would set, with the owner's flows left out.

        A latch outlives a recovery on purpose (#1832), so every read of the window is judged, not only the last; when
        the latch was written says nothing certain about the read that set it.  Several sources, or an opening the owner supplied, keep the latch.  An ended latch is kept with
        the newest flow, so taking a flow back can set it again (``_restore_latches``).
        """
        ledger = ll.LineLedger(self.service.store, self.service.preparations.clock, ensure=False)
        flows = ledger.owner_flows(line, db, state=ll.FLOW_OWNER)
        if not flows:   # A latch is also written before any ledger exists; nothing here may stop that.
            return
        sources = ledger.sources(line, db)
        if len(sources) != 1:
            return
        ended = []
        since, _running = self.since(line, db)
        window = ll.cut_at_or_before(self.service.preparations.clock(), self.cut(line))
        for root in owner_roots.capped_delegations(db, self.service.preparations.clock()):
            if root['line_id'] != line:
                continue
            ids = owner_roots.lineage(db, root['id'])
            for win, start in (('day', window), ('cumulative', since)):
                key = owner_roots.CUMULATIVE_WINDOW if win == 'cumulative' else f'day:{window:.0f}'
                code = next(code for code, name in owner_roots.CAP_WINDOWS.items() if name == win)
                trips = db.execute(f"SELECT rowid,* FROM owner_root_cap_trips WHERE cap=? AND win=? AND root_id IN "
                                   f"({','.join('?' * len(ids))})", (code, key, *ids)).fetchall()
                if not trips or (win == 'day' and db.execute(
                        f"SELECT 1 FROM line_ledger_owner_baselines WHERE window_start=? AND root_id IN ({','.join('?' * len(ids))})",
                        (window, *ids)).fetchone()):
                    continue
                rows = ledger.reads(line, db, source=sources[0], since=start)
                for trip in trips:
                    if not ll.LineLedger.ever_reached(rows, flows, day=win == 'day',
                                                      fixed=root.get(f'{win}_loss_limit'), pct=root.get(f'{win}_loss_pct')):
                        db.execute('DELETE FROM owner_root_cap_trips WHERE rowid=?', (trip['rowid'],))
                        ended.append({name: value for name, value in dict(trip).items() if name != 'rowid'})
                        LOG.info('loss cap latch ended by an owner flow root=%s cap=%s', root['id'], code)
        if ended:
            newest = flows[-1]
            db.execute('UPDATE line_ledger_owner_flows SET released=? WHERE line_id=? AND after_read=?',
                       (json.dumps(json.loads(newest['released']) + ended), line, newest['after_read']))

    def _restore_latches(self, db, line, flows):
        """Set every latch ``flows`` had ended again, as it was; the caller then ends those the rest still explain."""
        for trip in (trip for flow in flows for trip in json.loads(flow['released'])):
            db.execute(f"INSERT OR IGNORE INTO owner_root_cap_trips({','.join(trip)}) VALUES ({','.join('?' * len(trip))})",
                       tuple(trip.values()))
        db.execute("UPDATE line_ledger_owner_flows SET released='[]' WHERE line_id=?", (line,))

    def saved_flows(self, work_id):
        """The flows the owner's message ``work_id`` recorded that still count."""
        if not work_id:
            return []
        with self.service.store.db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_owner_flows'").fetchone() is None:
                return []
            return [dict(row) for row in db.execute('SELECT * FROM line_ledger_owner_flows WHERE work_id=? AND state=?',
                                                    (work_id, ll.FLOW_OWNER))]

    def undo_owner_flow(self, job, work_id, lang='ko'):
        """The owner takes back what they said: the step counts as before, and can be answered again."""
        if not self._baseline_owner(job):
            return None
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            lines = [row[0] for row in db.execute('SELECT DISTINCT line_id FROM line_ledger_owner_flows WHERE work_id=? AND state=?',
                                                  (work_id, ll.FLOW_OWNER))]
            for line in lines:
                # A latch two flows ended together is kept with one of them, so all of the line's come back first.
                flows = ll.LineLedger.owner_flows(line, db)
                db.execute('DELETE FROM line_ledger_owner_flows WHERE line_id=? AND work_id=? AND state=?',
                           (line, work_id, ll.FLOW_OWNER))
                self._restore_latches(db, line, flows)
                self.release_latches(db, line)
        return msg('owner_roots.flow_undone' if lines else 'owner_roots.flow_stale', lang)

    def losses_in(self, line_id, db, *, root_id=None):
        """#1832: ``(losses, day_window)`` measured on ``db`` (a dispatch's transaction), without settling.

        Settling writes rows in a transaction of its own, so it is left to the next ledger read; the losses read
        the recorded reads directly.  A store whose ledger was never created has no source: every cap is unknown.
        """
        cut = self.cut(line_id)
        clock = self.service.preparations.clock
        now = clock()
        window = ll.cut_at_or_before(now, cut)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_reads'").fetchone() is None:
            return {}, window
        since, _running = self.since(line_id, db)
        if since is None:
            return {}, window
        ledger = ll.LineLedger(self.service.store, clock, ensure=False)
        opening = None
        if root_id and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_owner_baselines'").fetchone():
            ids = owner_roots.lineage(db, root_id)
            # Keep the first recorded opening if an older version allowed multiple in this window.
            baseline = db.execute(
                f"SELECT value FROM line_ledger_owner_baselines WHERE root_id IN ({','.join('?' * len(ids))}) "
                "AND window_start=? ORDER BY rowid LIMIT 1", (*ids, window)).fetchone()
            if baseline:
                opening = Decimal(baseline['value'])
        losses = ledger.losses(line_id, cut, since=since, now=now, db=db, day_opening=opening)
        return losses, window

    # -- what runs and reads are told ------------------------------------------------------------------------

    def text(self, line_id, *, review=False):
        """The line's ledger and the loss caps measured on it, for a run's input or a read (#1948)."""
        ledger = self._ledger_text(line_id, review=review)
        with self.service.store.db() as db:
            db.execute('BEGIN')
            caps = self.service.payment_authority.measured_caps_text(line_id, db)
        return '\n'.join(part for part in (ledger, caps) if part)

    def _ledger_text(self, line_id, *, review=False):
        """The ledger part of a line's run input or read; '' for a line with no ledger and no reviewed read."""
        service = self.service
        ledger = self.settle(line_id)
        cut = self.cut(line_id)
        with service.store.db() as db:
            sources = ledger.sources(line_id, db)
            days = {source: ledger.days(line_id, db, source=source, limit=1) for source in sources}
            today = {source: ledger.reads(line_id, db, source=source, since=ll.cut_at_or_before(ledger.clock(), cut))
                     for source in sources}
        since, running = self.since(line_id)
        reviewed = self.reviewed_reads()
        if not sources:
            if not reviewed or running is None:
                return ''
            return msg('lines.ledger_none', reads='; '.join(reviewed))
        zone = cut[0]
        parts = []
        measures = ledger.losses(line_id, cut, since=since)
        for source in sources:
            for day in days[source]:
                parts.append(self.day_text(source, day))
            if not today[source]:
                parts.append(msg('lines.ledger_today_unread', source=source,
                                 since=prep.local_text(ll.cut_at_or_before(ledger.clock(), cut), getattr(zone, 'key', None)),
                                 reads='; '.join(item for item in reviewed if item.startswith(source + ':')) or '-'))
            cumulative = measures[source]['cumulative']
            if cumulative['baseline'] is not None:
                parts.append(msg('lines.ledger_change', source=source,
                                 since=prep.local_text(cumulative['since'], getattr(zone, 'key', None)),
                                 baseline=ll.amount(cumulative['baseline']), latest=ll.amount(cumulative['latest']) or msg('lines.ledger_unknown'),
                                 change=ll.amount(cumulative['change']) or msg('lines.ledger_unknown')))
            if review and running is not None:
                parts.extend(self.progress_lines(running, cumulative))
        parts.append(msg('lines.ledger_note'))
        return '\n'.join(parts)

    @staticmethod
    def day_text(source, day):
        unknown = msg('lines.ledger_unknown')

        def shown(value):
            return value if value is not None else unknown
        text = msg('lines.ledger_day', source=source, day=day['day'], reads=day['reads'],
                   opening=shown(day['opening_value']), closing=shown(day['closing_value']), cash=shown(day['cash']),
                   realised=shown(day['realised_pnl']), open=shown(day['open_pnl']), executions=shown(day['executions']))
        if day['unknown']:
            text += ' ' + msg('lines.ledger_unknown_named', names=', '.join(day['unknown']))
        return text

    @staticmethod
    def progress_lines(running, cumulative):
        found = ll.progress(running, cumulative)
        lines = []
        if found['change_percent'] is None:
            return [msg('lines.ledger_progress_unknown')]
        lines.append(msg('lines.ledger_change_percent', percent=ll.rounded(found['change_percent'])))
        if found['target_percent'] is not None:
            lines.append(msg('lines.ledger_target_progress', target=running['target'],
                             share=ll.rounded(found['target_share'], 1)))
        else:
            lines.append(msg('lines.ledger_not_numeric', which=msg('lines.ledger_which_target'), words=running['target']))
        if found['loss_percent'] is not None:
            lines.append(msg('lines.ledger_loss_progress', loss=running['largest_loss'],
                             share=ll.rounded(found['loss_share'], 1)))
        else:
            lines.append(msg('lines.ledger_not_numeric', which=msg('lines.ledger_which_loss'),
                             words=running['largest_loss']))
        return lines

    def run_text(self, job, row):
        """What a run of the line reads about its ledger; an account run with running terms also gets progress."""
        line_id = row.get('line_id')
        if not line_id:
            return ''
        brief = self.service.lines.readable(line_id)
        if brief is None or brief['state'] != el.STATE_ACTIVE:
            return ''
        try:
            self.prepare_setup(job, line_id)
        except Exception as exc:
            # The run can still read the ledger and ask for a missing input.
            LOG.warning("line balance setup unavailable kind=%s", type(exc).__name__)
        return self.text(line_id, review=row.get('origin') == prep.ORIGIN_LINE_ACCOUNT)

    def read_part(self, line_id):
        text = self.text(line_id, review=True)
        return {'ledger_text': text} if text else {}


def numeric_paths(data, path='$'):
    """JSONPath leaves the map can read as numbers, without sending account amounts to the AI."""
    if api_requests.decimal_of(data) is not None:
        yield path
    elif isinstance(data, dict):
        for key, value in data.items():
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,80}', key):
                yield from numeric_paths(value, f'{path}.{key}')
    elif isinstance(data, list):
        for index, value in enumerate(data):
            yield from numeric_paths(value, f'{path}[{index}]')
