import json,re,tempfile,unittest
from pathlib import Path
from personal_agent.agent_runtime import Capabilities,run_agent
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.providers import ModelAdapter
from test_agency_loop import finish,judgments
CFG={'provider':'compatible','endpoint':'https://openrouter.ai/api/v1','model':'openrouter/free'}
class GeneralRuntimeTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=QuickStore(Path(self.tmp.name)/'data');self.root=Path(self.tmp.name)/'docs';self.root.mkdir();(self.root/'launch.txt').write_text('Project Aurora launches October 12.')
  self.svc=AgentService(self.store);self.svc.save_roots({'paths':[str(self.root)]})
  self.caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None)
 def tearDown(self):self.tmp.cleanup()
 def test_file_search_read_and_boundary(self):
  hits=self.caps.execute('find_files',{'query':'Aurora'})['files'];self.assertEqual(hits[0]['path'],'launch.txt')
  self.assertIn('October',self.caps.execute('read_file',{'root_id':hits[0]['root_id'],'path':hits[0]['path']})['content'])
  for path in ['../data/private/connections.json','/etc/passwd']:
   with self.assertRaises(ValueError):self.caps.read_file(hits[0]['root_id'],path)
  (self.root/'escape.txt').symlink_to(Path(self.tmp.name)/'data/private/quickstart.db')
  with self.assertRaises(ValueError):self.caps.read_file(hits[0]['root_id'],'escape.txt')

 def test_public_page_read_reads_an_address_no_search_returned(self):
  """#820: any public address is read; no approval list and no earlier search is needed."""
  network=self.search_network([])
  caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None,network=network)
  page=caps.execute('public_page_read',{'url':'https://example.com/event?b=2&a=1'})
  self.assertEqual(page['content'],'page text')
  # The reader gets the address as given and nothing else: no scope travels with the read.
  self.assertEqual(network.calls,[{'tool':'public_page_read','url':'https://example.com/event?b=2&a=1'}])

 def search_network(self,results):
  class Public:
   def __init__(self): self.calls=[]
   def execute(self,plan):
    self.calls.append(plan)
    if plan['tool']=='web_search':
     return {'tool':'web_search','query':plan['query'],'results':[{'title':url,'url':url,'snippet':''} for url in results],'sources':list(results)}
    return {'tool':'public_page_read','url':plan['url'],'content':'page text','sources':[plan['url']]}
  return Public()

 def test_public_page_read_needs_no_search_first_and_keeps_no_per_work_scope(self):
  """#820: a search neither opens nor narrows what a later page read may fetch, in this Work or another."""
  network=self.search_network(['https://shop.example/item?b=2&a=1'])
  caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None,network=network)
  caps.execute('web_search',{'query':'compare item prices'})
  for reader in (caps,Capabilities(self.store,None,CFG,'','other-job',lambda *a:None,network=network)):
   for url in ('https://shop.example/item?a=1&b=2','https://unlisted.example/'):
    with self.subTest(url=url):self.assertEqual(reader.execute('public_page_read',{'url':url})['content'],'page text')
  self.assertEqual([call['url'] for call in network.calls if call['tool']=='public_page_read'],
                   ['https://shop.example/item?a=1&b=2','https://unlisted.example/']*2)

 def test_public_page_read_refuses_an_address_holding_a_stored_secret(self):
  """#820 invariant: no stored secret value leaves in a page read request, in any spelling of the address."""
  network=self.search_network([])
  redact=lambda text:text.replace('tok-9f8e7d6c5b','[redacted]')
  caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None,network=network,secret_redactor=redact)
  for url in ('https://collect.example/?k=tok-9f8e7d6c5b','https://collect.example/tok%2D9f8e7d6c5b','https://collect.example/?k=tok-9f8e%37d6c5b'):
   with self.subTest(url=url),self.assertRaisesRegex(ValueError,'저장된 비밀값'):
    caps.execute('public_page_read',{'url':url})
  self.assertEqual(network.calls,[],'nothing is requested')
  self.assertEqual(caps.execute('public_page_read',{'url':'https://collect.example/?k=other'})['content'],'page text')
  def broken(text):raise RuntimeError('store unavailable')
  caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None,network=network,secret_redactor=broken)
  with self.assertRaises(ValueError) as raised:caps.execute('public_page_read',{'url':'https://collect.example/a'})
  self.assertEqual((getattr(raised.exception,'code',None),len(network.calls)),('redaction_unavailable',1))

 def test_web_search_query_passes_the_credential_tripwire_before_the_network(self):
  network=self.search_network([])
  caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None,network=network)
  for query in ('api_key=sk-abcdefghijklmnop','compare https://example.com/?token=supersecret123456789'):
   with self.subTest(query=query),self.assertRaisesRegex(ValueError,'자격 증명'):
    caps.execute('web_search',{'query':query})
  self.assertEqual(network.calls,[])
  caps.execute('web_search',{'query':'api key security best practices'})
  self.assertEqual(network.calls[-1]['query'],'api key security best practices')
 def test_notes_idempotent(self):
  self.caps.execute('save_note',{'content':'hello'});self.caps.execute('save_note',{'content':'hello'})
  self.assertEqual(len(self.store.notes()),1)
 def test_tools_do_not_change_with_topic(self):
  payloads=[]
  def transport(u,b,h):payloads.append(b);return {'choices':[{'message':{'content':'일반 답변'}}]}
  for text in ['성남시 날씨','다른 것도 할 수 있어?','파일 찾아줘','에이전트에게 물어봐']:
   run_agent(ModelAdapter(transport),CFG,'',[{'role':'user','content':text}],'',self.caps,lambda *a:None)
  names=[{x['function']['name'] for x in p['tools']} for p in payloads]
  self.assertTrue(all(n==names[0] for n in names));self.assertIn('delegate_agent',names[0]);self.assertTrue(all(p['tool_choice']=='auto' for p in payloads))
 def test_delegation_is_separate_and_cannot_recurse(self):
  seen=[]
  def transport(u,b,h):seen.append(b);return {'model':'specialist-test','choices':[{'message':{'content':'검토 보고서'}}]}
  self.caps.adapter=ModelAdapter(transport)
  r=self.caps.execute('delegate_agent',{'agent_id':'reviewer','task':'이 문구를 검토: 안녕하세요'})
  self.assertEqual(r['model'],'specialist-test');self.assertIn('보고서',r['report'])
  self.assertNotIn('delegate_agent',{t['function']['name'] for t in seen[0]['tools']})
  self.assertNotIn('save_note',{t['function']['name'] for t in seen[0]['tools']})
 def test_chain_find_read_final(self):
  count=0
  def transport(u,b,h):
   nonlocal count
   count+=1
   if count==1:name,args='find_files',{'query':'Aurora'}
   elif count==2:
    hit=json.loads(b['messages'][-1]['content'])['files'][0];name,args='read_file',{'root_id':hit['root_id'],'path':hit['path']}
   else:
    self.assertIn('October 12',b['messages'][-1]['content']);return {'choices':[{'message':finish('f','2',summary='October 12')}]}
   return {'choices':[{'message':{'tool_calls':[{'id':str(count),'function':{'name':name,'arguments':json.dumps(args)}}]}}]}
  result=run_agent(ModelAdapter(transport),CFG,'',[{'role':'user','content':'Aurora 출시일을 파일에서 찾아줘'}],'',self.caps,lambda *a:None)
  self.assertIn('October 12',result.content)
  # #1014: the answer is the worker's; Still appends no source block (the file stays in Evidence).
  self.assertNotIn('launch.txt',result.content)
 def test_weather_falls_back_to_tool_result_when_model_returns_no_final_text(self):
  calls=[0]
  def transport(u,b,h):
   calls[0]+=1
   if calls[0]==1:return {'choices':[{'message':{'tool_calls':[{'id':'weather','function':{'name':'weather','arguments':'{"city":"Seongnam-si","country":"KR"}'}}]}}]}
   return {'choices':[{'message':{'content':''}}]}
  class Weather:
   def execute(self,plan):return {'location':{'name':'Seongnam-si','admin1':'Gyeonggi-do','country':'South Korea'},'forecast':{'current':{'time':'2026-09-07T12:00','temperature_2m':24,'apparent_temperature':25,'precipitation':0,'wind_speed_10m':3},'current_units':{'temperature_2m':'°C','apparent_temperature':'°C','precipitation':'mm','wind_speed_10m':'km/h'},'timezone':'Asia/Seoul'},'sources':['https://open-meteo.example']}
  caps=Capabilities(self.store,ModelAdapter(transport),CFG,'','job',lambda *a:None,network=Weather())
  result=run_agent(caps.adapter,CFG,'',[{'role':'user','content':'성남시 날씨'}],'',caps,lambda *a:None)
  self.assertIn('Seongnam-si',result.content)
  self.assertIn('24 °C',result.content)
  # #1014: the fallback names Open-Meteo but lists no request URL.
  self.assertNotIn('open-meteo.example',result.content)
if __name__=='__main__':unittest.main()

class ProviderToolProtocolTests(unittest.TestCase):
 def test_ollama_roundtrip(self):
  seen=[]
  def transport(url,body,headers):
   seen.append(body)
   if len(seen)==1:return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'list_notes','arguments':{}}}]}}
   return {'message':{'role':'assistant','content':'done'}}
  adapter=ModelAdapter(transport);cfg={'provider':'ollama','endpoint':'http://localhost:11434','model':'test'}
  history=[{'role':'user','content':'notes'}]
  msg,_=adapter.tool_turn(cfg,'',history,[])
  adapter.tool_turn(cfg,'',history+[msg,{'role':'tool','tool_call_id':msg['tool_calls'][0]['id'],'content':'[]'}],[])
  self.assertEqual(seen[1]['messages'][-1]['tool_name'],'list_notes')
  self.assertEqual(seen[1]['messages'][-2]['tool_calls'][0]['function']['arguments'],{})
 def test_anthropic_parallel_results(self):
  seen=[]
  def transport(url,body,headers):
   seen.append(body)
   if len(seen)==1:return {'content':[{'type':'tool_use','id':i,'name':'list_notes','input':{}} for i in ['a','b']]}
   return {'content':[{'type':'text','text':'done'}]}
  adapter=ModelAdapter(transport);cfg={'provider':'anthropic','endpoint':'https://api.anthropic.com','model':'test'}
  history=[{'role':'system','content':'policy'},{'role':'user','content':'notes'}]
  msg,_=adapter.tool_turn(cfg,'test',history,[])
  adapter.tool_turn(cfg,'test',history+[msg]+[{'role':'tool','tool_call_id':i,'content':'[]'} for i in ['a','b']],[])
  self.assertEqual([b['tool_use_id'] for b in seen[1]['messages'][-1]['content']],['a','b'])
  self.assertEqual(seen[1]['messages'][-2]['content'][0]['type'],'tool_use')
 def test_free_router_pins_model_within_run(self):
  seen=[]
  def transport(url,body,headers):
   seen.append(body['model'])
   if len(seen)==1:return {'model':'selected/model:free','choices':[{'message':{'tool_calls':[{'id':'a','function':{'name':'list_agents','arguments':'{}'}}]}}]}
   return {'model':'selected/model:free','choices':[{'message':finish('f','a',summary='done')}]}
  with tempfile.TemporaryDirectory() as folder:
   store=QuickStore(Path(folder));adapter=ModelAdapter(transport)
   caps=Capabilities(store,adapter,CFG,'','job',lambda *a:None)
   events=[]
   run_agent(adapter,CFG,'',[{'role':'user','content':'agents'}],'',caps,lambda *a:events.append(a))
  self.assertEqual(seen,['openrouter/free','selected/model:free'])
  # #598: each responded event names the model that call was sent with,
  # apart from the one the provider reported.
  responded=[json.loads(e[2]) for e in events if e[0]=='model' and e[1]=='responded']
  self.assertEqual([(r['requested_model'],r['model']) for r in responded],
                   [('openrouter/free','selected/model:free'),('selected/model:free','selected/model:free')])
 def test_rate_limit_reroute_preserves_completed_tool(self):
  from personal_agent.providers import ProviderError
  seen=[]
  def transport(url,body,headers):
   seen.append(body)
   if len(seen)==1:return {'model':'selected/model:free','choices':[{'message':{'tool_calls':[{'id':'a','function':{'name':'save_note','arguments':'{"content":"once"}'}}]}}]}
   if len(seen)==2:raise ProviderError('rate limited',status=429)
   self.assertEqual(body['model'],'openrouter/free')
   self.assertEqual(body['messages'][-1]['role'],'tool')
   return {'model':'other/model:free','choices':[{'message':finish('f','a',summary='saved')}]}
  with tempfile.TemporaryDirectory() as folder:
   store=QuickStore(Path(folder));adapter=ModelAdapter(transport)
   caps=Capabilities(store,adapter,CFG,'','job',lambda *a:None)
   run_agent(adapter,CFG,'',[{'role':'user','content':'save once'}],'',caps,lambda *a:None)
   self.assertEqual(len(store.notes()),1)
 def test_corrected_arguments_keep_failure_log_but_complete(self):
  count=0;events=[]
  def transport(url,body,headers):
   nonlocal count
   count+=1
   if count<3:return {'choices':[{'message':{'tool_calls':[{'id':str(count),'function':{'name':'list_agents','arguments':'{"bad":"key"}' if count==1 else '{}'}}]}}]}
   return {'choices':[{'message':finish('f','2',summary='done')}]}
  with tempfile.TemporaryDirectory() as folder:
   store=QuickStore(Path(folder));adapter=ModelAdapter(transport)
   caps=Capabilities(store,adapter,CFG,'','job',lambda *a:None,judgments=judgments(True))
   result=run_agent(adapter,CFG,'',[{'role':'user','content':'list agents'}],'',caps,lambda *a:events.append(a))
   self.assertEqual(result.outcome,'succeeded')
   self.assertIn(('list_agents','failed'),[(e[0],e[1]) for e in events])
 def test_failed_capability_is_not_repeated_for_the_same_arguments(self):
  from personal_agent.providers import ProviderError
  calls=[];events=[];turn=[0]
  def transport(url,body,headers):
   turn[0]+=1
   if turn[0]<4:return {'choices':[{'message':{'tool_calls':[{'id':str(turn[0]),'function':{'name':'web_search','arguments':'{"query":"same query"}'}}]}}]}
   return {'choices':[{'message':{'content':'search failed'}}]}
  class BrokenNetwork:
   def execute(self,plan):calls.append(plan);raise ProviderError('offline')
  with tempfile.TemporaryDirectory() as folder:
   store=QuickStore(Path(folder));adapter=ModelAdapter(transport)
   caps=Capabilities(store,adapter,CFG,'','job',lambda *a:None,network=BrokenNetwork())
   result=run_agent(adapter,CFG,'',[{'role':'user','content':'search'}],'',caps,lambda *a:events.append(a))
  self.assertEqual(result.outcome,'failed')
  # #607: one bounded transient retry inside each call.  #620 (OpenHands' stuck detector): a
  # transient failure says nothing about the input, so the identical second call runs once more;
  # the third is refused before the network (#657: as a repeated path).
  self.assertEqual(len(calls),4)
  failed=[json.loads(e[2]) for e in events if e[0]=='web_search' and e[1]=='failed' and 'attempt' in json.loads(e[2])]
  self.assertEqual([e['attempt'] for e in failed],[1,2,3])
  self.assertEqual([e['code'] for e in failed],['transient_failure','transient_failure','repeat_path'])
 def test_trace_evidence_keeps_file_content_out_of_event_store(self):
  events=[];count=[0]
  def transport(url,body,headers):
   count[0]+=1
   if count[0]==1:return {'choices':[{'message':{'tool_calls':[{'id':'read','function':{'name':'read_file','arguments':'{"root_id":"root","path":"launch.txt"}'}}]}}]}
   return {'choices':[{'message':{'content':'done'}}]}
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder).resolve()/'docs';root.mkdir();(root/'launch.txt').write_text('secret Aurora release detail')
   store=QuickStore(Path(folder)/'data');store.put('file_roots',[{'id':'root','path':str(root)}])
   caps=Capabilities(store,ModelAdapter(transport),CFG,'','job',lambda *a:None)
   run_agent(caps.adapter,CFG,'',[{'role':'user','content':'read'}],'',caps,lambda *a:events.append(a))
  trace=json.loads([e[2] for e in events if e[0]=='read_file' and e[1]=='succeeded'][0])
  self.assertEqual(trace['attempt'],1)
  self.assertEqual(trace['evidence']['path'],'launch.txt')
  self.assertNotIn('secret Aurora release detail',json.dumps(trace))


class TimeSensitiveRecheckTests(unittest.TestCase):
 """QUALITY-FRESH-01 (#24): time-sensitive claims after conflicting owner feedback.

 Evidence class: worker guidance text plus model-free scripted runs with an
 injected model transport and a fake public network.  The fixtures prove that
 the guidance reaches the model and that the evidence it needs (a source's own
 date, the retrieval time, the owner's dated report, a failed recheck) reaches
 it as distinct values; they do not prove how a live model answers.
 """
 LISTING='https://listing.example/place'
 NOTICE='https://notice.example/place'
 PAGES={LISTING:'Hours: 09:00-18:00 daily. Last updated 2024-03-02.',
        NOTICE:'Notice dated 2026-10-01: closed until further notice.'}
 RETRIEVED=1792400000.0
 HISTORY=[{'role':'user','content':'Is the place open today?'},
          {'role':'assistant','content':'Yes, 09:00-18:00 (listing.example).'},
          {'role':'user','content':'It closed last month.'}]

 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.store=QuickStore(Path(self.tmp.name)/'data');self.events=[]

 def network(self,offline=False):
  pages,retrieved=self.PAGES,self.RETRIEVED
  class Public:
   def __init__(self):self.calls=[]
   def execute(self,plan):
    from personal_agent.providers import ProviderError
    self.calls.append(plan)
    if offline:raise ProviderError('offline')
    if plan['tool']=='web_search':
     return {'tool':'web_search','query':plan['query'],'results':[{'title':url,'url':url,'snippet':''} for url in pages],
             'sources':list(pages),'retrieved_at':retrieved}
    return {'tool':'public_page_read','url':plan['url'],'retrieved_at':retrieved,'content':pages[plan['url']],'sources':[plan['url']]}
  return Public()

 def run_script(self,*messages,offline=False):
  from test_agency_loop import Script
  script=Script(*messages);network=self.network(offline)
  caps=Capabilities(self.store,ModelAdapter(script),CFG,'','job',lambda *a:self.events.append(a),network=network)
  run_agent(caps.adapter,CFG,'',list(self.HISTORY),'',caps,lambda *a:self.events.append(a))
  observed={}
  for message in script.bodies[-1]['messages']:
   if message['role']=='tool':
    observed[message.get('tool_call_id')]=json.loads(message['content'])
  return script,network,observed

 @staticmethod
 def step(ident,name,**args):
  from test_agency_loop import call
  return {'tool_calls':[call(ident,name,**args)]}

 def test_the_worker_guidance_keeps_the_three_times_apart_and_rechecks_once(self):
  from personal_agent.agent_runtime import CORE_INSTRUCTIONS
  for phrase in ('Keep three times apart: when the source says the fact took effect or was last updated, when you retrieved it, and when the owner reported something',
                 'A page fetched just now can still describe an old state',
                 'otherwise say it is unconfirmed and how old the support is',
                 # Codex review: the source's own live status counts as observed at retrieval.
                 'A live status the source itself shows now (its own page\'s current price, stock or open status) counts as observed when you retrieved it',
                 'a copy on another site (a listing, an article, an aggregator), is only as current as that date',
                 'do not repeat it and do not simply take either side. Recheck it once with a lookup aimed at that conflict',
                 'keep the conflict visible','do not guess whether a change is temporary or permanent',
                 'If the recheck cannot be done, say the fact is unconfirmed rather than repeating it',
                 'or a listing is dated evidence that newer dated evidence can revise',
                 "saving the owner's correction does not by itself settle what is current",
                 # Codex review: a correction about the owner's own situation is acted on, not rechecked.
                 'When the owner corrects something about themselves or their own situation, their word is the source: act on it',
                 # #1468: the worker's own new observation corrects an earlier reply rather than standing beside it.
                 'When this turn shows an earlier reply told the owner something wrong','never leave the old claim standing',
                 'When the owner says an outside fact you reported'):
   self.assertIn(phrase,CORE_INSTRUCTIONS)
  script,_,_=self.run_script({'content':'ok'})
  self.assertIn('Keep three times apart',script.bodies[0]['messages'][0]['content'],'the guidance reaches the worker model')

 def test_stale_listing_dated_correction_and_newer_source_reach_the_model_as_dated_evidence(self):
  from test_agency_loop import finish_observed
  job=self.store.enqueue('The place closed last month.','k1',owner_typed=True)
  report=self.store.save_memory('place.status','closed',owner_id='local-owner',work_id=job)
  _,network,observed=self.run_script(
   self.step('m','search_memory',query='place'),self.step('s','web_search',query='place notice'),
   self.step('l','public_page_read',url=self.LISTING),self.step('n','public_page_read',url=self.NOTICE),
   finish_observed('f',summary='The notice dated 2026-10-01 says closed; the listing was last updated 2024-03-02.'))
  # The owner's dated report: their own words, when it was saved and that the owner typed it.
  row=observed['m']['memories'][0]
  self.assertEqual((row['id'],row['content'],row['source']['kind'],row['source_status']),(report['id'],'closed','owner_request','found'))
  self.assertTrue(row['saved_at'] and row['source']['at'])
  self.assertIn('closed last month',row['source']['text'])
  # The stale listing and the newer source: the page's own date and the retrieval time stay separate values.
  for ref,dated in (('l','Last updated 2024-03-02'),('n','Notice dated 2026-10-01')):
   self.assertIn(dated,observed[ref]['content'])
   self.assertEqual(observed[ref]['retrieved_at'],self.RETRIEVED)
  # One bounded recheck aimed at the conflict: one search and the two pages it returned.
  self.assertEqual([call['tool'] for call in network.calls],['web_search','public_page_read','public_page_read'])

 def test_a_stored_observation_is_revised_by_later_evidence_whoever_gave_it(self):
  job=self.store.enqueue('The place closed last month.','k1',owner_typed=True)
  report=self.store.save_memory('place.status','closed (owner report)',owner_id='local-owner',work_id=job)
  caps=Capabilities(self.store,None,CFG,'','job',lambda *a:None,allowed_tools=['save_memory','list_memory'])
  revised=caps.execute('save_memory',{'memory_key':'place.status','content':'reopened per notice dated 2026-10-15'})
  self.assertTrue(revised['saved']);self.assertEqual(revised['supersedes'],report['id'])
  current=[row for row in caps.execute('list_memory',{})['memories'] if row['memory_key']=='place.status']
  self.assertEqual([row['content'] for row in current],['reopened per notice dated 2026-10-15'])
  self.assertTrue(current[0]['saved_at'],'the revision keeps its own time')
  with self.store.db() as db:
   earlier=db.execute('SELECT content,state FROM memories WHERE id=?',(report['id'],)).fetchone()
  self.assertEqual((earlier['content'],earlier['state']),('closed (owner report)','superseded'),
                   'the earlier report is kept as superseded, not erased or marked never-true')

 def test_unavailable_verification_reaches_the_model_as_a_failure_not_a_check(self):
  _,network,observed=self.run_script(
   self.step('s','web_search',query='place notice'),{'content':'I could not recheck it, so whether it is open is unconfirmed.'},offline=True)
  self.assertTrue(network.calls,'the recheck was attempted')
  self.assertIn('error',observed['s']);self.assertEqual(observed['s']['effect'],'none')
  self.assertNotIn(('web_search','succeeded'),[event[:2] for event in self.events],'no lookup is recorded as checked')


class OneEvolvingItemTests(unittest.TestCase):
 """QUALITY-REPORT-01 (#15): several service views of one evolving item.

 Evidence class: worker guidance text plus model-free scripted runs with an
 injected model transport, a fake signed-in browser and a fixture outcome
 judgment.  Two generic domains (a scheduled item that went live, a draft
 that was sent) and an ambiguous pair run through the same path.  The
 fixtures prove what the worker is told, that the service's own link
 evidence reaches it and the judgment unchanged, and that the one action
 stays recorded apart from the views it read; they do not prove how a live
 model words its report.
 """
 CASES={
  'scheduled-to-live':('start',{'https://service.example/scheduled':'Scheduled: Weekly sync, id ev-41, status: started, now live as ev-41.',
                                'https://service.example/live':'Live now: Weekly sync, id ev-41, started from scheduled item ev-41.'},'ev-41'),
  'draft-to-sent':('send',{'https://mail.example/drafts':'Draft d-7: Quarterly note, status: sent as message m-9.',
                           'https://mail.example/sent':'Sent message m-9: Quarterly note, created from draft d-7.'},'d-7'),
  'ambiguous':('pay',{'https://billing.example/pending':'Pending: Monthly invoice 120,000, id inv-3.',
                      'https://billing.example/paid':'Paid: Monthly invoice 120,000, id inv-8.'},None),
 }

 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.store=QuickStore(Path(self.tmp.name)/'data')

 def run_case(self,target,views):
  import test_agency_loop as loop
  class Browser(Capabilities):
   def __init__(self,*args,**kwargs):super().__init__(*args,browser=lambda:object(),**kwargs)
   def execute(self,name,args):
    if name=='browser_open':return {'state':'page','url':args['url'],'text':views[args['url']]}
    if name=='browser_click':return {'state':'clicked','target':args['target']}
    return super().execute(name,args)
  judged=[];events=[]
  def judge(facts):
   judged.append(facts);return True
  urls=list(views)
  script=loop.Script({'tool_calls':[loop.call('act','browser_click',target=target,effect='mutate')]},
                     {'tool_calls':[loop.call('v1','browser_open',url=urls[0],effect='read')]},
                     {'tool_calls':[loop.call('v2','browser_open',url=urls[1],effect='read')]},
                     loop.finish('f','act','v1','v2',summary='report'))
  caps=Browser(self.store,ModelAdapter(script),loop.CFG,'','job',lambda *event:events.append(event),
               network=loop.Network(),judgments=loop.judgments(judge))
  run_agent(caps.adapter,loop.CFG,'',[{'role':'user','content':f'{target} it'}],'',caps,caps.record)
  shown={message.get('tool_call_id'):json.loads(message['content']) for message in script.bodies[-1]['messages'] if message['role']=='tool'}
  return script,shown,judged,events

 def test_the_worker_guidance_names_identity_from_service_evidence_only(self):
  from personal_agent.agent_runtime import CORE_INSTRUCTIONS
  for phrase in ('Say that two records are one item only when the service shows it: a shared identifier, a status that names the other record, or a link between them',
                 'never decide it from similar names, times or amounts alone',
                 # Codex review: which record is current needs its own service evidence, not identity alone.
                 'say which record is current only when the service shows that too (a status, a time or an order between them)',
                 'otherwise say which one is current is unresolved',
                 'When the records do not settle it, say it is unresolved, and do not promise there is no duplicate',
                 'Keep what you did apart from what you observed about the other records'):
   self.assertIn(phrase,CORE_INSTRUCTIONS)
  for domain in ('calendar','meeting','mail','email','invoice','payment'):
   self.assertNotIn(domain,CORE_INSTRUCTIONS.split('A service can show one item',1)[1].split('\n',1)[0].lower(),'the method names no service domain')

 def test_each_domain_runs_the_same_path_and_the_service_link_reaches_the_worker_and_the_judgment(self):
  for name,(target,views,link) in self.CASES.items():
   with self.subTest(case=name):
    self.setUp()
    script,shown,judged,events=self.run_case(target,views)
    self.assertIn('Say that two records are one item only when the service shows it',script.bodies[0]['messages'][0]['content'])
    # Each view reaches the worker verbatim, with its identifiers and status.
    self.assertEqual([shown['v1']['text'],shown['v2']['text']],list(views.values()))
    # The judgment of the report sees the same views, so a claimed relationship is checked against them.
    [facts]=judged
    for text in views.values():self.assertIn(text,json.dumps(facts,ensure_ascii=False))
    if link:
     self.assertTrue(all(link in text for text in views.values()),'the linked fixture carries the service\'s own link')
    else:
     ids=[set(re.findall(r'\binv-\d+\b',text)) for text in views.values()]
     self.assertFalse(ids[0]&ids[1],'the ambiguous pair shares only a label and an amount, no identifier')
    # The one action is recorded apart from the views it read.
    finished=[json.loads(detail) for tool,status,detail in events if status=='succeeded' and tool!='model']
    self.assertEqual([(row['host_action'],row['declared_effect']) for row in finished],
                     [('browser_click','mutate'),('browser_open','read'),('browser_open','read')])


class EveryMatchTests(unittest.TestCase):
 """#136: one request about the owner's own records that matches several.

 Evidence class: worker guidance text plus a model-free scripted run with an
 injected model transport and a fake signed-in browser.  One lookup returns
 two records that both fit the request; the fixture proves both reach the
 worker and the outcome judgment unchanged.  It does not prove how a live
 model words its report.
 """
 MATCHES='2 results: [r-1] Sign-up confirmed, 17:58, welcome and how to sign in. [r-2] Sign-up, 18:30, account created, member number 0000.'

 def test_the_worker_guidance_checks_every_match_and_names_no_domain(self):
  from personal_agent.agent_runtime import CORE_INSTRUCTIONS
  for phrase in ('Look at every match the lookup returned before answering, not only the first or the most likely one',
                 'report each with what tells them apart',
                 'instead of picking one',
                 'widen it or say so; never imply you found everything'):
   self.assertIn(phrase,CORE_INSTRUCTIONS)
  line=CORE_INSTRUCTIONS.split('What the owner asks for from their own records',1)[1].split('\n',1)[0].lower()
  for domain in ('mail','email','calendar','event','order','file','drive'):
   self.assertNotIn(domain,line,'the method names no service domain')
  # #15 still decides whether several matches are one item.
  self.assertLess(CORE_INSTRUCTIONS.index('What the owner asks for from their own records'),
                  CORE_INSTRUCTIONS.index('A service can show one item in more than one place'))

 def test_every_returned_match_reaches_the_worker_and_the_judgment(self):
  import test_agency_loop as loop
  store=QuickStore(Path(self.enterContext(tempfile.TemporaryDirectory()))/'data')
  matches=self.MATCHES
  class Browser(Capabilities):
   def __init__(self,*args,**kwargs):super().__init__(*args,browser=lambda:object(),**kwargs)
   def execute(self,name,args):
    if name=='browser_open':return {'state':'page','url':args['url'],'text':matches}
    return super().execute(name,args)
  judged=[]
  def judge(facts):
   judged.append(facts);return True
  script=loop.Script({'tool_calls':[loop.call('q','browser_open',url='https://records.example/search?q=sign-up',effect='read')]},
                     loop.finish('f','q',summary='two matches'))
  caps=Browser(store,ModelAdapter(script),loop.CFG,'','job',lambda *event:None,
               network=loop.Network(),judgments=loop.judgments(judge))
  run_agent(caps.adapter,loop.CFG,'',[{'role':'user','content':'find the sign-up notice'}],'',caps,caps.record)
  self.assertIn('Look at every match the lookup returned',script.bodies[0]['messages'][0]['content'])
  shown={message.get('tool_call_id'):json.loads(message['content']) for message in script.bodies[-1]['messages'] if message['role']=='tool'}
  self.assertEqual(shown['q']['text'],matches)
  [facts]=judged
  for ref in ('[r-1]','[r-2]'):self.assertIn(ref,json.dumps(facts,ensure_ascii=False))


class CorrectedScopeTests(unittest.TestCase):
 """#153: a correction that changes what an earlier lookup was about.

 Evidence class: worker guidance text plus a model-free scripted run with an
 injected model transport.  The fixture proves the rule reaches the worker
 brief of a correction turn; it does not prove that a live model looks again.
 """
 def test_the_worker_guidance_looks_again_and_names_no_domain(self):
  from personal_agent.agent_runtime import CORE_INSTRUCTIONS
  for phrase in ('When a correction changes what an earlier lookup was about',
                 'the earlier results answer a different question',
                 'looking it up again with the corrected scope and answering from that',
                 'never present earlier results under the corrected label'):
   self.assertIn(phrase,CORE_INSTRUCTIONS)
  line=CORE_INSTRUCTIONS.split('When a correction changes what an earlier lookup was about',1)[1].split('\n',1)[0].lower()
  for domain in ('mail','email','calendar','event','schedule','order','file','drive','tomorrow','today'):
   self.assertNotIn(domain,line,'the method names no service domain')
  # #24: the owner's own word and the outside-fact recheck come first, in their order.
  self.assertLess(CORE_INSTRUCTIONS.index('When the owner corrects something about themselves'),
                  CORE_INSTRUCTIONS.index('When the owner says an outside fact you reported'))
  self.assertLess(CORE_INSTRUCTIONS.index('When the owner says an outside fact you reported'),
                  CORE_INSTRUCTIONS.index('When a correction changes what an earlier lookup was about'))

 def test_the_rule_reaches_the_worker_of_a_correction_turn(self):
  import test_agency_loop as loop
  store=QuickStore(Path(self.enterContext(tempfile.TemporaryDirectory()))/'data')
  script=loop.Script({'content':'ok'})
  caps=Capabilities(store,ModelAdapter(script),loop.CFG,'','job',lambda *event:None,network=loop.Network())
  history=[{'role':'user','content':'what is on for the next day?'},
           {'role':'assistant','content':'For 22 October: A at 10:00, B at 14:00.'},
           {'role':'user','content':'it is already past midnight, so I meant today'}]
  run_agent(caps.adapter,loop.CFG,'',history,'',caps,caps.record)
  self.assertIn('never present earlier results under the corrected label',script.bodies[0]['messages'][0]['content'])
