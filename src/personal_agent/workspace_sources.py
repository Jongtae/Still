"""File workspace roots, Chrome history settings and the per-Work lookup sources record, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import time

from .quickstart_service import (LOG, WORK_SOURCES_BACKFILL_KEY, WORK_SOURCES_BACKFILL_VERSION, WORK_SOURCES_KEY,
                                 WORK_SOURCES_LIMIT, backfill_work_sources, base_label, chrome_history,
                                 FileWorkspace, folder_grants, history_provenance, LedgerSuperseded,
                                 lookup_sources, msg, OwnerLocalRequired)


class WorkspaceSources:
    """File workspace and Work source records over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def chrome_history_settings(self, action, body=None, *, local_surface=False):
        service=self.service
        if not local_surface:
            raise OwnerLocalRequired(msg('chrome_history.local_only'))
        if action == 'grant':
            if body.get('confirm') is not True:
                raise chrome_history.HistoryError('confirm_grant')
            service.chrome_history.grant(body.get('profile_dir'))
        elif action == 'revoke':
            service.chrome_history.revoke(body.get('profile_dir'))
        elif action != 'list':
            raise ValueError(msg('chrome_history.profile_required'))
        return service.chrome_history.settings()

    def save_roots(self, body, local_surface=True):
        """Replace the Settings read-folder list.

        ``local_surface`` is False for an owner session that is not this Mac
        reached directly (#779).  Such a session may only keep a subset of the
        stored folders, exactly as stored: removing a folder reduces authority,
        like declining a folder request.  A new, replaced or re-spelled path
        raises ``OwnerLocalRequired`` before anything is written.  The check and
        the write share the service lock, so a concurrent removal on the Mac
        cannot turn a remote "keep" back into an add.
        """
        service=self.service
        with service.lock:
            if not local_surface:
                paths=body.get('paths') if isinstance(body,dict) else None
                stored={root.get('path') for root in service.store.config('file_roots',[]) if isinstance(root,dict)}
                if not isinstance(paths,list) or not all(isinstance(p,str) and p in stored for p in paths):
                    raise OwnerLocalRequired()
            return service._save_roots(body)

    def _save_roots(self, body, *, db=None):
        service=self.service
        paths=body.get('paths')
        if not isinstance(paths,list) or len(paths)>8 or any(not isinstance(p,str) for p in paths):raise ValueError(msg('quickstart_service.folder_limit'))
        roots=[];stored={root.get('path'):root for root in service.store.config('file_roots',[],db=db)}
        # #820: a broad folder (the home folder, or one holding credential or system locations) is
        # granted once the owner confirms it; a folder already stored was confirmed when it was added.
        confirmed=service._broad_confirmations(body)|set(stored)
        for value in paths:
            if value in stored and folder_grants.blocked(value,service.store):
                # Keep an already-stored grant the rules now forbid as-is (still blocked at use)
                # so the owner can change other folders without first clearing every blocked one.
                if all(root['path']!=value for root in roots):roots.append(stored[value])
                continue
            p=folder_grants.validate(value,service.store,confirm_broad=confirmed)
            if any(root['path']==str(p) for root in roots):continue
            roots.append({'id':__import__('hashlib').sha256(str(p).encode()).hexdigest()[:12],'path':str(p)})
        service.store.put('file_roots',roots,db=db)
        return {'roots':[{**root,'blocked':folder_grants.blocked(root['path'],service.store)} for root in roots]}

    def configure_file_workspace(self, body, local_surface=True):
        """Replace the reference folders and the result folder.

        Off this Mac (#779) only a removal is accepted: the same result folder,
        exactly as stored, and a subset of the stored reference folders.
        Setting or changing the result folder, or adding a reference, raises
        ``OwnerLocalRequired`` before anything is written.
        """
        service=self.service
        if not isinstance(body,dict): raise ValueError(msg('quickstart_service.check_file_workspace'))
        files=FileWorkspace(service.store)
        with service.lock:
            if not local_surface:
                status=files.status()
                stored={ref.get('path') for ref in status.get('references',[]) if isinstance(ref,dict)}
                references=body.get('references')
                if not (isinstance(references,list) and all(isinstance(p,str) and p in stored for p in references)
                        and status.get('workspace') and body.get('workspace')==status.get('workspace')):
                    raise OwnerLocalRequired()
            # Off this Mac the result folder is kept, never re-chosen: a stored
            # folder the rules now block (e.g. a parent replaced by a symlink)
            # stays as stored instead of being re-resolved to a new target.
            files.configure(body.get('references',[]),body.get('workspace',''),keep_blocked_workspace=not local_surface,
                            confirm_broad=service._broad_confirmations(body))
            return files.projection()

    def record_work_sources(self, job_id, labels, *, db=None):
        service=self.service
        if db is None:
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                return service.record_work_sources(job_id, labels, db=db)
        service._record_work_sources(job_id, labels, db=db)

    def _record_work_sources(self, job_id, labels, *, db):
        """Widen one Work's durable source record (#605); never narrows it.

        Written before model use and again after the run, so a restart, a
        second bridge process and every later Work that is shown this Work's
        messages read the same sources.  A failed write leaves the Work
        unrecorded, which later Works treat as restrictive.
        """
        service=self.service
        try:
            service.store.require_read_checkpoint_writer(db)
        except LedgerSuperseded:
            return
        labels=tuple(labels)
        for label in labels:
            # Generic private labels also describe our own write receipts. Only
            # the existing host mark propagates here; reads are marked at intake.
            if base_label(label)=='outside-content':
                service.store._insert_intake_source(db,job_id,service.store._outside_content_detail({'category':label,'operation':'inherited-context'}),time.time())
        try:
            rows=service.store.config(WORK_SOURCES_KEY,{},db=db)
            rows=rows if isinstance(rows,dict) else {}
            current=rows.pop(job_id,None)
            merged=set(current if isinstance(current,list) else [])|{str(label) for label in labels if str(label).strip()}
            rows[job_id]=sorted(merged)
            while len(rows)>WORK_SOURCES_LIMIT:rows.pop(next(iter(rows)))
            service.store.put(WORK_SOURCES_KEY,rows,db=db)
        except Exception:
            LOG.warning('work source provenance could not be recorded job=%s',job_id)

    def work_lookup_sources(self, job, prompt):
        """Resolver of this Work's lookup binding (#605; #818: no redaction set).

        Always supplied, so every public lookup is composed (N3).
        """
        service=self.service
        def resolve(bound=job['message']):
            current=service.store.job(job['id']) or {}
            if current.get('message')!=bound:
                raise ValueError(msg('quickstart_service.public_query_changed'))
            sources=lookup_sources(service.store,job['id'])
            # A retry's effective request is the owner's own earlier words.
            if prompt!=bound:sources['current']=prompt
            return sources
        return resolve

    def work_lookup_options(self, job, prompt):
        """The #605 lookup-composition arguments of one Work's ``Capabilities``."""
        service=self.service
        return {'lookup_sources':service.work_lookup_sources(job,prompt)}

    def shown_history_provenance(self, rows, document_jobs):
        """History-window labels for the earlier messages a worker is actually shown."""
        service=self.service
        if not rows:return set()
        tools={tool['id']:tool for package in service.runtime_packages() for tool in package['tools']}
        service.backfill_legacy_work_sources(tools,document_jobs)
        return history_provenance(service.store,rows,tools,document_jobs)

    def backfill_legacy_work_sources(self, tools=None, document_jobs=None):
        """Record deterministic sources for pre-#605 Works once per store (#701).

        ``agent_runtime.backfill_work_sources`` derives them from durable
        signals only; this writes the result under the service lock and marks
        the store so later turns read the same records instead of re-deriving.
        A legacy Work with any private signal stays unrecorded (private).
        A store an earlier version already backfilled is corrected by
        widening the records that version could have written (#703).
        Returns the number of records written.
        """
        service=self.service
        marker=service.store.config(WORK_SOURCES_BACKFILL_KEY,{})
        if isinstance(marker,dict) and marker.get('version')==WORK_SOURCES_BACKFILL_VERSION:return 0
        corrected_before=None
        if isinstance(marker,dict) and marker.get('version') is not None:
            at=marker.get('at')
            # Without a usable run time every record may have been written by it.
            corrected_before=float(at) if isinstance(at,(int,float)) and not isinstance(at,bool) else float('inf')
        if tools is None:tools={tool['id']:tool for package in service.runtime_packages() for tool in package['tools']}
        if document_jobs is None:document_jobs=set(service.store.config('file_workspace_document_jobs',[]) or [])
        try:
            with service.lock:
                updates=backfill_work_sources(service.store,tools,document_jobs,corrected_before=corrected_before,
                                              splice_chats=service.legacy_splice_chats())
                rows=service.store.config(WORK_SOURCES_KEY,{})
                rows=rows if isinstance(rows,dict) else {}
                # Backfilled legacy Works go first: they are the oldest, so the
                # WORK_SOURCES_LIMIT pruning below never drops a newer record for them.
                merged={job:labels for job,labels in updates.items() if job not in rows}
                for job,labels in rows.items():merged[job]=updates.get(job,labels)
                while len(merged)>WORK_SOURCES_LIMIT:merged.pop(next(iter(merged)))
                service.store.put(WORK_SOURCES_KEY,merged)
                service.store.put(WORK_SOURCES_BACKFILL_KEY,{'version':WORK_SOURCES_BACKFILL_VERSION,'at':time.time(),
                                                          'recorded':len(updates)})
        except Exception:
            LOG.warning('legacy work source backfill failed')
            return 0
        return len(updates)

    def legacy_splice_chats(self):
        """Chats a pre-#570 connector file splice could have reached (#703).

        The removed Drive handoff spliced the owner's selected files into a turn
        of the chat it was offered to, and before #570 left no trace of it.
        Its durable state names that chat (the offer's owner and the
        selection's owner) and survives disconnect.  Connector state only; no
        message text is read.
        """
        service=self.service
        chats=set()
        for value in service.store.config('retired_drive_739',{}).values():
            owner=value.get('owner') if isinstance(value,dict) else None
            if isinstance(owner,int) and not isinstance(owner,bool):chats.add(owner)
        return frozenset(chats)

    def read_file_workspace(self, job_id):
        """Whether this Work's worker read a file-workspace reference or saved result (#182).

        From the Work's own durable ``read_file`` events (either route records them), never its words.
        """
        service=self.service
        from .agent_runtime import SAVED_RESULTS_ROOT, WORKSPACE_REFERENCE_PREFIX
        for event in service.store.task_events(job_id):
            evidence=(event.get('trace') or {}).get('evidence') if isinstance(event.get('trace'),dict) else None
            root=evidence.get('root_id') if isinstance(evidence,dict) else None
            # #182 review: a setup-only answer read no document.
            if isinstance(evidence,dict) and 'setup-required' in (evidence.get('qualifiers') or ()):continue
            # #182 review: by the recorded host action, so a package alias of read_file counts too.
            action=(event.get('trace') or {}).get('host_action') if isinstance(event.get('trace'),dict) else None
            def workspace_root(value):
                return isinstance(value,str) and (value==SAVED_RESULTS_ROOT or value.startswith(WORKSPACE_REFERENCE_PREFIX))
            if event.get('status')!='succeeded':continue
            if (action or event.get('tool'))=='read_file' and workspace_root(root):
                return True
            # #182 review: a search that listed file-workspace hits already put their names in the answer's reach.
            if (action or event.get('tool'))=='find_files' and isinstance(evidence,dict) and any(
                    isinstance(item,dict) and workspace_root(item.get('root_id')) for item in evidence.get('files') or ()):
                return True
        return False

    def record_file_workspace_document_job(self, job_id, db=None):
        service=self.service
        if db is None:
            with service.store.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return service.record_file_workspace_document_job(job_id,db=conn)
        service.store.require_read_checkpoint_writer(db)
        rows=service.store.config('file_workspace_document_jobs',[],db=db)
        rows=rows if isinstance(rows,list) else []
        # #182 review: insertion order kept and this Work appended last, so pruning drops the oldest, never it.
        service.store.put('file_workspace_document_jobs',[row for row in rows if row!=job_id][-99:]+[job_id],db=db)
