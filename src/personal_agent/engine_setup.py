"""AI engine setup: subscription CLI isolation and login, onboarding, AI route selection and model save/probe, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import hashlib
import hmac
import secrets
import sys
import time

from .quickstart_service import (BOUNDED_PROFILE, HOST_CLI_PROFILES, STRICT_PROFILE, TOOL_PROBE, AgentOSMcpTools,
                                 msg, profile_status, ProviderError, ReadOnlyAgentOSMcpTools,
                                 StrictIsolatedAgentOSMcpTools, validate_model, ws)


class EngineSetup:
    """AI engine and model setup over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def subscription_execution_profile(self):
        """The CLI capability profile, read from its one declaration (#604).

        #616: on the host CLI route it is the owner-selected trust profile;
        the strict-isolated choice also shows which CLI versions passed and
        whether the current CLI, platform or paths no longer match them.
        """
        service=self.service
        if service.isolated_engine_adapter:
            return profile_status(ReadOnlyAgentOSMcpTools.PROFILE)
        selection=service.subscription_isolation()
        if selection['profile']==service.UNRECOGNISED_PROFILE:
            return {'profile':service.UNRECOGNISED_PROFILE,'mode':'bounded-agentos-mcp','trust':'unknown',
                    'limitation':'the stored CLI profile is not recognised; CLI turns are refused until a profile is chosen',
                    'tools':[],'unavailable':{},'selectable':list(HOST_CLI_PROFILES),'qualified':{},'requalify_needed':True}
        status=profile_status(selection['profile'])
        qualified={engine:{key:row.get(key) for key in ('version','platform','checked_at')}
                   for engine,row in selection['qualified'].items() if isinstance(row,dict)}
        cached=getattr(service.execution_adapter,'strict_cached_qualification',None)
        if selection['profile']==STRICT_PROFILE and callable(cached):
            engine=service.store.config('subscription_engine',{}).get('id','')
            binary=service.subscription_engines.finder({'codex':'codex','claude-code':'claude'}.get(engine,''))
            current=cached(engine,binary,service.store.root)
            if current:
                qualified[engine]={key:current.get(key) for key in ('version','platform','checked_at')}
        status.update(selectable=list(HOST_CLI_PROFILES),qualified=qualified)
        if selection['profile']==STRICT_PROFILE:
            status['requalify_needed']=bool(service.strict_requalify_reasons())
        return status

    def subscription_isolation(self):
        """The owner's host-CLI profile choice (#616).

        No choice means trusted-local (the #604 default).  A stored value this
        build does not recognise fails closed: it is not read as trusted-local.
        """
        service=self.service
        absent=object()
        row=service.store.config('subscription_isolation',absent)
        # Review N3: only an absent row is the default; a present row that is
        # not a dict (even JSON null), lacks `profile` or names an unknown one
        # fails closed.
        if row is absent:profile=BOUNDED_PROFILE
        elif isinstance(row,dict) and row.get('profile') in HOST_CLI_PROFILES:profile=row['profile']
        else:profile=service.UNRECOGNISED_PROFILE
        qualified=row.get('qualified') if isinstance(row,dict) and isinstance(row.get('qualified'),dict) else {}
        return {'profile':profile,'qualified':qualified}

    def strict_requalify_reasons(self):
        """Why the selected CLI's strict qualification no longer applies (no subprocess)."""
        service=self.service
        selection=service.subscription_isolation()
        engine=service.store.config('subscription_engine',{}).get('id','')
        record=selection['qualified'].get(engine)
        binary=service.subscription_engines.finder({'codex':'codex','claude-code':'claude'}.get(engine,''))
        cached=getattr(service.execution_adapter,'strict_cached_qualification',None)
        if callable(cached) and cached(engine,binary,service.store.root):return []
        if not isinstance(record,dict):return ['not-qualified']
        check=getattr(service.execution_adapter,'strict_binding_mismatch',None)
        if not callable(check):return []
        return check(engine,record,service.store.root,binary)

    def subscription_facade(self, engine=None):
        """The facade class and constructor keywords of the selected host-CLI profile.

        strict-isolated and an unrecognised stored value both yield the strict
        facade. A valid strict selection is checked automatically for the
        current binary; an unrecognised selection stays refused. Nothing falls back.
        ``engine`` (#710) names the CLI a Work attempt runs on; by default the
        selected Main AI CLI.
        """
        service=self.service
        selection=service.subscription_isolation()
        if selection['profile']==BOUNDED_PROFILE:
            return AgentOSMcpTools,{}
        if selection['profile']!=STRICT_PROFILE:
            return StrictIsolatedAgentOSMcpTools,{'qualification':None,'qualification_allowed':False}
        engine=engine or service.store.config('subscription_engine',{}).get('id','')
        record=selection['qualified'].get(engine)
        # A record from another platform (a moved data folder) qualifies nothing here.
        usable=isinstance(record,dict) and record.get('platform')==sys.platform
        return StrictIsolatedAgentOSMcpTools,{'qualification':record if usable else None}

    def select_subscription_isolation(self, body):
        """Owner choice of the host-CLI trust profile (#616).

        strict-isolated is saved only after a passing no-model qualification of
        the selected CLI; on failure the previous profile stays in effect.
        Choosing trusted-local is always an explicit owner action.  Neither
        choice ever happens automatically.  The write is compare-and-set: a
        qualification that finishes after another owner choice changed the
        selection is not applied.
        """
        service=self.service
        if not isinstance(body,dict) or body.get('profile') not in HOST_CLI_PROFILES:
            raise ValueError(msg('quickstart_service.select_execution_profile'))
        if service.isolated_engine_adapter:
            raise ValueError(msg('quickstart_service.sidecar_profile'))
        profile=body['profile']
        if profile==BOUNDED_PROFILE:
            with service.lock:
                current=service.subscription_isolation()
                service.store.put('subscription_isolation',{'profile':BOUNDED_PROFILE,'qualified':current['qualified']})
            return {'profile':BOUNDED_PROFILE,'subscription_execution':service.subscription_execution_profile()}
        with service.lock:
            current=service.subscription_isolation()
            engine=body.get('engine') or service.store.config('subscription_engine',{}).get('id','')
        if engine not in ('codex','claude-code'):
            raise ValueError(msg('quickstart_service.connect_engine_for_isolation'))
        qualify=getattr(service.execution_adapter,'qualify_strict',None)
        if not callable(qualify):
            raise ValueError(msg('quickstart_service.isolation_unsupported'))
        binary=service.subscription_engines.finder({'codex':'codex','claude-code':'claude'}[engine])
        result=qualify(engine,binary=binary,store_root=service.store.root)
        if not result.get('qualified'):
            raise ValueError(msg('quickstart_service.isolation_failed', reason=result.get('reason') or 'unknown', profile=current['profile']))
        record={'version':result['version'],'platform':sys.platform,'checked_at':time.time(),
                'checks':[check['check'] for check in result['checks']],'binding':result.get('binding'),
                'binary_sha256':result.get('binary_sha256'),'native_sha256':result.get('native_sha256'),
                'disabled_features':result.get('disabled_features')}
        with service.lock:
            if service.subscription_isolation()!=current:
                raise ValueError(msg('quickstart_service.profile_changed_during_check'))
            service.store.put('subscription_isolation',{'profile':STRICT_PROFILE,'qualified':{**current['qualified'],engine:record}})
        return {'profile':STRICT_PROFILE,'qualification':result,'subscription_execution':service.subscription_execution_profile()}

    def subscription_engine_status(self):
        service=self.service
        connected=service.store.config('subscription_engine',{})
        engines=[]
        for engine in service.subscription_engines.available():
            item=dict(engine);item['connected']=connected.get('id')==engine['id']
            item['authentication']=connected.get('authentication','') if item['connected'] else ''
            # Last observed login check (#571); never run on page entry.
            item['login']=dict((service.store.config('engine_login',{}) or {}).get(engine['id']) or {'state':'unchecked'})
            # The isolated sidecar owns its own CLI login; host state would mislead.
            if service.isolated_engine_adapter:item['login']={'state':'sidecar'}
            if engine['id']=='claude-code':item['credential']=bool(service.store.secret('claude_code_token'))
            engines.append(item)
        return {'engines':engines, 'selected':connected.get('id','')}

    def check_engine_login(self, engine_id):
        """Run the official, local login check for one CLI and remember it."""
        service=self.service
        from .subscription_engines import ENGINES
        if engine_id not in ENGINES:raise ValueError(msg('quickstart_service.select_subscription_engine'))
        if service.isolated_engine_adapter:return {'state':'sidecar'}
        checker=getattr(service.execution_adapter,'login_status',None)
        # Resolve the CLI exactly as discovery does, so the check and the
        # installed/selectable state describe the same binary.
        binary=service.subscription_engines.finder(ENGINES[engine_id].command)
        result=checker(engine_id,binary=binary) if callable(checker) else {'state':'unknown','detail':'no checker'}
        state=result.get('state') if result.get('state') in ('signed-in','signed-out','unknown','token-saved') else 'unknown'
        return service._remember_engine_login(engine_id,state,'check')

    def _remember_engine_login(self, engine_id, state, source):
        service=self.service
        record={'state':state,'checked_at':time.time(),'source':source}
        with service.lock:
            rows=dict(service.store.config('engine_login',{}) or {});rows[engine_id]=record
            service.store.put('engine_login',rows)
        return record

    def save_engine_credential(self, body):
        """Store or remove the Claude Code token from `claude setup-token` (#571)."""
        service=self.service
        if not isinstance(body,dict) or body.get('engine')!='claude-code':raise ValueError(msg('quickstart_service.claude_token_only'))
        token=body.get('token')
        if not isinstance(token,str):raise ValueError(msg('quickstart_service.enter_token'))
        token=token.strip()
        if token and (len(token)<20 or len(token)>1024 or any(ch.isspace() for ch in token)):
            raise ValueError(msg('quickstart_service.paste_claude_token'))
        service.store.secret('claude_code_token',token)
        # Re-check after saving or removing, so a selected route never keeps a
        # login state that described the previous token.
        service.check_engine_login('claude-code')
        return service.subscription_engine_status()

    def onboarding(self):
        """Credential-free local readiness and recovery guidance for an owner."""
        service=self.service
        subscription=service.subscription_engine_status()
        model=service.store.config('model',{})
        model_ready=service.model_ready(model,service.store.config('model_test'))
        selected=subscription['selected']
        recovery=service.store.recovery_summary()
        steps=[]
        if not service.store.claimed():
            steps.append({'id':'claim', 'state':'needed', 'message':msg('service.onboarding_claim_needed')})
        if selected:
            steps.append({'id':'engine', 'state':'ready', 'message':msg('service.onboarding_engine_selected',engine=selected)})
        elif model_ready:
            pass
        elif any(item['installed'] for item in subscription['engines']):
            steps.append({'id':'engine', 'state':'needed', 'message':msg('service.onboarding_engine_login_needed')})
        else:
            steps.append({'id':'engine', 'state':'needed', 'message':msg('service.onboarding_engine_install_needed')})
        if model_ready:
            steps.append({'id':'model', 'state':'ready', 'message':msg('service.onboarding_model_ready')})
        elif not selected:
            steps.append({'id':'model', 'state':'needed', 'message':msg('service.onboarding_model_needed')})
        # #90: the step names the latest restart; older interrupted rows stay counted in 'recovery'.
        # #842: and clears once what it cut off has settled (each of its counts is settled now).
        if any(cut and recovery.get(key) for key,cut in service.store.last_recovery().items()):
            steps.append({'id':'recovery', 'state':'attention', 'message':msg('service.onboarding_recovery_attention')})
        else:
            steps.append({'id':'recovery', 'state':'ready', 'message':msg('service.onboarding_recovery_ready')})
        return {'steps':steps, 'subscription_engine':selected, 'model_ready':model_ready,
                'recovery':recovery}

    def select_ai_route(self, body):
        """Make one already-configured route the effective route for new Work.

        Selecting is an explicit owner action: saving or testing a key never
        switches routes, and a route that is not ready is refused while the
        previous route stays active.  There is no automatic fallback.
        """
        service=self.service
        if not isinstance(body,dict):raise ValueError(msg('quickstart_service.select_ai_connection'))
        route=body.get('route')
        if route=='direct-api':
            with service.lock:
                if not service.store.config('model',{}).get('model'):
                    raise ValueError(msg('quickstart_service.direct_api_missing'))
                if not service.model_ready():
                    raise ValueError(msg('quickstart_service.verify_direct_api_first'))
                switched=bool(service.store.config('subscription_engine',{}).get('id'))
                service.store.put('subscription_engine',{})
            if switched:
                # #2139: every Main AI switch re-points a following Judgment AI, as `activate` does.
                service.decision_routes.follow_main_switched(service.main_ai.current())
            return service.subscription_engine_status()
        if route in {engine['id'] for engine in service.subscription_engines.available()}:
            return service.connect_subscription_engine({'engine':route,'officially_authenticated':body.get('officially_authenticated')})
        raise ValueError(msg('quickstart_service.select_supported_ai'))

    def usage_limit_route_options(self, job):
        """Already signed-in subscription routes for one matching failed Work."""
        service=self.service
        if not isinstance(job, dict) or not ws.is_failed(job.get('status')):return []
        provenance=service.store.turn_provenance(job.get('id')) or {}
        engine_id=provenance.get('engine')
        if (provenance.get('route')!='subscription' or provenance.get('failure_class')!='usage-limit'
                or not isinstance(engine_id,str) or provenance.get('usage_limit_recovery_selected')):return []
        status=service.subscription_engine_status()
        if status.get('selected')!=engine_id:return []
        return [{'id':item['id'],'name':item['name']} for item in status['engines']
                if item['id']!=engine_id and item.get('installed') and item.get('login',{}).get('state')=='signed-in']

    def _validate_usage_limit_recovery(self, work_id, target_engine, expected_current):
        """Require a still-failed Work and its still-selected exhausted route."""
        service=self.service
        job=service.store.job(work_id)
        provenance=service.store.turn_provenance(work_id) or {}
        if (not job or not ws.is_failed(job.get('status')) or provenance.get('route')!='subscription'
                or provenance.get('failure_class')!='usage-limit'
                or provenance.get('engine')!=expected_current
                or provenance.get('usage_limit_recovery_selected')):
            raise ValueError(msg('quickstart_service.usage_request_expired'))
        if not any(item['id']==target_engine for item in service.usage_limit_route_options(job)):
            raise ValueError(msg('quickstart_service.usage_selection_changed'))
        return job

    def connect_subscription_engine(self, body, *, expected_current=None, require_signed_in=False, follow=True):
        service=self.service
        if not isinstance(body,dict):raise ValueError(msg('quickstart_service.check_connection_info'))
        engine_id=body.get('engine','')
        recovery_work_id=body.get('recovery_work_id')
        if expected_current is None:expected_current=body.get('expected_current')
        if recovery_work_id is not None:
            if not isinstance(recovery_work_id,str) or not isinstance(expected_current,str) or not expected_current:
                raise ValueError(msg('quickstart_service.usage_ai_unknown'))
            require_signed_in=True
            with service.lock:service._validate_usage_limit_recovery(recovery_work_id,engine_id,expected_current)
        record=service.subscription_engines.connect(engine_id,body.get('officially_authenticated'))
        # #571: check the CLI's own login, in the environment Still runs it
        # with, before switching. A known sign-out refuses the switch; an
        # unknown result is allowed only as this explicit owner action and is
        # labelled as unconfirmed.
        # The isolated sidecar owns its own CLI login, so the host check does
        # not describe it.
        if not service.isolated_engine_adapter and callable(getattr(service.execution_adapter,'login_status',None)):
            login=service.check_engine_login(record['id'])
            if login['state']=='signed-out':
                from .subscription_engines import ENGINES
                raise ValueError(msg('service.engine_signed_out',name=ENGINES[record['id']].name,
                                     help=service.ENGINE_LOGIN_HELP[record['id']]))
            if require_signed_in and login['state']!='signed-in':
                raise ValueError(msg('service.the_login_status_could_not_be'))
        elif require_signed_in:
            raise ValueError(msg('quickstart_service.signin_status_unknown'))
        with service.lock:
            current=service.store.config('subscription_engine',{}).get('id','')
            if expected_current is not None and current!=expected_current:
                raise ValueError(msg('quickstart_service.selected_ai_changed'))
            if recovery_work_id is not None:
                job=service._validate_usage_limit_recovery(recovery_work_id,engine_id,expected_current)
            service.store.put('subscription_engine',record)
            if recovery_work_id is not None:
                service.record_turn_provenance(recovery_work_id,usage_limit_recovery_selected=engine_id)
        if follow and current!=record['id']:
            # #2139: every Main AI switch - a recovery button, Telegram, first setup - re-points a
            # following Judgment AI, as `activate` does; before, judgments stayed refused.
            service.decision_routes.follow_main_switched(record['id'])
        return service.subscription_engine_status()

    def save_model(self, body, strict=False):
        service=self.service
        config=validate_model(body)
        key=body.get('api_key','')
        if not isinstance(key,str) or len(key)>4096: raise ValueError(msg('quickstart_service.enter_valid_api_key'))
        before=service.main_ai.current()
        with service.lock:
            previous=service.store.config('model',{})
            changed=any(config.get(k)!=previous.get(k) for k in ('provider','endpoint'))
            effective_key=key
            if (not effective_key and config.get('provider')==previous.get('provider') and
                    config.get('endpoint')==previous.get('endpoint')):
                effective_key=service.store.secret('model_key')
            # Never silently send an existing key to a newly selected host/provider.
            if changed and config.get('provider') != 'ollama' and not key and (strict or body.get('require_key')):
                raise ValueError(msg('quickstart_service.api_target_changed_apply'))
            tested=None
            if strict:
                proof=body.get('test_proof','')
                pending=service.store.config('model_draft_test',{})
                valid=(isinstance(proof,str) and len(proof)>=32 and isinstance(pending,dict) and
                       hmac.compare_digest(hashlib.sha256(proof.encode()).hexdigest(),str(pending.get('proof_hash',''))) and
                       pending.get('fingerprint')==service.model_fingerprint(config) and
                       hmac.compare_digest(
                           hmac.new(proof.encode(),effective_key.encode(),hashlib.sha256).hexdigest(),
                           str(pending.get('credential_digest','')),
                       ) and isinstance(pending.get('record'),dict) and
                       service.model_ready(config,pending.get('record')))
                if not valid:
                    raise ValueError(msg('quickstart_service.apply_tested_settings_only'))
                tested=dict(pending['record'])
            if key or changed or body.get('clear_key'):
                service.store.secret('model_key',key)
            if key:
                # #2139: the provider's own slot too, which the Main AI chooser reads; the one-time
                # `model_key` migration has already run once Settings was opened.
                service.main_ai.store_slot_key(config,key)
            service.store.put('model',config)
            service.store.put('model_test',tested)
            service.store.put('model_draft_test',None)
        after=service.main_ai.current()
        if after and after!=before:
            # #2139: a new direct-API provider is a Main AI switch too.
            service.decision_routes.follow_main_switched(after)
        return service.settings()

    def probe_model(self, config, key):
        """Probe one exact config/key (text + native tool call); stores nothing."""
        service=self.service
        return service._probe_model(validate_model(config),key)[0]

    def _probe_model(self, config, key):
        service=self.service
        now=time.time()
        record={'ok':False,'text_ok':False,'tools_ok':False,'time':now,
                'provider':config['provider'],'model':config['model'],
                'fingerprint':service.model_fingerprint(config)}
        try:
            result=service.adapter.invoke(config,key,[{'role':'user','content':'Reply briefly to confirm the connection.'}])
            record.update(text_ok=True, text_model=result.model)
            probe, actual=service.adapter.tool_turn(config,key,[
                {'role':'system','content':'Use the supplied connection probe tool exactly once. Do not answer with text.'},
                {'role':'user','content':'Run the connection probe now.'},
            ],[TOOL_PROBE],tool_choice='required')
            calls=probe.get('tool_calls') if isinstance(probe,dict) else None
            supported=bool(isinstance(calls,list) and any(isinstance(call,dict) and call.get('function',{}).get('name')=='agentos_connection_probe' for call in calls))
            if not supported:
                raise ProviderError(msg('quickstart.native_tool_calls_unconfirmed'))
            record.update(ok=True,tools_ok=True,model=actual)
            # Free routing can vary between requests. Pin only the model proven
            # by this probe, while retaining the user's original provider setup.
            if config.get('provider')=='compatible' and config.get('endpoint')=='https://openrouter.ai/api/v1' and config.get('model')=='openrouter/free':
                record['runtime_model']=actual
            response=result.content
        except (ValueError,ProviderError) as exc:
            record['error']=str(exc)
            response=''
        return record,response

    def test_model(self, draft=None, strict=False):
        service=self.service
        with service.lock:
            config=validate_model(draft) if draft is not None else service.store.config('model',{})
            key=(draft or {}).get('api_key','') if draft is not None else ''
            current=service.store.config('model',{})
            if not key and config.get('provider')==current.get('provider') and config.get('endpoint')==current.get('endpoint'):
                key=service.store.secret('model_key')
            if (draft is not None and config.get('provider') != 'ollama' and
                    (strict or draft.get('require_key')) and
                    any(config.get(k)!=current.get(k) for k in ('provider','endpoint')) and not key):
                raise ValueError(msg('quickstart_service.api_target_changed_test'))
        if not config:
            raise ValueError(msg('quickstart_service.select_model_first'))
        record,response=service._probe_model(config,key)
        with service.lock:
            if service.store.config('model',{})==config:
                service.store.put('model_test',record)
            proof=''
            if draft is not None:
                if record['ok']:
                    proof=secrets.token_urlsafe(32)
                    service.store.put('model_draft_test',{
                        'proof_hash':hashlib.sha256(proof.encode()).hexdigest(),
                        'credential_digest':hmac.new(proof.encode(),key.encode(),hashlib.sha256).hexdigest(),
                        'fingerprint':service.model_fingerprint(config),
                        'record':record,
                    })
                else:
                    service.store.put('model_draft_test',None)
        return {'ok':record['ok'],'text_ok':record['text_ok'],'tools_ok':record['tools_ok'],
                'response':response,'error':record.get('error',''),'model':record['model'],
                'test_proof':proof}

    def model_ready(self, config=None, result=None):
        service=self.service
        config=service.store.config('model',{}) if config is None else config
        result=service.store.config('model_test') if result is None else result
        return bool(config and isinstance(result,dict) and result.get('ok') and result.get('tools_ok')
                    and result.get('fingerprint')==service.model_fingerprint(config)
                    and isinstance(result.get('time'),(int,float)))
