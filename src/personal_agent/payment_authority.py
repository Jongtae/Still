"""Payment autonomy, standing delegations and payment roots, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import functools
import hashlib
import json
import threading
import time
from contextlib import nullcontext
from decimal import Decimal

from .information_use import ORDER_AUTHORITY_LINE
from .messages import WEB_LANGUAGES
from .refusal_resolutions import mark_refusal
from .quickstart_service import (LOG, ToolError, msg, not_run, owner_language, prep)

def _until(root):
    """When ``root`` ends, in local time, or that the owner ends it."""
    return (time.strftime('%Y-%m-%d %H:%M',time.localtime(root['ends_at'])) if root.get('ends_at')
            else 'the owner ends it')


def _command_text(brief, root):
    """#2084: one line's entrusting by the owner's own typed message, as the context and the line's read state it."""
    from . import entrusted_lines as el
    return (f"the owner's own typed message entrusted line {el.line_name(brief)!r}; the line's work and its orders act "
            f"under that command until {_until(root)} (the payment autonomy switch and any loss caps on the account still apply); "
            "it needs no standing delegation and no renewal before then")


#: Guards each service's pending cap latches and measurement notices.
_CAP_TRIPS_LOCK = threading.Lock()

def cap_notice_id(notification):
    """#1849: the ``cap:<root>:<cap>:<window>`` id a loss-cap notice is bound to.

    A row's notice keeps it as its job id (its fingerprint is the row); an owner-wide notice, queued once per
    surface, keeps it as its fingerprint.
    """
    notification=notification or {}
    fingerprint=str(notification.get('fingerprint') or '')
    return fingerprint if fingerprint.startswith('cap:') else str(notification.get('job_id') or '')



def _order_name(label):
    """#2045: what identifies one sent order in its receipt label: the AI's description, else the values
    Still checked, else where the request went (Codex P2 on #2046: never the bare money line)."""
    from .code_run import APPROVAL_FIELDS_LABEL, APPROVAL_FIELDS_OK, APPROVAL_MONEY_LINE
    for part in str(label or '').split('\n\n'):
        lines=[line.strip() for line in part.strip().splitlines() if line.strip()]
        if not lines or lines[0]==APPROVAL_MONEY_LINE:continue
        if lines[0]==APPROVAL_FIELDS_LABEL:
            values=[line for line in lines[1:] if line!=APPROVAL_FIELDS_OK and not line.startswith(('✅','⚠️'))]
            if values:return ' · '.join(values)[:160]
            continue
        return lines[0][:160]
    return ''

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
            data = {'delegations': []}
            for root in owner_roots.standing(db, now):
                keys = ('id', 'effects', 'capabilities', 'amount_limit', 'ends_at', 'note')
                row = {key: root[key] for key in keys}
                if root.get('line_id'):
                    row.update({key: root[key] for key in ('line_id', *owner_roots.LOSS_CAPS)})
                    if settings_view:
                        amounts = self._loss_share_amounts(root, db)
                        languages = {'ko': 'ko', **WEB_LANGUAGES}
                        row['loss_scope'] = {web: self._loss_scope_text(root, amounts, lang)
                                             for lang, web in languages.items()}
                        row['loss_setup'] = self.loss_setup_texts(root, db)
                data['delegations'].append(row)
            if settings_view:
                data['revision'] = owner_roots.standing_revision(db,now)
                data['effect_kinds'] = owner_roots.EFFECT_KINDS
                data['lines'] = [{'id': line['line_id'], 'title': line['title'] or line['task']}
                                 for line in service.lines.lines()]
        if names or settings_view:
            data['capabilities'] = sorted({owner_roots.capability_name(name) for name in names})
        return data

    def context_line(self):
        """#2026: the order authority that stands now, as the gate reads it, for the current context; None for none.

        Facts only (the switch, each standing delegation's scope, end and caps, a cap that refuses now, and #2084 each
        active line the owner's own typed message entrusted, with that command's end): it grants nothing, and every
        order is still checked when it is made.
        """
        from . import entrusted_lines as el, owner_roots
        service=self.service
        with service.store.db() as db:
            now=service.preparations.clock()
            on=service.payment_autonomy_settings(db=db)['enabled']
            roots=owner_roots.standing(db,now)
            commands=self.line_commands(db,now)
            if not on and not roots and not commands:return None
            held={root['id'] for root,_code,_text in self.cap_hold(db)[0]} if roots else set()
            rows=[]
            for root in roots:
                brief=service.lines.readable(root['line_id'],db) if root.get('line_id') else None
                through=', '.join(root.get('capabilities') or ()) or 'any connected account'
                parts=[f"entrusted line {el.line_name(brief)!r}" if brief else 'any work',
                       'actions '+', '.join(root['effects'] or owner_roots.EFFECT_KINDS),
                       'through '+through]
                if root.get('amount_limit') is not None:parts.append(f"at most {root['amount_limit']:g} each")
                caps=', '.join(f'{name} {root[name]:g}' for name in owner_roots.LOSS_CAPS if root.get(name) is not None)
                if caps:parts.append('loss caps '+caps)
                parts.append('until '+_until(root))
                if root['id'] in held:parts.append('a loss cap is reached, so new orders are refused now')
                rows.append('; '.join(parts))
        return service._redact_known_secrets(
            ORDER_AUTHORITY_LINE+f"payment autonomy {'on' if on else 'off (each order or payment needs the owner to approve it)'}"
            +''.join(f' | standing delegation: {row}' for row in rows)
            +''.join(f' | owner command: {_command_text(brief,root)}' for root,brief in commands)).replace('\n',' ')

    def line_commands(self, db, now, line_id=None):
        """#2084: ``(root, brief)`` for each active line whose entrusting by the owner's own typed message stands now.

        That command is the owner root the line's work acts under (C17, #1703; ``record_line_root``), so the AI is
        told it beside the standing delegations instead of reading an older delegation's end as the line's authority.
        """
        from . import entrusted_lines as el, owner_roots
        found=[]
        for root in owner_roots.standing_line_roots(db,now):
            if line_id is not None and root['line_id']!=line_id:continue
            brief=self.service.lines.readable(root['line_id'],db)
            if brief and brief['state']==el.STATE_ACTIVE:found.append((root,brief))
        return found

    def line_command_text(self, line_id, db):
        """#2084: the owner command that entrusts ``line_id`` now, as one fact for the line's read; None for none."""
        found=self.line_commands(db,self.service.preparations.clock(),line_id)
        return self.service._redact_known_secrets(_command_text(found[0][1],found[0][0])) if found else None

    def _payment_root(self, job, binding, refusal, *, capability=None, amount=None, db=None, cap_exception=None):
        """#1704: the owner root one action is checked against, or None.

        A run whose row stands (``refusal`` None) acts under its row's root; the action must be inside its
        scope, else ``{'refused': code}``.  Any other run (Still's own work, a row with no root or an ended one)
        acts only under the first owner standing delegation that covers the action; a replay never does.  #2224: a
        delegation that names a line is there only for that line's runs (``owner_roots.line_allows``).
        Owner-typed Works are not preparations and keep the owner's own standing (None here).

        #1849 (D11): first, whatever Work sends it, the loss caps of every standing delegation whose account takes in
        ``capability`` are judged (``account_caps_refusal``); a reached or unmeasurable cap refuses the action
        (``{'refused': code}``), the owner's own typed Work excepted.
        """
        service=self.service
        from . import owner_roots
        from .owner_replay import is_replay
        if binding is None or is_replay(job):return None
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        kind=owner_roots.effect_kind(binding.get('action'))
        now=service.preparations.clock()
        with (service.store.db() if db is None else nullcontext(db)) as db:
            current=(db.execute('SELECT * FROM preparations WHERE id=?',(preparation_id,)).fetchone()
                     if preparation_id is not None else None)
            if current is not None and prep.stopped(db,dict(current)):
                # #1752 (C17): the owner stopped this work; its still-finishing run acts under no root and
                # no standing delegation either (as a stopped command's or line's run, which stops outright).
                return {'refused':'root_ended'}
            # Every capped delegation of the account is judged (and its reached caps latched) before any refusal
            # below is returned (Codex P1 on #1850).
            account=self.account_caps_refusal(job, capability, db, row=current, cap_exception=cap_exception)
            if account:return {'refused':account}
            if preparation_id is None:return None
            if refusal is None:
                row=current
                root=service.row_root(row,db=db)
                if root is None:return {'refused':'root_ended'}
                code=(owner_roots.refusal(root,now,kind,capability,amount)
                      or self.bounds_refusal(root, current, db, cap_exception=cap_exception))
                return {**root,'refused':code} if code else root
            # #1832: a delegation bound to a line covers nothing while that line is stopped or its loss cap is
            # reached (or unmeasurable); another delegation the owner set may still cover the action.
            bounded=None
            line=owner_roots.work_line(db,job)
            for root in owner_roots.standing(db,now):
                if not owner_roots.line_allows(root,line):continue
                if cap_exception and root['id'] != cap_exception[1]:continue
                if owner_roots.refusal(root,now,kind,capability,amount) is not None:continue
                code=self.bounds_refusal(root, current, db, cap_exception=cap_exception)
                if code is None:return root
                bounded=bounded or code
            return {'refused':bounded} if bounded else None

    def account_caps_refusal(self, job, capability, db, *, row=None, cap_exception=None):
        """#1849 (D11): why the loss caps on the account ``capability`` refuse a new state-changing action, or None.

        Owner decision 2026-12-13: a delegation's loss caps apply per account, the connection or capability the
        delegation names (``owner_roots.account_delegations``; an action whose connection is not known is taken in by
        every capped delegation).  At a reached cap, or when the loss cannot be measured, every state-changing action
        sent through that account is refused, whatever line, row, Work or root sends it.  The only exception is the
        owner's own typed conversation Work (``owner_typed_work``): the owner is present, so their typed orders and
        unwind proceed.  Each capped delegation is judged as in #1832 (``_caps_refusal``: latched caps hold, the ledger
        is measured on ``db``, the owner is told once), every one before the first refusal is returned.  Nothing is
        cancelled, narrowed or unwound.  ``row`` is the acting run's row, if any (its channel is told too).
        """
        from . import owner_roots
        if job is not None and self.service.owner_typed_work(job):return None
        now=self.service.preparations.clock()
        if row is None and job is not None:
            # #1849 review: the acting run's own row (a line run, a check or their continuation), so its channel is
            # told and the Telegram notice carries the Continue button; a Work with no row is told owner-wide.
            preparation_id=prep.preparation_of(job.get('request_key'))
            row=(db.execute('SELECT * FROM preparations WHERE id=?',(preparation_id,)).fetchone()
                 if preparation_id is not None else None)
        found=None
        line=owner_roots.work_line(db,job)
        for delegation in owner_roots.account_delegations(db,now,capability,line=line):
            code=self._caps_refusal(delegation, row, db, protective=cap_exception == (capability, delegation['id']))
            found=found or code
        return found

    def account_caps_hold(self, job, capability, db):
        """#1849: the cap code that would refuse ``job``'s state change on the account ``capability`` now, or None.

        The same judgment as ``account_caps_refusal`` without latching or telling anything (read-only), so a caller
        can learn whether a press it has not judged yet needs judging at all, or name the cap on an approval card.
        """
        from . import owner_roots
        if job is not None and self.service.owner_typed_work(job):return None
        now=self.service.preparations.clock()
        line=owner_roots.work_line(db,job)
        for delegation in owner_roots.account_delegations(db,now,capability,line=line):
            held,reached,_day,lifted,_loss_unknown,_losses=self._cap_state(delegation,db)
            code=(next((code for code in held if code not in lifted),None)
                  or next((item[0] for item in reached if item[0] not in lifted),None))
            if code:return code
        return None

    def has_capped_delegation(self, job, capabilities=(None,)):
        """Hold browser submits while a standing cap can trip, even between tool steps."""
        from . import owner_roots
        if job is None or self.service.owner_typed_work(job):
            return False
        try:
            with self.service.store.db() as db:
                caps = owner_roots.capped_delegations(db, self.service.preparations.clock())
                line = owner_roots.work_line(db, job)
                return any(owner_roots.account_covers(cap, capability, db=db, line=line)
                           for cap in caps for capability in capabilities)
        except Exception:  # noqa: BLE001 - an unreadable delegation list also requires the submit gate
            return True

    def caps_blocking_payment(self, job, capabilities, *, db=None, latch=False):
        """Return a cap refusal code, including LOSS_UNKNOWN when the state cannot be read."""
        from . import owner_roots
        try:
            with (self.service.store.db() if db is None else nullcontext(db)) as db:
                check = self.account_caps_refusal if latch else self.account_caps_hold
                codes = [check(job, capability, db) for capability in capabilities]
        except Exception:  # noqa: BLE001 - an unreadable cap cannot authorize autonomy
            return owner_roots.LOSS_UNKNOWN
        return next((code for code in codes if code), None)

    def cap_hold_text(self, job, capability):
        """Cap refusal text for the owner approving one exact action."""
        code = self.caps_blocking_payment(job, (capability,))
        return self.refusal_text(code) if code else ''

    def bounds_refusal(self, root, row, db, *, cap_exception=None):
        """#1832 (D3 A, stop): why a delegation bound to a line does not cover a new state-changing action now.

        ``None`` for a root with no line.  The line's stop ends every action under it (``line_not_active``).  With
        a loss cap, a cap whose latch holds in its window refuses (``owner_root_cap_trips``); else the ledger is
        measured on ``db`` (``_caps_refusal``).  Only measures from the destination's own answers are read: never an
        AI-declared figure or a terms target.
        """
        from . import owner_roots
        if not owner_roots.bounded(root):return None
        if prep.line_refusal(db,root['line_id']):return owner_roots.LINE_NOT_ACTIVE
        if not owner_roots.capped(root):return None
        return self._caps_refusal(root, row, db, protective=bool(cap_exception and cap_exception[1] == root['id']))

    def _cap_measurements(self, root, db):
        from . import owner_roots
        try:
            ledger = self.service.preparations_service.ledger_service
            root_id = root.get('narrow') or root.get('change') or root.get('id')
            return ledger.losses_in(root['line_id'], db, root_id=root_id)
        except Exception as exc:  # noqa: BLE001 - an unreadable ledger is an unknown loss (fail closed)
            LOG.warning('delegation loss not measured root=%s kind=%s', root.get('id'), type(exc).__name__)
            return None, None

    @staticmethod
    def _limit_text(root, window, equivalent, lang='ko'):
        from .line_ledger import amount
        fixed = root.get(f'{window}_loss_limit')
        pct = root.get(f'{window}_loss_pct')
        if pct is None:
            return fixed if fixed is not None else msg('owner_roots.standing_any', lang)
        share = msg('owner_roots.loss_share', lang, pct=amount(pct).removesuffix('.0'),
                    amount=amount(equivalent) if equivalent is not None else msg('owner_roots.loss_share_unknown', lang))
        return msg('owner_roots.loss_both', lang, fixed=fixed, share=share) if fixed is not None else share

    def _loss_scope_text(self, root, amounts, lang='ko'):
        from . import owner_roots
        caps = {window: self._limit_text(root, window, amounts.get(window), lang)
                for window in owner_roots.CAP_WINDOWS.values()}
        return msg('owner_roots.standing_scope_line', lang, line=root['line_id'], **caps)

    def _loss_share_amounts(self, root, db):
        from . import owner_roots
        if not any(root.get(key) is not None for key in owner_roots.LOSS_PCTS):
            return {}
        losses, _window = self._cap_measurements(root, db)
        return {window: owner_roots.share_amount(root, losses, window)
                for window in owner_roots.CAP_WINDOWS.values()}

    def loss_scope_text(self, root):
        with self.service.store.db() as db:
            db.execute('BEGIN')
            return self._loss_scope_text(root, self._loss_share_amounts(root, db))

    def loss_setup_status(self, root, db):
        """Explain what is missing using the reviewed map and ledger already stored on this device."""
        from . import owner_roots
        if not owner_roots.capped(root):
            return ''
        losses, _window = self._cap_measurements(root, db)
        if not owner_roots.loss_cap_state(root, losses)[1]:
            return ''
        ledger = self.service.preparations_service.ledger_service
        status = ledger.cap_map_status(root, losses or {}, db=db)
        if status != 'mapped':
            return status
        return 'unusable_read' if losses else 'no_read'

    @staticmethod
    def _loss_setup_text(status, lang='ko'):
        if not status:
            return ''
        guidance = 'run_read' if status in ('no_read', 'unusable_read') else 'review_map'
        # #1898: the gate sends the owner's own typed order whatever the caps say (``account_caps_refusal``).
        return '\n'.join(msg('owner_roots.ledger_' + key, lang) for key in (status, guidance, 'still_sends'))

    def loss_setup_texts(self, root, db):
        status = self.loss_setup_status(root, db)
        return {web: self._loss_setup_text(status, lang) for lang, web in {'ko': 'ko', **WEB_LANGUAGES}.items()}

    def loss_setup_notice(self, root, db=None):
        if db is None:
            with self.service.store.db() as conn:
                conn.execute('BEGIN')
                return self.loss_setup_notice(root, conn)
        return self._loss_setup_text(self.loss_setup_status(root, db))

    def _cap_state(self, root, db):
        """The loss-cap state of a capped ``root``: ``(held, reached, day, lifted, loss_unknown, losses)``.

        ``held`` are its latched caps (written, or noted and being written) in the current windows, ``reached`` the
        caps the ledger measured on ``db`` refuses now (``owner_roots.loss_cap_state``), ``day`` the settlement day's
        window, ``lifted`` the caps the owner continued past for that day (#1849), and ``loss_unknown`` whether any
        configured cap lacks a measurement for any source. The last item is the underlying ledger measurement.
        """
        from . import owner_roots
        losses,window=self._cap_measurements(root,db)
        day=f'day:{window:.0f}' if window is not None else None
        windows=[owner_roots.CUMULATIVE_WINDOW,*([day] if day else [])]
        held=list(dict.fromkeys([*owner_roots.tripped_codes(db,root['id'],windows),
                                 *self._pending_latches(db,root['id'],windows)]))
        reached,loss_unknown=owner_roots.loss_cap_state(root,losses)
        return held,reached,day,owner_roots.continued(db,root['id'],day),loss_unknown,losses

    def _caps_refusal(self, root, row, db, *, protective=False):
        """#1832, #1849: why capped delegation ``root``'s loss caps refuse a new state-changing action now, or None.

        A cap whose latch holds in its window refuses; else the ledger of the delegation's line is measured on ``db``
        (the dispatch's write transaction, so two orders near the cap are judged one after the other against what is
        recorded); an unmeasurable loss refuses (fail closed).  The owner is told once per reached cap and window, and
        once a day while the loss is unknown; nothing is unwound (``flush_cap_trips``).  A cap the owner continued
        past for today (``continue_caps``) does not refuse today; it is neither re-latched nor told again.
        """
        from . import owner_roots
        held,reached,day,lifted,loss_unknown,losses=self._cap_state(root,db)
        self._note_unadjusted_sources(db, root, losses)
        holding=[code for code in held if code not in lifted]
        refusing=[item for item in reached if item[0] not in lifted]
        # Every reached cap is latched, even while another one already holds: a cumulative breach must not
        # lapse with a day latch (Codex P1 on #1845).  An unmeasurable loss is told only when nothing holds.
        for code,loss,limit in refusing:
            if code==owner_roots.LOSS_UNKNOWN and (holding or any(item[0]!=code for item in refusing)):
                continue
            win=owner_roots.CUMULATIVE_WINDOW if code==owner_roots.LOSS_CAP_CUMULATIVE else (day or 'day:unknown')
            self._note_cap_trip(db,{'root':root['id'],'line':root['line_id'],'code':code,'window':win,
                                    'loss':str(loss) if loss is not None else None,'limit':limit,
                                    'limits':(() if code==owner_roots.LOSS_UNKNOWN else
                                              owner_roots.reached_limits(root,losses,code)),
                                    'share_amounts': {window: owner_roots.share_amount(root, losses, window)
                                                      for window in owner_roots.CAP_WINDOWS.values()},
                                    'row':(row['id'] if row is not None else None)})
        if protective:
            # The matched delegation's reached caps still latch. An unmeasurable loss stays fail-closed.
            return owner_roots.LOSS_UNKNOWN if loss_unknown else None
        return (holding[0] if holding else None) or (refusing[0][0] if refusing else None)

    @staticmethod
    def _window_read(db, line_id, window, day):
        """Whether the line's ledger has any balance read in the ``day`` (or cumulative) window."""
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_reads'").fetchone() is None:
            return False
        since = float(day.split(':', 1)[1]) if window == 'day' and day else 0
        return db.execute('SELECT 1 FROM line_ledger_reads WHERE line_id=? AND read_at>=? LIMIT 1',
                          (line_id, since)).fetchone() is not None

    def measured_caps_text(self, line_id, db):
        """#1948: the loss caps measured on this line's ledger, for its runs and reads, as the gate judges them now.

        ``_cap_state`` is the gate's own state, so the AI is never left to guess whether a cap can be measured.
        Read-only; '' for a line no standing delegation's caps are measured on.
        """
        from . import owner_roots
        from .line_ledger import amount
        lines,unadjusted=[],[]
        reads='; '.join(self.service.preparations_service.ledger_service.reviewed_reads())
        for root in owner_roots.capped_delegations(db,self.service.preparations.clock()):
            if root['line_id']!=line_id:continue
            held,_reached,day,lifted,_unknown,losses=self._cap_state(root,db)
            limits=owner_roots.measured_limits(root,losses)
            over={code for code,*_rest,reached in limits if reached}
            for code,window,key,loss,limit,unknown,reached in limits:
                latched=code in held or code in over
                if latched and code not in lifted:state='reached'
                # Continuing a reached cap does not lift an unknown loss; the gate names a window unknown only
                # while none of its limits is reached (``loss_cap_state``).
                elif unknown and code not in over and owner_roots.LOSS_UNKNOWN not in lifted:
                    # #2021: before the window's first balance read nothing is wrong yet; the run's own read settles it.
                    state='unread' if reads and not self._window_read(db,line_id,window,day) else 'unknown'
                elif unknown:state='unknown_continued'
                elif latched:state='continued'
                else:state='within'
                share=key in owner_roots.LOSS_PCTS
                lines.append(msg('lines.ledger_cap_'+window,
                                 limit=(self._limit_text({key:root[key]},window,limit) if share
                                        else amount(Decimal(str(root[key])))),
                                 loss=amount(loss) if loss is not None and not unknown else msg('lines.ledger_unknown'),
                                 state=msg('lines.ledger_cap_'+state,**({'reads':reads} if state=='unread' else {}))))
                unadjusted+=[source for source,item in (losses or {}).items()
                             if (item.get(f'{window}_pct',item[window]) if share else item[window])['flows_unadjusted']]
        if not lines:return ''
        # The gate decides, the AI does not judge the caps again (#2018): one statement of that, and what moves the figure.
        flows=[msg('lines.ledger_caps_flows')] if unadjusted else []
        if unadjusted:
            ledger=self.service.preparations_service.ledger_service
            flows+=[msg('lines.ledger_open_step',step=ledger.step_text(step,'owner_roots.flow_question'))
                    for step in ledger.open_steps(db) if any(ref['line']==line_id for ref in step['refs'])][:1]
        return '\n'.join([*dict.fromkeys(lines),msg('lines.ledger_caps_note'),*flows])

    def cap_hold(self, db, *, line_id=None):
        """#1849: ``(caps, day)``: the delegation caps that refuse now, and today's settlement window.

        ``caps`` are ``(delegation, cap, description)`` for each capped delegation's cap that refuses now (latched or
        reached, not continued); with ``line_id``, only the delegations whose ledger is that line's.  ``day`` is the
        first measurable settlement window found.  Read-only (nothing is latched or told here); used to name exactly
        what an owner continue covers: a continue is bound to the delegation whose cap was reached.
        """
        from . import owner_roots
        now=self.service.preparations.clock()
        caps,day=[],None
        windows=owner_roots.CAP_WINDOWS
        for delegation in owner_roots.standing(db,now):
            if not owner_roots.capped(delegation) or (line_id is not None and delegation['line_id']!=line_id):continue
            held,reached,window,lifted,_loss_unknown,losses=self._cap_state(delegation,db)
            day=day or window
            for code in dict.fromkeys([*held, *(item[0] for item in reached)]):
                if code in lifted:
                    continue
                cap_window = windows.get(code)
                description = None
                if cap_window is not None:
                    share = owner_roots.share_amount(delegation, losses, cap_window)
                    description = self._limit_text(delegation, cap_window, share, 'en')
                    if isinstance(description, (int, float)):
                        description = f'{description:g}'
                caps.append((delegation, code, description))
        return caps,day

    def continue_caps(self, caps, *, via, source, notice_window=None, notice_at=None):
        """#1849 (D11): the owner continues past exactly ``caps`` for today; the ``(delegation id, cap)`` pairs continued.

        Called only from the authenticated owner-interaction path: the owner's own typed words judged to ask for
        exactly this (``via`` owner-typed), or the cap notice's button bound to its delegation, cap and window
        (owner-button).  ``caps`` are the ``(delegation id, cap)`` pairs the owner was asked about; each continued pair
        lifts exactly that delegation's one cap for the settlement day of its own ledger, never another delegation's
        (not even one a narrowing put in its place), a cap reached after it was asked, or a later day.  The owner's act
        must fall in that settlement day (``notice_at``: the notice's time, or the typed message's), and a day notice
        only works for its own day (``notice_window``).  The delegations, their caps, every root and line stay exactly
        as they are; nothing is unwound.
        """
        from . import owner_roots
        service=self.service
        asked={(root_id,code) for root_id,code in caps or ()}
        chosen=[]
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            now=service.preparations.clock()
            latching=(owner_roots.LOSS_CAP_DAY,owner_roots.LOSS_CAP_CUMULATIVE)
            with _CAP_TRIPS_LOCK:
                pending=list(service.__dict__.get('_cap_trips_pending') or ())
            for delegation in owner_roots.capped_delegations(db,now):
                if not any(root_id==delegation['id'] for root_id,_code in asked):continue
                held,reached,day,lifted,_loss_unknown,losses=self._cap_state(delegation,db)
                if day is None or day=='day:unknown':continue
                if notice_at is not None and notice_at<float(day.split(':',1)[1]):continue
                if notice_window is not None and notice_window.startswith('day:') and notice_window!=day:continue
                refusing=[code for code in held if code not in lifted]+[code for code,_l,_m in reached if code not in lifted]
                picked=[code for code in dict.fromkeys(refusing) if (delegation['id'],code) in asked]
                if not picked:continue
                # A reached cap no order has tripped yet is latched first, in this transaction (Codex P1 on #1850):
                # the continue lifts it for today only, so a later day (even after a recovery) is capped again.  So is
                # a latch noted by a dispatch and not yet written.  The owner, who is continuing past it, is not told
                # again; a pending notice that was already written is not repeated either (``record_trip`` writes once).
                for code,loss,limit in reached:
                    if code in picked and code in latching:
                        win=owner_roots.CUMULATIVE_WINDOW if code==owner_roots.LOSS_CAP_CUMULATIVE else day
                        owner_roots.record_trip(db,now,delegation['id'],code,win,delegation['line_id'],
                                                str(loss) if loss is not None else None,limit,
                                                owner_roots.reached_limits(delegation,losses,code))
                for trip in pending:
                    if trip['root']==delegation['id'] and trip['code'] in picked and trip['code'] in latching:
                        owner_roots.record_trip(db,now,trip['root'],trip['code'],trip['window'],trip['line'],
                                                trip['loss'],trip['limit'],trip.get('limits') or ())
                written=owner_roots.record_continue(db,now,[(delegation['id'],code) for code in picked],day,via,source)
                if written:
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (source or f"delegation:{delegation['id']}",'delegation_cap_continue','recorded',
                                json.dumps({'delegation':delegation['id'],'caps':[code for _r,code in written],
                                            'window':day,'via':via},ensure_ascii=False),time.time()))
                chosen+=[(delegation['id'],code) for code in picked]
        if chosen:LOG.info('delegation caps continued by owner caps=%s via=%s',','.join(code for _r,code in chosen),via)
        return chosen

    def cap_names(self, delegation, db):
        """#1849 (D11): ``(account, delegation)``: how the owner reads a capped delegation's account and the delegation.

        The account is the connections it names (redacted), or every connection; the delegation is the owner's own
        note for it, else the line whose ledger measures its caps.
        """
        from . import entrusted_lines as el
        service=self.service
        names=delegation.get('capabilities')
        account=(', '.join(service._redact_known_secrets(name) for name in names) if names
                 else msg('owner_roots.cap_account_every'))
        if delegation.get('note'):
            return account,service._redact_known_secrets(delegation['note'])
        brief=service.lines.readable(delegation['line_id'],db) if delegation.get('line_id') else None
        return account,(service._redact_known_secrets(el.line_name(brief)) if brief else delegation.get('line_id') or '')

    def continue_by_button(self, notification):
        """#1849: the cap notice's button: continue exactly the cap it named, on the day it was sent; or None.

        The notice is bound to one delegation, cap and window (``cap:<root>:<cap>:<window>``, written only by
        ``_tell_cap_trip``); the button continues that delegation's cap for the settlement day the notice was sent
        in, and no other delegation's.  Returns ``{'account', 'delegation', 'caps'}``, or None when nothing applies.
        """
        from . import owner_roots
        service=self.service
        parts=cap_notice_id(notification).split(':')
        if len(parts)<4 or parts[0]!='cap' or parts[2] not in (owner_roots.LOSS_CAP_DAY,owner_roots.LOSS_CAP_CUMULATIVE,
                                                                 owner_roots.LOSS_UNKNOWN):
            return None
        root_id,code,window=parts[1],parts[2],':'.join(parts[3:])
        with service.store.db() as db:
            root=owner_roots.get(db,root_id)
            if root is None:return None
            account,delegation=self.cap_names(root,db)
        created=notification.get('created')
        continued=self.continue_caps([(root_id,code)],via='owner-button',source=f"notice:{notification.get('id')}",
                                     notice_window=window,notice_at=created if isinstance(created,(int,float)) else 0)
        if not continued:return None
        return {'account':account,'delegation':delegation,'caps':list(dict.fromkeys(cap for _root,cap in continued))}

    def _pending_latches(self, db, root_id, windows):
        """Reached caps noted but not yet written (their dispatch's transaction is still open) hold as latches."""
        from . import owner_roots
        pending=self.service.__dict__.get('_cap_trips_pending') or ()
        found=[]
        for trip in list(pending):
            if trip['code']==owner_roots.LOSS_UNKNOWN or trip['window'] not in windows:continue
            if trip['code'] not in found and owner_roots.latch_holds(db,root_id,{
                    'root_id':trip['root'],'cap':trip['code'],'limits':trip.get('limits')}):
                found.append(trip['code'])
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

    def refusal_error(self, code, tool_code='payment_autonomy_changed'):
        return mark_refusal(not_run(ToolError(self.refusal_text(code), tool_code)), code)

    def _note_unadjusted_sources(self, db, root, losses):
        """Tell the owner when a configured cap uses value without a flow adjustment."""
        pending = {}
        for source, measures in (losses or {}).items():
            windows = [measures[window] for window in ('day', 'cumulative')
                       if root.get(f'{window}_loss_limit') is not None]
            windows.extend(measures.get(f'{window}_pct', measures[window]) for window in ('day', 'cumulative')
                           if root.get(f'{window}_loss_pct') is not None)
            if any(measure['flows_unadjusted'] for measure in windows):
                notice = f"ledger-flows-unadjusted:{hashlib.sha256(source.encode()).hexdigest()}"
                if not db.execute('SELECT 1 FROM messages WHERE job_id=?', (notice,)).fetchone():
                    pending[notice] = source
        if pending:
            with _CAP_TRIPS_LOCK:
                self.service.__dict__.setdefault('_unadjusted_sources_pending', {}).update(pending)
            if not db.in_transaction:
                self.flush_cap_trips()

    def _flush_unadjusted_sources(self):
        """Write the transcript and outbox together after the dispatch transaction ends."""
        service = self.service
        with _CAP_TRIPS_LOCK:
            pending = dict(service.__dict__.get('_unadjusted_sources_pending', {}))
        for notice, source in pending.items():
            try:
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if not db.execute('SELECT 1 FROM messages WHERE job_id=?', (notice,)).fetchone():
                        now = service.preparations.clock()
                        text = msg('lines.ledger_flows_unadjusted', source=service._redact_known_secrets(source))
                        db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                                   ('assistant', text, prep.CHANNEL_WEB, now, notice))
                        for owner, generation, surface in service.preparations_service.budget_notice_destinations():
                            service.store.telegram.queue_notification(
                                f'{notice}@{surface}', owner, generation, prep.LEDGER_FLOWS_NOTICE_KIND,
                                notice, surface, db=db, created=now)
                with _CAP_TRIPS_LOCK:
                    service.__dict__['_unadjusted_sources_pending'].pop(notice, None)
            except Exception as exc:  # noqa: BLE001 - keep the notice queued for the next flush
                LOG.warning('ledger measurement notice not recorded kind=%s', type(exc).__name__)
                return

    def _note_cap_trip(self, db, trip):
        """Record ``trip`` now when ``db`` holds no write transaction; else keep it for ``flush_cap_trips``.

        A refusal raised inside a dispatch transaction rolls that transaction back, so the latch and its one
        notice are written in a transaction of their own once the dispatch's has ended.
        """
        service=self.service
        lock=_CAP_TRIPS_LOCK
        with lock:
            pending=service.__dict__.setdefault('_cap_trips_pending',[])
            same=[item for item in pending if (item['root'],item['code'],item['window'])==
                  (trip['root'],trip['code'],trip['window'])]
            # Another limit reached before the first write: a second item, so one a flush is writing never changes.
            if not same or not set(trip.get('limits') or ())<={limit for item in same for limit in item.get('limits') or ()}:
                pending.append(trip)
        if not db.in_transaction:
            self.flush_cap_trips()

    def flush_cap_trips(self):
        """Persist pending measurement notices and reached-cap latches."""
        self._flush_unadjusted_sources()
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
                                               trip['loss'],trip['limit'],trip.get('limits') or ()):
                        # #2196: a refusal measured before the owner's answer can be written after it.
                        service.preparations_service.ledger_service.release_latches(db,trip['line'])
                        if db.execute('SELECT 1 FROM owner_root_cap_trips WHERE root_id=? AND cap=? AND win=?',
                                      (trip['root'],trip['code'],trip['window'])).fetchone():
                            self._tell_cap_trip(db,trip,now)
                written(trip)
            except Exception as exc:  # noqa: BLE001 - the refusal stands; the latch and its notice are retried later
                LOG.warning('delegation cap notice not recorded root=%s kind=%s',trip['root'],type(exc).__name__)
                return

    def _tell_cap_trip(self, db, trip, now):
        """The one owner notice of a newly written latch, in the latch's own transaction."""
        from . import owner_roots
        service=self.service
        # #1849 (D11): the notice names the account the cap pauses and the delegation that set it.
        root=owner_roots.get(db,trip['root']) or {'id':trip['root'],'line_id':trip['line']}
        account,delegation=self.cap_names(root,db)
        shares = trip.get('share_amounts', {})
        if trip['code']==owner_roots.LOSS_UNKNOWN:
            # #1849: with no measurable settlement day there is nothing to continue for today, so the notice offers
            # no continue (and the surface shows no button for it).
            text=msg('owner_roots.cap_notice_unknown_unmeasured' if trip['window']=='day:unknown'
                     else 'owner_roots.cap_notice_unknown',account=account,delegation=delegation)
            if any(root.get(key) is not None for key in owner_roots.LOSS_PCTS):
                text += '\n' + self._loss_scope_text(root, shares)
            setup = self.loss_setup_notice(root, db)
            if setup:
                text += '\n' + setup
            if trip['window'] != 'day:unknown' and any(root.get(f'day_{key}') is not None
                                                       for key in ('loss_limit', 'loss_pct')):
                losses, window = self._cap_measurements(root, db)
                if losses == {} and window is not None and trip['window'] == f'day:{window:.0f}':
                    text += '\n' + msg('owner_roots.baseline_question', reference=f"{root['id']}-{window:.0f}")
        else:
            from .line_ledger import amount
            window=owner_roots.CAP_WINDOWS[trip['code']]
            limit=trip['limit']
            if root.get(f'{window}_loss_pct') is not None:
                configured=self._limit_text(root,window,shares.get(window))
                limit=msg('owner_roots.loss_reached_limit', settings=configured, limit=amount(limit))
            text=msg('owner_roots.cap_notice_reached',account=account,delegation=delegation,limit=limit,
                     loss=amount(Decimal(trip['loss'])) if trip['loss'] is not None else trip['loss'],which=msg('owner_roots.cap_which_'+trip['code']))
        notice=f"cap:{trip['root']}:{trip['code']}:{trip['window']}"
        db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                   ('assistant',text,prep.CHANNEL_WEB,now,notice))
        row=db.execute('SELECT * FROM preparations WHERE id=?',(trip['row'],)).fetchone() if trip['row'] else None
        covered=set()
        if row is not None:
            service.preparations._queue_status_notice(db,row,notice,prep.LOSS_CAP_NOTICE_KIND,now)
            covered={item['surface'] for item in db.execute(
                'SELECT surface FROM telegram_notifications WHERE job_id=? AND kind=?',(notice,prep.LOSS_CAP_NOTICE_KIND))}
        # #1849 review: the notice and its Continue button reach the owner on every paired conversation, as the
        # owner-wide budget notice does, whether or not an acting row was told on its own channel (a web row's channel
        # has no outbox; a Telegram row's covers only Telegram).  A surface the row's notice already reached is not
        # told again; the notice id rides in the fingerprint (``cap_notice_id``); one outbox row per surface.  The
        # latch is written once, so each surface is told once.
        for owner,generation,surface in service.preparations_service.budget_notice_destinations():
            if surface in covered:continue
            service.store.telegram.queue_notification(f'{notice}@{surface}',owner,generation,
                                                      prep.LOSS_CAP_NOTICE_KIND,notice,surface,db=db,created=now)
        LOG.info('delegation cap refused root=%s cap=%s window=%s',trip['root'],trip['code'],trip['window'])

    def loss_caps_code(self, root, db):
        """#1898: read-only ``_caps_refusal``: the loss cap of ``root`` that refuses now, or None, whatever its line does."""
        from . import owner_roots
        if not owner_roots.capped(root):return None
        held,reached,_day,lifted,_unknown,_losses=self._cap_state(root,db)
        codes=[code for code in held if code not in lifted]+[item[0] for item in reached if item[0] not in lifted]
        return codes[0] if codes else None

    def _account_caps(self, db, now):
        """#1898: read-only ``account_caps_refusal`` for every account: ``(code, delegation)`` of each cap that refuses now.

        The gate judges these per account whatever root an action is under, a capped delegation's own actions included.
        """
        from . import owner_roots
        found=[(self.loss_caps_code(item,db),item) for item in owner_roots.capped_delegations(db,now)]
        return [(code,item) for code,item in found if code]

    def listing_caps(self):
        """#2367: ``_account_caps`` for one read-only listing, measured when a row first needs it and then reused.

        Every row of a listing is told from the same ledger, so N rows need one measurement.  Only text is made
        from it: the payment gate never takes it and measures on its own transaction at each decision.
        """
        @functools.cache
        def caps():
            with self.service.store.db() as db:
                return tuple(self._account_caps(db,self.service.preparations.clock()))
        return caps

    def _open_scopes(self, roots, db, now, account_caps=None):
        """#1898: ``(open, refusals)``: where a run under any of ``roots`` may send an order now, and where it may not.

        ``open`` are ``(root, accounts)`` (None: any account); ``refusals`` are ``(code, accounts)``, one per code.  A
        root whose line stopped covers nothing (``bounds_refusal``); a loss cap closes its account under every root.  A
        web origin covers its subdomains, so a cap on one closes only that part of a root's account.
        """
        from . import owner_roots
        covers=owner_roots.account_covers
        usable=[root for root in roots if not (owner_roots.bounded(root) and prep.line_refusal(db,root['line_id']))]
        # #2047: a capped delegation naming no connection holds the connections its line's ledger reads, and every
        # account for a root of its own line.
        lines={root.get('line_id') for root in usable}
        caps=[(code,item if item.get('line_id') in lines else {**item,'capabilities':owner_roots.account_names(item,db)})
              for code,item in (self._account_caps(db,now) if account_caps is None else account_caps())]
        opened,refused=[],[]
        for root in usable:
            names=root.get('capabilities')
            free=None if names is None else [name for name in names if not any(covers(item,name) for _code,item in caps)]
            if free or free is None and all(item.get('capabilities') for _code,item in caps):
                opened.append((root,free))
        for code,item in caps:
            names=item.get('capabilities')
            if any(root.get('capabilities') is None or names is None
                   or any(covers(item,name) for name in root['capabilities']) or any(covers(root,name) for name in names)
                   for root in usable):
                refused.append((code,names))
        if not usable:
            refused=[(owner_roots.LINE_NOT_ACTIVE,root.get('capabilities')) for root in roots]
        merged={}
        for code,names in refused:
            merged[code]=None if names is None or merged.get(code,()) is None else sorted({*merged.get(code,()),*names})
        return opened,list(merged.items())

    def run_authority(self, row, *, db=None, account_caps=None):
        """#1898: the one answer to "may a run of ``row`` send an order now, and under what".

        The payment gate's own rules (``_payment_root``), read without an action: autonomy off asks per action; a
        stopped row acts under nothing; a row whose own root stands acts under it, else under any owner standing
        delegation that is there for its runs (#2224).  Where a stopped line or a loss cap refuses, the accounts and the reason are named beside what is
        open, so a run is never told it cannot order where the gate would let it, nor told it may where a cap refuses.
        ``{'key': message key, 'open': [(root, accounts)], 'refusals': [(code, accounts)]}`` (accounts None: any).
        """
        service=self.service
        from . import owner_roots
        now=service.preparations.clock()
        row=dict(row) if row is not None else {}
        with (service.store.db() if db is None else nullcontext(db)) as db:
            if row.get('id') and 'state' not in row:
                current=db.execute('SELECT * FROM preparations WHERE id=?',(row['id'],)).fetchone()
                if current is not None:row={**dict(current),**row}
            if row.get('id') and prep.stopped(db,row):
                return {'key':'payment_autonomy.run_standing_ended','open':[],'refusals':[]}
            refusal=service.row_standing_refusal(row,db=db)
            legacy=('payment_autonomy.run_standing_ended' if refusal!='payment_autonomy.changed' else
                    'payment_autonomy.run_not_entrusted' if row.get('accepted_by')==prep.ACCEPTED_OWNER_WORK
                    and row.get('origin') not in prep.STILL_SET_ORIGINS else 'payment_autonomy.run_self_set')
            if not self.payment_autonomy_settings(db=db)['enabled']:
                # Off: no run pays without a per-action approval it cannot ask for, whatever covers it.
                return {'key':'payment_autonomy.run_approval' if refusal is None else legacy,'open':[],'refusals':[]}
            if refusal is None:
                root=service.row_root(row,db=db)
                if root is None:return {'key':'payment_autonomy.run_allowed','open':[],'refusals':[]}
                key,roots='payment_autonomy.run_allowed',[root]
            else:
                key,roots='payment_autonomy.run_delegated',[root for root in owner_roots.standing(db,now)
                                                            if owner_roots.stands(root,now)
                                                            and owner_roots.line_allows(root,row.get('line_id'))]
                if not roots:return {'key':legacy,'open':[],'refusals':[]}
            opened,refusals=self._open_scopes(roots,db,now,account_caps)
            return {'key':key if opened else 'payment_autonomy.run_capped','open':opened,'refusals':refusals}

    def run_text(self, row, *, db=None, lang=None, account_caps=None):
        """#1898: what a run (and Settings) is told about its orders, from ``run_authority``.

        ``account_caps`` is one listing's shared measurement (``listing_caps``).
        """
        found=self.run_authority(row,db=db,account_caps=account_caps)
        every=msg('owner_roots.standing_any',lang)
        if found['key']=='payment_autonomy.run_delegated':
            lines=[msg(found['key'],lang,accounts=', '.join(accounts or [every]),
                       effects=', '.join(root.get('effects') or [every])) for root,accounts in found['open']]
        else:
            lines=[] if found['key']=='payment_autonomy.run_capped' else [msg(found['key'],lang)]
        lines+=[msg('payment_autonomy.run_capped',lang,reason=self.refusal_text(code),
                    accounts=', '.join(accounts or [msg('owner_roots.cap_account_every',lang)]))
                for code,accounts in found['refusals']]
        return '\n'.join(dict.fromkeys(lines))

    def effect_root(self, job, binding, *, capability=None, amount=None, db=None, cap_exception=None):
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
            root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db,
                                       cap_exception=cap_exception)
        if root is None:
            return {'root':None,'owner_typed':False,'object':None,'refused':None,'now':now}
        if root.get('refused'):
            return {'root':None,'owner_typed':False,'object':None,'refused':root['refused'],'now':now}
        return {'root':root['id'],'owner_typed':False,'object':root,'refused':None,'now':now}

    def _authorize_payment_autonomy(self, job, binding, description, *, ticket=None, dispatch=False, db=None, capability=None, amount=None, also=(), cap_exception=None,
                                    protective_observation=None):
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
                    result=service._authorize_payment_autonomy(job,binding,description,ticket=ticket,dispatch=True,db=db,capability=capability,amount=amount,also=also,
                                                            cap_exception=cap_exception,
                                                            protective_observation=protective_observation)
            finally:
                # #1832: a cap reached at dispatch is latched and told after the dispatch's transaction ends.
                self.flush_cap_trips()
            return result
        if dispatch and also:
            code = self.caps_blocking_payment(job, also, db=db, latch=True)
            if code:
                if ticket:
                    raise self.refusal_error(code)
                return None
        mode=service.payment_autonomy_settings(db=db)
        refusal=service._run_standing_refusal(job,db=db)
        root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db,
                                   cap_exception=cap_exception)
        if refusal and (binding is None or root is None):
            if ticket:
                if not mode['enabled']:refusal='payment_autonomy.changed'
                lang=owner_language(service.store,job['id']) if refusal=='payment_autonomy.standing_required' else None
                raise not_run(ToolError(msg(refusal,lang),'payment_autonomy_changed'))
            return None
        if binding is not None and root is not None and root.get('refused'):
            # #1704: outside the root's scope (effect kind, account, amount): refused with the reason.
            if ticket:raise self.refusal_error(root['refused'])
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
        if protective_observation is not None:
            authorization['protective_observation'] = protective_observation
        receipt=db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job['id'],'payment_autonomy','authorized',json.dumps({'scope':'payment','effect':'none',
                    'evidence':authorization},ensure_ascii=False),time.time())).lastrowid
        return {**authorization,'receipt':receipt,'scope':scope}

    def payment_autonomy_closing(self, job_id, *, name=False):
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
            # #2045: a Work that ends without its answer names what it sent, in the AI's own words.
            named=[json.loads(row['detail']).get('evidence',{}).get('label','') for row in db.execute(
                "SELECT detail FROM tool_events WHERE job_id=? AND tool='payment_autonomy' AND status='authorized' ORDER BY id",
                (job_id,))] if name else []
            calls,_unscoped=_effect_call_history(db,job_id)
        observed=failed=unknown=0
        for work,_action,effect,status,_detail in calls:
            if work!=job_id:continue
            if effect==EFFECT_UNKNOWN or (effect==EFFECT_CHANGED and status=='running'):unknown+=1
            elif effect==EFFECT_CHANGED and status=='succeeded':observed+=1
            elif effect==EFFECT_CHANGED:failed+=1
        # #1971: only what the owner can use; a result Still never saw is still said, never passed over.
        line=msg('payment_autonomy.closing',allowed=receipts['authorized'])
        if failed:line+=' '+msg('payment_autonomy.closing_failed',failed=failed)
        if unknown:line+=' '+msg('payment_autonomy.closing_unknown',unknown=unknown)
        if not (observed or failed or unknown):line+=' '+msg('payment_autonomy.closing_unseen')
        if receipts.get('not_run'):line+=' '+msg('payment_autonomy.closing_stopped',stopped=receipts['not_run'])
        named=[name for name in map(_order_name,named) if name]
        return line+''.join(f'\n- {text}' for text in named)

    def _with_payment_autonomy_closing(self, job_id, text, *, name=False):
        """``text`` followed by the payment-mode closing line when the Work has one (#782)."""
        service=self.service
        try:line=service.payment_autonomy_closing(job_id,name=name)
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

    def scheduled_payment_refusal(self, job, binding=None, *, capability=None, amount=None):
        blocked = self.scheduled_payment_block(job, binding, capability=capability, amount=amount)
        return blocked[1] if blocked else None

    def scheduled_payment_block(self, job, binding=None, *, capability=None, amount=None):
        service=self.service
        if not service.unattended_work(job):
            return None
        with service.store.db() as db:
            refusal = service._run_standing_refusal(job,db=db)
            if service.payment_autonomy_settings(db=db)['enabled']:
                root=service._payment_root(job,binding,refusal,capability=capability,amount=amount,db=db)
                if refusal and root is None:
                    return 'unattended_run', msg('payment_autonomy.standing_required', owner_language(service.store,job['id']))
                if root is not None and root.get('refused') and (refusal or root['refused'] in self.bound_codes()):
                    # #1832: a bound delegation says why; #1849 (D11): so does a reached cap on the account, also
                    # for a run whose own row stands.
                    return root['refused'], self.refusal_text(root['refused'])
        return None
