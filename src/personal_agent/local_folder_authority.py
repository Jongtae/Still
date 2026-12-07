"""Local folder authority requests, selection and approval, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import hmac
import json
import time
from pathlib import Path

from .quickstart_service import (ConnectorContractError, ConversationHandoffError, FileWorkspace,
                                 LOCAL_AUTHORITY_KIND, LOCAL_AUTHORITY_LABELS, LOCAL_AUTHORITY_PREVIEWS,
                                 LOCAL_AUTHORITY_SCOPES, LOCAL_DOCUMENT_RESUME_KEY, LOCAL_FOLDER_READ,
                                 LOCAL_KEPT_WORKSPACE_TEXT, LOCAL_REFERENCE_READ, LOCAL_RESULT_WRITE,
                                 LOCAL_RESUMED_KEY, LOCAL_RESUMED_NOTICE, _owner_key, folder_grants,
                                 local_authority_guidance, local_folder_picker, local_refusal_text, msg)


class LocalFolderAuthority:
    """Local folder requests and grants over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def local_authority_need(self, capabilities, job_id):
        """The declared local authority a read-only turn found missing, or None.

        Keyed on the typed tool result (``needs_setup`` + ``requires``), never
        on the owner's wording: the model chose the tool, Still decides
        whether the grant exists.
        """
        service=self.service
        # Eligibility is decided from every *attempted* call, including one that
        # raised, so a failed effect (a delegation, a note) is never re-run.
        if not service.may_continue(job_id,'resume')[0]:return None
        need=None
        for result in capabilities.memo.values():
            if isinstance(result,dict) and result.get('needs_setup') is True and result.get('requires') in LOCAL_AUTHORITY_SCOPES:
                need=need or result['requires']
        return need

    def recorded_local_authority_need(self, job_id, since=None):
        """The declared local authority a call another process ran found missing, or None (#182 review).

        A trusted-local CLI's folder reads and result saves run in the bridge, so their results never
        reach this process's ``memo``; their durable events carry the typed ``requires``.  Guarded
        by the one continuation rule (``may_continue``, #618): only a Work whose every prior action,
        the CLI turn included, has an observed disposition that changed nothing parks and resumes.
        """
        service=self.service
        if not service.may_continue(job_id,'resume')[0]:return None
        with service.store.db() as db:
            # ``since``: the attempt's first event id (``last_event_id``), so an earlier attempt's need is not reused.
            rows=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND status='succeeded' AND id>? ORDER BY id",
                            (job_id,since or 0)).fetchall()
        for row in rows:
            try:detail=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):continue
            evidence=detail.get('evidence') if isinstance(detail,dict) else None
            if (isinstance(evidence,dict) and evidence.get('requires') in LOCAL_AUTHORITY_SCOPES
                    and 'setup-required' in (evidence.get('qualifiers') or ())):
                return evidence['requires']
        return None

    def workspace_authority_need(self):
        """Which folder a save-a-result request still lacks: the read first, then the write."""
        service=self.service
        active=FileWorkspace(service.store).active()
        if not active.get('references'):return LOCAL_REFERENCE_READ
        if not active.get('workspace'):return LOCAL_RESULT_WRITE
        return None

    def local_folder_request_url(self):
        service=self.service
        base=service.local_settings_url()
        return base+'#settings/files' if base else ''

    def park_for_local_authority(self, job, key, notice=''):
        """Park one Work for one local authority and say the one next action."""
        service=self.service
        owner_id=service.issuer_owner_id(job)
        try:
            _handle,superseded=service.local_handoff.park(owner_id,job['id'],key,generation=service._owner_generation(owner_id))
        except ConnectorContractError as exc:
            raise ValueError(local_refusal_text(exc.reason)) from None
        if superseded:
            service.cancel_superseded_work([superseded])
        guidance=notice+local_authority_guidance(key,service.local_folder_request_url())
        with service.store.db() as db:
            service._record_connection_wait(db,job,guidance)
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',(job['id'],'local_authority','requested',json.dumps({'authority':LOCAL_AUTHORITY_KIND[key],'scopes':list(LOCAL_AUTHORITY_SCOPES[key])}),time.time()))
        service.update_task_card(job,'awaiting_connection')
        return True

    def _local_handoff_owner(self, row):
        """Recover the parked owner from the hashed index row, never from the request."""
        service=self.service
        # Match current issuers by their stored hash; ordering grants no authority.
        candidates=[*service.surface_connector_owners(),'local-owner']
        for candidate in candidates:
            if hmac.compare_digest(_owner_key(candidate),str(row.get('owner',''))):
                return candidate
        return None

    def _local_row(self, handoff_id):
        service=self.service
        if not isinstance(handoff_id,str) or not handoff_id:return None
        for key in LOCAL_AUTHORITY_SCOPES:
            row=service.resume_index.record(key,handoff_id=handoff_id)
            if row:
                return key,row
        return None

    def _plan_local_grant(self, key, value):
        """Validate one folder for one declared authority; nothing is written yet."""
        service=self.service
        if key==LOCAL_FOLDER_READ:
            # #820: a folder a Work asked for is never a broad one; the owner grants that in Settings.
            path=folder_grants.validate(value,service.store,broad_allowed=False)
            paths=[root.get('path') for root in service.store.config('file_roots',[]) if isinstance(root,dict)]
            if str(path) not in paths and len(paths)>=8:raise ValueError(msg('quickstart_service.folder_limit'))
            def commit(*, db=None):
                with service.lock:
                    current=[root.get('path') for root in service.store.config('file_roots',[],db=db) if isinstance(root,dict)]
                    if str(path) not in current:service._save_roots({'paths':[*current,str(path)]},db=db)
            return path,commit
        return FileWorkspace(service.store).plan_grant('reference' if key==LOCAL_REFERENCE_READ else 'workspace',value)

    def folder_picker_available(self):
        service=self.service
        return bool(service.folder_picker) or local_folder_picker.available()

    def pick_settings_folder(self, body):
        """Return a validated Settings draft path without saving or granting it."""
        service=self.service
        prompts={'read':LOCAL_FOLDER_READ,'reference':LOCAL_REFERENCE_READ,'result':LOCAL_RESULT_WRITE}
        kind=body.get('kind')
        if not isinstance(kind,str) or kind not in prompts:
            raise ValueError(msg('quickstart_service.invalid_folder_kind'))
        picker=service.folder_picker or local_folder_picker.choose_folder
        value=picker(service.LOCAL_PICKER_PROMPTS[prompts[kind]])
        if value is None:return {'state':'cancelled'}
        # A draft, not a grant: a broad read folder is confirmed when it is saved (#820); the
        # result-write folder is never a broad one.
        path=folder_grants.validate(value,service.store,confirm_broad=True,broad_allowed=kind!='result')
        return {'state':'selected','name':path.name,'path':str(path)}

    def local_authority_requests(self):
        """Pending folder requests for the owner-local approval surface."""
        service=self.service
        requests=[]
        for key in LOCAL_AUTHORITY_SCOPES:
            for row in service.resume_index.records(key):
                job=service.store.job(row['work_id']) if row else None
                if not job or job.get('status')!='awaiting_connection':continue
                selected=service._local_selections.get(row['handoff_id'])
                requests.append({'handoff_id':row['handoff_id'],'authority':LOCAL_AUTHORITY_KIND[key],
                                 'label':LOCAL_AUTHORITY_LABELS[key],'preview':LOCAL_AUTHORITY_PREVIEWS[key],
                                 'request':service._progress_title(job.get('message'),job['id']),
                                 'selection':{'name':Path(selected).name,'path':selected} if selected else None})
        return {'requests':requests,'picker':service.folder_picker_available()}

    def select_local_folder(self, body):
        """Choose (not yet grant) one folder for one pending request on this Mac."""
        service=self.service
        found=service._local_row(body.get('handoff_id') if isinstance(body,dict) else None)
        if not found:raise ConversationHandoffError('no_pending_work')
        key,row=found
        value=body.get('path')
        if value is None:
            picker=service.folder_picker or local_folder_picker.choose_folder
            value=picker(service.LOCAL_PICKER_PROMPTS[key])
            if not value:return {'state':'cancelled'}
        path,_commit=service._plan_local_grant(key,value)
        service._local_selections[row['handoff_id']]=str(path)
        return {'state':'selected','authority':LOCAL_AUTHORITY_KIND[key],'name':path.name,'path':str(path),
                'preview':LOCAL_AUTHORITY_PREVIEWS[key]}

    def approve_local_folder(self, body):
        """Grant exactly the selected folder for exactly one authority, then resume once."""
        service=self.service
        with service._local_approve_lock:
            return service._approve_local_folder(body)

    def _approve_local_folder(self, body):
        service=self.service
        found=service._local_row(body.get('handoff_id') if isinstance(body,dict) else None)
        if not found:raise ConversationHandoffError('no_pending_work')
        key,row=found
        selected=service._local_selections.get(row['handoff_id'])
        if not selected:raise ValueError(msg('quickstart_service.pick_folder_on_mac'))
        # Re-validate at approval: the folder may have changed since selection.
        _path,commit=service._plan_local_grant(key,selected)
        owner=service._local_handoff_owner(row)
        if owner is None:raise ConversationHandoffError('wrong_owner')
        job=service.store.job(row['work_id'])
        if not job or job.get('status')!='awaiting_connection':
            service.resume_index.supersede(connector_id=key,owner_id=owner,work_id=row['work_id'])
            service._local_selections.pop(row['handoff_id'],None)
            raise ConversationHandoffError('work_already_completed')
        # A result folder set in Settings meanwhile is never silently replaced:
        # the request continues with it and the owner is told so.
        # Keyed on a usable workspace actually existing (active() drops a blocked
        # one), not on what else the request still lacks.
        kept_existing=False
        def schedule(work_id):
            nonlocal kept_existing
            # The exact grant, queue CAS and continuation marker commit together.
            # A lost pending.complete may leave a claim, but never a granted
            # folder with an unreachable original Work. Settings shares the lock.
            with service.lock, service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if service._local_handoff_owner(row)!=owner:
                    raise ConversationHandoffError('wrong_owner')
                if row.get('generation','')!=service._owner_generation(owner):
                    raise ConversationHandoffError('generation_changed')
                if service.work_stopped(work_id):
                    raise ConversationHandoffError('work_already_completed')
                scheduled=service._schedule_resumed_work(work_id,db=db)
                if not scheduled:raise ConversationHandoffError('work_already_completed')
                kept_existing=key==LOCAL_RESULT_WRITE and bool(FileWorkspace(service.store).active().get('workspace'))
                if not kept_existing:commit(db=db)
                service._remember_work(LOCAL_RESUMED_KEY,work_id,db=db)
                return True
        try:
            try:
                _work_id,scheduled=service.local_handoff.resume(owner,key,LOCAL_AUTHORITY_SCOPES[key],schedule,
                                                             generation=service._owner_generation(owner),
                                                             abandon=service._abandon_local_work,handoff_id=row['handoff_id'])
            except ConnectorContractError:
                # Another approval of the same request completed first; the
                # compare-and-set already refused a second schedule.
                raise ConversationHandoffError('replayed_resume') from None
        except ConversationHandoffError as exc:
            if exc.reason in ('wrong_owner','generation_changed','work_already_completed'):
                changed=service.local_handoff.settle(row,exc.reason,service._abandon_local_work)
                if changed and service._surface_work(job):
                    service._present_outcome(service.store.job(job['id']),delivered=False,blocked=False)
            if service._surface_work(job):service._notify_owner(owner,local_refusal_text(exc.reason))
            raise
        finally:
            current=service.resume_index.record(key,handoff_id=row['handoff_id'])
            if not current or current.get('handoff_id')!=row['handoff_id']:
                service._local_selections.pop(row['handoff_id'],None)
        if service._surface_work(job):
            service._notify_owner(owner,LOCAL_KEPT_WORKSPACE_TEXT if kept_existing else LOCAL_RESUMED_NOTICE[LOCAL_AUTHORITY_KIND[key]])
        return {'state':'approved','authority':LOCAL_AUTHORITY_KIND[key],'scheduled':scheduled,'name':Path(selected).name,
                'kept_existing':kept_existing}

    def deny_local_folder(self, body):
        """The owner declined: nothing is granted and the parked Work fails explicitly."""
        service=self.service
        found=service._local_row(body.get('handoff_id') if isinstance(body,dict) else None)
        if not found:raise ConversationHandoffError('no_pending_work')
        key,row=found
        service._local_selections.pop(row['handoff_id'],None)
        service.resume_index._release(key,row.get('handoff_id'))
        service._abandon_local_work(row['work_id'],'denied')
        owner=service._local_handoff_owner(row)
        if owner:service._notify_owner(owner,local_refusal_text('denied'))
        return {'state':'denied'}

    def retire_document_consent(self):
        """Clear what the removed document-sharing consent stored (#820); returns the parked Works dropped.

        A Work an earlier version parked for that approval is no longer parked on
        anything: it stays failed as recorded and is never resumed now.  Its kept
        Telegram photo is released unless another owner wait still needs it.
        """
        service=self.service
        with service.lock:
            raw=service.store.config(LOCAL_DOCUMENT_RESUME_KEY,{})
            with service.store.db() as db:
                # #820: the removed public page approval's list of addresses goes with it.
                db.execute('DELETE FROM config WHERE key IN (?,?,?)',(LOCAL_DOCUMENT_RESUME_KEY,'document_sharing','public_page_sharing'))
        parked=[key for key in (raw if isinstance(raw,dict) else ()) if isinstance(key,str)]
        for work_id in parked:
            if not service.photo_work_has_pending_resume(work_id):service.store.remove_telegram_photo(work_id)
        return parked

    def _abandon_local_work(self, work_id, reason):
        service=self.service
        changed=service._fail_waiting_work(work_id,local_refusal_text(reason))
        if changed:service.update_task_card(service.store.job(work_id),'failed')
        return changed
