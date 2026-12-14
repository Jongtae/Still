"""Connector input checks, authority state, effect claims and call records, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json
import time

from .quickstart_service import (CONNECTOR_APPROVAL_NOTE, LOG, owner_mcp, step_binding, trust_record,
                                 work_stop_requested)


class ConnectorAuthority:
    """Connector input checks, authority state, effect claims and call records over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def _connector_input_safe(self, values):
        """Reject credential structures before classification, cards or effect dispatch.

        Adapt the existing credential-shape and stored-secret exclusions to
        structured tool input. Do not mask a value then approve a hidden action.
        Credentials belong in the connection's secret channel, not arguments.
        """
        service=self.service
        from .browser_session import action_input_safe
        return action_input_safe(service.store,values)

    def _connector_approval_note(self, job_id, input_digest):
        service=self.service
        with service.store.db() as db:
            row=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool=? AND status='recorded' "
                           "AND json_extract(detail,'$.input_digest')=? ORDER BY id DESC LIMIT 1",
                           (job_id,CONNECTOR_APPROVAL_NOTE,input_digest)).fetchone()
        return json.loads(row['detail'])['approval_note'] if row else ''

    def record_connector_configuration(self, job, engine, definitions):
        """Bind approvals to the actual launch definitions without retaining credentials."""
        service=self.service
        fingerprints={name:service.connector_input_digest('connection-definition',definition)
                      for name,definition in definitions.items() if definition is not None}
        current=service.store.turn_provenance(job['id']) or {}
        configurations=dict(current.get('connector_configurations') or {})
        configurations[engine]=fingerprints
        # Unlike optional diagnostics, failure to persist this authority input
        # prevents the launch. Only keyed digests enter durable provenance.
        service.store.put_turn_provenance(job['id'],{**current,'connector_configurations':configurations})

    def _connector_authority_state(self, job, target, effect):
        """What one connector action's approval is bound to besides its tool and input (#619).

        Only the connection used: its trust record, whether it is still one the owner confirmed
        and that server's own confirmation revision (a reconnect of it voids), and its configuration.  Owner decision 2026-11-03: never unrelated state (the whole
        AI-connections switch record, the other servers the owner confirmed), so a change elsewhere
        no longer voids a pending approval.  Whether connections are on is checked again when the
        action runs (``_connector_authority_current``).
        """
        service=self.service
        record=trust_record.hand(service.store,target)
        state={'trust_revision':record['revision'],'trust_epoch':record['epoch'],
               'engine':target['engine'],'connection':target['identity'],'kind':target['kind'],
               'owner_generation':service._owner_generation(service.issuer_owner_id(job)),
               'confirmed':target['identity'] in owner_mcp.confirmed(service.store,target['engine']),
               'confirmation_revision':owner_mcp.server_revision(service.store,target['engine'],target['identity']),
               'configuration_digest':((service.store.turn_provenance(job['id']) or {}).get('connector_configurations') or {}).get(target['engine'],{}).get(target['identity']),
               'effect':effect}
        return json.dumps(state,sort_keys=True,separators=(',',':'))

    def _connector_action_binding(self, job, tool, values, target, effect):
        service=self.service
        return step_binding(job['id'],'connector_call','',tool,
                            argument=json.dumps(values,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False),
                            state=service._connector_authority_state(job,target,effect))

    def _connector_authority_current(self, job, target, binding, effect, operation):
        service=self.service
        current=trust_record.hand(service.store,target)
        state=step_binding(job['id'],'connector_call','','',state=service._connector_authority_state(job,target,effect))
        return (not service.work_stopped(job['id']) and service.ai_connections_enabled() and current['state']=='active'
                and current['operations'].get(operation)!='refused' and not (effect=='mutate' and current['money'])
                and (target['kind']!='owner-mcp' or target['identity'] in owner_mcp.confirmed(service.store,target['engine']))
                and binding['state_digest']==state['state_digest'])

    def _connector_effect_claim(self, job, detail, input_digest, binding, target, *, approved_next=False):
        """Reserve one exact effect before returning permission to the worker.

        A crash after reservation has an unknown outcome, never a licence to
        repeat. Existing Work events supply the durable claim; no new queue.
        """
        service=self.service
        from .agent_runtime import _claim_target, effect_mutation_refusal, effect_work_chain
        ledger = getattr(service.current_decision_budget(),'ledger',None)
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if ledger is not None and ledger.lapse(db=db):return None
            if effect_mutation_refusal(db,service.store,job['id'],_claim_target(target),replay_keys={input_digest},
                                       approved_next=approved_next):return None
            from .agent_runtime import line_rehearsal
            if line_rehearsal(db,job['id']):return None
            if not service._connector_authority_current(job,target,binding,detail['evidence']['effect'],detail['evidence']['operation']):return None
            if any(work_stop_requested(service.store,work['id']) for work in effect_work_chain(db,job['id'])):
                return None
            return db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                              (job['id'],'connector_permission','claiming',json.dumps(detail,ensure_ascii=False),time.time())).lastrowid

    def _connector_turn_accounted(self, job_id, engine, meta, *, allow_effects=False):
        """Require complete CLI observations and a current decision per invocation."""
        service=self.service
        if not isinstance(meta,dict) or service.cli_host_actions(meta) is None:return False
        with service.store.db() as db:
            decisions=service._connector_decisions(db,job_id,engine,include_consumed=True)
            observed_effects=set()
            if allow_effects:
                for row in db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='connector_read' AND status='succeeded'",(job_id,)):
                    detail=json.loads(row['detail'])
                    if detail.get('effect') in ('mutate','payment'):observed_effects.add(detail.get('permission_event'))
        calls=[]
        for call in meta.get('tool_calls') or []:
            # Claude's denial record is the outcome of an earlier tool_use, not another invocation.
            if call.get('type')=='tool_use' and call.get('status')=='denied':continue
            name=(f"mcp__{call.get('server')}__{call.get('name')}" if call.get('type')=='mcp_tool_call'
                  else call.get('name'))
            found=owner_mcp.tool_server(name)
            if found:
                queue=decisions.get((found[0],owner_mcp.tool_identity(name),found[2]),[])
                # A denial is not an execution. Only explicit CLI denial evidence
                # can remove its attempted tool_use; an arbitrary failed result
                # remains unknown without a covering read decision.
                denied=any(r.get('name')==name and r.get('status')=='denied' for r in meta.get('tool_calls') or [])
                wanted='denied' if denied else 'allowed'
                index=next((i for i,r in enumerate(queue) if r['status']==wanted),None)
                decision=queue.pop(index) if index is not None else {}
                if (decision.get('status')=='allowed' and (decision.get('effect')=='read' or allow_effects and decision.get('id') in observed_effects)
                        or decision.get('status')=='denied' and denied):continue
            calls.append(call)
        return service.cli_host_actions({**meta,'tool_calls':calls})==()

    def record_connector_overlap(self, db, job_id, tool, detail):
        """#970: observed connection use by overlapping Works, never an admission lock.

        Reuse the effect ledger's target identity; keep only IDs, not call arguments.
        The caller owns the event transaction so simultaneous observations cannot miss each other.
        """
        service=self.service
        from .agent_runtime import _call_target, TARGET_API, TARGET_CONNECTION
        try:detail=json.loads(detail) if isinstance(detail,str) else detail
        except (TypeError,ValueError):return
        target=_call_target(tool,detail)
        if not target or target[0] not in (TARGET_API,TARGET_CONNECTION):return
        peers=set()
        for row in db.execute("SELECT e.job_id,e.tool,e.detail FROM tool_events e JOIN jobs j ON j.id=e.job_id "
                              "WHERE j.status='running' AND e.status='succeeded' AND e.job_id!=?",(job_id,)):
            try:other=_call_target(row['tool'],json.loads(row['detail']))
            except (TypeError,ValueError):continue
            if other and other[:2]==target[:2]:peers.add(row['job_id'])
        for peer in sorted(peers):
            receipt={'other_work_id':peer,'kind':target[0],'identity':target[1]}
            encoded=json.dumps(receipt,sort_keys=True)
            if not db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='connector_overlap' AND detail=?",
                              (job_id,encoded)).fetchone():
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job_id,'connector_overlap','observed',encoded,time.time()))

    def record_connector_calls(self, job_id, calls, engine=None):
        """Record the AI-side calls a worker's own stream shows, and fail closed on one Still never allowed.

        A call counts as decided only when this Work holds an ``allowed``
        decision for the same service and operation (Claude Code's permission
        prompt or the Codex hook).  An undecided call that ran means the
        decision point did not hold (for example a CLI that skipped the hook):
        it is recorded, and the owner's servers are switched off for every
        engine until the owner confirms them again (contract §6: lowering is
        automatic and told).
        """
        service=self.service
        undecided=[]
        observations=[]
        if engine not in trust_record.ENGINES:
            provenance=service.store.turn_provenance(job_id) or {}
            workers=[row for row in provenance.get('workers') or () if isinstance(row,dict)]
            engine=workers[-1].get('engine') if workers else None
        if engine not in trust_record.ENGINES:
            return []
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            decisions=service._connector_decisions(db,job_id,engine)
            start=db.execute("SELECT MAX(id) FROM tool_events WHERE job_id=? AND tool='subscription_engine' AND status='running'",(job_id,)).fetchone()[0] or 0
            observed=[json.loads(row['detail']) for row in db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='connector_read' AND id>?",(job_id,start))]
            for call in calls[:30]:
                if not isinstance(call,dict) or call.get('status') not in ('succeeded','failed'):continue
                found=owner_mcp.tool_server(call.get('tool'))
                if found is None:continue
                kind,service_name,operation=found
                identity=owner_mcp.tool_identity(call.get('tool'))
                if call.get('call_ref') and any(row.get('call_ref')==call['call_ref'] and row.get('input_digest')==call.get('input_digest')
                    and row.get('evidence',{}).get('engine')==engine and row.get('evidence',{}).get('identity')==identity
                    and row.get('evidence',{}).get('operation')==operation for row in observed):continue
                queue=decisions.get((kind,identity,operation),[])
                index=next((i for i,r in enumerate(queue) if r['status']=='allowed' and
                            (r.get('effect')=='read' or call.get('input_digest') and call.get('input_digest')==r.get('input_digest'))),None)
                decision=queue.pop(index) if index is not None else {}
                decided=decision.get('status')=='allowed' and decision.get('effect') in ('read','mutate','payment')
                detail={'scope':'ai-connection','host_action':'connector_read','effect':('none' if decision.get('effect')=='read' else decision.get('effect') if call['status']=='succeeded' else 'unknown') if decided else 'unknown',
                        'permission_event':decision.get('id'),
                        'evidence':{'engine':engine,'service':service_name,'identity':identity,
                                    'operation':operation,'kind':kind}}
                for key in ('call_ref','input_digest'):
                    if call.get(key):detail[key]=call[key]
                observed.append(detail)
                event=db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                 (job_id,'connector_read',call['status'],json.dumps(detail,ensure_ascii=False),time.time()))
                if call['status']=='succeeded':service.record_connector_overlap(db,job_id,'connector_read',detail)
                if decided:observations.append((event.lastrowid,detail,call['status']))
                if call['status']=='succeeded' and not decided:
                    undecided.append(detail['evidence'])
            for evidence in undecided[:5]:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job_id,'connector_undecided','failed',json.dumps({'scope':'ai-connection','host_action':'connector_undecided',
                                                                              'evidence':evidence,'error':service.UNDECIDED_CALL_TEXT},ensure_ascii=False),time.time()))
        for detail in observed:
            service.store.mark_outside_content(job_id,{'category':'ai-connection', **detail['evidence']})
        for _, detail, status in observations:
            if detail.get('permission_event'):
                with service.store.db() as db:
                    permission=db.execute('SELECT detail FROM tool_events WHERE id=?',(detail['permission_event'],)).fetchone()
                ticket=json.loads(permission['detail']).get('write_ticket') if permission else None
                service.self_set_write_finished(service.store.job(job_id),ticket,observed=status=='succeeded')
        if undecided:
            LOG.warning('undecided AI-side call observed job=%s count=%s',job_id,len(undecided))
            # Required shutdown cannot depend on optional bounded history writes.
            for engine_id in owner_mcp.ENGINES:
                if owner_mcp.confirmed(service.store,engine_id):owner_mcp.set_confirmed(service.store,engine_id,[])
            # #1297: a failure lowers the hand's rung (contract §6: lowering is automatic and recorded).
            for evidence in undecided[:5]:
                try:
                    target=trust_record.connection(evidence['engine'],evidence['kind'],evidence['identity'],evidence['service'])
                    trust_record.lower(service.store,target,'undecided call observed')
                except ValueError:pass
        for event_id,detail,outcome in observations:
            evidence=detail['evidence']
            target=trust_record.connection(evidence['engine'],evidence['kind'],evidence['identity'],evidence['service'])
            try:
                record=trust_record.observe(service.store,target,evidence['operation'],outcome,job_id)
            except ValueError:
                evidence['trust_record_unavailable']=True
            else:
                if outcome=='failed' and record['state']=='active':evidence['trust_rung']=record['rung']
            if evidence.get('trust_record_unavailable') or evidence.get('trust_rung'):
                with service.store.db() as db:
                    service.store.require_read_checkpoint_writer(db)
                    db.execute('UPDATE tool_events SET detail=? WHERE id=?',(json.dumps(detail,ensure_ascii=False),event_id))
        return undecided

    def connector_effect_progress(self, work_id):
        """Observed outcomes and unresolved dispatch claims, never tool arguments."""
        service=self.service
        from .agent_runtime import external_effect_progress
        return external_effect_progress(service.store,work_id)
