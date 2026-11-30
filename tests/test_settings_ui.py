from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).parents[1] / "src" / "personal_agent" / "web"
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "style.css").read_text(encoding="utf-8")


DOM_CHECKS = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const app=fs.readFileSync(process.argv[1],'utf8'),ids=new Map();
function matches(node,selector){
 if(selector.includes(':not(:disabled)')){if(node.disabled)return false;selector=selector.replace(':not(:disabled)','');}
 if(selector.endsWith(':checked')){if(!node.checked)return false;selector=selector.slice(0,-8);}
 const tag=selector.match(/^[a-z]+/);if(tag&&node.tag!==tag[0])return false;
 for(const match of selector.matchAll(/\.([\w-]+)/g))if(!node.className.split(' ').includes(match[1]))return false;
 for(const match of selector.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)){
  const key=match[1],value=key.startsWith('data-')?node.dataset[key.slice(5).replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase())]:node[key]??node.attrs[key];
  if(match[2]===undefined?!value:String(value)!==match[2])return false;
 }return true;
}
class Element {
 constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.className='';this.hidden=false;this._text='';this.value='';this.disabled=false;this.parentNode=null;this._root=false;}
 set id(value){this._id=value;ids.set(value,this);} get id(){return this._id;}
 set textContent(value){this.replaceChildren();this._text=String(value);} get textContent(){return this._text+this.children.map(node=>typeof node==='string'?node:node.textContent).join('');}
 append(...nodes){for(const node of nodes){if(typeof node!=='string'){if(node.parentNode)node.parentNode.children=node.parentNode.children.filter(item=>item!==node);node.parentNode=this;}this.children.push(node);}}
 replaceChildren(...nodes){for(const child of this.children)if(typeof child!=='string')child.parentNode=null;this._text='';this.children=[];this.append(...nodes);}
 setAttribute(key,value){this.attrs[key]=String(value);} focus(){document.activeElement=this;} get isConnected(){return this.parentNode?this.parentNode.isConnected:this._root;}
 contains(node){return this===node||descendants(this).includes(node);}
 setSelectionRange(start,end){this.selectionStart=start;this.selectionEnd=end;}
 get classList(){const node=this;return {toggle(name,on){const parts=new Set(node.className.split(' ').filter(Boolean));if(on===undefined)on=!parts.has(name);if(on)parts.add(name);else parts.delete(name);node.className=[...parts].join(' ');},add(name){this.toggle(name,true);},remove(name){this.toggle(name,false);},contains(name){return node.className.split(' ').includes(name);}};}
 querySelectorAll(selector){return descendants(this).filter(node=>matches(node,selector));}
 querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
}
function descendants(node){return node.children.flatMap(child=>typeof child==='string'?[]:[child,...descendants(child)]);}
for(const id of ['active-ai','ai-chooser-list','ai-chooser-consequence','ai-chooser-feedback','ai-chooser-apply','ai-chooser-cancel','ai-chooser-discard','ai-discard-keep','ai-discard-confirm','telegram-current','telegram-change','telegram-form','telegram-status','telegram-feedback','telegram-submit','disconnect','new-pair','telegram-pair','connector-controls','connector-feedback','google-disconnect','google-disconnect-cancel','google-disconnect-confirm','google-disconnect-retry']){const node=new Element('div');node.id=id;node._root=true;}
const $=id=>ids.get(id),document={activeElement:null,getElementById:$,createElement:tag=>new Element(tag)};
const part=(start,end)=>app.slice(app.indexOf(start),app.indexOf(end));
const source=part('const LANGUAGES=','function normalizeEndpoint(')+
 part('function element(', 'function setError(')+
 part('const providers=', 'let claimed=')+
 part('function aiFact(', 'function renderSubscriptionEngines(')+
 part('const DECISION_TRANSPORT_LABEL=','function decisionFailedSuffix(')+part('function decisionActiveTitle(','function decisionCheckText(')+
 part('function renderTelegram(', "$('telegram-change').onclick")+part("$('ai-chooser-cancel').onclick","$('ai-chooser-apply').onclick")+part('function modelListNote(','function decisionModelList(');
const calls=[];let refreshes=0,failRoute=false,consumeNotice=false,gate=null;
const ctx={document,$,telegramDraftOpen:false,console,api:async(path,body)=>{calls.push({path,body});if(gate)return gate.promise;if(failRoute)throw new Error('switch refused');return {};},refresh:async()=>{refreshes++;if(consumeNotice)ctx.renderExecutionConnection(settings);},busy:async(button,fn)=>fn(),setError:(id,error)=>{$(id).textContent=error?.message||String(error||'');},setFeedback:(id,text)=>{$(id).textContent=text||'';}};
vm.createContext(ctx);vm.runInContext(source,ctx);vm.runInContext("setLanguage('ko')",ctx);
const buttonIn=id=>descendants($(id)).find(node=>node.tag==='button');
// #781: Main AI and Judgment AI are peer preferences; the chooser keeps a fixed order.
const dialog=new Element('dialog');dialog.id='ai-chooser';dialog._root=true;dialog.append($('ai-chooser-list'),$('ai-chooser-consequence'),$('ai-chooser-feedback'),$('ai-chooser-apply'),$('ai-chooser-cancel'),$('ai-chooser-discard'));$('ai-chooser-discard').append($('ai-discard-keep'),$('ai-discard-confirm'));dialog.open=false;dialog.showModal=()=>{dialog.open=true;};dialog.close=()=>{dialog.open=false;dialog.onclose&&dialog.onclose();};
const api=(id,extra={})=>({id,kind:'api',name:{openai:'OpenAI',anthropic:'Anthropic',openrouter:'OpenRouter'}[id],destination:{openai:'api.openai.com',anthropic:'api.anthropic.com',openrouter:'openrouter.ai'}[id],model:'m-'+id,key:{saved:false,saved_at:null,pending:false},check:null,...extra});
const sub=(id,extra={})=>({id,kind:'subscription',name:{codex:'Codex','claude-code':'Claude Code'}[id],destination:{codex:'OpenAI (Codex 구독 계정)','claude-code':'Anthropic (Claude Code 구독 계정)'}[id],installed:true,login:{state:'signed-in',checked_at:1700000000},credential:false,check:null,...extra});
const routesFor=(overrides={})=>['codex','claude-code','openai','anthropic','openrouter'].map(id=>overrides[id]||(id==='codex'||id==='claude-code'?sub(id):api(id)));
const follow={openai:{available:true,model:'gpt-4o-mini',destination:'api.openai.com'},anthropic:{available:true,model:'claude-haiku-4-5',destination:'api.anthropic.com'},openrouter:{available:true,model:'openai/gpt-4o-mini',destination:'openrouter.ai'},'claude-code':{available:true,model:'haiku',destination:'Anthropic (Claude Code 구독 계정)'},codex:{available:false,reason:'Codex는 따라갈 수 없습니다.'}};
const settingsFor=(current,overrides={},decision={})=>({model:{provider:'anthropic',endpoint:'https://api.anthropic.com',model:'m-anthropic'},model_ready:true,subscription_engines:{selected:['codex','claude-code'].includes(current)?current:'',engines:[]},
 main_ai:{current,order:['codex','claude-code','openai','anthropic','openrouter'],routes:routesFor(overrides),last_check:{state:'ok',checked_at:1700000000}},
 decision_route:{mode:'follow_main',main:current,follow:follow[current]||{available:false,reason:'-'},follow_candidates:follow,active:{transport:'direct_api',source:'follow',requested_model:'claude-haiku-4-5',destination:'api.anthropic.com',available:true},...decision}});
const rowsOf=()=>descendants($('active-ai')).filter(node=>node.className.startsWith('settings-row')&&node.tag==='div'&&node.className.split(' ')[0]==='settings-row');
const titles=()=>descendants($('active-ai')).filter(node=>node.className==='settings-row-title').map(node=>node.textContent);
const buttonsIn=id=>descendants($(id)).filter(node=>node.tag==='button');const same=(a,b,m)=>assert.equal(JSON.stringify(a),JSON.stringify(b),m);
const currentCount=()=>descendants($('active-ai')).filter(node=>node.className==='settings-state active'&&node.textContent==='현재 사용 중').length;
let settings=settingsFor('anthropic',{anthropic:api('anthropic',{key:{saved:true,saved_at:1700000000,pending:false}})});
ctx.renderExecutionConnection(settings);const changeButton=buttonsIn('active-ai').find(node=>node.textContent==='변경');ctx.renderExecutionConnection(JSON.parse(JSON.stringify(settings)));
assert.equal(buttonsIn('active-ai').find(node=>node.textContent==='변경'),changeButton,'unchanged AI polling preserves the focused action node');
const groups=()=>$('active-ai').children.filter(node=>node.className==='ai-preference-group');
same(groups().map(node=>node.attrs['aria-label']),['기본 AI','판단 AI'],'Main and Judgment are peer preference groups');
assert(groups()[0].textContent.includes('Anthropic · API'));
assert.equal(currentCount(),0,'configuration does not imply a currently running task');
assert(groups()[0].textContent.includes('연결 확인됨'));
assert(!descendants($('active-ai')).some(node=>node.className.split(' ').includes('subordinate')));
assert($('active-ai').textContent.includes('기본 AI와 같은 계정의 가벼운 모델 (claude-haiku-4-5)'),'the Judgment AI line names its light model');
assert(groups()[0].textContent.includes('전송 대상')&&groups()[0].textContent.includes('api.anthropic.com'),'destination is its own summary row');
assert.equal(descendants($('active-ai')).filter(node=>node.tag==='details').length,1,'no per-row disclosures; one card-level 기술 세부 정보');
assert(!$('active-ai').textContent.includes('다른 선택지'),'no second list of routes on the card');
// #809: provider/model/effort and subscription relationship are in the leading summary.
const summaryState=settingsFor('codex',{codex:sub('codex',{model:'gpt-6-luna'})},{mode:'follow_main',main:'codex',active:{transport:'subscription_cli',engine:'codex',source:'follow',main:'codex',available:true,requested_model:'gpt-5.6-luna',effort:'low'},effective:{state:'active',transport:'subscription_cli',model:'gpt-5.6-luna',destination:'OpenAI'}});
ctx.renderExecutionConnection(summaryState);
const mainSummary=groups()[0].children[0],judgeSummary=groups()[1].children[0];
assert(mainSummary.textContent.includes('Codex · 구독 계정 · gpt-6-luna'));
assert(mainSummary.textContent.includes('추론 강도: CLI 기본값'));assert(!mainSummary.textContent.includes('medium'),'no invented Main effort');
assert(judgeSummary.textContent.includes('Codex · gpt-5.6-luna · low'));assert(judgeSummary.textContent.includes('기본 AI 구독 사용 · 판단 모델은 별도'));
let summaryVariant=JSON.parse(JSON.stringify(summaryState));summaryVariant.decision_route.effective={state:'fallback',transport:'direct_api',model:'fallback-model',destination:'api.openai.com'};
let summary=ctx.judgmentSummary(summaryVariant);assert(summary.summary.includes('fallback-model'));assert(!summary.summary.includes('low'));assert(!summary.summary.includes('Codex'));assert(summary.relationship.includes('현재는 대체 AI'));
summaryVariant.decision_route.effective.state='checking';assert(ctx.judgmentSummary(summaryVariant).relationship.includes('적용 확인 중'));
summaryVariant.decision_route.effective={state:'off',transport:'off',model:''};summary=ctx.judgmentSummary(summaryVariant);assert.equal(summary.summary,'사용 안 함');
// #1059: following with no route yet, the mode is the heading, not "설정된 모델 없음" over it.
summaryVariant=JSON.parse(JSON.stringify(summaryState));summaryVariant.decision_route={mode:'follow_main',active:{transport:'none'}};summary=ctx.judgmentSummary(summaryVariant);assert.equal(summary.summary,'기본 AI 따라가기');assert.equal(summary.relationship,'');
summaryVariant=JSON.parse(JSON.stringify(summaryState));summaryVariant.decision_route.mode='explicit';assert.equal(ctx.judgmentSummary(summaryVariant).relationship,'따로 지정');
summaryVariant.decision_route.mode='follow_main';summaryVariant.main_ai.current=null;assert(!ctx.judgmentSummary(summaryVariant).relationship.includes('구독 사용'));summaryVariant.main_ai.current='codex';summaryVariant.decision_route.active.stale=true;assert(!ctx.judgmentSummary(summaryVariant).relationship.includes('구독 사용'));
summaryVariant.decision_route.active.stale=false;summaryVariant.decision_route.active.effort=null;assert(!ctx.judgmentSummary(summaryVariant).summary.includes('low'));
summaryVariant.decision_route.active={transport:'direct_api',provider:'openai',requested_model:'api-model',source:'default',available:true};summaryVariant.decision_route.effective={state:'fallback',transport:'direct_api',model:'api-model'};assert(ctx.judgmentSummary(summaryVariant).summary.startsWith('OpenAI · api-model'));
ctx.renderExecutionConnection(settings);
// Truthful state matrix: selected route, saved credential and observed check remain distinct.
for(const [login,label,kind] of [['signed-out','로그인 필요','attention'],['unchecked','로그인 확인 전','neutral'],['unknown','로그인 상태 확인 필요','attention'],['token-saved','토큰 저장됨 · 로그인 확인 전','neutral'],['sidecar','실행 환경에서 인증 관리','neutral'],['signed-in','로그인 확인됨','neutral']]){
 const view=ctx.mainAiView(settingsFor('codex',{codex:sub('codex',{login:{state:login}})}));
 assert.equal(view.state,label);assert.equal(view.kind,kind);assert.equal(view.checkable,login!=='sidecar');
}
// Only finite numeric evidence times can supersede a failed subscription check.
for(const [loginTime,checkTime,kind] of [
 [200.25,100.5,'neutral'],[100,200,'attention'],[100,100,'attention'],
 [200,null,'attention'],[200,undefined,'attention'],[200,'100','attention'],[200,'','attention'],[200,false,'attention'],[200,NaN,'attention'],[200,Infinity,'attention'],[200,-Infinity,'attention'],
 [null,-1,'attention'],[undefined,100,'attention'],['200',100,'attention'],['',-1,'attention'],[true,0,'attention'],[NaN,100,'attention'],[Infinity,100,'attention'],[-Infinity,-200,'attention'],
 [200,'malformed','attention'],['malformed',100,'attention']]){
 const recoveryRoute=sub('codex',{login:{state:'signed-in',checked_at:loginTime},check:{state:'failed',checked_at:checkTime,failure:'auth'}});
 const stale=ctx.mainAiView(settingsFor('codex',{codex:recoveryRoute}));
 assert.equal(stale.kind,kind);assert.equal(stale.description.includes('마지막 확인 실패'),kind==='attention');
 const candidate=ctx.chooserRow(recoveryRoute,{current:'codex'});
 assert.equal(candidate.textContent.includes('마지막 확인 실패'),kind==='attention','chooser and overview use the same evidence-time rule');
}
const savedApi=()=>settingsFor('openai',{openai:api('openai',{key:{saved:true,pending:false}})});
let projected=savedApi();projected.main_ai.routes[2].key.pending=true;
assert.equal(ctx.mainAiView(projected).state,'새 키 적용 전');
projected=savedApi();projected.main_ai.last_check={state:'failed',error:'synthetic refusal'};
assert.equal(ctx.mainAiView(projected).kind,'attention');assert(ctx.mainAiView(projected).description.includes('synthetic refusal'));
projected=savedApi();projected.main_ai.last_check={state:'unchecked'};
assert.equal(ctx.mainAiView(projected).state,'키 저장됨 · 연결 확인 전');
// #211: a cloud provider profile is named in the active title, and its unsaved fields are a chooser draft.
const cloudStatus={provider:'bedrock',destination:'Amazon Bedrock (us-east-1)',daily_calls:5,used_today:0,providers:[{id:'bedrock',name:'Amazon Bedrock',settings:['AWS_REGION'],secrets:['AWS_BEARER_TOKEN_BEDROCK'],saved_secrets:[],values:{AWS_REGION:'us-east-1'},docs:[],missing:[]}]};
assert.equal(ctx.mainAiView(settingsFor('claude-code',{'claude-code':sub('claude-code',{cloud:cloudStatus})})).title,'Claude Code · Amazon Bedrock');
assert.equal(ctx.mainAiView(settingsFor('claude-code',{'claude-code':sub('claude-code',{cloud:{...cloudStatus,provider:'subscription',providers:cloudStatus.providers}})})).title,'Claude Code · 구독 계정');
{const holder=new Element('div');holder.append(ctx.cloudProviderForm(sub('claude-code',{cloud:cloudStatus})));ctx.__cloudHolder=holder;vm.runInContext('aiAccountNode=__cloudHolder',ctx);
 assert.equal(ctx.chooserCloudDirty(),false,'an untouched cloud form is not a draft');
 holder.querySelectorAll('input').find(node=>node.name==='AWS_REGION').value='eu-west-1';
 assert.equal(ctx.chooserCloudDirty(),true,'an edited cloud setting is an unsaved draft');assert.equal(ctx.chooserAccountDirty(),true);
 holder.querySelectorAll('input').find(node=>node.name==='AWS_REGION').value='us-east-1';
 holder.querySelectorAll('select')[0].value='subscription';assert.equal(ctx.chooserCloudDirty(),true,'a changed provider is an unsaved draft');
 vm.runInContext("aiAccountPanel='claude-code';aiPending=false",ctx);$('ai-chooser-discard').hidden=true;ctx.chooserPanel('codex');
 assert.equal(vm.runInContext('aiAccountPanel',ctx),'claude-code','switching panels with a cloud draft asks first');assert.equal($('ai-chooser-discard').hidden,false);
 ctx.chooserClearDiscard();vm.runInContext("aiAccountPanel=''",ctx);
 vm.runInContext('aiAccountNode=null',ctx);}
// #211 review: drafts survive a provider switch; removal is confirmed in place; a credential save asks before dropping profile edits.
{const twoProviders={...cloudStatus,providers:[{...cloudStatus.providers[0],saved_secrets:['AWS_BEARER_TOKEN_BEDROCK']},{id:'foundry',name:'Microsoft Foundry',settings:['ANTHROPIC_FOUNDRY_RESOURCE'],secrets:['ANTHROPIC_FOUNDRY_API_KEY'],saved_secrets:[],values:{},docs:[],missing:[]}]};
 const holder=new Element('div');holder.append(ctx.cloudProviderForm(sub('claude-code',{cloud:twoProviders})));ctx.__cloudHolder=holder;vm.runInContext('aiAccountNode=__cloudHolder',ctx);
 const region=()=>holder.querySelectorAll('input').find(node=>node.name==='AWS_REGION'),select=holder.querySelectorAll('select')[0];
 region().value='eu-west-1';select.value='foundry';select.onchange();assert.equal(region(),undefined);
 select.value='bedrock';select.onchange();assert.equal(region().value,'eu-west-1','an edit survives switching providers and back');
 // #211 review: a draft hidden behind another provider still counts as unsaved; a plain round trip does not.
 region().value='us-east-1';select.value='foundry';select.onchange();select.value='bedrock';select.onchange();
 assert.equal(ctx.chooserCloudDirty(),false,'switching back and forth without edits is not a draft');
 select.value='foundry';select.onchange();holder.querySelectorAll('input').find(node=>node.name==='ANTHROPIC_FOUNDRY_RESOURCE').value='corp-ai';
 select.value='bedrock';select.onchange();assert.equal(ctx.chooserCloudDirty(),true,'an edit left on the other provider is still unsaved');
 region().value='eu-west-1';
 const before=calls.length,buttons=()=>holder.querySelectorAll('button');
 buttons().find(node=>node.textContent==='지우기').onclick();
 assert.equal(calls.length,before,'one click on 지우기 deletes nothing');
 assert(buttons().some(node=>node.textContent==='지우기 확인'&&!node.parentNode.hidden),'the removal asks for confirmation');
 $('ai-chooser-discard').hidden=true;buttons().find(node=>node.textContent==='지우기 확인').onclick();
 assert.equal($('ai-chooser-discard').hidden,false,'confirming removal with unsaved profile edits asks before discarding them');assert.equal(calls.length,before);
 ctx.chooserClearDiscard();vm.runInContext('aiAccountNode=null',ctx);}
// #211 review: an unfinished cloud profile outranks a cached signed-in login in the active status.
{const unfinished={...cloudStatus,problem:'Amazon Bedrock 설정에 필요한 값이 없습니다: AWS_REGION'};
 const view=ctx.mainAiView(settingsFor('claude-code',{'claude-code':sub('claude-code',{cloud:unfinished,login:{state:'signed-in',checked_at:1700000000}})}));
 assert.equal(view.state,'클라우드 제공자 설정 필요');assert.equal(view.kind,'attention');assert(view.description.includes('AWS_REGION'));}
// #211 review: credentials saved for a provider that is no longer selected stay removable, with confirmation.
{const dormant={...cloudStatus,provider:'subscription',destination:'',providers:[{...cloudStatus.providers[0],saved_secrets:['AWS_BEARER_TOKEN_BEDROCK']}]};
 const holder=new Element('div');holder.append(ctx.cloudProviderForm(sub('claude-code',{cloud:dormant})));
 const remove=holder.querySelectorAll('button').find(node=>node.textContent==='지우기');assert(remove,'a dormant saved credential offers removal');
 const before=calls.length;remove.onclick();assert.equal(calls.length,before);
 assert(holder.querySelectorAll('button').some(node=>node.textContent==='지우기 확인'&&!node.parentNode.hidden));}
{const holder=new Element('div');holder.append(ctx.cloudProviderForm(sub('claude-code',{cloud:cloudStatus})));ctx.__cloudHolder=holder;vm.runInContext('aiAccountNode=__cloudHolder',ctx);
 holder.querySelectorAll('input').find(node=>node.name==='AWS_REGION').value='eu-west-1';
 const secretRow=holder.querySelectorAll('form.cloud-secret')[0];secretRow.querySelectorAll('input')[0].value='fixture-secret-value';
 const before=calls.length;$('ai-chooser-discard').hidden=true;secretRow.onsubmit({preventDefault(){}});
 assert.equal($('ai-chooser-discard').hidden,false,'saving a credential with unsaved profile edits asks first');assert.equal(calls.length,before);
 ctx.chooserClearDiscard();
 vm.runInContext('aiAccountNode=null',ctx);}
const technical=descendants($('active-ai')).find(node=>node.tag==='details');technical.open=true;
settings.main_ai.last_check.checked_at++;ctx.renderExecutionConnection(settings);
assert(descendants($('active-ai')).find(node=>node.dataset.disclosure==='technical').open,'polling preserves expanded technical disclosure');
(async()=>{
 // 확인 re-probes without switching.
 const check=buttonsIn('active-ai').find(node=>node.dataset.focusKey==='ai-check');await check.onclick({currentTarget:check});
 same(calls.pop(),{path:'/api/main-ai/check',body:{}});
 // The chooser opens as a modal dialog with the fixed order, whatever is current.
 ctx.openAiChooser(changeButton);assert(dialog.open,'the chooser is a modal <dialog>');
 const order=()=>descendants($('ai-chooser-list')).filter(node=>node.tag==='input'&&node.type==='radio'&&node.name==='main-ai').map(node=>node.value);
 same(order(),['codex','claude-code','openai','anthropic','openrouter']);
 const clearModelLists=()=>vm.runInContext("if(typeof mainAiModelLists!=='undefined')for(const id of Object.keys(mainAiModelLists))delete mainAiModelLists[id]",ctx);
 const modelMode=mode=>descendants($('ai-chooser-list')).find(node=>node.name==='main-ai-model-mode'&&node.value===mode);
 const radio=id=>descendants($('ai-chooser-list')).find(node=>node.tag==='input'&&node.type==='radio'&&node.name==='main-ai'&&node.value===id);
 assert(radio('anthropic').checked,'the current Main AI is preselected');
 // A saved key is 저장됨 · date; never an input or a partial value.
 const anthropicRow=descendants($('ai-chooser-list')).find(node=>node.className==='chooser-row'&&node.textContent.includes('Anthropic'));
 assert(anthropicRow.textContent.includes('키 저장됨 ·'),'saved key shows 저장됨 · date');
 assert(!descendants(anthropicRow).some(node=>node.tag==='input'&&node.type==='password'),'no key input while a key is saved');
 assert(descendants(anthropicRow).some(node=>node.tag==='button'&&node.textContent==='계정 설정'));
 assert(!descendants(anthropicRow).some(node=>node.tag==='button'&&['바꾸기','지우기'].includes(node.textContent)),'credential operations are only in the opened account panel');
 // A provider without a key cannot be chosen until a key is saved.
 assert(radio('openai').disabled,'no key, not selectable');
 // Selecting another route never re-sorts; the consequence lists both destinations.
 radio('claude-code').onchange();same(order(),['codex','claude-code','openai','anthropic','openrouter'],'switching the selection does not reorder');
 assert($('ai-chooser-consequence').textContent.includes('기본 AI 전송 대상: Anthropic (Claude Code 구독 계정)'));
 const followConsequence='판단 AI도 기본 AI를 따라 바뀝니다. 새 기본 AI의 계정으로 백그라운드에서 확인하고, 확인되는 동안에는 지금 판단 경로를 씁니다.';
 assert($('ai-chooser-consequence').textContent.includes(followConsequence),'follow qualification is asynchronous and keeps the current judgment route');
 radio('codex').onchange();assert($('ai-chooser-consequence').textContent.includes(followConsequence));
 assert(modelMode('auto').checked);assert($('ai-chooser-list').textContent.includes('자동 (CLI 기본값)'));
 assert(!descendants($('ai-chooser-list')).some(node=>node.name==='main-ai-model'),'auto offers no model select');
 assert(!calls.some(call=>call.path==='/api/decision-route/models'),'opening and rendering never fetch model lists');
 // 확인하고 사용: one request; failure stays in the dialog and changes nothing.
 failRoute=true;await ctx.applyAiChoice($('ai-chooser-apply'));
 same(calls.pop(),{path:'/api/main-ai/activate',body:{route:'codex',model_mode:'auto',effort:''}});
 assert(dialog.open,'a refused switch keeps the chooser open');assert.equal($('ai-chooser-feedback').textContent,'switch refused');
 failRoute=false;refreshes=0;await ctx.applyAiChoice($('ai-chooser-apply'));
 assert(!dialog.open,'a passed switch closes the chooser');assert.equal(refreshes,1);
 // Key entry: 키 입력 opens a password field in place; saving never activates.
 ctx.openAiChooser(changeButton);const keyButton=descendants($('ai-chooser-list')).find(node=>node.tag==='button'&&node.textContent==='키 입력');keyButton.onclick({currentTarget:keyButton});
 const keyForm=descendants($('ai-chooser-list')).find(node=>node.tag==='form'&&node.className==='chooser-key');const keyInput=descendants(keyForm).find(node=>node.tag==='input');
 assert.equal(keyInput.type,'password');keyInput.value='sk-synthetic';calls.length=0;const choiceBeforeSave=vm.runInContext('aiChoice',ctx);consumeNotice=true;await keyForm.onsubmit({preventDefault(){}});consumeNotice=false;
 assert.equal(vm.runInContext('aiChoice',ctx),choiceBeforeSave,'credential save never changes draft selection');
 assert($('ai-chooser-feedback').textContent.includes('아직 기본 AI는 바뀌지 않았습니다.'),'save notice survives refreshed overview consuming aiNotice');
 same(calls,[{path:'/api/main-ai/key',body:{provider:'openai',key:'sk-synthetic'}}],'saving a key is its own request and never activates');
 dialog.close();
 // Needs-attention states stay on the card.
 ctx.renderExecutionConnection(settingsFor('anthropic',{},{active:{transport:'off',source:'follow',available:false},follow_check:{state:'failed',failure:'auth'}}));
 assert.equal(currentCount(),0,'a route without a saved key is not presented as in use');
 assert($('active-ai').textContent.includes('저장된 API 키가 없어 요청이 실패합니다'));
 assert($('active-ai').textContent.includes('기본 AI를 따라 gpt-4o-mini을(를) 쓰려면 확인이 필요합니다')||$('active-ai').textContent.includes('쓰려면 확인이 필요합니다'),'a failed judgment probe is shown as needing attention');
 ctx.renderExecutionConnection(settingsFor('codex',{},{follow:follow.codex,active:{transport:'off',source:'follow',available:false}}));
 assert($('active-ai').textContent.includes('기본 AI를 따라갈 수 없습니다: Codex는 따라갈 수 없습니다.'),'Codex shows why the Judgment AI is not set');
 // #679: the server's effective route is what the card says - a fallback is named as one, with its reason.
 const codexFollow={available:true,transport:'subscription_cli',model:'gpt-5.6-luna',candidates:['gpt-5.6-luna','gpt-5.6-terra'],destination:'OpenAI (Codex 구독 계정)'};
 ctx.renderExecutionConnection(settingsFor('codex',{},{follow:codexFollow,active:{transport:'direct_api',source:'default',requested_model:'gpt-4o-mini',destination:'api.openai.com',available:true},
  effective:{state:'fallback',transport:'direct_api',model:'gpt-4o-mini',destination:'api.openai.com',template:'구독 판단을 쓸 수 없어 OpenAI API({model})를 쓰는 중: {reason}',params:{model:'gpt-4o-mini'},
   reason_template:'기본 AI({main})를 따르는 구독 판단을 아직 확인하지 않았습니다. 확인을 누르면 가장 저렴한 모델부터 검증합니다.',reason_params:{main:'Codex'}}}));
 assert($('active-ai').textContent.includes('구독 판단을 쓸 수 없어 OpenAI API(gpt-4o-mini)를 쓰는 중: 기본 AI(Codex)를 따르는 구독 판단을 아직 확인하지 않았습니다.'),'no silent API fallback');
 assert($('active-ai').textContent.includes('대체 AI 사용 설정'));assert($('active-ai').textContent.includes('전송 대상: api.openai.com'));
 const followCheck=buttonsIn('active-ai').find(node=>node.dataset.focusKey==='judgment-check');assert(followCheck,'확인 re-resolves the follow route from the card');
 await followCheck.onclick({currentTarget:followCheck});same(calls.pop(),{path:'/api/decision-route/activate',body:{transport:'follow_main'}});
 ctx.renderExecutionConnection(settingsFor('codex',{},{follow:codexFollow,active:{transport:'subscription_cli',source:'follow',engine:'codex',requested_model:'gpt-5.6-luna',available:true,destination:'OpenAI (Codex 구독 계정)'},
  effective:{state:'active',transport:'subscription_cli',model:'gpt-5.6-luna',destination:'OpenAI (Codex 구독 계정)',template:'기본 AI({main})를 따라가는 중 — {model}, {verified}',params:{main:'Codex',model:'gpt-5.6-luna',verified:'검증됨'}}}));
 assert(groups()[1].children[0].textContent.includes('Codex · gpt-5.6-luna'));assert(groups()[1].children[0].textContent.includes('기본 AI 구독 사용'));assert(groups()[1].textContent.includes('확인됨'));
 assert(!buttonsIn('active-ai').some(node=>node.dataset.focusKey==='judgment-check'),'an active route offers no re-check on the card');
 ctx.renderExecutionConnection(settingsFor('codex',{codex:sub('codex',{installed:false})}));
 assert($('active-ai').textContent.includes('선택한 CLI를 찾지 못했습니다'));assert.equal(currentCount(),0,'a missing CLI is not presented as in use');
 ctx.renderExecutionConnection({...settingsFor('other'),model:{provider:'ollama',endpoint:'http://127.0.0.1:11434',model:'llama'},main_ai:{...settingsFor('other').main_ai,other:{provider:'ollama',model:'llama',destination:'http://127.0.0.1:11434'}}});
 assert($('active-ai').textContent.includes('확인 필요')&&$('active-ai').textContent.includes('변경 목록에 없습니다'),'an existing Ollama route renders truthfully');
 ctx.renderExecutionConnection(settingsFor(''));
 assert.equal(currentCount(),0);assert($('active-ai').textContent.includes('선택된 AI 없음')&&$('active-ai').textContent.includes('작업에 사용할 AI를 선택하면 시작할 수 있습니다.'));
 ctx.renderExecutionConnection(settingsFor('',{},{effective:{state:'fallback',transport:'direct_api',model:'gpt-4o-mini',destination:'api.openai.com',template:'기본 경로로 OpenAI API({model})를 쓰는 중',params:{model:'gpt-4o-mini'}}}));
 assert($('active-ai').textContent.includes('대체 AI 사용 설정')&&$('active-ai').textContent.includes('전송 대상: api.openai.com'),'an effective Judgment AI fallback remains visible when Main AI is unset');
 // #679: the Work model for a subscription CLI is shown, chosen in the chooser and sent with 확인하고 사용.
 const note='Still은 Codex 개인 설정을 격리하므로 ~/.codex/config.toml의 모델은 쓰지 않습니다. 비워 두면 CLI 기본 모델을 씁니다.';
 calls.length=0;
 ctx.renderExecutionConnection(settingsFor('codex',{codex:sub('codex',{model:'gpt-5.6-luna',model_note:note})},{model_lists:{codex:{models:[{id:'gpt-5.6-luna'},{id:'gpt-5.6-terra'}]}}}));
 assert($('active-ai').textContent.includes('gpt-5.6-luna'),'the Work model is visible on the card');
 assert(descendants($('active-ai')).find(node=>node.tag==='details').textContent.includes('~/.codex/config.toml의 모델은 쓰지 않습니다'),'config mechanics remain available in technical disclosure');
 assert(!groups()[0].textContent.includes('~/.codex/config.toml'),'config mechanics stay off the scan path');
 ctx.openAiChooser(changeButton);
 const workModel=descendants($('ai-chooser-list')).find(node=>node.tag==='select'&&node.name==='main-ai-model');
 assert(workModel,'the selected subscription route offers a model field');assert.equal(workModel.value,'gpt-5.6-luna');
 assert(descendants($('ai-chooser-list')).some(node=>node.tag==='option'&&node.value==='gpt-5.6-terra'),'suggestions come from a refreshed list');
 workModel.value='gpt-5.6-terra';workModel.onchange();
 await ctx.applyAiChoice($('ai-chooser-apply'));
 same(calls.find(call=>call.path==='/api/main-ai/activate'),{path:'/api/main-ai/activate',body:{route:'codex',model_mode:'pinned',effort:'',model:'gpt-5.6-terra'}});
 assert(!calls.some(call=>String(call.path).startsWith('/api/decision-route/models')),'no model list is fetched by rendering or choosing a cached model');
 ctx.renderExecutionConnection(settingsFor('codex',{codex:sub('codex',{model_mode:'pinned',model:'gpt-5.6-terra',effort:'high'})}));
 assert(groups()[0].textContent.includes('gpt-5.6-terra'),'the card shows the pinned model');
 assert(groups()[0].textContent.includes('추론 강도: high'),'the card shows the configured effort');
 clearModelLists();
 // Only an explicit Pinned selection or refresh fetches the list; effort belongs to the selected row.
 ctx.renderExecutionConnection(settingsFor('codex',{codex:sub('codex',{model_mode:'auto',model:''})},{mode:'explicit'}));
 ctx.openAiChooser(changeButton);calls.length=0;ctx.renderAiChooser();
 assert($('ai-chooser-consequence').textContent.includes('판단 AI는 따로 지정한 '+ctx.decisionActiveTitle(settingsFor('codex').decision_route.active)+'을(를) 그대로 씁니다. 기본 AI를 바꿔도 바뀌지 않습니다.'));
 assert.equal(calls.length,0,'opening and rerendering an uncached route fetch nothing');
 const listModels=[{id:'gpt-5.6-terra'},{id:'effort-model',efforts:['low','high']}];
 const originalApi=ctx.api;ctx.api=async(path,body)=>path==='/api/decision-route/models'?(calls.push({path,body}),{models:listModels}):originalApi(path,body);
 modelMode('pinned').onchange();await new Promise(resolve=>setImmediate(resolve));
 same(calls,[{path:'/api/decision-route/models',body:{route:'codex'}}],'picking Pinned without a cache fetches once');
 ctx.renderAiChooser();modelMode('auto').onchange();modelMode('pinned').onchange();
 assert.equal(calls.length,1,'rerendering and reselecting Pinned reuse the cache');
 const selectedModel=()=>descendants($('ai-chooser-list')).find(node=>node.name==='main-ai-model');
 const effortSelect=()=>descendants($('ai-chooser-list')).find(node=>node.name==='main-ai-effort');
 assert.equal(effortSelect(),undefined,'a model without efforts has no effort select');
 selectedModel().value='effort-model';selectedModel().onchange();assert(effortSelect());
 same(effortSelect().children.map(node=>node.value),['','low','high']);
 effortSelect().value='high';effortSelect().onchange();await ctx.applyAiChoice($('ai-chooser-apply'));
 same(calls.pop(),{path:'/api/main-ai/activate',body:{route:'codex',model_mode:'pinned',effort:'high',model:'effort-model'}});
 ctx.openAiChooser(changeButton);modelMode('pinned').onchange();
 selectedModel().value='effort-model';selectedModel().onchange();selectedModel().value='gpt-5.6-terra';selectedModel().onchange();
 assert.equal(effortSelect(),undefined,'switching to a model without efforts removes the effort select');
 await buttonsIn('ai-chooser-list').find(node=>node.textContent==='목록 새로고침').onclick();
 assert.equal(calls.filter(call=>call.path==='/api/decision-route/models').length,2,'explicit refresh fetches a cached list again');
 ctx.chooserDismiss();assert.equal($('ai-chooser-discard').hidden,false,'a mode/model draft asks before discard');$('ai-discard-confirm').onclick();
 ctx.api=originalApi;
 ctx.renderExecutionConnection(settingsFor('openai',{openai:api('openai',{model_mode:'auto',default_model:'api-default'})}));
 assert(groups()[0].textContent.includes('자동 · api-default'));ctx.openAiChooser(changeButton);
 assert($('ai-chooser-list').textContent.includes('자동 (api-default)'));dialog.close();
 ctx.renderExecutionConnection(settingsFor('claude-code',{'claude-code':sub('claude-code',{model:''})}));
 assert($('active-ai').textContent.includes('CLI 기본값'));
 // #679 review P1: the isolated sidecar takes no model - no field, and 확인하고 사용 clears a stored one.
 const isolatedNote='격리 런타임 배포는 작업 모델 지정을 지원하지 않아 CLI 기본 모델을 씁니다.';
 ctx.renderExecutionConnection(settingsFor('codex',{codex:sub('codex',{model:'gpt-5.6-luna',model_selectable:false,model_note:isolatedNote})}));
 assert($('active-ai').textContent.includes(isolatedNote));
 ctx.openAiChooser(changeButton);calls.length=0;
 assert(!descendants($('ai-chooser-list')).some(node=>node.tag==='select'&&node.name==='main-ai-model'),'no model field on an isolated route');
 await ctx.applyAiChoice($('ai-chooser-apply'));
 same(calls.find(call=>call.path==='/api/main-ai/activate'),{path:'/api/main-ai/activate',body:{route:'codex',model_mode:'auto',effort:''}});
 clearModelLists();
 // #782 compact account/model layout, local drafts and deferred completion isolation.
 settings=settingsFor('codex',{codex:sub('codex',{model_mode:'pinned',model:'server-model'}),anthropic:api('anthropic',{key:{saved:true,pending:false}})},{model_lists:{codex:{models:[{id:'draft-model'}]}}});
 ctx.renderExecutionConnection(settings);ctx.openAiChooser(changeButton);calls.length=0;
 const accounts=()=>descendants($('ai-chooser-list')).filter(node=>node.className==='chooser-account');
 const models=()=>descendants($('ai-chooser-list')).filter(node=>node.name==='main-ai-model');
 const model=()=>models()[0];
 const confirmDiscard=()=>$('ai-discard-confirm').onclick();
 const keepDiscard=()=>$('ai-discard-keep').onclick();
 assert.equal(models().length,1);assert.equal(model().parentNode.parentNode,$('ai-chooser-list'),'selected model sits below provider groups');
 assert(modelMode('pinned').checked);assert(model().querySelectorAll('option').some(node=>node.value==='server-model'),'the current model supplements the cached list');
 model().value='draft-model';model().onchange();model().focus();const firstModel=model();
 ctx.renderAiChooser();assert.equal(model(),firstModel);assert.equal(document.activeElement,firstModel);
 ctx.chooserPanel('openai');assert.equal(accounts().length,1);const setupGuide=accounts()[0].querySelector('details');assert.equal(setupGuide.open,true);setupGuide.open=false;const password=accounts()[0].querySelector('input[type="password"]');password.value='synthetic-unsaved';password.focus();password.setSelectionRange(3,7);
 ctx.renderAiChooser();assert.equal(accounts()[0].querySelector('details'),setupGuide);assert.equal(setupGuide.open,false,'polling preserves the API guide disclosure');assert.equal(accounts()[0].querySelector('input[type="password"]'),password);assert.equal(document.activeElement,password);assert.equal(password.selectionStart,3);assert.equal(password.selectionEnd,7);
 radio('claude-code').onchange();assert.equal(accounts()[0].querySelector('input[type="password"]'),password,'radio selection preserves independent account draft');
 assert(modelMode('auto').checked,'the other route keeps its own mode');
 radio('codex').onchange();assert(modelMode('pinned').checked,'per-route mode survives switching');assert.equal(model().value,'draft-model','per-route model draft survives switching');
 ctx.chooserPanel('anthropic');assert.equal($('ai-chooser-discard').hidden,false);assert.equal(accounts()[0].dataset.route,'openai');keepDiscard();assert.equal(password.value,'synthetic-unsaved');
 ctx.chooserPanel('anthropic');confirmDiscard();assert.equal(accounts().length,1);assert.equal(accounts()[0].dataset.route,'anthropic');assert.equal(vm.runInContext('aiChoice',ctx),'codex','account management never selects a route');
 let cancelled=false;dialog.oncancel({preventDefault(){cancelled=true;}});assert(cancelled);assert(dialog.open);assert.equal($('ai-chooser-discard').hidden,false);keepDiscard();assert(dialog.open);
 ctx.chooserDismiss();confirmDiscard();assert(!dialog.open);ctx.openAiChooser(changeButton);assert.equal(model().value,'server-model','discarded model draft is reset on reopen');assert.equal(accounts().length,0);assert.equal(calls.length,0,'all editing, switching and discard actions are local');
 // A confirmed key deletion is separate from route selection and activation.
 ctx.chooserPanel('anthropic');const accountButton=text=>descendants(accounts()[0]).find(node=>node.tag==='button'&&node.textContent===text);
 accountButton('지우기').onclick();assert.equal(calls.length,0);accountButton('취소').onclick();assert.equal(calls.length,0);accountButton('지우기').onclick();await accountButton('지우기 확인').onclick({currentTarget:accountButton('지우기 확인')});
 same(calls,[{path:'/api/main-ai/key',body:{provider:'anthropic',key:''}}]);
 dialog.close();settings=settingsFor('codex',{'claude-code':sub('claude-code',{credential:false,login:{state:'signed-out'}})});ctx.renderExecutionConnection(settings);ctx.openAiChooser(changeButton);calls.length=0;
 ctx.chooserPanel('claude-code');const tokenForm=descendants(accounts()[0]).find(node=>node.className==='engine-token'),token=tokenForm.querySelector('input[type="password"]');token.value='synthetic-claude-token';token.focus();token.setSelectionRange(2,6);
 const loginCheck=accountButton('로그인 확인');await loginCheck.onclick({currentTarget:loginCheck});
 same(calls,[{path:'/api/subscription-engines/login-status',body:{engine:'claude-code'}}]);assert.equal(accounts()[0].querySelector('input[type="password"]'),token);assert.equal(token.value,'synthetic-claude-token');assert.equal(token.selectionStart,2);assert.equal(token.selectionEnd,6);
 calls.length=0;await ctx.applyAiChoice($('ai-chooser-apply'));assert.equal(calls.length,0,'apply asks before discarding an unsaved credential');assert.equal($('ai-chooser-discard').hidden,false);keepDiscard();assert.equal(token.value,'synthetic-claude-token');
 await tokenForm.onsubmit({preventDefault(){}});same(calls,[{path:'/api/subscription-engines/credential',body:{engine:'claude-code',token:'synthetic-claude-token'}}]);
 assert.equal(vm.runInContext('aiChoice',ctx),'codex');assert($('ai-chooser-feedback').textContent.includes('기본 AI는 아직 바뀌지 않았습니다.'));
 ctx.chooserDismiss();assert(!dialog.open);assert.equal(calls.length,1,'outer cancel never reverses a completed token save');
 clearModelLists();
 settings=settingsFor('codex',{codex:sub('codex',{model_mode:'pinned',model:'server-model'}),'claude-code':sub('claude-code',{credential:true})},{model_lists:{codex:{models:[{id:'retry-model'}]}}});ctx.renderExecutionConnection(settings);ctx.openAiChooser(changeButton);ctx.chooserPanel('claude-code');calls.length=0;
 accountButton('토큰 제거').onclick();assert.equal(calls.length,0);accountButton('취소').onclick();assert.equal(calls.length,0);accountButton('토큰 제거').onclick();await accountButton('토큰 제거 확인').onclick({currentTarget:accountButton('토큰 제거 확인')});
 same(calls,[{path:'/api/subscription-engines/credential',body:{engine:'claude-code',token:''}}]);
 dialog.close();ctx.openAiChooser(changeButton);calls.length=0;
 const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};
 // Resolve a dismissed request after a fresh dialog has been opened.
 gate=deferred();const oldRequest=ctx.applyAiChoice($('ai-chooser-apply'));await ctx.applyAiChoice($('ai-chooser-apply'));assert.equal(calls.length,1);assert.equal($('ai-chooser-cancel').textContent,'닫기');
 ctx.chooserDismiss();assert(!dialog.open);ctx.openAiChooser(changeButton);await ctx.applyAiChoice($('ai-chooser-apply'));assert.equal(calls.length,1,'global pending guard survives dialog reopen');
 assert.equal($('ai-chooser-apply').disabled,true);const reopenedModel=model();assert(reopenedModel,'pending completion preserves a real model select');gate.resolve({judgment:{state:'queued'}});await oldRequest;gate=null;
 assert(dialog.open,'late success never closes the new dialog');assert($('ai-chooser-feedback').textContent.includes('판단 AI는 백그라운드에서 확인합니다.'),'reopened dialog settles pending notice with observed completion');assert.equal(model(),reopenedModel);assert.equal($('ai-chooser-apply').disabled,false);assert.equal(vm.runInContext('aiChoice',ctx),'codex');
 // Reject a dismissed request without replacing the newer model draft; settle the old pending notice.
 gate=deferred();const failingRequest=ctx.applyAiChoice($('ai-chooser-apply'));ctx.chooserDismiss();ctx.openAiChooser(changeButton);ctx.chooserFeedback('new dialog feedback');const newerModel=model();
 gate.reject(new Error('old request refusal'));await failingRequest;gate=null;
 assert(dialog.open);assert.equal(model(),newerModel);assert.equal($('ai-chooser-feedback').textContent,'old request refusal');assert.equal($('ai-chooser-apply').disabled,false);
 // An in-session rejection keeps the edited model and shows an actionable failure.
 model().value='retry-model';model().onchange();gate=deferred();const currentRequest=ctx.applyAiChoice($('ai-chooser-apply'));gate.reject(new Error('current request refusal'));await currentRequest;gate=null;
 assert(dialog.open);assert.equal(model().value,'retry-model');assert.equal($('ai-chooser-feedback').textContent,'current request refusal');assert.equal($('ai-chooser-apply').disabled,false);
 // External credential completion refreshes a clean account panel, while protecting local secret drafts.
 dialog.close();settings=settingsFor('codex');ctx.renderExecutionConnection(settings);ctx.openAiChooser(changeButton);calls.length=0;
 ctx.chooserPanel('openrouter');const cleanPanel=accounts()[0];assert(cleanPanel.querySelector('input[type="password"]'));
 settings.main_ai.routes.find(route=>route.id==='openrouter').key={saved:true,saved_at:1700000002,pending:false};
 ctx.renderExecutionConnection(settings);ctx.renderAiChooser();
 assert.notEqual(accounts()[0],cleanPanel,'changed credential presence refreshes a clean panel');
 assert.equal(accounts()[0].querySelector('input[type="password"]'),null,'a saved OpenRouter key no longer appears as missing');
 assert(accountButton('바꾸기')&&accountButton('지우기'),'completed account setup exposes management actions');
 accountButton('바꾸기').onclick();const replacement=accounts()[0].querySelector('input[type="password"]');replacement.value='synthetic-replacement-draft';replacement.focus();replacement.setSelectionRange(2,6);
 accountButton('바꾸기').onclick();assert.equal(accounts()[0].querySelector('input[type="password"]'),replacement,'repeat replace focuses the existing editor');assert.equal(replacement.value,'synthetic-replacement-draft');assert.equal(document.activeElement,replacement);assert.equal(replacement.selectionStart,2);assert.equal(replacement.selectionEnd,6);
 ctx.chooserPanel('');confirmDiscard();
 ctx.chooserPanel('openai');const dirtyPanel=accounts()[0],dirtyKey=dirtyPanel.querySelector('input[type="password"]');dirtyKey.value='synthetic-draft-to-retain';dirtyKey.focus();dirtyKey.setSelectionRange(1,4);
 settings.main_ai.routes.find(route=>route.id==='openai').key={saved:true,saved_at:1700000003,pending:false};
 ctx.renderExecutionConnection(settings);ctx.renderAiChooser();
 assert.equal(accounts()[0],dirtyPanel,'changed saved-key metadata never destroys unfinished credential entry');assert.equal(dirtyKey.value,'synthetic-draft-to-retain');assert.equal(document.activeElement,dirtyKey);assert.equal(dirtyKey.selectionStart,1);assert.equal(dirtyKey.selectionEnd,4);
 const failedCandidate=settings.main_ai.routes.find(route=>route.id==='claude-code');failedCandidate.check={state:'failed',failure:'auth',checked_at:1700000010};
 ctx.renderExecutionConnection(settings);ctx.renderAiChooser();
 const failedRow=descendants($('ai-chooser-list')).find(node=>node.className==='chooser-row'&&node.textContent.includes('Claude Code'));
 assert(failedRow.textContent.includes('로그인 또는 인증 실패'),'candidate failure explains the recorded reason, not only a generic failed marker');
 assert.equal(calls.length,0,'external state rendering never initiates an account save, check or activation');
 // A non-saving login check must not make an unrelated unsaved token disposable.
 dialog.close();settings=settingsFor('codex',{'claude-code':sub('claude-code',{credential:false,login:{state:'signed-out'}})});ctx.renderExecutionConnection(settings);ctx.openAiChooser(changeButton);ctx.chooserPanel('claude-code');calls.length=0;
 const pendingTokenForm=descendants(accounts()[0]).find(node=>node.className==='engine-token'),pendingToken=pendingTokenForm.querySelector('input[type="password"]');pendingToken.value='synthetic-token-while-checking';
 gate=deferred();const pendingLogin=accountButton('로그인 확인').onclick({currentTarget:accountButton('로그인 확인')});ctx.chooserDismiss();
 assert(dialog.open,'pending login check cannot silently discard an unsaved token');assert.equal($('ai-chooser-discard').hidden,false);assert.equal(calls.length,1);keepDiscard();assert.equal(pendingToken.value,'synthetic-token-while-checking');
 gate.resolve({state:'signed-out'});await pendingLogin;gate=null;
 assert(dialog.open);assert.equal(accounts()[0].querySelector('input[type="password"]'),pendingToken);assert.equal(pendingToken.value,'synthetic-token-while-checking');
 // Completing another explicit account action invalidates an earlier apply-discard callback.
 calls.length=0;await ctx.applyAiChoice($('ai-chooser-apply'));assert.equal($('ai-chooser-discard').hidden,false);assert.equal(calls.length,0);
 gate=deferred();const pendingSave=pendingTokenForm.onsubmit({preventDefault(){}});assert.equal($('ai-chooser-discard').hidden,true,'starting a save clears stale discard UI');
 settings.main_ai.routes.find(route=>route.id==='claude-code').credential=true;
 gate.resolve({engines:[{id:'claude-code',login:{state:'token-saved'}}]});await pendingSave;gate=null;
 assert.equal(accounts()[0].querySelector('input[type="password"]'),null);assert.equal(vm.runInContext('aiDiscardAction',ctx),null);assert.equal($('ai-chooser-discard').hidden,true);
 confirmDiscard();assert(dialog.open,'stale discard confirmation is harmless after completed save');
 same(calls,[{path:'/api/subscription-engines/credential',body:{engine:'claude-code',token:'synthetic-token-while-checking'}}],'stale apply callback cannot activate after token save');
})().catch(error=>{console.error(error);process.exit(1);});
ctx.renderTelegram({telegram:{enabled:true,paired:true,username:'fixture'},telegram_status:{message:'ok'}});
const telegramButton=buttonIn('telegram-current');ctx.renderTelegram({telegram:{enabled:true,paired:true,username:'fixture'},telegram_status:{message:'ok'}});
assert.equal(buttonIn('telegram-current'),telegramButton,'unchanged Telegram polling preserves its action node');
// Connection state matrix (#506), one service row per Google service (#535): every contract state, an unknown value and a long label.
const stateOf=row=>row.children.find(node=>typeof node!=='string'&&node.className.startsWith('settings-state'));
const rowActions=row=>{const box=row.children.find(node=>typeof node!=='string'&&node.className==='settings-row-actions');return box?descendants(box).filter(node=>node.tag==='a'):[];};
const detailsOf=row=>row.children.find(node=>typeof node!=='string'&&node.tag==='details');
const svc=(levels,routes=[],name='서비스')=>({service:'fixture',name,levels,ai_routes:routes});
const matrix=[
 [{connector_id:'google-gmail-read',label:'Gmail',state:'connected',required_scopes:['gmail.readonly'],connect_path:'/google-gmail'},'Google Gmail','연결됨','active',null,'다시 연결'],
 [{connector_id:'google-calendar',label:'google-calendar',state:'disconnected',required_scopes:['calendar.readonly'],connect_path:'/google-calendar'},'Google Calendar','연결 안 됨','neutral','연결','연결'],
 [{connector_id:'google-calendar-write',label:'Google Calendar 일정 만들기',state:'reauth_required',required_scopes:['calendar.events'],connect_path:'/google-calendar'},'Google Calendar 일정 만들기','다시 인증 필요','attention','다시 연결','다시 연결'],
 [{connector_id:'gmail-modify',label:'Gmail 메일 정리',state:'disconnected',required_scopes:['gmail.modify'],connect_path:'/gmail-modify'},'Gmail 메일 정리','연결 안 됨','neutral','연결','연결'],
 [{connector_id:'fixture-blocked',label:'Blocked',state:'blocked',required_scopes:[],connect_path:'/blocked'},'Blocked','차단됨','attention',null,null],
 [{connector_id:'fixture-unknown',label:'Unknown',state:'surprising',required_scopes:[],connect_path:'/unknown'},'Unknown','확인 필요','attention',null,null],
];
for(const [connector,name,label,kind,action,levelAction] of matrix){
 ctx.renderConnectors([svc([{...connector,level:'read'}])]);const row=$('connector-controls').children[0];
 assert.equal(descendants(row).find(node=>node.className==='settings-row-title').textContent,'서비스','the row is the service');
 assert.equal(stateOf(row).textContent,label,`${connector.connector_id} state label`);assert(stateOf(row).className.endsWith(kind),`${connector.connector_id} tone`);
 const links=rowActions(row);if(action){assert.equal(links.length,1,`${connector.connector_id} offers one action`);assert.equal(links[0].textContent,action);assert.equal(links[0].href,connector.connect_path);}else assert.equal(links.length,0,`${connector.connector_id} offers no row action it cannot complete or does not need`);
 const details=detailsOf(row);assert(details&&details.textContent.includes(`연결 ID: ${connector.connector_id}`),'connector ID only inside 세부 정보');
 assert.equal(descendants(details).find(node=>node.className==='google-level-title').textContent,name,`${connector.connector_id} keeps its grant name as a level`);
 const levelLink=descendants(details).find(node=>node.tag==='a');if(levelAction)assert.equal(levelLink?.textContent,levelAction,'the level keeps its own link');else assert.equal(levelLink,undefined);
 assert(!descendants(row).filter(node=>node!==details&&!descendants(details).includes(node)).some(node=>node._text&&node._text.includes(connector.connector_id)&&connector.connector_id!==name),'no raw connector ID outside 세부 정보');
}
// #535: Gmail's read, modify and filters grants are one row; the one action is the next permission, never a second "allow changes".
{const read={connector_id:'google-gmail-read',label:'Gmail',state:'connected',required_scopes:['gmail.readonly'],connect_path:'/google-gmail',level:'read',source:'own-client'},
  modify={connector_id:'gmail-modify',label:'Gmail 메일 정리',state:'disconnected',required_scopes:['gmail.modify'],connect_path:'/gmail-modify',level:'modify'},
  filters={connector_id:'gmail-filters',label:'Gmail 메일 필터',state:'disconnected',required_scopes:['gmail.settings.basic'],connect_path:'/gmail-filters',level:'filters'};
 ctx.renderConnectors([svc([read,modify,filters],[],'Gmail')]);const box=$('connector-controls');assert.equal(box.children.length,1,'one Gmail row');const row=box.children[0];
 same(rowActions(row).map(node=>[node.textContent,node.href]),[['정리 권한 추가','/gmail-modify']],'the next disconnected grant is the one action');
 assert(!box.textContent.includes('변경 권한 허용'),'no duplicated allow-changes action');
 assert(row.textContent.includes('Still 직접 연결 · 자체 Google client: 읽기'),'the Still-owned route names its method and what it can do');
 const details=detailsOf(row),levels=descendants(details).filter(node=>node.className==='google-level');assert.equal(levels.length,3,'each grant is a level under 세부 정보');
 same(levels.map(level=>descendants(level).find(node=>node.className.startsWith('settings-state')).textContent),['연결됨','연결 안 됨','연결 안 됨'],'each level has its own state');
 same(descendants(details).filter(node=>node.tag==='button'&&node.textContent==='연결 해제').map(node=>node.dataset.focusKey),['google-disconnect:google-gmail-read'],'disconnect stays per grant, only on a live one');
 ctx.renderConnectors([svc([read,{...modify,state:'connected'},filters],[],'Gmail')]);same(rowActions($('connector-controls').children[0]).map(node=>node.textContent),['필터 권한 추가']);
 assert($('connector-controls').children[0].textContent.includes('읽기 · 정리'));
 ctx.renderConnectors([svc([read,{...modify,state:'reauth_required'},filters],[],'Gmail')]);const attention=$('connector-controls').children[0];
 same(rowActions(attention).map(node=>[node.textContent,node.href]),[['다시 연결','/gmail-modify']],'a level that needs sign-in again comes first');assert.equal(stateOf(attention).textContent,'다시 인증 필요');
 ctx.renderConnectors([svc([read,{...modify,state:'connected'},{...filters,state:'connected'}],[],'Gmail')]);assert.equal(rowActions($('connector-controls').children[0]).length,0,'nothing to add once every grant is connected');
 // A grant the connected modify level includes (server-declared covered_by) is covered, not missing.
 ctx.renderConnectors([svc([{...read,state:'disconnected',covered_by:'gmail-modify'},{...modify,state:'connected'},filters],[],'Gmail')]);const covered=$('connector-controls').children[0];
 same(rowActions(covered).map(node=>[node.textContent,node.href]),[['필터 권한 추가','/gmail-filters']],'the next action is the level really missing');
 assert(covered.textContent.includes(': 읽기 · 정리'),'the capability list includes the covered level');
 const readLevel=descendants(detailsOf(covered)).filter(node=>node.className==='google-level')[0];
 assert.equal(descendants(readLevel).find(node=>node.className.startsWith('settings-state')).textContent,'정리에 포함됨');assert(readLevel.textContent.includes('Gmail 메일 정리 연결이 이 권한을 포함합니다'));
 ctx.renderConnectors([svc([{...read,state:'disconnected',covered_by:'gmail-modify'},modify,filters],[],'Gmail')]);
 same(rowActions($('connector-controls').children[0]).map(node=>node.textContent),['연결'],'coverage holds only while the covering level is connected');}
// #535: the AI-side route shows which AI and which connection, and "configured" is never shown as "used".
{const used={engine:'claude-code',engine_name:'Claude Code',kind:'ai-connection',identity:'Gmail',name:'Gmail',state:'used',configured:false,usable:true,unusable_reason:'',last_used_at:1700000000,last_outcome:'succeeded'},
  configured={engine:'codex',engine_name:'Codex',kind:'owner-mcp',identity:'gmail-mcp',name:'gmail-mcp',state:'configured',configured:true,usable:false,unusable_reason:'not_confirmed',last_used_at:null,last_outcome:null};
 ctx.renderConnectors([svc([],[configured],'Gmail')]);let row=$('connector-controls').children[0];
 assert.equal(stateOf(row).textContent,'AI 연결 · 쓰지 않음','a configured server not allowed for tasks is not called used or configured-in-use');assert(!row.textContent.includes('사용 확인됨'));
 assert(row.textContent.includes('AI 연결 · Codex의 gmail-mcp: 구성됨 · 작업에서 쓰지 않음'));assert(!row.dataset.hasOwnProperty('inactive'),'a known AI-side route keeps the service visible');
 assert(row.textContent.includes('실행과 로그인 여부는 확인하지 않았습니다'),'configured means named in the AI settings, nothing more');
 ctx.renderConnectors([svc([{connector_id:'google-gmail-read',label:'Gmail',state:'disconnected',required_scopes:[],connect_path:'/google-gmail',level:'read'}],[used,configured],'Gmail')]);row=$('connector-controls').children[0];
 assert.equal(stateOf(row).textContent,'AI 연결 · 사용 확인됨');assert(stateOf(row).className.endsWith('active'));
 assert(row.textContent.includes('AI 연결 · Claude Code의 Gmail: 사용 확인됨')&&row.textContent.includes('Still 직접 연결: 연결 안 됨'),'both routes are shown');
 same(rowActions(row).map(node=>node.textContent),['Still로 직접 연결'],'with an AI route in use, connecting reads as an additional Still connection');
 const details=detailsOf(row);assert(details.textContent.includes('Google에서 권한이 취소되는 것은 아닙니다'),'disconnecting there is not provider revocation');
 assert(details.textContent.includes('claude.ai 커넥터'),'the route kind is named');assert.equal(descendants(details).filter(node=>node.tag==='button').length,0,'Still offers no disconnect for an AI-side route');
 ctx.renderConnectors([svc([{connector_id:'google-gmail-read',label:'Gmail',state:'disconnected',required_scopes:[],connect_path:'/google-gmail',level:'read'}],[],'Gmail')]);assert(Object.hasOwn($('connector-controls').children[0].dataset,'inactive'),'nothing connected and no AI route: only in the add dialog');}
ctx.renderConnectors([]);assert($('connector-controls').textContent.includes('연결할 수 있는 Google 서비스가 없습니다'));
assert(app.includes("'ArrowLeft','ArrowRight'"),'settings tabs handle horizontal arrow keys');
console.log('settings DOM regressions passed');
"""


def test_settings_uses_goal_oriented_owner_language():
    assert "<h1>AI</h1>" in HTML
    assert ">AI</button>" in HTML
    # #390: 파일 · 저장 became 파일 · 권한 and 개인정보 · 진단 became 기억 · 개인정보.
    assert "파일 · 권한" in HTML and "파일 · 저장" not in HTML
    assert "기억 · 개인정보" in HTML and "개인정보 · 진단" not in HTML
    assert "외부 연결" in HTML
    assert "내 기록" not in HTML
    assert "AI가 찾아볼 폴더" in HTML
    assert "결과 저장 폴더" in HTML
    assert "<textarea id=\"root-paths\"" not in HTML
    assert "프로젝트는 대화와 결과" in HTML
    assert "현재 상태를 먼저 확인" not in HTML
    assert HTML.count('id="settings-nav"') == 1


def test_ai_chooser_switches_in_one_explicit_request():
    # #619 AC5: 확인하고 사용 probes and switches; keys are saved separately.
    assert "api('/api/main-ai/activate',body)" in APP
    assert "api('/api/main-ai/key'" in APP
    assert "/api/model/test" not in APP
    assert 'id="ai-chooser-apply" class="primary" type="button">확인하고 사용<' in HTML


def test_refresh_does_not_replace_active_editing_surfaces():
    assert "contextDraftDirty" in APP
    assert "if(!contextDraftDirty" in APP
    assert "telegramDraftOpen" in APP
    assert "if(!telegramDraftOpen)" in APP


def test_mobile_checkbox_is_not_full_width_input():
    assert ".check-row input{width:auto" in CSS
    assert "@media(max-width:620px)" in CSS


def test_owner_flow_has_two_destinations_and_optional_projects():
    # #781: activity and settings categories share one rail, without a duplicate settings entry.
    assert HTML.count('data-view="tasks"') == 1
    assert 'data-view="settings"' not in HTML
    assert HTML.count('data-view="') == 1
    assert HTML.index('id="settings-nav"') < HTML.index('<main')
    assert 'id="language-select"' in HTML and 'id="logout"' in HTML
    assert 'data-view="records"' not in HTML
    assert 'id="chat-form"' not in HTML
    # Projects stay reachable as optional grouping under 파일 · 권한.
    files = HTML[HTML.index('id="settings-files"'):HTML.index('id="settings-external"')]
    assert 'id="projects"' in files and 'id="workspace-form"' in files
    assert "setup-checklist" not in APP


def test_guidance_preserves_observed_progress_and_ai_state_boundaries():
    assert "어떻게 처리했는지" in APP
    assert "관찰된 실행 이벤트가 없습니다" in APP
    assert "결과 정보 없음" in APP
    assert "모델 정보 미제공" in APP
    assert "실제 실행은 작업에서 확인" in APP


def test_settings_uses_one_accessible_preferences_navigation():
    assert 'id="settings-nav" class="settings-nav" role="tablist"' in HTML
    for key, panel in (("ai", "settings-ai"), ("files", "settings-files"),
                       ("external", "settings-external"), ("privacy", "settings-privacy")):
        assert f'data-settings="{key}"' in HTML
        assert f'aria-controls="{panel}"' in HTML
        assert f'id="{panel}" class="settings-pane" role="tabpanel"' in HTML
    assert ".settings-layout{" in CSS
    assert "@media(max-width:620px)" in CSS


def test_setting_rows_translate_internal_connection_ids_and_keep_details_disclosed():
    assert "function settingsRow(" in APP
    assert "CONNECTOR_NAMES" in APP
    assert "CAPABILITY_NAMES" not in APP
    # #535: a service row's 세부 정보 holds each grant level with its raw lines.
    assert "details.append(element('summary',t('세부 정보')))" in APP
    assert "for(const line of view.lines)block.append(element('span',line,'settings-technical-line'))" in APP
    assert "element('strong',capability.id)" not in APP
    assert "(connector?.required_scopes||[]).join(', ')" in APP
    assert ".settings-row-action.destructive" in CSS


def test_exact_items_keep_each_owner_record_type_distinct():
    for label in ("t('메모')", "t('기억')", "t('저장된 결과')", "t('저장 전 기억 후보')"):
        assert label in APP
    # Deletion stays type-bound: a saved result never goes to a Memory endpoint.
    assert "const kind=item.kind==='artifact'?'results':'memories'" in APP
    # Temporary material keeps its own Settings list and delete confirmation.
    assert "api('/api/context-inbox/delete',{id:item.id})" in APP
    assert "function showRecords()" not in APP


def test_settings_renderers_preserve_polling_controls_and_truthful_route_state():
    node = shutil.which("node")
    if node is None:
        return
    subprocess.run(
        [node, "-e", DOM_CHECKS, str(ROOT / "app.js")],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )


FOLDER_CHECKS = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const app=fs.readFileSync(process.argv[1],'utf8'),ids=new Map();
class Element {
 constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.className='';this.hidden=false;this.value='';this._text='';this.listeners={};}
 set id(value){this._id=value;ids.set(value,this);} get id(){return this._id;}
 set textContent(value){this._text=String(value);this.children=[];} get textContent(){return this._text+this.children.map(node=>typeof node==='string'?node:node.textContent).join('');}
 append(...nodes){this.children.push(...nodes);} replaceChildren(...nodes){this._text='';this.children=[];this.append(...nodes);}
 setAttribute(key,value){this.attrs[key]=value;} addEventListener(type,fn){this.listeners[type]=fn;} focus(){focused=this;}
 querySelector(selector){return descendants(this).find(node=>selector[0]==='.'?node.className.split(' ').includes(selector.slice(1)):node.tag===selector.split('[')[0])||null;}
}
let focused=null;
function descendants(node){return node.children.flatMap(child=>typeof child==='string'?[]:[child,...descendants(child)]);}
for(const id of ['chrome-history-settings','chrome-history-profiles','chrome-history-feedback','root-list','roots-feedback','root-path-input','roots-form','file-workspace-list','file-workspace-form','workspace-reference-list','workspace-reference-input','workspace-reference-add','file-workspace-path','file-workspace-feedback','file-workspace-cancel','document-boundary','document-boundary-feedback'])new Element('div').id=id;
// #390 U6: the static folder picker buttons are bound once alongside the forms.
const pickerButtons=['read','reference','result'].map(kind=>{const button=new Element('button');button.dataset.folderPick=kind;button.dataset.folderInput={read:'root-path-input',reference:'workspace-reference-input',result:'file-workspace-path'}[kind];button.hidden=true;return button;});
const $=id=>ids.get(id),document={getElementById:$,createElement:tag=>new Element(tag),
 querySelectorAll:selector=>selector==='[data-folder-pick]'?pickerButtons:[],
 querySelector:selector=>pickerButtons.find(button=>selector==='[data-folder-pick="'+button.dataset.folderPick+'"]')||null};
const part=(start,end)=>app.slice(app.indexOf(start),app.indexOf(end));
const source=part('const LANGUAGES=','function normalizeEndpoint(')+part('function element(', 'function focusSettingsTarget(')+part('let savedRoots=', 'function renderTelegram(');
const calls=[];let refreshes=0,refuse=null,refuseReason=null,refusePath=null,refuseOnce=false,confirmAnswer=false,confirmed=[],revisions=0,gate=null,historyGranted=false;
const ctx={document,$,console,window:{confirm:text=>{confirmed.push(text);return confirmAnswer;}},invalidateRootsLoad:()=>revisions++,invalidateFileWorkspaceLoad:()=>revisions++,
 api:async(path,body)=>{calls.push({path,body});if(gate)await gate;if(refuse){const failure=new Error(refuse);if(refuseReason)failure.reason=refuseReason;if(refusePath)failure.path=refusePath;if(refuseOnce){refuse=null;refuseReason=null;refusePath=null;refuseOnce=false;}throw failure;}if(path==='/api/settings/chrome-history')return {profiles:[{profile_dir:'Default',display_name:'Personal',granted:historyGranted}]};if(path.endsWith('chrome-history/grant'))historyGranted=true;if(path.endsWith('chrome-history/revoke'))historyGranted=false;if(path==='/api/files/roots')return {roots:body.paths.map(path=>({path}))};if(path==='/api/file-workspace')return {references:body.references.map(path=>({path})),workspace:body.workspace};return {};},
 refresh:async()=>{refreshes++;},busy:async(button,fn)=>fn(),setError:(id,error)=>{$(id).textContent=error?.message||String(error||'');$(id).dataset.error='1';},setFeedback:(id,text)=>{$(id).textContent=text||'';delete $(id).dataset.error;}};
vm.createContext(ctx);vm.runInContext(source,ctx);vm.runInContext("setLanguage('ko')",ctx);
const same=(actual,expected,message)=>assert.equal(JSON.stringify(actual),JSON.stringify(expected),message);
const buttons=id=>descendants($(id)).filter(node=>node.tag==='button');
const press=async(id,label)=>{const button=buttons(id).find(node=>node.textContent===label);assert(button,`${label} in ${id}`);await button.onclick({currentTarget:button});};
(async()=>{
 await ctx.loadChromeHistory();
 assert($('chrome-history-profiles').textContent.includes('Personal (Default)'));
 await press('chrome-history-profiles','읽기 허용');
 assert(!historyGranted,'declining the Chrome grant sends no change');
 confirmAnswer=true;
 await press('chrome-history-profiles','읽기 허용');
 const historyGrant=calls.find(call=>call.path==='/api/settings/chrome-history/grant');
 same(historyGrant.body,{profile_dir:'Default',confirm:true},'the confirmed grant names one profile');
 await press('chrome-history-profiles','읽기 권한 취소');
 same(calls.find(call=>call.path==='/api/settings/chrome-history/revoke').body,
      {profile_dir:'Default',confirm:false},'revocation names the same profile');
 assert(!historyGranted);
 confirmAnswer=false;confirmed=[];calls.length=0;
 ctx.renderRootList([]);
 assert($('root-list').textContent.includes('아직 연결한 폴더가 없습니다'),'empty AI folder list is explicit');
 ctx.renderRootList(['/tmp/a/Research','/tmp/b/Notes']);
 assert($('root-list').textContent.includes('Research'),'folder name is the row title');
 assert($('root-list').textContent.includes('/tmp/a/Research'),'full path stays visible');
 assert.equal(descendants($('root-list')).filter(node=>node.className==='settings-state active'&&node.textContent==='연결됨').length,2,'state column shows connection state');
 assert($('root-list').textContent.includes('읽기 전용'),'role is in the description');
 const first=buttons('root-list')[0];ctx.renderRootList(['/tmp/a/Research','/tmp/b/Notes']);
 assert.equal(buttons('root-list')[0],first,'unchanged polling keeps row nodes');
 $('root-path-input').value='  /tmp/c/New  ';
 await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 same(calls.pop(),{path:'/api/files/roots',body:{paths:['/tmp/a/Research','/tmp/b/Notes','/tmp/c/New']}},'add posts the full resulting list');
 assert.equal($('root-path-input').value,'','accepted draft is cleared');
 refuse='전체 홈이나 시스템 루트 대신 작업용 하위 폴더를 선택하세요.';
 $('root-path-input').value='/Users/me';
 await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal($('roots-feedback').textContent,refuse,'refusal shown next to the input');
 assert.equal($('root-path-input').value,'/Users/me','refused draft is kept');
 assert.equal(focused,$('root-path-input'),'focus returns to the refused input');
 assert.equal($('roots-feedback').dataset.error,'1','an ordinary refusal is shown as an error');
 // #779: a phone on the tunnel may not add a folder; that is a next step on the Mac, in the owner's language.
 const catalog=JSON.parse(fs.readFileSync(require('node:path').join(process.argv[1],'..','..','messages.json'),'utf8'));
 const macOnlyMessage=catalog['service.continue_on_the_mac_adding_or'],macOnly=macOnlyMessage.ko;
 refuse=macOnly;refuseReason='owner_local_surface';vm.runInContext("setLanguage('en')",ctx);
 await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal($('roots-feedback').textContent,'Continue on the Mac: adding or changing a folder happens in Still opened on this Mac. You can still remove a connected folder here.','an off-Mac add is a translated next step');
 assert.equal($('roots-feedback').dataset.error,undefined,'an off-Mac add is not shown as an error');
 assert.equal($('root-path-input').value,'/Users/me','the draft is kept for the Mac');
 for(const [language,locale] of [['zh-CN','zh'],['ja','ja']]){vm.runInContext(`setLanguage('${language}')`,ctx);assert.equal(ctx.t(macOnly),macOnlyMessage[locale],`${language} translates the off-Mac refusal`);}
 vm.runInContext("setLanguage('ko')",ctx);refuseReason=null;
 // #820: a broad folder asks once with what it includes; declining saves nothing, confirming saves with that one folder named.
 const includes='/Users/me 폴더를 연결하면 AI가 그 아래의 모든 문서를 읽을 수 있어요.';
 refuse=includes;refuseReason='confirm_broad';refusePath='/Users/me';refuseOnce=true;confirmAnswer=false;
 let posted=calls.length;await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal(calls.length,posted+1,'declining sends nothing more');same(confirmed,[includes],'the owner is shown what the folder includes');
 assert.equal($('roots-feedback').textContent,'폴더를 연결하지 않았습니다.','a declined broad folder is a plain note');assert.equal($('roots-feedback').dataset.error,undefined);
 refuse=includes;refuseReason='confirm_broad';refusePath='/Users/me';refuseOnce=true;confirmAnswer=true;
 posted=calls.length;await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 same(calls.slice(posted).map(call=>call.body.confirm_broad||null),[null,['/Users/me']],'one confirmation, for exactly the folder asked about');
 ctx.renderRootList(['/tmp/a/Research','/tmp/b/Notes','/tmp/c/New']);
 refuse=null;const before=calls.length;
 await press('root-list','제거');
 assert.equal(calls.length,before,'remove asks before saving');
 assert.equal(focused?.textContent,'제거 확인','confirm button receives focus');
 assert($('root-list').textContent.includes('제거할까요?'));
 await press('root-list','취소');assert(!$('root-list').textContent.includes('제거할까요?'));
 await press('root-list','제거');await press('root-list','제거 확인');
 same(calls.pop().body,{paths:['/tmp/b/Notes','/tmp/c/New']},'remove drops exactly one folder');
 assert($('roots-feedback').textContent.includes('파일은 그대로'),'removal says files are untouched');
 const blockedReason='인증 정보나 시스템 설정이 있는 폴더는 연결할 수 없습니다';
 ctx.renderRootList([{path:'/tmp/blocked-a',blocked:blockedReason},{path:'/tmp/blocked-b',blocked:blockedReason},{path:'/tmp/ordinary'}]);
 await press('root-list','제거');await press('root-list','제거 확인');
 same(calls.pop().body,{paths:['/tmp/blocked-b','/tmp/ordinary']},'removing one blocked root keeps the other blocked root in the request');
 ctx.renderRootList(['/tmp/b/Notes','/tmp/c/New']);
 $('root-path-input').value='/tmp/b/Notes/';const count=calls.length;
 await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal(calls.length,count,'duplicate with trailing slash is not posted');
 let release;gate=new Promise(resolve=>release=resolve);
 await press('root-list','제거');const inflight=descendants($('root-list')).find(node=>node.textContent==='제거 확인');const pendingSave=inflight.onclick({currentTarget:inflight});
 $('root-path-input').value='/tmp/d/Other';await $('roots-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 const rootPosts=calls.filter(call=>call.path==='/api/files/roots');
 assert.equal(JSON.stringify(rootPosts[rootPosts.length-1].body),JSON.stringify({paths:['/tmp/c/New']}),'second save is refused while one is in flight');
 assert($('roots-feedback').textContent.includes('저장하는 중'),'blocked add explains why');
 gate=null;release();await pendingSave;
 assert.equal(calls.filter(call=>call.path==='/api/files/roots').length,rootPosts.length,'no stale second POST after the first lands');
 ctx.renderRootList(['/tmp/c/New']);await press('root-list','제거');ctx.renderRootList([]);ctx.renderRootList(['/tmp/c/New']);
 assert(!$('root-list').textContent.includes('제거할까요?'),'stale pending removal is cleared when the folder disappears');

 ctx.renderRootList([{path:'/tmp/ok'},{path:'/Users/me/.ssh',blocked:'인증 정보나 시스템 설정이 있는 폴더는 연결할 수 없습니다'}]);
 assert.equal(descendants($('root-list')).filter(node=>node.className==='settings-state attention'&&node.textContent==='사용 중지됨').length,1,'a stored folder the rules now forbid is disclosed, not hidden');
 assert($('root-list').textContent.includes('인증 정보나 시스템 설정'),'the block reason is shown');
 ctx.renderFileWorkspace({references:[{path:'/Users/me/.aws',blocked:'인증 정보나 시스템 설정이 있는 폴더는 연결할 수 없습니다'}],workspace:'/tmp/out',workspace_blocked:null});
 assert($('file-workspace-list').textContent.includes('사용 중지됨'));
 ctx.renderFileWorkspace({references:[],workspace:null});
 assert($('file-workspace-list').textContent.includes('설정하지 않음'));
 assert.equal($('file-workspace-form').hidden,true,'edit form closed by default');
 await press('file-workspace-list','설정');
 assert.equal($('file-workspace-form').hidden,false);assert.equal($('file-workspace-list').hidden,true);
 $('workspace-reference-input').value='/tmp/src/Meetings';ctx.addWorkspaceReference();
 ctx.renderFileWorkspace({references:[{path:'/tmp/other'}],workspace:'/tmp/other-out'});
 assert.equal($('file-workspace-form').hidden,false,'polling does not close an open edit');
 assert($('workspace-reference-list').textContent.includes('Meetings'),'polling keeps the draft references');
 assert($('workspace-reference-list').textContent.includes('저장 전'),'unsaved source is marked as not yet saved');
 $('file-workspace-path').value='';
 await $('file-workspace-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal($('file-workspace-feedback').textContent,'결과 저장 폴더를 입력하세요.');
 $('workspace-reference-input').value='/tmp/src/Typed';$('file-workspace-path').value='/tmp/out/Results';
 await $('file-workspace-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 same(calls.pop(),{path:'/api/file-workspace',body:{references:['/tmp/src/Meetings','/tmp/src/Typed'],workspace:'/tmp/out/Results'}},'paired save includes a typed but unadded source');
 assert.equal($('file-workspace-form').hidden,true);
 assert($('file-workspace-list').textContent.includes('결과 저장 · 새 파일'));
 assert($('file-workspace-list').textContent.includes('원본 · 읽기 전용'));
 await press('file-workspace-list','폴더 변경');
 refuse='참고 폴더와 관리 작업공간은 겹치지 않게 연결하세요.';$('file-workspace-path').value='/tmp/src/Meetings';
 await $('file-workspace-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal($('file-workspace-feedback').textContent,refuse);assert.equal($('file-workspace-form').hidden,false,'refused edit stays open');
 refuse=macOnly;refuseReason='owner_local_surface';
 await $('file-workspace-form').onsubmit({preventDefault(){},submitter:new Element('button')});
 assert.equal($('file-workspace-feedback').textContent,macOnly,'an off-Mac result-folder change says to continue on the Mac');
 assert.equal($('file-workspace-feedback').dataset.error,undefined,'an off-Mac change is not shown as an error');
 assert.equal($('file-workspace-form').hidden,false,'the refused edit stays open');
 refuseReason=null;
 refuse=null;$('file-workspace-cancel').onclick();assert.equal($('file-workspace-form').hidden,true);
 assert.equal(focused?.textContent,'폴더 변경','closing the editor returns focus to its opener');

 // #820: an external model reads the documents with no sharing approval; the row only says where they go.
 const sentBefore=calls.length;
 ctx.renderDocumentBoundary({external_model:true,requires_approval:false});
 assert($('document-boundary').textContent.includes('외부 AI로 보냄'));
 assert(!$('document-boundary').textContent.includes('승인'),'no approval is asked for or shown');
 assert.equal(calls.length,sentBefore,'rendering the row sends nothing');
 ctx.renderDocumentBoundary({external_model:false,requires_approval:false});assert($('document-boundary').textContent.includes('보내지 않음'));
 console.log('folder settings DOM checks passed');
})().catch(error=>{console.error(error);process.exit(1);});
"""


def test_folder_settings_render_rows_and_preserve_drafts():
    node = shutil.which("node")
    if node is None:
        return
    subprocess.run(
        [node, "-e", FOLDER_CHECKS, str(ROOT / "app.js")],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )


WORK_MODE_CHECKS = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const app=fs.readFileSync(process.argv[1],'utf8');
const source=app.slice(app.indexOf('function renderWorkMode('),app.indexOf("$('current-context-timezone-form').onsubmit"));
const nodes={'work-mode-enabled':{checked:false,disabled:false},'work-mode-feedback':{textContent:''}};
let release,served=null;const calls=[];
const ctx={$:id=>nodes[id],document:{activeElement:null},t:text=>text,refresh:async()=>{},
 api:async(path,body)=>{calls.push(body);await new Promise(resolve=>{release=resolve;});return served;},
 setFeedback:(id,text)=>{nodes[id].textContent=text;},setError:(id,error)=>{nodes[id].textContent=String(error);}};
vm.createContext(ctx);vm.runInContext(source,ctx);
(async()=>{
 const toggle=nodes['work-mode-enabled'];
 toggle.checked=true;ctx.document.activeElement=toggle;toggle.onchange({currentTarget:toggle});
 assert.equal(toggle.disabled,true,'no second change while the first request runs');
 assert.equal(calls.length,1);assert.equal(calls[0].enabled,true);
 // Another request (another tab) turned it off meanwhile: the page shows what the server holds.
 served={enabled:false};release();await new Promise(resolve=>setTimeout(resolve,0));
 assert.equal(toggle.disabled,false);
 assert.equal(toggle.checked,false,'the returned state, not the clicked one, even while focused');
 assert(nodes['work-mode-feedback'].textContent.includes('껐습니다'));
 // #208 review: a refresh always shows the server's state, focused or not, unless a change is in flight.
 ctx.document.activeElement=toggle;ctx.renderWorkMode({enabled:true});assert.equal(toggle.checked,true,'another tab switched it on');
 toggle.disabled=true;ctx.renderWorkMode({enabled:false});assert.equal(toggle.checked,true,'not while this page changes it');
 toggle.disabled=false;
 console.log('work mode switch checks passed');
})().catch(error=>{console.error(error);process.exit(1);});
"""


def test_the_work_mode_switch_is_serialized_and_shows_the_returned_state():
    """#208 review: one request at a time from the page, reconciled with the state the server returned."""
    node = shutil.which("node")
    if node is None:
        return
    subprocess.run([node, "-e", WORK_MODE_CHECKS, str(ROOT / "app.js")], check=True, capture_output=True, text=True,
                   timeout=20)


def test_report_times_controls_keep_edits_and_submit_ordered_owner_times():
    node = shutil.which('node')
    if not node:
        import pytest
        pytest.skip('node unavailable')
    checks = DOM_CHECKS.split('// #781:')[0] + r"""
const same=(a,b,m)=>assert.equal(JSON.stringify(a),JSON.stringify(b),m);
const pane=new Element('section');pane.id='settings-privacy';pane._root=true;
vm.runInContext(part('// #799: the existing owner-model controls','function renderCurrentContext('),ctx);
ctx.renderReportControls({dream:true,report_times:['09:00','18:00']});
assert.equal($('report-look-back').checked,true);
assert.equal($('report-times').value,'09:00, 18:00');
const input=$('report-times'),form=input.parentNode;
input.value='08:15, 20:45';input.oninput();
ctx.renderReportControls({dream:false,report_times:['09:00']});
assert.equal(input.value,'08:15, 20:45','polling preserves unsaved times');
assert.equal($('report-look-back').checked,false);
(async()=>{
 await form.onsubmit({preventDefault(){}});
 same(calls.at(-1),{path:'/api/owner-model/request',body:{operation:'set',report_times:['08:15','20:45']}},'only the owner-model setting is posted');
 ctx.renderReportControls({dream:true,report_times:['08:15','20:45']});
 assert.equal(input.value,'08:15, 20:45');
 failRoute=true;input.value='24:00';input.oninput();await form.onsubmit({preventDefault(){}});
 assert.equal(input.value,'24:00','failed validation preserves the draft');
 assert($('report-feedback').textContent.includes('refused'));
 failRoute=false;const toggle=$('report-look-back');toggle.checked=false;await toggle.onchange();
 same(calls.at(-1).body,{operation:'set',dream:false},'the adjacent look-back switch uses the existing control');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    subprocess.run([node, '-e', checks, str(ROOT / 'app.js')], check=True, capture_output=True, text=True, timeout=30)
