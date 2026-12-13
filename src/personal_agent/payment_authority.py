"""Payment autonomy, standing delegations and payment roots, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import hashlib
import json
import threading
import time
from contextlib import nullcontext

from .quickstart_service import (LOG, ToolError, msg, not_run, owner_language, payment_autonomy_notice, prep)

#: #1832: guards each service's pending reached-cap latches (``flush_cap_trips``).
_CAP_TRIPS_LOCK = threading.Lock()

class PaymentAuthority:
    """Payment autonomy, standing delegations and payment roots over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def payment_autonomy_settings(self, *, db=None):
        service=self.service
        row=service.store.config('payment_autonomy',{},db=db)
        return {'enabled':row.get('enabled') is True,'revision':int(row.get('revision',0))}

    def _set_payment_autonomy(self, enabled, expected_revision):
        """Only SettingsOrchestrator's exact confirmed draft calls this setter."""
        service=self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=service.payment_autonomy_settings(db=db)
            if current['revision']!=expected_revision:raise ValueError(msg('payment_autonomy.changed'))
            service.store.put('payment_autonomy',{'enabled':enabled,'revision':current['revision']+1},db=db)

    def set_payment_autonomy(self, body):
        """The owner's Settings switch for payment autonomy (#662); the local endpoint is its only caller.

        ``revision`` is the one the owner saw, so a switch changed elsewhere since is refused, not overwritten.
        """
        service=self.service
        body=body if isinstance(body,dict) else {}
        if not isinstance(body.get('enabled'),bool) or not isinstance(body.get('revision'),int):
            raise ValueError(msg('payment_autonomy.changed'))
        service._set_payment_autonomy(body['enabled'],body['revision'])
        return service.payment_autonomy_settings()

    def standing_delegations(self, *, settings_view=False):
        """#1704: the owner's standing delegations that stand now (the Settings read model)."""
        service=self.service
        from . import owner_roots
        from .browser_session import site_origin
        from .self_set_writes import connections
        names = set()
        for key in connections(service):
            if key.startswith('slot:'):
                names.add(key.removeprefix('slot:'))
            elif key.startswith('connector:'):
                names.add(key)
        for session in service.browser_status().get('sessions') or ():
            # The stored site (its registrable name), which covers its subdomains at the gate (``owner_roots``).
            origin = site_origin(f"https://{session['site']}/") if session.get('site') else site_origin(session.get('login_url'))
            if origin:
                names.add(origin)
        with service.store.db() as db:
            db.execute('BEGIN')
            now = service.preparations.clock()
            # #1832: a delegation bound to a line also shows that line and its loss caps.
            data = {'delegations': [{key: root[key] for key in ('id','effects','capabilities','amount_limit','ends_at','note',
                                                                *(('line_id',*owner_roots.LOSS_CAPS) if root.get('line_id') else ()))}
                                    for root in owner_roots.standing(db,now)]}
            if settings_view:
                data['revision'] = owner_roots.standing_revision(db,now)
                data['effect_kinds'] = owner_roots.EFFECT_KINDS
        if names or settings_view:
            data['capabilities'] = sorted({owner_roots.capability_name(name) for name in names})
        return data

    def _payment_root(self, job, binding, refusal, *, capability=None, amount=None, db=None):
        """#1704: the owner root one action is checked against, or None.

        A run whose row stands (``refusal`` None) acts under its row's root; the action must be inside its
        scope, else ``{'refused': code}``.  Any other run (Still's own work, a row with no root or an ended one)
        acts only under the first owner standing delegation that covers the action; a replay never does.
        Owner-typed Works are not preparations and keep the owner's own standing (None here).
        """
        service=self.service
        from . import owner_roots
        from .owner_replay import is_replay
        if binding is None or is_replay(job):return None
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        if preparation_id is None:return None
        kind=owner_roots.effect_kind(binding.get('action'))
        now=service.preparations.clock()
        with (service.store.db() if db is None else nullcontext(db)) as db:
            current=db.execute('SELECT * FROM preparations WHERE id=?',(preparation_id,)).fetchone()
            if current is not None and prep.stopped(db,dict(current)):
                # #1752 (C17): the owner stopped this work; its still-finishing run acts under no root and
                # no standing delegation either (as a stopped command's or line's run, which stops outright).
                return {'refused':'root_ended'}
            if refusal is None:
                row=current
                root=service.row_root(row,db=db)
                if root is None:return {'refused':'root_ended'}
                code=(owner_roots.refusal(root,now,kind,capability,amount)
                      or self.bounds_refusal(root,current,db,job=job))
                return {**root,'refused':code} if code else root
            if current is None:
                # #1849: a run whose row is gone is still attributed to the row's line (its recorded lineage).
                lineage=prep.preparation_lineage(db,preparation_id)
                current={'id':preparation_id,'line_id':lineage['line_id']} if lineage and lineage['line_id'] else None
            # #1832: a delegation bound to a line covers nothing while that line is stopped or its loss cap is
            # reached (or unmeasurable); another delegation the owner set may still cover the action.  #1849: the
            # loss caps of the run's own line refuse whichever delegation would cover it.
            bounded=None
            for root in owner_roots.standing(db,now):
                if owner_roots.refusal(root,now,kind,capability,amount) is not None:continue
                code=self.bounds_refusal(root,current,db,job=job)
                if code is None:return root
                bounded=bounded or code
            return {'refused':bounded} if bounded else None

    def bounds_refusal(self, root, row, db, *, job=None):
        """#1832 (D3 A, stop), #1849 (D9): why ``root`` does not cover a new state-changing action of ``row`` now.

        ``root``'s own line binding first (``_root_bounds``), then the loss caps the owner set for ``row``'s own line
        (``line_caps_refusal``): those apply to every action attributed to that line, whatever root authorizes it,
        an owner command root included.  ``job`` is the run acting (``attributed_lines``).  ``None`` when neither
        refuses.
        """
        # Both are judged before either refusal is returned, so every reached cap of the line is latched (Codex P1
        # on #1850): a cumulative breach seen by one delegation must not go unlatched behind another's refusal.
        own=self._root_bounds(root,row,db)
        line=self.line_caps_refusal(row,db,skip=root,job=job)
        return own or line

    def attributed_lines(self, job, row, db):
        """#1849: the lines a new state-changing action of ``row``'s run ``job`` is attributed to.

        A row of a line is that line's (its ``line_id``).  A lineless row's run is attributed to every line it
        belongs to or holds (#1849 review, ``PreparationsService.known_lines``): its row's lineage, the lines its row
        was set up from, and every line the run read or was handed, judgment inputs excluded.  The owner's own typed
        Work is the owner present and is attributed to no line.
        """
        line_id=(dict(row).get('line_id') if row is not None else None)
        if line_id:return [line_id]
        if job is None or self.service.owner_typed_work(job):return []
        return [line for line,_belongs in self.service.preparations_service.known_lines(job,db=db)]

    def line_caps_refusal(self, row, db, *, skip=None, job=None):
        """#1849 (D9): why the loss caps the owner set for ``row``'s line refuse a new state-changing action, or None.

        A row (a line run, piece, check or the line's account) is attributed to the line its ``line_id`` names, a
        lineless row's run ``job`` to every line it knows (``attributed_lines``, #1849 review).  Each
        standing delegation naming that line with a cap (``owner_roots.line_delegations``) is judged as in #1832:
        latched caps hold, the ledger is measured on ``db``, an unmeasurable loss refuses, the owner is told once.
        Nothing is cancelled, narrowed or unwound: the command root, the line and the delegation stay as they are; only
        new state-changing actions of the line pause.  ``skip`` is a root already judged by ``_root_bounds``.
        """
        from . import owner_roots
        now=self.service.preparations.clock()
        found=None
        for line_id in self.attributed_lines(job,row,db):
            for delegation in owner_roots.line_delegations(db,now,line_id):
                if skip is not None and delegation['id']==skip.get('id'):continue
                # Every capped delegation is judged (and its reached caps latched) before the first refusal is
                # returned (Codex P1 on #1850).
                code=self._root_bounds(delegation,row,db)
                found=found or code
        return found

    def _cap_state(self, root, db):
        """The loss-cap state of a capped ``root``: ``(held, reached, day, lifted)``.

        ``held`` are its latched caps (written, or noted and being written) in the current windows, ``reached`` the
        caps the ledger measured on ``db`` refuses now (``owner_roots.reached_caps``), ``day`` the settlement day's
        window and ``lifted`` the caps the owner continued past for that day (#1849).
        """
        from . import owner_roots
        line_id=root['line_id']
        try:
            losses,window=self.service.preparations_service.ledger_service.losses_in(line_id,db)
        except Exception as exc:  # noqa: BLE001 - an unreadable ledger is an unknown loss (fail closed)
            LOG.warning('delegation loss not measured root=%s kind=%s',root['id'],type(exc).__name__)
            losses,window=None,None
        day=f'day:{window:.0f}' if window is not None else None
        windows=[owner_roots.CUMULATIVE_WINDOW,*([day] if day else [])]
        held=list(dict.fromkeys([*owner_roots.tripped_codes(db,root['id'],windows),
                                 *self._pending_latches(db,root['id'],windows)]))
        reached=owner_roots.reached_caps(root,losses)
        return held,reached,day,owner_roots.continued(db,root['id'],day)

    def _root_bounds(self, root, row, db):
        """#1832 (D3 A, stop): why a delegation bound to a line does not cover a new state-changing action now.

        ``None`` for a root with no line.  The line's stop ends every action under it (``line_not_active``).  With
        a loss cap: a cap reached earlier in its window holds (a latch that survives a restart and a recovery of
        the measured value), else the line's ledger is measured on ``db`` (the dispatch's own transaction, so two
        orders near the cap are judged one after the other against what is recorded); an unmeasurable loss refuses
        (fail closed).  The owner is told once per reached cap and window, and once a day while the loss is
        unknown; nothing is unwound (``flush_cap_trips``).  Only measures from the destination's own answers are
        read: never an AI-declared figure or a terms target.  #1849: a cap the owner continued past for today
        (``continue_line``) does not refuse today; it is neither re-latched nor told again.
        """
        from . import owner_roots
        if not owner_roots.bounded(root):return None
        line_id=root['line_id']
        if prep.line_refusal(db,line_id):return owner_roots.LINE_NOT_ACTIVE
        if not owner_roots.capped(root):return None
        held,reached,day,lifted=self._cap_state(root,db)
        holding=[code for code in held if code not in lifted]
        refusing=[item for item in reached if item[0] not in lifted]
        # Every reached cap is latched, even while another one already holds: a cumulative breach must not
        # lapse with a day latch (Codex P1 on #1845).  An unmeasurable loss is told only when nothing holds.
        for code,loss,limit in refusing:
            if code==owner_roots.LOSS_UNKNOWN and (holding or any(item[0]!=code for item in refusing)):
                continue
            win=owner_roots.CUMULATIVE_WINDOW if code==owner_roots.LOSS_CAP_CUMULATIVE else (day or 'day:unknown')
            self._note_cap_trip(db,{'root':root['id'],'line':line_id,'code':code,'window':win,
                                    'loss':str(loss) if loss is not None else None,'limit':limit,
                                    'row':(row['id'] if row is not None else None)})
        return (holding[0] if holding else None) or (refusing[0][0] if refusing else None)

    def line_cap_hold(self, line_id, db):
        """#1849: ``(caps, day)``: what refuses ``line_id``'s new actions now, and today's window.

        ``caps`` are ``(delegation id, cap, limit)`` for each delegation's cap that refuses now (latched or reached,
        not continued).  Read-only (nothing is latched or told here); used to name exactly what an owner continue
        covers: a continue is bound to the delegation whose cap was reached, never to every cap of that kind.
        """
        from . import owner_roots
        now=self.service.preparations.clock()
        caps,day=[],None
        if prep.line_refusal(db,line_id):return caps,day
        keys={owner_roots.LOSS_CAP_DAY:'day_loss_limit',owner_roots.LOSS_CAP_CUMULATIVE:'cumulative_loss_limit'}
        for delegation in owner_roots.line_delegations(db,now,line_id):
            held,reached,window,lifted=self._cap_state(delegation,db)
            day=day or window
            found=[(code,delegation.get(keys.get(code))) for code in held]+[(code,limit) for code,_loss,limit in reached]
            for code,limit in found:
                if code not in lifted and all((item[0],item[1])!=(delegation['id'],code) for item in caps):
                    caps.append((delegation['id'],code,limit))
        return caps,day

    def continue_line(self, line_id, *, via, source, caps, notice_window=None, notice_at=None):
        """#1849 (D9): the owner continues past exactly ``caps`` of ``line_id`` for today; the caps continued, or [].

        Called only from the authenticated owner-interaction path: the owner's own typed words judged to ask for
        exactly this (``via`` owner-typed), or the cap notice's button bound to its delegation, cap and window
        (owner-button).  ``caps`` are the ``(delegation id, cap)`` pairs the owner was asked about; only those that
        still refuse today are continued (the exact delegation, never one a narrowing put in its place), so a continue
        never covers another delegation's cap, a cap reached after it was asked, or a later day.  The owner's act must
        fall in the settlement day it continues (``notice_at``: the notice's time, or the typed message's), and a day
        notice only works for its own day (``notice_window``).  The command root, the line and every delegation and cap stay exactly as they are; nothing
        is unwound.  Returns the ``(delegation id, cap)`` pairs continued.
        """
        from . import owner_roots
        service=self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            held,day=self.line_cap_hold(line_id,db)
            if day is None or day=='day:unknown':return []
            start=float(day.split(':',1)[1])
            if notice_at is not None and notice_at<start:return []
            if notice_window is not None and notice_window.startswith('day:') and notice_window!=day:return []
            # Exactly the delegation the owner was asked about: a delegation a narrowing put in its place may carry
            # stricter caps than the ones the owner saw, so it is never continued on the old one's behalf.
            asked={(root_id,code) for root_id,code in caps or ()}
            chosen=[(root_id,code) for root_id,code,_limit in held if (root_id,code) in asked]
            if not chosen:return []
            now=service.preparations.clock()
            # A reached cap no order has tripped yet is latched first, in this transaction (Codex P1 on #1850): the
            # continue lifts it for today only, so a later day (even after a recovery) is capped again.  So is a latch
            # noted by a dispatch and not yet written.  The owner, who is continuing past it, is not told again; a
            # pending notice that was already written is not repeated either (``record_trip`` writes once).
            latching=(owner_roots.LOSS_CAP_DAY,owner_roots.LOSS_CAP_CUMULATIVE)
            for delegation in owner_roots.line_delegations(db,now,line_id):
                _held,reached,_window,_lifted=self._cap_state(delegation,db)
                for code,loss,limit in reached:
                    if (delegation['id'],code) in chosen and code in latching:
                        win=owner_roots.CUMULATIVE_WINDOW if code==owner_roots.LOSS_CAP_CUMULATIVE else day
                        owner_roots.record_trip(db,now,delegation['id'],code,win,line_id,
                                                str(loss) if loss is not None else None,limit)
            with _CAP_TRIPS_LOCK:
                pending=list(service.__dict__.get('_cap_trips_pending') or ())
            for trip in pending:
                if (trip['root'],trip['code']) in chosen and trip['code'] in latching:
                    owner_roots.record_trip(db,now,trip['root'],trip['code'],trip['window'],trip['line'],
                                            trip['loss'],trip['limit'])
            written=owner_roots.record_continue(db,now,line_id,chosen,day,via,source)
            if written:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (source or f'line:{line_id}','line_cap_continue','recorded',
                            json.dumps({'line_id':line_id,'caps':[list(item) for item in written],'window':day,'via':via},
                                       ensure_ascii=False),time.time()))
        LOG.info('line caps continued by owner line=%s caps=%s via=%s',line_id,','.join(code for _r,code in chosen),via)
        return chosen

    def continue_by_button(self, notification):
        """#1849: the cap notice's button: continue exactly the cap it named, on the day it was sent; or None.

        The notice is bound to one delegation, cap and window (``cap:<root>:<cap>:<window>``, written only by
        ``_tell_cap_trip``); the button continues that delegation's cap for the settlement day the notice was sent
        in, and no other delegation's.  Returns ``{'line': name, 'caps': [cap, ...]}``, or None when nothing applies.
        """
        from . import entrusted_lines as el
        from . import owner_roots
        service=self.service
        parts=str((notification or {}).get('job_id') or '').split(':')
        if len(parts)<4 or parts[0]!='cap' or parts[2] not in (owner_roots.LOSS_CAP_DAY,owner_roots.LOSS_CAP_CUMULATIVE,
                                                                 owner_roots.LOSS_UNKNOWN):
            return None
        root_id,code,window=parts[1],parts[2],':'.join(parts[3:])
        with service.store.db() as db:
            root=owner_roots.get(db,root_id)
            line_id=(root or {}).get('line_id')
            brief=service.lines.readable(line_id,db) if line_id else None
        if not line_id:return None
        created=notification.get('created')
        continued=self.continue_line(line_id,via='owner-button',source=f"notice:{notification.get('id')}",
                                     caps=[(root_id,code)],notice_window=window,
                                     notice_at=created if isinstance(created,(int,float)) else 0)
        if not continued:return None
        return {'line':service._redact_known_secrets(el.line_name(brief)) if brief else line_id,
                'caps':list(dict.fromkeys(cap for _root,cap in continued))}

    def _pending_latch(self, db, root_id, windows):
        """The first noted but unwritten latch of ``root_id`` in ``windows``, or None (``_pending_latches``)."""
        found=self._pending_latches(db,root_id,windows)
        return found[0] if found else None

    def _pending_latches(self, db, root_id, windows):
        """Reached caps noted but not yet written (their dispatch's transaction is still open) hold as latches."""
        from . import owner_roots
        pending=self.service.__dict__.get('_cap_trips_pending') or ()
        ids=None
        found=[]
        for trip in list(pending):
            if trip['code']==owner_roots.LOSS_UNKNOWN or trip['window'] not in windows:continue
            ids=ids if ids is not None else set(owner_roots.lineage(db,root_id))
            if trip['root'] in ids and trip['code'] not in found:found.append(trip['code'])
        return found

    #: #1832: the refusal codes a delegation's line binding gives (``bounds_refusal``).
    @staticmethod
    def bound_codes():
        from . import owner_roots
        return (owner_roots.LOSS_CAP_DAY, owner_roots.LOSS_CAP_CUMULATIVE, owner_roots.LOSS_UNKNOWN,
                owner_roots.LINE_NOT_ACTIVE)

    def bound_refusal(self, job, binding, *, capability=None, amount=None, db=None):
        """#1832: the bound code (line stop, loss cap) that refused this unattended action, or None."""
        service=self.service
        with (service.store.db() if db is None else nullcontext(db)) as db:
            refusal=service._run_standing_refusal(job,db=db)
            root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db)
        code=(root or {}).get('refused')
        return code if code in self.bound_codes() else None

    @staticmethod
    def refusal_text(code):
        """The words a refused action's result carries: a bound's own reason, else the root's scope code."""
        if code in PaymentAuthority.bound_codes():
            return msg('owner_roots.refusal_'+code)
        return msg('payment_autonomy.outside_root',reason=code)

    def _note_cap_trip(self, db, trip):
        """Record ``trip`` now when ``db`` holds no write transaction; else keep it for ``flush_cap_trips``.

        A refusal raised inside a dispatch transaction rolls that transaction back, so the latch and its one
        notice are written in a transaction of their own once the dispatch's has ended.
        """
        service=self.service
        lock=_CAP_TRIPS_LOCK
        with lock:
            pending=service.__dict__.setdefault('_cap_trips_pending',[])
            if not any((item['root'],item['code'],item['window'])==(trip['root'],trip['code'],trip['window'])
                       for item in pending):
                pending.append(trip)
        if not db.in_transaction:
            self.flush_cap_trips()

    def flush_cap_trips(self):
        """Write the pending reached-cap latches; tell the owner once for each newly written one."""
        from . import owner_roots
        service=self.service
        lock=_CAP_TRIPS_LOCK
        # A trip stays in the shared pending list, where ``_pending_latches`` sees it, until its write has committed
        # (or found it already written): an in-flight latch is never invisible to a concurrent dispatch (Codex P1
        # on #1845).  On a failure this and every later trip simply stay for the next flush.
        with lock:
            pending=list(service.__dict__.get('_cap_trips_pending') or [])

        def written(trip):
            with lock:
                kept=service.__dict__.get('_cap_trips_pending') or []
                service.__dict__['_cap_trips_pending']=[item for item in kept if item is not trip]
        for trip in pending:
            try:
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    now=service.preparations.clock()
                    if owner_roots.record_trip(db,now,trip['root'],trip['code'],trip['window'],trip['line'],
                                               trip['loss'],trip['limit']):
                        self._tell_cap_trip(db,trip,now)
                written(trip)
            except Exception as exc:  # noqa: BLE001 - the refusal stands; the latch and its notice are retried later
                LOG.warning('delegation cap notice not recorded root=%s kind=%s',trip['root'],type(exc).__name__)
                return

    def _tell_cap_trip(self, db, trip, now):
        """The one owner notice of a newly written latch, in the latch's own transaction."""
        from . import entrusted_lines as el
        from . import owner_roots
        service=self.service
        brief=service.lines.readable(trip['line'],db)
        line=service._redact_known_secrets(el.line_name(brief)) if brief else trip['line']
        if trip['code']==owner_roots.LOSS_UNKNOWN:
            # #1849: with no measurable settlement day there is nothing to continue for today, so the notice offers
            # no continue (and the surface shows no button for it).
            text=msg('owner_roots.cap_notice_unknown_unmeasured' if trip['window']=='day:unknown'
                     else 'owner_roots.cap_notice_unknown',line=line)
        else:
            text=msg('owner_roots.cap_notice_reached',line=line,limit=trip['limit'],loss=trip['loss'],
                     which=msg('owner_roots.cap_which_'+trip['code']))
        notice=f"cap:{trip['root']}:{trip['code']}:{trip['window']}"
        db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                   ('assistant',text,prep.CHANNEL_WEB,now,notice))
        row=db.execute('SELECT * FROM preparations WHERE id=?',(trip['row'],)).fetchone() if trip['row'] else None
        if row is not None:
            service.preparations._queue_status_notice(db,row,notice,prep.LOSS_CAP_NOTICE_KIND,now)
        LOG.info('delegation cap refused root=%s cap=%s window=%s',trip['root'],trip['code'],trip['window'])

    def effect_root(self, job, binding, *, capability=None, amount=None, db=None):
        """#1793: the authority one effect acts under, as its claim records it (design §1, "every claim records its root").

        ``{'root': text or None, 'owner_typed': bool, 'object': root or None, 'refused': code or None, 'now': t}``.
        The owner's own typed Work (or its continuation) acts with the owner's own standing:
        ``owner-typed:<request-chain root Work>``.  Any other run acts under the owner root the payment gate
        checks it against (``_payment_root``: its row's standing root, or the first covering standing
        delegation); ``object`` is that root when it covers this action, never a root it merely points at.
        Read-only: nothing here grants or records anything.
        """
        service=self.service
        from . import owner_roots
        from .agent_runtime import WorkLedger
        now=service.preparations.clock()
        with (service.store.db() if db is None else nullcontext(db)) as db:
            if not service.unattended_work(job):
                try:
                    chain=WorkLedger.request_chain(db,job['id'])
                except ValueError:
                    chain=[]
                first=service.store.job(chain[-1]['id']) if chain else None
                if first is not None and service.owner_typed_work(first):
                    return {'root':owner_roots.OWNER_TYPED_PREFIX+first['id'],'owner_typed':True,'object':None,
                            'refused':None,'now':now}
                return {'root':None,'owner_typed':False,'object':None,'refused':None,'now':now}
            refusal=service._run_standing_refusal(job,db=db)
            root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db)
        if root is None:
            return {'root':None,'owner_typed':False,'object':None,'refused':None,'now':now}
        if root.get('refused'):
            return {'root':None,'owner_typed':False,'object':None,'refused':root['refused'],'now':now}
        return {'root':root['id'],'owner_typed':False,'object':root,'refused':None,'now':now}

    def _authorize_payment_autonomy(self, job, binding, description, *, ticket=None, dispatch=False, db=None,
                                    status_notice=True, capability=None, amount=None):
        """One payment-mode gate: bind standing authority, recheck at dispatch, receipt and notice.

        A ticket is host-local, never a model-supplied approval. Claims, replay/unknown holds,
        secrets, connection authority and budgets remain the caller's dispatch prerequisites.
        A receipt records authorization, never an assertion that the external effect succeeded.
        """
        service=self.service
        if dispatch and db is None:
            try:
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    result=service._authorize_payment_autonomy(job,binding,description,ticket=ticket,dispatch=True,db=db,
                                                            status_notice=status_notice,capability=capability,amount=amount)
            finally:
                # #1832: a cap reached at dispatch is latched and told after the dispatch's transaction ends.
                self.flush_cap_trips()
            if result and status_notice:service._deliver_payment_autonomy_notice(job,result)
            return result
        mode=service.payment_autonomy_settings(db=db)
        refusal=service._run_standing_refusal(job,db=db)
        root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db)
        if refusal and (binding is None or root is None):
            if ticket:
                if not mode['enabled']:refusal='payment_autonomy.changed'
                lang=owner_language(service.store,job['id']) if refusal=='payment_autonomy.standing_required' else None
                raise not_run(ToolError(msg(refusal,lang),'payment_autonomy_changed'))
            return None
        if binding is not None and root is not None and root.get('refused'):
            # #1704: outside the root's scope (effect kind, account, amount): refused with the reason.
            if ticket:raise not_run(ToolError(self.refusal_text(root['refused']),'payment_autonomy_changed'))
            return None
        if binding is None:return mode if mode['enabled'] and not service.work_stopped(job['id']) else None
        from . import owner_roots
        scope = (owner_roots.capability_name(capability), amount if owner_roots.checkable_amount(amount) else None)
        keys=service._browser_step_keys(binding)
        if ticket is not None and (not mode['enabled'] or ticket['revision']!=mode['revision']
                                  or ticket['digest']!=keys['digest'] or ticket.get('scope')!=scope
                                  or ticket.get('root')!=(root['id'] if root else None)):
            raise not_run(ToolError(msg('payment_autonomy.changed'),'payment_autonomy_changed'))
        if not mode['enabled'] or service.work_stopped(job['id']):
            if ticket:raise not_run(ToolError(msg('payment_autonomy.changed'),'payment_autonomy_changed'))
            return None
        # Only the owner's worker uses this host surface; third-party runtimes retain their own
        # refused payment path. Received family sessions cannot acquire payment authority either.
        from .quickstart_store import REQUEST_APPROVAL_ACTIONS
        label=(str(description or '') if binding['action'] in REQUEST_APPROVAL_ACTIONS
               else service._redact_reason(' '.join(str(description or '').split()))[:120])
        # #1372: only a credential in the label keeps it out of the mode (C17 case 1).  A string a saved run or
        # check state once held, such as the connection's own host or path, is no credential leaving (#1265).
        from .current_context import redact_credentials
        if not label or len(label)>8000 or redact_credentials(service.store,label)!=label:
            if ticket:raise not_run(ToolError(msg('payment_autonomy.changed'),'payment_autonomy_changed'))
            return None
        authorization={'authorized_by':'payment-autonomy','revision':mode['revision'],
                       'mode_revision':mode['revision'],'action':binding['action'],'digest':keys['digest'],'label':label}
        if root:
            # #1704: the receipt names the owner root the action was checked against.
            authorization.update(root=root['id'],root_kind=root['kind'],root_action=owner_roots.action_key(service.store,binding),
                                 root_row=prep.preparation_of(job.get('request_key')))
        if not dispatch:return {**authorization,'scope':scope}
        if root:
            if owner_roots.duplicate(db,time.time(),root['id'],authorization['root_action'],authorization['root_row']):
                # C8: two rows under one root never place the same exact action twice.
                raise not_run(ToolError(msg('payment_autonomy.root_duplicate'),'payment_replayed'))
        # Browser dispatches have no API/connector claim, so retain a once-only exact-step receipt.
        if binding['action'].startswith('browser_'):
            from .agent_runtime import unknown_effect_targets
            if unknown_effect_targets(service.store,job['id']):
                raise not_run(ToolError(msg('payment_autonomy.held'),'effect_unknown'))
            # A receipt released because its step was stopped before dispatch holds no replay (Codex P2 on #668).
            for old in db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='payment_autonomy' AND status='authorized'",(job['id'],)):
                if json.loads(old['detail']).get('evidence',{}).get('digest')==keys['digest']:
                    raise not_run(ToolError(msg('payment_autonomy.held'),'payment_replayed'))
        receipt=db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job['id'],'payment_autonomy','authorized',json.dumps({'scope':'payment','effect':'none',
                    'evidence':authorization},ensure_ascii=False),time.time())).lastrowid
        if status_notice:service._record_payment_autonomy_status(job,authorization,db)
        return {**authorization,'receipt':receipt,'scope':scope}

    def _record_payment_autonomy_status(self, job, authorization, db):
        """#782: the durable half of the Work's one status notice, in the receipt's transaction.

        The first allowed request adds the notice row; each later one rewrites that same row with
        the count of ``authorized`` receipts and the latest request.  A row the owner forgot is
        never rewritten: the next request starts a new one.
        """
        service=self.service
        key=service.PAYMENT_STATUS_KEY+job['id']
        count=service._payment_receipt_counts(db,job['id']).get('authorized',0)
        text=payment_autonomy_notice(authorization,count=count)
        held=service.store.config(key,{},db=db) or {}
        row=held.get('row')
        if isinstance(row,int) and not db.execute('SELECT 1 FROM forgotten_messages WHERE message_id=?',(row,)).fetchone() \
                and db.execute("UPDATE messages SET content=? WHERE id=? AND job_id=? AND role='assistant'",
                               (text,row,job['id'])).rowcount==1:
            return
        row=service.record_conversation_notice(text,job=job,db=db)
        # A new row is a new bubble: the message showing the old one is not edited into it.
        service.store.put(key,{'row':row},db=db)

    def payment_autonomy_closing(self, job_id):
        """#782: one closing line for a Work the payment mode allowed requests in, or None.

        Derived only from Still's own records of this Work: its payment-mode receipts (allowed,
        and released before dispatch) and its recorded calls by their effect class
        (``record_effect``): a change that ended ``succeeded`` is observed, one that ended
        otherwise failed, and an ``unknown`` effect or a change still running is unknown.
        """
        service=self.service
        from .agent_runtime import EFFECT_CHANGED, EFFECT_UNKNOWN, _effect_call_history
        with service.store.db() as db:
            receipts=service._payment_receipt_counts(db,job_id)
            if not receipts.get('authorized'):return None
            calls,_unscoped=_effect_call_history(db,job_id)
        observed=failed=unknown=0
        for work,_action,effect,status,_detail in calls:
            if work!=job_id:continue
            if effect==EFFECT_UNKNOWN or (effect==EFFECT_CHANGED and status=='running'):unknown+=1
            elif effect==EFFECT_CHANGED and status=='succeeded':observed+=1
            elif effect==EFFECT_CHANGED:failed+=1
        line=msg('payment_autonomy.closing',allowed=receipts['authorized'],observed=observed,failed=failed,unknown=unknown)
        if receipts.get('not_run'):line+=' '+msg('payment_autonomy.closing_stopped',stopped=receipts['not_run'])
        return line

    def _with_payment_autonomy_closing(self, job_id, text):
        """``text`` followed by the payment-mode closing line when the Work has one (#782)."""
        service=self.service
        try:line=service.payment_autonomy_closing(job_id)
        except Exception as exc:  # noqa: BLE001 - a summary line never fails the Work's finish
            LOG.warning('payment autonomy closing line not built work=%s kind=%s',job_id,type(exc).__name__)
            return text
        if not line:return text
        return f'{text}\n\n{line}' if text else line

    def _release_payment_autonomy(self, job, authorization):
        """Mark a mode receipt ``not_run`` when the final recheck stopped its step before dispatch.

        The record stays; only an ``authorized`` receipt is a replay hold, so the owner turning
        the mode off and on again does not leave that exact step refused (Codex P2 on #668).
        """
        service=self.service
        receipt=(authorization or {}).get('receipt')
        if receipt is None:return
        with service.store.db() as db:
            service.store.require_read_checkpoint_writer(db)
            db.execute("UPDATE tool_events SET status='not_run' WHERE id=? AND job_id=? AND tool='payment_autonomy' "
                       "AND status='authorized'",(receipt,job['id']))

    def _deliver_payment_autonomy_notice(self, job, authorization):
        """#782: show the Work's one status notice on its surface, edited in place when it can be.

        The text is the durable row's (``_record_payment_autonomy_status``), so the bubble reads
        what the transcript reads; without a row it is this authorization's own notice.
        """
        service=self.service
        surface=service.surface_of(job)
        if surface is None:return
        key=service.PAYMENT_STATUS_KEY+job['id']
        with service._payment_status_lock:
            try:
                with service.store.db() as db:
                    held=service.store.config(key,{},db=db) or {}
                    row=db.execute('SELECT content FROM messages WHERE id=? AND job_id=?',
                                   (held.get('row'),job['id'])).fetchone() if isinstance(held.get('row'),int) else None
                text=row['content'] if row and row['content'] else payment_autonomy_notice(authorization)
                shown=held.get('shown')
                if isinstance(shown,dict) and shown.get('text')==hashlib.sha256(text.encode()).hexdigest():return
                shown=surface.deliver_status_notice(text,shown)
                if isinstance(shown,dict):
                    with service.store.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        current=service.store.config(key,{},db=db) or {}
                        if current.get('row')==held.get('row'):
                            service.store.put(key,{**current,'shown':{**shown,'text':hashlib.sha256(text.encode()).hexdigest()}},db=db)
            except Exception:
                LOG.warning('payment autonomy notice delivery failed')

    def scheduled_payment_refusal(self, job, binding=None, *, capability=None, amount=None):
        service=self.service
        if not service.unattended_work(job):
            return None
        with service.store.db() as db:
            refusal = service._run_standing_refusal(job,db=db)
            if refusal and service.payment_autonomy_settings(db=db)['enabled']:
                root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db)
                if root is None:
                    return msg('payment_autonomy.standing_required', owner_language(service.store,job['id']))
                if root.get('refused'):
                    return self.refusal_text(root['refused'])  # #1832: a bound delegation says why
        return None
