"""UI-QUALITY-01 (#558): presentation rules the local web must keep.

Static checks read the shipped files; behaviour checks execute the real
``app.js`` under Node with a minimal DOM stand-in, the same way
``tests/test_settings_ui.py`` does.  Nothing here contacts a server.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1] / "src" / "personal_agent" / "web"
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "style.css").read_text(encoding="utf-8")


def node_run(script):
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("Node is needed for JavaScript behaviour checks")
    return subprocess.run([node, "-e", script, str(ROOT / "app.js")], check=True,
                          capture_output=True, text=True, timeout=20).stdout


class TokensAndChrome(unittest.TestCase):
    def test_style_declares_the_token_set(self):
        for token in ("--ok:", "--attn:", "--danger:", "--run:", "--unknown:", "--accent:",
                      "--fs-1:", "--fs-6:", "--sp-1:", "--sp-7:", "--r-1:", "--r-2:", "--r-pill:"):
            self.assertIn(token, CSS)
        self.assertIn("prefers-reduced-motion", CSS)
        self.assertIn(":focus-visible", CSS)
        self.assertNotIn("transition:all", CSS.replace(" ", ""))
        self.assertNotIn("outline:none", CSS.replace(" ", ""))
        self.assertNotIn("user-scalable=no", HTML)
        self.assertNotIn("maximum-scale", HTML)

    def test_template_chrome_is_gone(self):
        self.assertNotIn("eyebrow", HTML)
        self.assertNotIn("eyebrow", APP)
        self.assertNotIn("count-chip", APP)
        for label in ("OWNER-LOCAL", ">WORK<", ">RECORDS<", ">SETTINGS<"):
            self.assertNotIn(label, HTML)
        self.assertNotIn("innerHTML", APP)
        self.assertNotIn("insertAdjacentHTML", APP)
        self.assertNotIn("toLocaleString()", APP)
        self.assertIn("Intl.RelativeTimeFormat", APP)
        self.assertIn("Intl.DateTimeFormat", APP)

    def test_there_is_no_generic_records_destination(self):
        # #562 superseded the searchable 내 기록 browser (#382 W3).
        for gone in ('data-view="records"', 'id="view-records"', 'id="record-search"', 'id="record-filter"',
                     'id="record-list"', ">내 기록<"):
            self.assertNotIn(gone, HTML)
        for gone in ("recordCountLabels", "function renderRecords(", "function loadRecords(", "showRecords"):
            self.assertNotIn(gone, APP)

    def test_status_and_destructive_grammar(self):
        self.assertIn("function badge(", APP)
        self.assertIn("function taskTone(", APP)
        self.assertIn(".destructive.confirm", CSS)
        self.assertIn("'삭제 확인'", APP)
        self.assertIn("telegramDisconnectPending", APP)
        self.assertIn('id="telegram-disconnect-cancel"', HTML)
        self.assertIn('class="switch"', HTML)
        self.assertIn("saveContextSources", APP)
        self.assertNotIn("수집 설정 저장", HTML)
        self.assertIn('id="context-policy"', HTML)
        self.assertIn("OFFLINE_MESSAGE", APP)
        self.assertNotIn("Failed to fetch", APP)
        self.assertIn('id="global-error" role="alert" class="error banner"', HTML)

    def test_internal_ids_stay_under_technical_details(self):
        self.assertIn("const TOOL_NAMES=", APP)
        self.assertIn("toolName(event.tool)", APP)
        self.assertIn("'기술 세부 정보'", APP)
        self.assertIn("fact('Work ID',task.id)", APP)
        self.assertNotIn("`요청 ID ${task.id}", APP)


class RenderingBehaviour(unittest.TestCase):
    def test_rich_text_is_safe_and_formatted(self):
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);ui.setLanguage('ko');
const text='# 제목\n\n**굵게** 와 `code` 그리고 [링크](https://example.invalid/a) [나쁜](javascript:alert(1)) <b>raw</b>\n\n- 항목 1\n- 항목 2\n\n1. 첫째\n2. 둘째\n\n```\nx<y\n```\nhttps://example.invalid/bare';
const blocks=ui.parseRichText(text);
assert.deepEqual(blocks.map(b=>b.type),['heading','paragraph','list','list','pre','paragraph']);
const inlines=blocks[1].lines[0];
assert.deepEqual(inlines.filter(i=>i.type==='link').map(i=>i.href),['https://example.invalid/a']);
assert(inlines.some(i=>i.type==='text'&&i.text.includes('[나쁜](javascript:alert(1))')),'non-http link stays literal text');
assert(inlines.some(i=>i.type==='text'&&i.text.includes('<b>raw</b>')),'html stays literal text');
assert.equal(inlines.find(i=>i.type==='strong').text,'굵게');
assert.equal(inlines.find(i=>i.type==='code').text,'code');
assert.equal(blocks[2].ordered,false);assert.equal(blocks[3].ordered,true);
assert.equal(blocks[4].text,'x<y');
assert.equal(blocks[5].lines[0][0].href,'https://example.invalid/bare');
assert.deepEqual(ui.parseRichText(''),[]);
assert.equal(ui.parseRichText('**미완성').length,1);
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_rich_text_renderer_uses_nodes_only(self):
        out = node_run(r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const app=fs.readFileSync(process.argv[1],'utf8');
class Element{constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.className='';this._text='';}
 set textContent(v){this._text=String(v);this.children=[];}get textContent(){return this._text+this.children.map(n=>typeof n==='string'?n:n.textContent).join('');}
 append(...n){this.children.push(...n);}setAttribute(k,v){this.attrs[k]=v;}}
const part=(a,b)=>app.slice(app.indexOf(a),app.indexOf(b));
const source=part('const LANGUAGES=','function normalizeEndpoint(')+part('function formatTimeParts(','const TOOL_NAMES=')+part('function element(','function focusSettingsTarget(');
const ctx={document:{createElement:tag=>new Element(tag)},console};vm.createContext(ctx);vm.runInContext(source,ctx);vm.runInContext("setLanguage('ko')",ctx);
const box=ctx.renderRichText('<script>alert(1)</script> [x](https://e.invalid/p) [y](javascript:x)');
const all=n=>n.children.flatMap(c=>typeof c==='string'?[c]:[c,...all(c)]);
const nodes=all(box);
assert(!nodes.some(n=>typeof n!=='string'&&n.tag==='script'),'no script element');
assert(nodes.some(n=>typeof n==='string'&&n.includes('<script>alert(1)</script>')),'script text stays text');
const links=nodes.filter(n=>typeof n!=='string'&&n.tag==='a');
assert.deepEqual(links.map(l=>[l.href,l.rel,l.target]),[['https://e.invalid/p','noopener noreferrer','_blank']]);
assert.equal(ctx.renderRichText('').textContent,'내용이 제공되지 않았습니다.');
const time=ctx.timeNode(Math.floor(Date.now()/1000)-120);
assert.equal(time.tag,'time');assert.equal(time.textContent,'2분 전');assert(time.title.length>0);assert(time.dateTime.endsWith('Z'));
assert.equal(ctx.timeNode(0).textContent,'시간 정보 없음');
assert.equal(ctx.badge('완료','ok').className,'badge ok');
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_time_and_tone_helpers(self):
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);ui.setLanguage('ko');
const now=Date.UTC(2026,8,24,12,0,0);
const at=seconds=>ui.formatTimeParts(now/1000-seconds,now).relative;
assert.equal(at(10),'방금');assert.equal(at(300),'5분 전');assert.equal(at(7200),'2시간 전');assert.equal(at(86400),'어제');assert.equal(at(86400*3),'3일 전');
assert.match(at(86400*30),/월 \d+일$/);
assert.match(ui.formatTimeParts(now/1000-86400*400,now).relative,/^\d{4}년/);
assert.deepEqual(ui.formatTimeParts(0,now),{relative:'시간 정보 없음',absolute:'',iso:''});
assert.equal(ui.taskTone({status_kind:'active'}),'run');
assert.equal(ui.taskTone({status:'failed',status_kind:'finished'}),'danger');
assert.equal(ui.taskTone({status:'partial',status_kind:'finished'}),'attention');
assert.equal(ui.taskTone({status:'cancelled',status_kind:'finished'}),'neutral');
assert.equal(ui.taskTone({status:'succeeded',status_kind:'finished',delivery:'unknown'}),'unknown');
assert.equal(ui.taskTone({status:'succeeded',status_kind:'finished'}),'ok');
assert.equal(ui.outcomeTone({status:'failed'},{kind:'attention'}),'danger');
assert.equal(ui.outcomeTone({status:'succeeded',waits:['x']},{kind:'attention'}),'attention');
assert.equal(ui.outcomeTone({status:'succeeded',status_kind:'finished'},{kind:''}),'ok');
assert.equal(ui.toolName('subscription_engine'),'구독 CLI 실행');assert.equal(ui.toolName('anything-else'),'도구 실행');
assert.equal(ui.eventTone('failed'),'danger');assert.equal(ui.eventStatusText('running'),'실행 중');
assert.match(ui.taskOutcome({waits:['첫째','둘째']}).text,/첫째\n둘째/);
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})


class ConversationTrace(unittest.TestCase):
    def test_tasks_view_is_a_chronological_turn_trace(self):
        tasks = HTML[HTML.index('id="view-tasks"'):HTML.index('id="view-item"')]
        self.assertIn('<ol id="task-list" class="trace"', tasks)
        self.assertNotIn('id="task-detail"', tasks)
        self.assertNotIn("master-detail", tasks)
        self.assertIn("(a.started_at||0)-(b.started_at||0)", APP)
        self.assertIn("'어떻게 처리했는지'", APP)
        self.assertIn("'기술 정보'", APP)

    def test_trace_is_derived_from_observed_state_only(self):
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);ui.setLanguage('ko');
const events=[{id:1,tool:'subscription_engine',status:'running',created:10,summary:'s'},{id:2,tool:'web_search',status:'succeeded',created:11,summary:'s'},{id:3,tool:'subscription_engine',status:'succeeded',created:12,summary:'s'}];
const done=ui.semanticTrace({status:'succeeded',status_kind:'finished',response:'answer',observed_at:13,events:[events[0],{...events[0],id:4,status:'succeeded',created:12}]});
assert.deepEqual(done.map(r=>r.text),['구독 CLI 실행 완료','답변'],'running->succeeded of one tool collapses to one line');
assert.deepEqual(done[0].eventIds,[1,4]);
const mixed=ui.semanticTrace({status:'succeeded',status_kind:'finished',observed_at:13,events});
assert.equal(mixed.length,4,'different tools are not merged');
const failed=ui.semanticTrace({status:'failed',status_kind:'finished',observed_at:5,events:[{id:9,tool:'subscription_engine',status:'running',created:1,summary:'a'},{id:10,tool:'subscription_engine',status:'failed',created:4,summary:'폴더 없음'}]});
assert.deepEqual(failed.map(r=>[r.text,r.tone]),[['구독 CLI 실행 실패','danger'],['실패','danger']]);
assert.equal(failed[0].note,'폴더 없음');
const running=ui.semanticTrace({status:'running',status_kind:'active',events:[events[0]]});
assert.deepEqual(running.map(r=>r.text),['구독 CLI 실행 시작'],'an active Work gets no invented closing line');
const unknown=ui.semanticTrace({status:'succeeded',status_kind:'finished',delivery:'unknown',observed_at:3,events:[]});
assert.deepEqual(unknown.map(r=>[r.text,r.tone]),[['전달 여부 알 수 없음','unknown']],'unknown delivery is not shown as an answer');
const partial=ui.semanticTrace({status:'partial',status_kind:'finished',observed_at:3,events:[]});
assert.deepEqual(partial.map(r=>r.tone),['attention']);
assert.equal(ui.relationText('retry'),'다시 시도한 요청');assert.equal(ui.relationText('correction'),'이전 요청을 정정');
assert.equal(ui.relationText('something-new'),'이전 요청과 연결됨');
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_relations_are_never_inferred_in_the_renderer(self):
        render = APP[APP.index("function renderTasks(){"):APP.index("function itemTitle(item){")]
        self.assertIn("if(task.relation){", render)
        self.assertIn("sameAsPrevious=!task.relation&&", render)
        self.assertIn("'직전 요청과 같은 내용'", render)
        self.assertNotIn("relation:{", render)


HANGUL = re.compile("[가-힣]")


def ui_source_keys():
    """Korean source strings the UI can show, collected from the shipped files."""
    body = APP[:APP.index("// I18N-CATALOG-START")] + APP[APP.index("// I18N-CATALOG-END"):]
    keys = set(m.group(1) for m in re.finditer(r"\bt\('((?:[^'\\]|\\.)*)'", body) if HANGUL.search(m.group(1)))
    for table in ("TOOL_NAMES", "RELATION_TEXT", "RELATION_LATER_TEXT", "DECISION_ROLE", "OFFLINE_MESSAGE", "providers", "providerNames",
                  "CONNECTOR_STATES", "CONNECTOR_NAMES", "CONNECTOR_PURPOSE", "CONNECTOR_LEVELS", "AI_ROUTE_STATES", "AI_ROUTE_KINDS",
                  "ENGINE_IDLE_STATE", "SETUP_GUIDES"):
        line = body[body.index("const " + table + "="):]
        line = line[:line.index("\n")]
        keys |= {v for v in re.findall(r"'([^']*)'", line) if HANGUL.search(v)}
    for text in re.findall(r">([^<>]*)<", HTML):
        if HANGUL.search(text.strip()):
            keys.add(text.strip())
    keys |= {v for v in re.findall(r'(?:placeholder|aria-label|title)="([^"]*)"', HTML) if HANGUL.search(v)}
    keys.discard("한국어")
    return sorted(keys)


class Languages(unittest.TestCase):
    def catalog(self):
        return json.loads(node_run("process.stdout.write(JSON.stringify(require(process.argv[1]).I18N))"))

    def test_every_ui_string_has_english_chinese_and_japanese(self):
        catalog = self.catalog()
        keys = ui_source_keys()
        self.assertGreater(len(keys), 400)
        for language in ("en", "zh-CN", "ja"):
            missing = [key for key in keys if not str(catalog[language].get(key, "")).strip() and key != "개"]
            self.assertEqual(missing, [], language)

    def test_translations_keep_placeholders_and_english_has_no_korean(self):
        catalog = self.catalog()
        for key in catalog["en"]:
            wanted = sorted(re.findall(r"\{(\w+)\}", key))
            for language in ("en", "zh-CN", "ja"):
                self.assertEqual(sorted(re.findall(r"\{(\w+)\}", catalog[language][key])), wanted, (language, key))
            if key != "한국어":
                self.assertIsNone(HANGUL.search(catalog["en"][key]), key)

    def test_english_is_the_default_and_the_owner_can_choose(self):
        self.assertEqual(HTML.count("data-language-select"), 2)
        self.assertIn("localStorage.setItem('agentos-language'", APP)
        self.assertIn("setLanguage(handedLanguage()||storedLanguage()||'en')", APP)
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);
assert.deepEqual(Object.keys(ui.LANGUAGES),['en','ko','zh-CN','ja']);
assert.equal(ui.statusText({status_kind:'active'}),'In progress');
assert.equal(ui.relationText('retry'),'Retry of');
assert.equal(ui.routeText({kind:'subscription',engine:'codex',status:'failed'}),'Codex subscription CLI · ran but failed');
assert.equal(ui.t('{count}개 일치',{count:3}),'3 matches');
assert.equal(ui.t('server text the catalog does not know'),'server text the catalog does not know','unknown text is shown as sent');
ui.setLanguage('ja');assert.equal(ui.statusText({status_kind:'active'}),'進行中');
ui.setLanguage('zh-CN');assert.equal(ui.statusText({status_kind:'active'}),'进行中');
ui.setLanguage('ko');assert.equal(ui.statusText({status_kind:'active'}),'진행 중');
assert.equal(ui.setLanguage('xx'),'en','an unknown choice falls back to English');
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})


class ReviewRegressions(unittest.TestCase):
    """Findings from the independent review of PR #563."""

    def test_ready_badge_reports_agent_state_without_conflating_ai_setup(self):
        self.assertIn("home.state==='ready'?['준비됨','neutral']:['상태 알 수 없음','unknown']", APP)

    def test_sharing_policy_allowed_only_for_the_model_it_was_approved_for(self):
        self.assertIn("contextPolicyApprovedFor===contextPolicyModelKey()", APP)
        self.assertIn("contextPolicyApprovedFor=contextPolicyModelKey()", APP)
        self.assertNotIn("contextPolicyApprovedThisSession", APP)

    def test_closing_line_never_claims_an_answer_that_was_not_given(self):
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);
assert.deepEqual(ui.semanticTrace({status:'succeeded',status_kind:'finished',observed_at:2,events:[]}).map(r=>r.text),['Done'],'no response means Done, not Answered');
assert.deepEqual(ui.semanticTrace({status:'succeeded',status_kind:'finished',response:'x',observed_at:2,events:[]}).map(r=>r.text),['Answered']);
assert.deepEqual(ui.semanticTrace({status:'awaiting_connection',status_kind:'attention',waits:['연결 대기'],observed_at:2,events:[]}),[],'a waiting Work gets no closing line');
assert.equal(ui.outcomeTone({status:'cancelled'},ui.taskOutcome({status:'cancelled'})),ui.taskTone({status:'cancelled',status_kind:'finished'}),'badge and body share one tone');
const blocks=ui.parseRichText('see https://example.invalid/x.');
assert.deepEqual(blocks[0].lines[0].map(p=>[p.type,p.text]),[['text','see '],['link','https://example.invalid/x'],['text','.']]);
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_japanese_removal_confirm_does_not_say_delete(self):
        catalog = json.loads(node_run("process.stdout.write(JSON.stringify(require(process.argv[1]).I18N))"))
        self.assertNotIn("削除", catalog["ja"]["제거 확인"])
        self.assertIn("外す", catalog["ja"]["제거 확인"])

    def test_open_disclosures_do_not_rebuild_the_trace(self):
        render = APP[APP.index("function renderTasks(){"):APP.index("function itemTitle(item){")]
        fingerprint = render[render.index("const fingerprint=JSON.stringify("):]
        fingerprint = fingerprint[:fingerprint.index(";")]
        self.assertNotIn("openTraces", fingerprint)
        self.assertNotIn("openTechnical", fingerprint)
        self.assertNotIn("openOriginals", fingerprint)
        disclosure = APP[APP.index("function traceDisclosure("):APP.index("function renderTasks(){")]
        self.assertIn("if(box.open===openSet.has(task.id))return;", disclosure)
        self.assertNotIn("taskRenderFingerprint=''", disclosure)


class TaskScopedContext(unittest.TestCase):
    """web/AGENTS.md: original request context is task-scoped and explicitly expanded."""

    def test_trace_defaults_to_the_redacted_title_and_expands_the_original_per_turn(self):
        render = APP[APP.index("function renderTasks(){"):APP.index("function itemTitle(item){")]
        self.assertIn("const summary=String(task.title||'').trim()", render)
        self.assertIn("user.append(element('p',summary||t('요청 내용 없음'),'turn-text'))", render)
        self.assertNotIn("task.request||task.title", render)
        self.assertNotIn("target.request", render)
        # the raw request is added to the DOM only inside the opened disclosure
        self.assertIn("if(box.open)box.append(element('p',original,'turn-text'))", render)
        self.assertIn("box.open=openOriginals.has(task.id)", render)


# #1713: the whole app runs in a vm with a small DOM stub; a direct-eval hook placed at the start of
# the browser block reaches its functions and state, so renderTasks and focusTurn run as shipped.
TRACE_RENDER_CHECK = r"""
const focused={el:null};
const fs=require('fs'),vm=require('vm');
const app=fs.readFileSync(process.argv[1],'utf8'),ids=new Map();
class El{constructor(tag){this.tagName=String(tag).toUpperCase();this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.style={};this.hidden=false;this._text='';this._cls=new Set();this.parentNode=null;this.focused=false;}
 set id(v){this._id=v;ids.set(v,this);} get id(){return this._id;}
 set className(v){this._cls=new Set(String(v).split(/\s+/).filter(Boolean));} get className(){return [...this._cls].join(' ');}
 get classList(){const n=this;return {add:(...c)=>c.forEach(x=>n._cls.add(x)),remove:(...c)=>c.forEach(x=>n._cls.delete(x)),toggle:(c,on)=>{const v=on===undefined?!n._cls.has(c):on;v?n._cls.add(c):n._cls.delete(c);return v;},contains:c=>n._cls.has(c)};}
 set textContent(v){this._text=String(v);this.children=[];} get textContent(){return this._text+this.children.map(c=>typeof c==='string'?c:c.textContent).join('');}
 append(...ns){for(const n of ns){if(n==null)continue;if(typeof n!=='string')n.parentNode=this;this.children.push(n);}} appendChild(n){this.append(n);return n;} prepend(...ns){this.children.unshift(...ns);}
 replaceChildren(...ns){this._text='';this.children=[];this.append(...ns);} remove(){if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(c=>c!==this);}
 setAttribute(k,v){this.attrs[k]=String(v);} getAttribute(k){return this.attrs[k]??null;} removeAttribute(k){delete this.attrs[k];} hasAttribute(k){return k in this.attrs;}
 addEventListener(){} removeEventListener(){} focus(){focused.el=this;} blur(){} scrollIntoView(){} getBoundingClientRect(){return {top:0,bottom:0,left:0,right:0,height:0,width:0};}
 get isConnected(){return true;} contains(){return false;} closest(){return null;} matches(){return false;}
 all(){return this.children.flatMap(c=>typeof c==='string'?[]:[c,...c.all()]);}
 querySelectorAll(sel){return this.all().filter(n=>match(n,sel));} querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
 insertAdjacentElement(){} before(){} after(){} cloneNode(){return new El(this.tag);}
}
function match(n,sel){sel=sel.trim().split(/\s+/).pop();const m=sel.match(/^([a-z]*)((?:\.[\w-]+)*)(?:\[data-([\w-]+)="([^"]*)"\])?$/i);if(!m)return false;const [,tag,cls,dk,dv]=m;if(tag&&n.tag!==tag)return false;for(const c of cls.split('.').filter(Boolean))if(!n._cls.has(c))return false;if(dk){const key=dk.replace(/-(\w)/g,(_,c)=>c.toUpperCase());if(n.dataset[key]!==dv)return false;}return true;}
const getById=id=>ids.get(id)||(()=>{const e=new El('div');e.id=id;return e;})();
const document={createTreeWalker:()=>({nextNode:()=>false}),getElementById:getById,createElement:t=>new El(t),createTextNode:t=>String(t),querySelectorAll:sel=>{const m=String(sel).match(/^#([\w-]+)\s+(.*)$/);return m?getById(m[1]).querySelectorAll(m[2]):[];},querySelector:sel=>document.querySelectorAll(sel)[0]||null,addEventListener(){},body:new El('body'),documentElement:new El('html'),get activeElement(){return focused.el;},visibilityState:'visible',hidden:false,title:''};
// A fixed local midday, so the render never depends on when the test runs.
const clock={now:(()=>{const d=new Date();d.setHours(12,0,0,0);return d.getTime();})()};
class FixedDate extends Date{constructor(...args){if(args.length)super(...args);else super(clock.now);}static now(){return clock.now;}}
const store={};const ctx={document,console,setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},requestAnimationFrame:()=>0,
 matchMedia:()=>({matches:false,addEventListener(){},addListener(){}}),navigator:{language:'ko',clipboard:null},location:{hash:'#tasks',pathname:'/',search:'',href:'http://x/'},history:{replaceState(){},pushState(){}},
 localStorage:{getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=String(v);},removeItem:k=>{delete store[k];}},sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
 fetch:async()=>({ok:true,status:200,json:async()=>({}),text:async()=>''}),scrollTo(){},scrollBy(){},addEventListener(){},removeEventListener(){},Intl,Date:FixedDate,URL,URLSearchParams,
 IntersectionObserver:undefined,MutationObserver:class{observe(){}disconnect(){}},ResizeObserver:class{observe(){}disconnect(){}},EventSource:class{close(){}},WebSocket:class{close(){}},CSS:{escape:s=>s},getComputedStyle:()=>({})};
ctx.NodeFilter={SHOW_TEXT:4};ctx.window=ctx;ctx.globalThis=ctx;vm.createContext(ctx);
vm.runInContext(app.replace("if(typeof document!=='undefined'){","if(typeof document!=='undefined'){globalThis.__eval=code=>eval(code);"),ctx);
const assert=require('node:assert/strict');
const run=code=>ctx.__eval(code);
run("setLanguage('ko');activeView='tasks';activeTaskTab='recent'");
const now=clock.now/1000,day=86400;
const task=(id,at,extra={})=>({id,title:'요청 '+id,request:'요청 '+id,status:'succeeded',status_kind:'finished',status_label:'완료',result_available:true,response:'답 '+id+'\n둘째 줄',events:[],started_at:at,observed_at:at+5,artifacts:[],retained:[],...extra});
ctx.__tasks=[task('y1',now-day-600),task('y2',now-day-300),task('t1',now-1200),task('t2',now-600)];
run("taskProgress={tasks:__tasks};taskRenderFingerprint='';renderTasks()");
const list=ctx.document.getElementById('task-list');
const pairs=()=>list.querySelectorAll('.turn-pair').map(n=>({id:n.dataset.workId,compact:n.classList.contains('compact')}));
assert.deepEqual(pairs(),[{id:'t2',compact:false},{id:'t1',compact:true}],'yesterday is folded; the older finished turn today is one line');
assert.ok(list.querySelector('.trace-day-count').textContent.includes('2'),'the folded day says how many');
run("focusTurn('y1')");
const target=list.querySelectorAll('.turn-pair').find(n=>n.dataset.workId==='y1');
assert.ok(target&&!target.classList.contains('compact'),'the jump reveals its day and opens the card');
assert.equal(focused.el,target.querySelector('.turn'),'the target turn receives focus');
assert.ok(list.querySelectorAll('.turn-pair').find(n=>n.dataset.workId==='y2').classList.contains('compact'),'only the target opens');
// A newer request arriving does not fold what the owner is reading in the previous newest turn.
run("expandedAnswers.add('t2')");
ctx.__tasks.push(task('t3',now-60));
run("taskProgress={tasks:__tasks};taskRenderFingerprint='';renderTasks()");
assert.equal(list.querySelectorAll('.turn-pair').find(n=>n.dataset.workId==='t2').classList.contains('compact'),false);
run("expandedAnswers.delete('t2');taskRenderFingerprint='';renderTasks()");
assert.equal(list.querySelectorAll('.turn-pair').find(n=>n.dataset.workId==='t2').classList.contains('compact'),true,'without it, the turn folds once a newer one arrives');
// Midnight passes while the owner reads the last turn of what was today: the day stays as it was.
run("expandedAnswers.add('t3')");clock.now+=day*1000;
run("taskRenderFingerprint='';renderTasks()");
const t3=list.querySelectorAll('.turn-pair').find(n=>n.dataset.workId==='t3');
assert.ok(t3&&!t3.classList.contains('compact'),'the day that was today is not folded at midnight');
console.log(JSON.stringify({ok:true}));
"""


class TraceNavigation(unittest.TestCase):
    """#572: long traces open at the latest exchange with a bounded, day-grouped window."""

    def test_window_keeps_the_latest_turns_newest_first_by_day(self):
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);ui.setLanguage('ko');
const now=Date.UTC(2026,8,25,12,0,0),day=86400;
const tasks=[];for(let i=0;i<45;i++)tasks.push({id:'t'+i,started_at:now/1000-(44-i)*3*3600});
const view=ui.traceWindow(tasks,20,new Set(),now);
assert.equal(view.hidden,25,'older turns are hidden, not dropped');
const shown=view.groups.flatMap(g=>g.tasks.map(x=>x.id));
assert.equal(shown.length,20);assert.equal(shown[0],'t44','#578: the latest turn is first');
assert.deepEqual(shown,tasks.slice(25).map(x=>x.id).reverse(),'newest first');
assert(view.groups.length>=2,'turns are split by day');
assert.equal(view.groups[0].label,'오늘','today comes first');
const yesterday=view.groups.find(g=>g.label==='어제');assert(yesterday,'yesterday is labelled');
assert(view.groups.indexOf(yesterday)>0,'past days come after today');
const collapsed=ui.traceWindow(tasks,20,new Set([yesterday.key,ui.dayKey(now/1000)]),now);
assert.equal(collapsed.groups.find(g=>g.key===yesterday.key).collapsed,true,'a past day can be collapsed');
assert.equal(collapsed.groups[0].collapsed,false,'today is never collapsed');
assert.equal(ui.traceWindow(tasks.slice(0,5),20,new Set(),now).hidden,0);
ui.setLanguage('en');assert.equal(ui.dayLabel(now/1000,now),'today');
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_finished_exchanges_fold_to_one_line_and_the_rest_stay_open(self):
        """#1713: only a finished exchange that needs nothing from the owner is a one-line card."""
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);ui.setLanguage('ko');
const ok={id:'a',status:'succeeded',status_kind:'finished',result_available:true,response:'**답** 입니다\n둘째 줄',events:[],started_at:1};
const newest={...ok,id:'n'},none=new Set(),later=new Map();
assert.equal(ui.compactTurn(ok,newest,later,none),true,'a finished plain answer folds');
assert.equal(ui.compactTurn(newest,newest,later,none),false,'the newest exchange stays open');
assert.equal(ui.compactTurn({...ok,status:'failed'},newest,later,none),false,'a failure stays open');
assert.equal(ui.compactTurn({...ok,status_kind:'active',status:'running'},newest,later,none),false,'running work stays open');
assert.equal(ui.compactTurn({...ok,settings_drafts:[{}]},newest,later,none),false,'a draft that needs the owner stays open');
assert.equal(ui.compactTurn({...ok,artifacts:[{path:'/x'}]},newest,later,none),false,'a result file stays open');
assert.equal(ui.compactTurn(ok,newest,new Map([['a',[{}]]]),none),false,'a turn a later one points to stays open');
assert.equal(ui.compactTurn(ok,newest,later,new Set(['a'])),false,'an exchange the owner opened stays open');
assert.equal(ui.compactPreview('**답** 입니다\n둘째'),'답 입니다','the card previews the first line, without markup');
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_earlier_days_start_folded_and_jumps_open_their_target(self):
        """#1713: rendered with a DOM stub: an earlier day starts folded, a jump reveals and focuses
        its target, and a turn the owner opened stays open when a newer request arrives."""
        out = node_run(TRACE_RENDER_CHECK)
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_render_puts_older_at_the_end_and_keeps_the_reading_position(self):
        render = APP[APP.index("function renderTasks(){"):APP.index("let traceObserver=null;")]
        self.assertIn("traceWindow(ordered,traceLimit,collapsedDays)", render)
        self.assertLess(render.index("'trace-top'"), render.index("group.tasks.forEach"), "the top sentinel precedes the turns")
        self.assertGreater(render.index("'trace-earlier'"), render.index("group.tasks.forEach"), "older turns load at the end")
        self.assertIn("if(anchor&&!traceNearTop)keepTraceAnchor(list,anchor);", render)
        self.assertIn("anchor=traceNearTop?null:traceAnchor(list)", render, "no layout read while at the top")
        self.assertIn("if(run!==traceAnchorRun||!same.isConnected)return;", APP, "stale settling frames stop")
        self.assertIn("if(grew&&!traceNearTop){traceUnseen+=arrived;", render)
        self.assertIn("window.scrollTo(0,0)", APP, "jump goes to the newest exchange at the top")
        self.assertIn('id="trace-jump-latest"', HTML)
        self.assertIn("IntersectionObserver", APP)
        self.assertIn("content-visibility:auto", CSS.replace(" ", ""))
        focus = APP[APP.index("function focusTurn("):APP.index("function turnHead(")]
        self.assertIn("traceLimit=Math.max(traceLimit,ordered.length-position)", focus, "a relation jump reveals an older turn")
        self.assertIn("grew=Boolean(previousNewest)&&newest.id!==previousNewest.id", render, "growth is detected by the newest turn, not the capped count")
        self.assertIn("previous=ordered[index-1]", render, "repeat detection uses the full chronological order")
        self.assertIn("user,agent", render, "inside one exchange the request still precedes the answer")
        self.assertNotIn(":last-of-type", APP)
        self.assertNotIn("trace-end", APP + CSS)


class EngineAuthUi(unittest.TestCase):
    """#571: login state, token entry and recovery are explicit and never echo the token."""

    def test_recovery_is_shown_only_for_auth_failures_and_switches_are_explicit(self):
        self.assertIn("if(task.failure_class==='auth')body.append(authRecovery(task))", APP)
        recovery = APP[APP.index("function authRecovery("):APP.index("function turnHead(")]
        self.assertIn("'/api/subscription-engines/login-status'", recovery)
        self.assertIn("'/api/ai-route',{route:'direct-api'}", recovery)
        self.assertIn("engine.login?.state!=='signed-in'", recovery, "only signed-in CLIs are offered")
        self.assertNotIn("setInterval", recovery)

    def test_usage_limit_recovery_offers_only_signed_in_alternates_and_never_replays(self):
        self.assertIn("if(task.failure_class==='usage-limit')body.append(usageLimitRecovery(task))", APP)
        recovery=APP[APP.index("function usageLimitRecovery("):APP.index("function turnHead(")]
        self.assertIn("current===engineId", recovery)
        self.assertIn("engine.installed&&engine.login?.state==='signed-in'", recovery)
        self.assertIn("'/api/subscription-engines/connect'", recovery)
        self.assertIn("recovery_work_id:task.id,expected_current:engineId", recovery)
        self.assertIn("AI 설정 열기", recovery)
        self.assertIn("실패한 요청은 자동으로 다시 실행하지 않았어요", recovery)
        self.assertNotIn("retry_from_control", recovery)

    def test_token_form_is_write_only(self):
        form = APP[APP.index("function claudeTokenForm("):APP.index("// #580: 대화 해석 (the DecisionEngine route)")]
        self.assertIn("input.type='password'", form)
        self.assertIn("input.autocomplete='off'", form)
        self.assertIn("input.value=''", form)
        self.assertNotIn("engine.credential)input.value", form)
        self.assertNotIn("token:engine", form)

    def test_token_save_reports_next_to_the_field(self):
        """#782: linked chooser feedback survives refresh; failed secret drafts remain editable."""
        from test_settings_ui import DOM_CHECKS

        # Reuse the same DOM and actual chooser source extraction as the settings
        # regressions, including node identity, focus and account-panel handling.
        harness = DOM_CHECKS.split("const calls=[];", 1)[0]
        out = node_run(harness + r"""
const calls=[];let refreshed=0,gate=null;
const engine={id:'claude-code',name:'Claude Code',kind:'subscription',installed:true,credential:false,
 login:{state:'signed-out'},model:'',destination:'Anthropic (Claude Code 구독 계정)'};
const settings={main_ai:{current:'claude-code',order:['claude-code'],routes:[engine]},
 subscription_engines:{selected:'claude-code'},decision_route:{mode:'off',active:{transport:'none'}}};
const ctx={document,$,console,telegramDraftOpen:false,
 api:async(path,body)=>{calls.push({path,body});return gate.promise;},
 refresh:async()=>{refreshed++;ctx.renderExecutionConnection(settings);},
 setFeedback:(id,text)=>{$(id).textContent=text||'';},setError:(id,error)=>{$(id).textContent=error.message;}};
vm.createContext(ctx);vm.runInContext(source,ctx);vm.runInContext("setLanguage('ko')",ctx);
const dialog=new Element('dialog');dialog.id='ai-chooser';dialog._root=true;
dialog.append($('ai-chooser-list'),$('ai-chooser-consequence'),$('ai-chooser-feedback'),$('ai-chooser-apply'),$('ai-chooser-cancel'),$('ai-chooser-discard'));
$('ai-chooser-discard').append($('ai-discard-keep'),$('ai-discard-confirm'));
dialog.showModal=()=>{dialog.open=true;};dialog.close=()=>{dialog.open=false;dialog.onclose?.();};
ctx.renderExecutionConnection(settings);ctx.openAiChooser($('active-ai').querySelector('button'));ctx.chooserPanel('claude-code');
const form=$('ai-chooser-list').querySelector('.engine-token'),input=form.querySelector('input[type="password"]');
const feedback=$('ai-chooser-feedback'),save=form.querySelector('button');
assert.equal(input.attrs['aria-describedby'],'ai-chooser-feedback','the password field is linked to the visible chooser status');
const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};
(async()=>{
 await form.onsubmit({preventDefault(){}});
 assert.match(feedback.textContent,/붙여 넣은 뒤/);assert.equal(calls.length,0);assert.equal(document.activeElement,input);
 const synthetic='tok-fixture-never-rendered';input.value=synthetic;gate=deferred();
 const failed=form.onsubmit({preventDefault(){}});
 assert.equal(save.disabled,true);assert.equal(input.disabled,true,'pending submission disables duplicate editing');
 gate.reject(new Error('경로를 찾을 수 없습니다.'));await failed;
 assert.match(feedback.textContent,/경로를 찾을 수 없습니다/);assert(feedback.classList.contains('error'));
 assert.equal(input.value,synthetic,'failed credential remains available for correction');
 assert.equal($('ai-chooser-list').querySelector('input[type="password"]'),input,'failure preserves the draft node');
 assert.equal(input.disabled,false);assert.equal(refreshed,0);
 assert.equal(document.activeElement,feedback,'the linked error receives focus');
 assert.deepEqual(JSON.parse(JSON.stringify(calls)),[{path:'/api/subscription-engines/credential',body:{engine:'claude-code',token:synthetic}}]);
 gate=deferred();const saved=form.onsubmit({preventDefault(){}});
 engine.credential=true;engine.login={state:'token-saved'};
 gate.resolve({engines:[{id:'claude-code',login:{state:'token-saved'}}]});await saved;
 assert.equal(refreshed,1);assert.equal(input.value,'','accepted secret is cleared');
 assert.equal(vm.runInContext('aiNotice',ctx),null,'the real overview renderer consumes the global notice');
 assert.match(feedback.textContent,/Claude Code 토큰을 저장했습니다/);
 assert.match(feedback.textContent,/기본 AI는 아직 바뀌지 않았습니다/);
 assert.match(feedback.textContent,/토큰 저장됨, 다음 요청에서 확인/);
 assert(!feedback.classList.contains('error'));assert(!feedback.textContent.includes(synthetic));
 assert.equal($('ai-chooser-list').querySelector('input[type="password"]'),null,'saved presence replaces entry without exposing its value');
 assert.equal(calls.length,2);assert(calls.every(call=>call.path==='/api/subscription-engines/credential'),'token saves never activate an AI');
 const notice=feedback.textContent;ctx.renderAiChooser();assert.equal(feedback.textContent,notice,'a normal render retains completion feedback');
 console.log(JSON.stringify({ok:true}));
})().catch(error=>{console.error(error);process.exit(1);});
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})


if __name__ == "__main__":
    unittest.main()


class DiagnosticsActivity(unittest.TestCase):
    """#1718: repeated tool events read as one row with a count."""

    def test_consecutive_identical_events_merge_and_order_is_kept(self):
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);
const e=(tool,status,created)=>({tool,status,created});
const groups=ui.groupToolEvents([e('a','succeeded',5),e('a','succeeded',4),e('a','failed',3),e('b','succeeded',2),e('a','succeeded',1)]);
assert.deepEqual(groups.map(g=>[g.tool,g.status,g.events.length]),[['a','succeeded',2],['a','failed',1],['b','succeeded',1],['a','succeeded',1]],'only consecutive same tool and status merge');
assert.equal(groups[0].events[0].created,5,'the newest event leads its row');
assert.deepEqual(ui.groupToolEvents([]),[]);
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})

    def test_opened_times_survive_a_polling_rebuild(self):
        # #1718 review: a newer event joining a group, or another group changing, keeps its key.
        out = node_run(r"""
const assert=require('node:assert/strict');const ui=require(process.argv[1]);
const e=(tool,status,created)=>({tool,status,created});
const key=events=>ui.groupToolEvents(events).map(ui.toolGroupKey);
const before=key([e('a','succeeded',4),e('a','succeeded',3),e('b','failed',2),e('b','failed',1)]);
const joined=key([e('a','succeeded',5),e('a','succeeded',4),e('a','succeeded',3),e('b','failed',2),e('b','failed',1)]);
const other=key([e('c','running',6),e('a','succeeded',4),e('a','succeeded',3),e('b','failed',2),e('b','failed',1)]);
assert.deepEqual(joined,before,'a newer event of the same group keeps its key');
assert.deepEqual(other.slice(1),before,'a new group does not change the others');
assert.notEqual(before[0],before[1]);
console.log(JSON.stringify({ok:true}));
""")
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), {"ok": True})
        render = APP[APP.index("function renderDiagnostics"):]
        render = render[:render.index("\n\n")]
        self.assertIn("details.record-times[open]", render)
        self.assertIn("times.open=opened.has(times.dataset.group)", render)
