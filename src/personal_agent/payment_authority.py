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
                      or self.bounds_refusal(root,current,db))
                return {**root,'refused':code} if code else root
            # #1832: a delegation bound to a line covers nothing while that line is stopped or its loss cap is
            # reached (or unmeasurable); another delegation the owner set may still cover the action.
            bounded=None
            for root in owner_roots.standing(db,now):
                if owner_roots.refusal(root,now,kind,capability,amount) is not None:continue
                code=self.bounds_refusal(root,current,db)
                if code is None:return root
                bounded=bounded or code
            return {'refused':bounded} if bounded else None

    def bounds_refusal(self, root, row, db):
        """#1832 (D3 A, stop): why a delegation bound to a line does not cover a new state-changing action now.

        ``None`` for a root with no line.  The line's stop ends every action under it (``line_not_active``).  With
        a loss cap: a cap reached earlier in its window holds (a latch that survives a restart and a recovery of
        the measured value), else the line's ledger is measured on ``db`` (the dispatch's own transaction, so two
        orders near the cap are judged one after the other against what is recorded); an unmeasurable loss refuses
        (fail closed).  The owner is told once per reached cap and window, and once a day while the loss is
        unknown; nothing is unwound (``flush_cap_trips``).  Only measures from the destination's own answers are
        read: never an AI-declared figure or a terms target.
        """
        from . import owner_roots
        if not owner_roots.bounded(root):return None
        line_id=root['line_id']
        if prep.line_refusal(db,line_id):return owner_roots.LINE_NOT_ACTIVE
        if not owner_roots.capped(root):return None
        service=self.service
        try:
            losses,window=service.preparations_service.ledger_service.losses_in(line_id,db)
        except Exception as exc:  # noqa: BLE001 - an unreadable ledger is an unknown loss (fail closed)
            LOG.warning('delegation loss not measured root=%s kind=%s',root['id'],type(exc).__name__)
            losses,window=None,None
        day=f'day:{window:.0f}' if window is not None else None
        windows=[owner_roots.CUMULATIVE_WINDOW,*([day] if day else [])]
        latched=owner_roots.tripped(db,root['id'],windows) or self._pending_latch(db,root['id'],windows)
        reached=owner_roots.reached_caps(root,losses)
        # Every reached cap is latched, even while another one already holds: a cumulative breach must not
        # lapse with a day latch (Codex P1 on #1845).  An unmeasurable loss is told only when nothing holds.
        for code,loss,limit in reached:
            if code==owner_roots.LOSS_UNKNOWN and (latched or any(item[0]!=code for item in reached)):
                continue
            win=owner_roots.CUMULATIVE_WINDOW if code==owner_roots.LOSS_CAP_CUMULATIVE else (day or 'day:unknown')
            self._note_cap_trip(db,{'root':root['id'],'line':line_id,'code':code,'window':win,
                                    'loss':str(loss) if loss is not None else None,'limit':limit,
                                    'row':(row['id'] if row is not None else None)})
        return latched or (reached[0][0] if reached else None)

    def _pending_latch(self, db, root_id, windows):
        """A reached cap noted but not yet written (its dispatch's transaction is still open) holds as a latch."""
        from . import owner_roots
        pending=self.service.__dict__.get('_cap_trips_pending') or ()
        ids=None
        for trip in list(pending):
            if trip['code']==owner_roots.LOSS_UNKNOWN or trip['window'] not in windows:continue
            ids=ids if ids is not None else set(owner_roots.lineage(db,root_id))
            if trip['root'] in ids:return trip['code']
        return None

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
        # A trip stays in the shared pending list, where ``_pending_latch`` sees it, until its write has committed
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
            text=msg('owner_roots.cap_notice_unknown',line=line)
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
