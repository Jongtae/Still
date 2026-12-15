"""Connector needs, parked Work and connector or native handoff resumption, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json

from .quickstart_service import (CONTINUE_TEXT, ConnectorContractError, ConnectorHandoff, ConversationHandoffError,
                                 EFFECT_RETRY_REFUSAL, LOCAL_AUTHORITY_SCOPES, UNKNOWN_EFFECT_RETRY_REFUSAL,
                                 WORK_STOPPED, local_refusal_text, msg, ws)


class ConnectorHandoffs:
    """Connector needs, parked Work and connector or native handoff resumption over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def connection_handoff(self, job, decision):
        """Owner guidance when a required connector is unavailable, else None.

        Nothing is invoked here and no connection is ever reported as having
        happened.  When the capability is not configured in this installation
        at all there is no connection to offer, so the request fails with that
        stated reason instead of being parked for a handoff that cannot come.
        """
        service=self.service
        connector_id=ConnectorHandoff.requirement(decision)
        if connector_id is None:
            return None
        if not service.connector_handoff:
            # This installation declares no connectors at all, so there is no
            # prerequisite to detect and no connection to offer.  Injecting
            # nothing must change nothing: every intent keeps exactly the
            # behaviour it had before this unit, which the pre-existing suite
            # is the evidence for.
            return None
        if not service.connector_handoff.known(connector_id):
            raise ValueError(ConnectorHandoff.unavailable(connector_id))
        return service._park_for_connector(job,connector_id)

    def _park_for_connector(self, job, connector_id):
        """Park one Work for one unmet connector and return the guidance, or None when ready."""
        service=self.service
        owner_id=service.issuer_owner_id(job)
        result=service.connector_handoff.prerequisite('local-owner',connector_id)
        if result is None:
            return None
        try:
            _handle,superseded=service.connector_handoff.park(owner_id,job['id'],connector_id,
                                                           generation=service._owner_generation(owner_id))
        except ConnectorContractError as exc:
            raise ValueError(ConnectorHandoff.refusal_text(exc.reason)) from None
        if superseded:
            service.cancel_superseded_work([superseded])
        # The guidance names the connection the owner must make; without the
        # address that makes it, the owner is told what is missing and not
        # where to go.  The URL is this connector's own start route, so it is
        # never invented and never names a port this process did not bind.
        return service.connector_handoff.guidance(result,service.connector_connect_url(connector_id))

    def connector_need(self, capabilities, job_id, since=None):
        """The connector a turn that changed nothing found missing: a typed read result, else a refused change."""
        service=self.service
        return service.connector_read_need(capabilities,job_id) or service.recorded_connector_write_need(job_id,since)

    def recorded_connector_write_need(self, job_id, since=None):
        """The write connection a change refused before dispatch named (#363), or None.

        The refusal is a failed event of either route (``_error_observation`` records ``requires``);
        guarded like ``connector_read_need``: only a Work whose every attempt changed nothing parks.
        """
        service=self.service
        from .agent_runtime import EFFECT_NONE, record_effect
        if not service.connector_handoff or not service.may_continue(job_id,'resume')[0]:return None
        with service.store.db() as db:
            rows=db.execute("SELECT tool,status,detail FROM tool_events WHERE job_id=? AND status='failed' AND id>? ORDER BY id",
                            (job_id,since or 0)).fetchall()
        for row in rows:
            try:detail=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):continue
            if not isinstance(detail,dict):continue
            need=detail.get('requires')
            if (need in service.PARKABLE_WRITE_CONNECTORS and service.connector_handoff.known(need)
                    and record_effect(detail.get('host_action') or row['tool'],detail,row['status'])==EFFECT_NONE):
                return need
        return None

    def connector_read_need(self, capabilities, job_id):
        """The declared connector a read-only turn found missing, or None.

        Keyed on the typed tool result (``needs_setup`` + ``requires``) and
        guarded exactly like ``local_authority_need``: only a Work whose every
        attempt was a read may be parked and resumed.
        """
        service=self.service
        if not service.connector_handoff or not service.may_continue(job_id,'resume')[0]:return None
        for result in capabilities.memo.values():
            if (isinstance(result,dict) and result.get('needs_setup') is True
                    and result.get('requires') in service.PARKABLE_READ_CONNECTORS
                    and service.connector_handoff.known(result['requires'])):
                return result['requires']
        return None

    def park_for_connector_read(self, job, connector_id, notice=''):
        """Park a read-only Work for one connection; one durable resume, like a pre-run handoff."""
        service=self.service
        guidance=service._park_for_connector(job,connector_id)
        if guidance is None:
            return False
        guidance=notice+guidance
        with service.store.db() as db:
            service._record_connection_wait(db,job,guidance)
        service.update_task_card(job,'awaiting_connection')
        return True

    def supersede_pending_handoffs(self, except_work_id=None, owner_id=None):
        """Drop this owner's pending resume paths because the owner corrected course."""
        service=self.service
        if not service.resume_index:return []
        dropped=service.resume_index.supersede(owner_id=owner_id,except_work_id=except_work_id)
        return service.cancel_superseded_work(dropped)

    def _schedule_resumed_work(self, work_id, *, db=None):
        """Re-queue one parked Work and report whether *this* call did it.

        The `AND status='awaiting_connection'` predicate is the exactly-once
        decision, and it is the same compare-and-set the shipped Drive resume
        already uses.  `rowcount` is read rather than discarded precisely so a
        duplicate callback, a recovered claim and a restart are observably
        refused here instead of silently making the resume at-least-once.
        """
        service=self.service
        if db is None:
            with service.store.db() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return service._schedule_resumed_work(work_id,db=connection)
        return db.execute("UPDATE jobs SET status='queued',error=NULL,delivery='none' WHERE id=? AND status='awaiting_connection'",(work_id,)).rowcount==1

    def resume_connector_work(self, connector_id, owner_id, granted_scopes):
        """Resume the Work parked for one connector, exactly once.

        This never reports a connection itself.  The caller must already have
        observed one, and the Wave 0 contract re-checks `require_connected`
        inside `claim`, so a handoff whose connector is denied, disconnected,
        re-auth pending or blocked is refused rather than resumed.
        """
        service=self.service
        if not service.connector_handoff:
            raise ValueError(ConnectorHandoff.unavailable(connector_id))
        records=service.connector_handoff.records(connector_id,owner_id=None if owner_id=='local-owner' else owner_id)
        if not records:
            reason='wrong_owner' if service.connector_handoff.record(connector_id) else 'no_pending_work'
            raise ConversationHandoffError(reason)
        resumed=[]
        refused=[]
        for row in records:
            try:
                issuer=service._local_handoff_owner(row)
                if issuer is None:raise ConversationHandoffError('wrong_owner')
                work_id,scheduled=service.connector_handoff.resume(
                    issuer,connector_id,granted_scopes,service._schedule_resumed_work,
                    generation=service._owner_generation(issuer),abandon=service._abandon_parked_work,
                    handoff_id=row['handoff_id'])
                resumed.append({'work_id':work_id,'scheduled':scheduled})
            except ConversationHandoffError as exc:
                # One expired or stale wait must not starve other valid Works.
                refused.append({'work_id':row['work_id'],'reason':exc.reason})
                if issuer is not None and row.get('generation','')==service._owner_generation(issuer):
                    service._notify_owner(issuer,ConnectorHandoff.refusal_text(exc.reason))
        if not resumed:
            raise ConversationHandoffError(refused[0]['reason'])
        representative=next((row for row in resumed if row['scheduled']),resumed[-1])
        return {**representative,'connector_id':connector_id,'resumed':resumed,'refused':refused}

    def settle_native_handoffs(self):
        """Close dead native/local waits without an owner callback or a model call."""
        service=self.service
        if not service.resume_index:return 0
        notices=[]
        # Local approval publishes the selected grant and queue together.
        # Serialize settlement with its claim/commit/complete boundary.
        with service._local_approve_lock:
            for row in service.resume_index.records():
                key=row['connector_id']
                local=key in LOCAL_AUTHORITY_SCOPES
                handoff=service.local_handoff if local else service.connector_handoff
                if handoff is None:continue
                job=service.store.job(row['work_id'])
                if not job or not ws.is_awaiting_connection(job.get('status')):
                    # Keep claimed/queued recovery handles: their claimant, not
                    # an expired offer, still owns completion after a crash.
                    if not job or ws.is_terminal(job.get('status')):
                        if job:
                            try:
                                handoff.pending.complete(row['resume_token'],service.issuer_owner_id(job),
                                                         key,row['handoff_id'])
                            except ConnectorContractError:
                                pass  # Unclaimed/terminal offers need no claim or scheduling.
                        handoff._release(key,row['handoff_id'])
                    continue
                owner=service._local_handoff_owner(row)
                if owner is None:
                    reason='wrong_owner'
                elif row.get('generation','')!=service._owner_generation(owner):
                    reason='generation_changed'
                else:
                    try:
                        reason=handoff.pending.settlement_reason(row['resume_token'],owner,key,row['work_id'])
                    except ConnectorContractError as exc:
                        if exc.reason=='invalid_clock':continue
                        reason=exc.reason
                if not reason:continue
                text=local_refusal_text(reason) if local else ConnectorHandoff.refusal_text(reason)
                if handoff.settle(row,reason,lambda work_id,_reason:service._fail_waiting_work(work_id,text)):
                    service._local_selections.pop(row['handoff_id'],None)
                    notices.append((row['work_id'],owner,text,row.get('generation','')))
        for work_id,owner,text,generation in notices:
            job=service.store.job(work_id)
            service.update_task_card(job,'failed')
            if service._surface_work(job):service._present_outcome(job,delivered=False,blocked=False)
            if owner and generation==service._owner_generation(owner):service._notify_owner(owner,text)
        return len(notices)

    def resume_ready_native_work(self):
        """Recover a committed connection when its callback lost the queue handoff.

        Readiness is current local registry state, not a new provider probe.
        The existing exact claim/complete and Work CAS perform continuation;
        local folder requests still require their own exact selected approval.
        """
        service=self.service
        handoff=service.connector_handoff
        if handoff is None:return 0
        resumed=0
        for row in handoff.records():
            key=row['connector_id']
            if not handoff.known(key):continue
            job=service.store.job(row['work_id'])
            if not job or not ws.is_awaiting_connection(job.get('status')):continue
            owner=service._local_handoff_owner(row)
            if owner is None or row.get('generation','')!=service._owner_generation(owner):continue
            terminal='failed'
            try:
                if handoff.prerequisite(owner,key) is not None:continue
                # #618 E2: the same rule that let the Work park decides its resume.
                _ok,blocker=service.may_continue(job['id'],'resume')
                if blocker in ('unknown','unaccounted'):
                    refusal=UNKNOWN_EFFECT_RETRY_REFUSAL;terminal='unknown' if blocker=='unknown' else 'failed'
                elif blocker=='limit':
                    refusal=msg(CONTINUE_TEXT['limit'])
                elif blocker:
                    refusal=EFFECT_RETRY_REFUSAL
                elif service.work_stopped(job['id']):
                    refusal=WORK_STOPPED
                else:
                    refusal=None
            except (ValueError,TypeError,KeyError):
                # Unreadable request/effect evidence cannot license replay or
                # prevent independent queued Works from reaching the worker.
                refusal=UNKNOWN_EFFECT_RETRY_REFUSAL;terminal='unknown'
            if refusal:
                changed=handoff.settle(row,'unsafe_resume',
                    lambda work_id,_reason:service._fail_waiting_work(work_id,refusal,status=terminal))
                if changed:
                    current=service.store.job(job['id'])
                    service.update_task_card(current,terminal)
                    if service._surface_work(current):
                        service._present_outcome(current,delivered=False,blocked=False)
                        service._notify_owner(owner,refusal)
                continue
            try:
                _work_id,scheduled=handoff.resume(owner,key,handoff._required_scopes(key),
                    service._schedule_resumed_work,generation=service._owner_generation(owner),
                    abandon=service._abandon_parked_work,handoff_id=row['handoff_id'])
                resumed+=int(scheduled)
            except (ConnectorContractError,ConversationHandoffError) as exc:
                # Another callback may have settled this exact handle. A
                # retryable claim stays quiet; terminal failure is told once.
                current=service.store.job(job['id'])
                if current and ws.is_failed(current.get('status')) and service._surface_work(current):
                    service._notify_owner(owner,ConnectorHandoff.refusal_text(exc.reason))
        return resumed

    def deny_connector_work(self, connector_id, owner_id, reason='denied'):
        """Fail the parked Work explicitly after a refused or failed connection."""
        service=self.service
        if not service.connector_handoff:
            raise ValueError(ConnectorHandoff.unavailable(connector_id))
        records=service.connector_handoff.records(connector_id,owner_id=None if owner_id=='local-owner' else owner_id)
        if not records:
            reason='wrong_owner' if service.connector_handoff.record(connector_id) else 'no_pending_work'
            raise ConversationHandoffError(reason)
        for row in records:
            issuer=service._local_handoff_owner(row)
            if issuer is None or row.get('generation','')!=service._owner_generation(issuer):continue
            work_id=service.connector_handoff.deny(issuer,connector_id,handoff_id=row['handoff_id'])
            service._abandon_parked_work(work_id,reason)
            service._notify_owner(issuer,ConnectorHandoff.refusal_text(reason))
        return records[-1]['work_id']
