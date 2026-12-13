"""Per-turn Work records: provenance, sent turns, attempt input, worker and observed tools, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import hashlib
import time
import uuid

from .quickstart_service import (LOG, MEMORY_OWNER, attempt_identity, base_label, information_use, om,
                                 public_http_url, worker_line)


class TurnRecords:
    """Per-turn Work records over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def _reported_url(self, value):
        """A URL a worker reported, as a record may keep it, or ''.

        Kept only when it is a public http(s) URL that carries no stored secret or credential
        shape: an address the redactor would change is dropped whole, never stored in part.
        """
        service=self.service
        if not isinstance(value,str) or not public_http_url(value):return ''
        return value if service._redact_provenance(value)==value else ''

    def record_turn_provenance(self, job_id, *, db=None, terminal=False, **fields):
        """Keep what this Work actually sent and what the worker reported.

        Redacted before persistence, bounded, local only; shown in developer
        mode. Source intake is enforced first; the optional audit below is best-effort.
        """
        service=self.service
        for search in fields.get('native_searches') or ():
            if isinstance(search,dict):
                service.store.mark_outside_content(job_id,{'category':'native-search','operation':'web_search'})
        # #1236 review: a connector read the CLI's own stream shows completing is the read that happened.
        reads=fields.pop('connector_reads',None)
        if isinstance(reads,list) and reads:
            try:service.record_connector_calls(job_id,reads)
            except Exception:
                LOG.warning('connector reads not recorded job=%s',job_id)
        try:
            for key in ('prompt_envelope','instructions'):
                if key in fields:fields[key]=service._redact_provenance(fields[key])
            if isinstance(fields.get('argv'),list):fields['argv']=[service._redact_provenance(part)[:300] for part in fields['argv']]
            if isinstance(fields.get('reported_model'),str):fields['reported_model']=service._redact_provenance(fields['reported_model'])[:120]
            for key in ('tool_calls','agentos_tool_calls'):
                if isinstance(fields.get(key),list):
                    fields[key]=[{k:service._redact_provenance(v)[:80] for k,v in call.items() if isinstance(v,str)} for call in fields[key] if isinstance(call,dict)]
            # #1404: an ACP engine's permission requests: the title can quote a command, so it is redacted like
            # every other recorded string, for refused requests too; only the title and the decision are kept.
            if isinstance(fields.get('acp_decisions'),list):
                fields['acp_decisions']=[{'title':service._redact_provenance(str(row.get('title') or ''))[:80],'allowed':row.get('allowed') is True}
                                         for row in fields['acp_decisions'] if isinstance(row,dict)][:50]
            # #621: the CLI's own searches as the turn record keeps them: queries, reasons and titles
            # redacted; their result text only in the redacted web_search events, never here.
            if isinstance(fields.get('native_searches'),list):
                fields['native_searches']=[{**{k:v for k,v in search.items() if k not in ('excerpt','queries','reason','results')},
                                            'queries':[service._redact_provenance(str(query))[:200] for query in search.get('queries') or []][:5],
                                            'reason':service._redact_provenance(str(search.get('reason') or ''))[:200],
                                            'results':[{'title':service._redact_provenance(str(row.get('title') or ''))[:300],'url':url}
                                                       for row in search.get('results') or [] if isinstance(row,dict)
                                                       for url in [service._reported_url(row.get('url'))] if url][:10]}
                                           for search in fields['native_searches'] if isinstance(search,dict)]
            if isinstance(fields.get('cited_urls'),list):
                fields['cited_urls']=[url for url in (service._redact_provenance(str(url))[:300] for url in fields['cited_urls'])
                                      if public_http_url(url)][:8]
            if isinstance(fields.get('stream_errors'),list):
                # Keep useful CLI errors; remove stored credentials and apply existing bounds.
                from .bounded_execution import redact_reason
                fields['stream_errors']=[service.scrub_work_text(job_id,service._redact_provenance(redact_reason(str(text))))[:300]
                                         for text in fields['stream_errors'][:3]]
            # One transaction merges the fields into the stored record, so concurrent writers keep each other's.
            service.store.merge_turn_provenance(job_id,{**{k:v for k,v in fields.items() if v is not None},'recorded_at':time.time()},
                                             combine=service._combine_turn_record,db=db,terminal=terminal)
        except Exception:
            LOG.warning('turn provenance could not be recorded job=%s',job_id)

    def record_photo_attempt(self, job_id, *, status, count=1, route=None, engine=None, provider=None, attempt_id=None):
        """Accumulate one Work's image destination evidence without storing image bytes."""
        service=self.service
        try:
            current=service.store.turn_provenance(job_id) or {}
            rows=current.get('photo_inputs') if isinstance(current.get('photo_inputs'),list) else []
            if attempt_id is None:
                attempt_id=max((row.get('attempt',0) for row in rows if isinstance(row,dict)
                                and isinstance(row.get('attempt'),int)),default=0)+1
            row={'attempt':attempt_id,'source':'Telegram photo','count':count,'status':status}
            if route:row['route']=route
            if engine:row['engine']=engine
            if provider:row['provider']=provider
            updated=[{**item} for item in rows if isinstance(item,dict)]
            for index,item in enumerate(updated):
                if item.get('attempt')==attempt_id:
                    updated[index]=row
                    break
            else:
                updated.append(row)
            service.record_turn_provenance(job_id,photo_inputs=updated,photo_input=row)
            return attempt_id
        except Exception:
            LOG.warning('photo provenance could not be recorded job=%s',job_id)
            return attempt_id

    def photo_work_has_pending_resume(self, work_id):
        """Keep the Telegram photo available while an owner-approved continuation can requeue this Work."""
        service=self.service
        # #471: also while the budget boundary this run hit is still being turned into a Continue offer.
        return service.work_has_pending_resume(work_id) or service.budget_continue_offer(work_id).get('state')=='pending'

    def work_has_pending_resume(self, work_id, now=None):
        """Existing owner-input waits shared by photo retention and scheduled settlement."""
        service=self.service
        if (service.store.job(work_id) or {}).get('status')=='awaiting_connection':
            return True
        login=service._browser_login(work_id) or {}
        if login.get('state') in ('requested','opening','offered','closing','resuming'):
            return True
        browser=service._browser_request(work_id) or {}
        if browser.get('state') in ('requested','issued'):
            return True
        attachment=service.store.context_attachment(work_id)
        if attachment and not attachment.get('approved'):
            return True
        if service.context_observations.awaiting_answer(work_id,now):
            return True
        offer=service.budget_continue_offer(work_id)
        return offer.get('state')=='offered' and service.budget_continue_current(service.store.job(work_id),offer)

    def photo_attempt_received_model_response(self, work_id, since_event_id):
        """Whether a direct model turn responded after this photo-backed attempt began."""
        service=self.service
        with service.store.db() as db:
            return db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='model' AND status='responded' AND id>? LIMIT 1",
                              (work_id,since_event_id or 0)).fetchone() is not None

    def record_turn_sent(self, job_id, *, sent, instructions, instructions_channel, private_sources=(), **fields):
        """Enforce source intake, then keep a best-effort record of what a turn sent.

        ``attempt_input`` (#825), when given, is this attempt's entry (``attempt``, ``route``, the
        ``offered`` / ``served`` / ``native`` tool identities): it is appended to ``attempt_inputs``
        with the instructions and prompt digests, as ``prepared`` until ``record_attempt_input``
        says whether the input was sent.  Returns the entry's ``ref`` (None without one).
        """
        service=self.service
        private_sources=tuple(private_sources)
        for label in private_sources:
            # The worker flattens history labels, which include write receipts.
            # A generic private-store label is not evidence of outside intake.
            if base_label(label)=='outside-content':
                service.store.mark_outside_content(job_id,{'category':label,'operation':'prompt-context'})
        # Both worker routes supply host-recorded references for material read
        # into this prompt. Unlike audit labels, these identify actual intake.
        for source in (fields.get('owner_information') or {}).get('spliced') or ():
            service.store.mark_outside_content(job_id,{'category':'spliced-content',
                                                  'operation':'prompt-context','source':source})
        service.store.inherit_outside_content(job_id,
            (row['work_id'] for row in (fields.get('owner_information') or {}).get('earlier_exchanges') or ()),
            'earlier-exchanges')
        try:
            entry=fields.pop('attempt_input',None)
            withheld=sorted(set(private_sources)&service.PROVENANCE_WITHHELD_SOURCES)
            size=len(sent.encode())
            if withheld:
                envelope=(f'[not stored: this turn included {", ".join(withheld)}; '
                          f'{size} bytes, sha256 {hashlib.sha256(sent.encode()).hexdigest()[:16]}]')
            else:
                # #819: ``record_turn_provenance`` redacts the envelope, once.
                envelope=sent
            fields.update(prompt_envelope=envelope,prompt_bytes=size,prompt_withheld=withheld or None,instructions_channel=instructions_channel)
            if instructions:
                fields.update(instructions=instructions,instructions_digest=hashlib.sha256(instructions.encode()).hexdigest()[:16])
            else:
                fields.update(instructions_version=None)
            ref=None
            if isinstance(entry,dict):
                # #825: per attempt, so a later attempt never overwrites an earlier one's identity
                # (the top-level fields above stay last-writer, as historical readers expect).
                ref=uuid.uuid4().hex[:12]
                fields['attempt_input_append']={**{key:value for key,value in entry.items() if value is not None},'ref':ref,'input':'prepared',
                                                'instructions_digest':attempt_identity.instructions_digest(instructions),
                                                'instructions_channel':instructions_channel,
                                                'prompt_digest':attempt_identity.short_digest(sent)}
            service.record_turn_provenance(job_id,**fields)
            return ref
        except Exception:
            LOG.warning('turn provenance could not be recorded job=%s',job_id)

    def record_attempt_input(self, job_id, ref, state):
        """Whether attempt ``ref``'s recorded input reached its worker (#825).

        ``sent``: the provider responded, or the launched CLI completed its turn; ``not-sent``: a
        preflight failed before dispatch (or the run ended before any model turn); ``unknown``:
        the dispatch failed and Still cannot tell whether the input reached the worker.
        """
        service=self.service
        if not ref or state not in attempt_identity.INPUT_STATES:return
        service.record_turn_provenance(job_id,attempt_input_update={'ref':ref,'input':state})

    def owner_information_refs(self, sections, spliced=()):
        """References of the owner-model sections and splices one turn carries (#826).

        Keys, refs and short labels only, each through the stored-secret
        redaction; recorded on the Work's turn record at send time.
        """
        service=self.service
        try:
            def lesson_key(memory_id):
                row=service.store.memory(memory_id,MEMORY_OWNER,current_only=False)
                return row['memory_key'] if row and row['memory_key'].startswith(om.LESSONS_PREFIX) else None
            refs=information_use.section_references(sections.get('profile'),sections.get('current_context'),
                                                    sections.get('prepared'),spliced,lesson_key=lesson_key,
                                                    profile_items=sections.get('profile_items'))
            def clean(value):
                if isinstance(value,str):return service._redact_known_secrets(value)
                if isinstance(value,list):return [clean(item) for item in value]
                if isinstance(value,dict):return {key:clean(item) for key,item in value.items()}
                return value
            return clean(refs)
        except Exception:
            # A real splice must retain its intake carrier before model use.
            # Only the optional section audit can fail without stopping a turn.
            if spliced:raise
            LOG.warning('owner information references unavailable')
            return None

    def record_turn_worker(self, job_id, entry, effort=''):
        """Append one attempt's worker (route, engine or provider, model, own web search) to the turn record (#826).

        It is also what the waiting bubble shows while this attempt runs (owner direction 2026-10-31):
        the worker and the model it was launched with, never a guessed one.
        """
        service=self.service
        service.live_workers[job_id]=worker_line(entry,effort)
        if (entry or {}).get('attempt',1)!=1:
            # #1183: only the first plan writes a wait line; a re-delegated attempt shows the bare wait.
            service.live_acknowledgements.pop(job_id,None)
        try:
            # #825: appended inside the merge transaction (two writers keep each other's rows);
            # ``workers_dropped`` counts the rows the bound of six removed.
            service.record_turn_provenance(job_id,worker_append={key:value for key,value in entry.items() if value is not None})
        except Exception:
            LOG.warning('turn provenance could not be recorded job=%s',job_id)

    def record_observed_tools(self, job_id):
        """Tool calls Still itself executed for this Work (its own events)."""
        from .quickstart_store import CONVERSATION_WORK_EXCHANGES
        service=self.service
        try:
            rows=[{'name':str(row.get('tool') or '')[:80],'status':str(row.get('status') or '')[:20]}
                  for row in service.store.task_events(job_id)
                  if row.get('tool') not in ('model','subscription_engine') and row.get('status') in ('succeeded','failed','denied','withheld')][:30]
            recalled=[]
            for event in service.store.task_events(job_id):
                trace=event.get('trace') or {}
                if event.get('status')=='succeeded' and (trace.get('host_action') or event.get('tool'))=='search_conversation':
                    recalled.extend((trace.get('evidence') or {}).get('exchange_refs') or [])
            service.record_turn_provenance(job_id,agentos_tool_calls=rows,conversation_tool_reads=list({tuple(ref['message_ids']):ref for ref in recalled}.values())[:CONVERSATION_WORK_EXCHANGES])
        except Exception:
            LOG.warning('turn provenance could not be recorded job=%s',job_id)
