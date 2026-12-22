"""#471: real Work lifecycle, ledger and effect guards; scripted workers, no live models."""
import json
import time
import unittest
from unittest import mock

import test_agency_loop as loop
from personal_agent import owner_mcp, trust_record
from personal_agent.agent_runtime import WorkLedger, WORK_LEDGER_KEY, WORK_STOP_KEY
from personal_agent.messages import msg
from personal_agent.refusal_resolutions import problem, resolution_message
from personal_agent.work_execution import WorkRun
from personal_agent.conversation_surface import notice_binding, notice_text


class _BudgetCase(unittest.TestCase):
    """The stopped-Work helpers, with no tests of their own (#2141: an importer reran them)."""

    def service(self, script=None):
        service,store=loop.OwnerEntryPointTests.service(self,script or loop.Script(),loop.Network())
        original=service.work_budget
        def budget(work_id):
            value=original(work_id)
            value.attempts=1
            return value
        service.work_budget=budget
        return service,store

    def stopped(self, code='attempt_budget', progress=True, **options):
        service,store=self.service()
        job=store.enqueue('Read the material and produce a comparison','budget-test',**options)
        run=WorkRun(store.job(job),time.time())
        budget=service.work_budget(job)
        budget.spend_attempt();budget.spend_turn();budget.ledger.pause()
        if code in ('deadline','deadline_exceeded'):
            store.put(budget.ledger.key,{**store.config(budget.ledger.key),'remaining_seconds':0})
        with store.db() as db:
            if progress:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job,'list_notes','succeeded',json.dumps({'evidence':{'count':3,'titles':['Read A, B and C']}}),time.time()))
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job,'model' if code=='turn_budget' else 'list_notes','stopped' if code=='turn_budget' else 'failed',json.dumps({'code':code,'ran':False,'effect':'none'}),time.time()))
            db.execute("UPDATE jobs SET status='partial',response=? WHERE id=?",('Compared A and B; C still needs comparison.',job))
        run.outcome='partial'
        return service,store,job,run,budget

    def press(self,service,job):
        return service.budget_continue_decision({'work_id':job,'nonce':service.budget_continue_offer(job)['nonce']})


class BudgetContinueTests(_BudgetCase):
    def test_budget_codes_offer_observed_done_left_and_missing_usage(self):
        for code in ('attempt_budget','turn_budget','deadline','deadline_exceeded'):
            with self.subTest(code=code):
                service,store,job,run,_=self.stopped(code)
                self.assertTrue(service.offer_budget_continue(run))
                offer=service.budget_continue_offer(job)
                self.assertIn(msg('information_use.usage_not_reported'),offer['text'])
                # #1034: the owner is told what they got (the answer's first line), not Still's records.
                self.assertIn('지금까지: Compared A and B; C still needs comparison.',offer['text'])
                for machinery in (msg('budget_continue.done',count=1),'read_state','num_turns','cli_tool_calls'):
                    self.assertNotIn(machinery,offer['text'])
                self.assertIn(msg('budget_continue.done',count=1),offer['progress'])
                self.assertIn(msg('budget_continue.remaining'),offer['text'])
                self.assertIn('1',offer['text'])
                self.assertIn('Read A, B and C',offer['progress'])
                self.assertTrue(service.task_progress(job)['selected']['budget_continue'])
                self.assertTrue(self.press(service,job)['resumed'])
                renewed=store.config(WORK_LEDGER_KEY+':'+job)
                self.assertEqual((renewed['attempts'],renewed['turns']),(0,0))
                self.assertGreater(renewed['remaining_seconds'],0)
                service.work_budget(job).check()

    def test_owner_question_falls_back_to_steps_and_names_usage_without_raw_keys(self):
        """#1034: no answer yet -> the step count in plain words; usage is cost, else tokens, never key names."""
        service,store,job,run,_=self.stopped()
        with store.db() as db:db.execute("UPDATE jobs SET response=NULL WHERE id=?",(job,))
        totals={'usage':{'input_tokens':1200,'output_tokens':34,'cache_read_input_tokens':9000},'num_turns':7,
                'cost_usd':None,'cli_tool_calls':76,'partial':False}
        real=service.work_information_use
        def info(work_id,**kwargs):
            value=real(work_id,**kwargs)
            return {**value,'usage':{**value['usage'],'totals':totals}}
        with mock.patch.object(service,'work_information_use',info):
            self.assertTrue(service.offer_budget_continue(run))
        text=service.budget_continue_offer(job)['text']
        self.assertIn(msg('budget_continue.done_steps',count=1),text)
        self.assertIn(msg('budget_continue.tokens',count='1,234'),text)
        for raw in ('input_tokens','cache_read','num_turns','cli_tool_calls'):
            self.assertNotIn(raw,text)
        service,store,job,run,_=self.stopped()
        real=service.work_information_use
        with mock.patch.object(service,'work_information_use',
                               lambda work_id,**kwargs:{**real(work_id,**kwargs),'usage':{'totals':{**totals,'cost_usd':0.42}}}):
            self.assertTrue(service.offer_budget_continue(run))
        self.assertIn('USD 0.42',service.budget_continue_offer(job)['text'])

    def test_real_worker_resumes_same_work_with_fresh_budget_and_carried_answer(self):
        script=loop.Script({'tool_calls':[loop.call('a','list_notes')]},
                           {'tool_calls':[loop.call('b','find_files',query='remaining')]},
                           {'content':'Compared A and B; C remains.'},
                           {'content':'The comparison is complete.'})
        service,store=self.service(script)
        job=store.enqueue('Read the material and produce a comparison','real-budget')
        self.assertTrue(service.run_one())
        self.assertEqual(store.job(job)['status'],'partial')
        offer=service.budget_continue_offer(job)
        self.assertEqual(offer['state'],'offered')
        first_response=store.job(job)['response']
        old=store.config(WORK_LEDGER_KEY+':'+job)
        self.assertEqual(old['attempts'],1)
        self.assertTrue(self.press(service,job)['resumed'])
        self.assertEqual(store.job(job)['status'],'queued')
        renewed=store.config(WORK_LEDGER_KEY+':'+job)
        self.assertEqual((renewed['attempts'],renewed['turns'],renewed['nudges']),(0,0,0))
        self.assertGreater(renewed['remaining_seconds'],0)
        self.assertFalse(self.press(service,job)['resumed'])
        self.assertTrue(service.run_one())
        prompt='\n'.join(message.get('content') or '' for message in script.bodies[-1]['messages'])
        self.assertIn(first_response,prompt)
        self.assertIn('Do not repeat completed actions',prompt)
        self.assertEqual(store.job(job)['status'],'succeeded')
        receipts=[e for e in store.task_events(job) if e['tool']=='action_continuation' and e['status']=='queued']
        self.assertEqual(len(receipts),1)

    def test_budget_continue_offer_is_separate_from_the_reply_and_settles_on_resume(self):
        note = 'Pick up the library books.'
        answer = 'I saved the note.'
        partial_answer = 'I checked the notes and still need to save this one.'
        script = loop.Script({'tool_calls': [loop.call('read', 'list_notes')]},
                             {'tool_calls': [loop.call('write', 'save_note', content=note + ' ')]},
                             {'content': partial_answer})
        service, store = self.service(script)
        job = store.enqueue(f'Save a note: {note}', 'write-budget', owner_typed=True)
        notice = resolution_message(problem('attempt_budget'))

        self.assertTrue(service.run_one())
        self.assertEqual(store.job(job)['status'], 'partial')
        self.assertEqual(store.job(job)['response'], partial_answer)
        self.assertTrue(any(event['trace'].get('code') == 'attempt_budget' for event in store.task_events(job)))
        offer = service.budget_continue_offer(job)
        self.assertEqual(offer['state'], 'offered')
        self.assertIn(partial_answer, offer['text'])
        self.assertEqual(store.notes(), [])
        self.assertTrue(self.press(service, job)['resumed'])

        service.use_decision_engine(loop.goal_engine(True))
        # The saved note is the same even though the raw tool arguments changed.
        script.messages.extend([{'tool_calls': [loop.call('retry', 'save_note', content=note)]},
                                loop.finish_observed('done', summary=answer)])
        self.assertTrue(service.run_one())
        self.assertEqual([row['content'] for row in store.notes()], [note])
        self.assertIn(answer, store.job(job)['response'])
        self.assertNotIn(notice, store.job(job)['response'])
        self.assertEqual(store.job(job)['status'], 'succeeded')
        self.assertFalse(service.budget_continue_current(store.job(job), offer))

    def test_observed_change_cannot_be_replayed_and_unknown_withholds(self):
        service,store,job,run,_=self.stopped()
        service.set_ai_connections({'enabled':True})
        owner_mcp.set_confirmed(store,'codex',['synthetic'])
        target=trust_record.connection('codex','owner-mcp','synthetic')
        trust_record.set_operation(store,target,'apply_change','mutate')
        args={'engine':'codex','tool_name':'mcp__synthetic__apply_change','input':{'item':'a'}}
        with store.db() as db:db.execute("UPDATE jobs SET status='running' WHERE id=?",(job,))
        effect_ledger=WorkLedger(store,job,fresh=True)
        self.assertEqual(service.connector_permission(store.job(job),args)['behavior'],'allow')
        digest=service.connector_input_digest(args['tool_name'],args['input'])
        service.record_connector_calls(job,[{'tool':args['tool_name'],'status':'succeeded','input_digest':digest}],engine='codex')
        effect_ledger.pause()
        with store.db() as db:db.execute("UPDATE jobs SET status='partial' WHERE id=?",(job,))
        self.assertTrue(service.offer_budget_continue(run))
        self.assertTrue(self.press(service,job)['resumed'])
        self.assertIn('Observed completed action',service.action_continuation_note(store.job(job)))
        resumed_ledger=WorkLedger(store,job,fresh=True)
        denied=service.connector_permission(store.job(job),args)
        self.assertEqual(denied['behavior'],'deny')
        self.assertIn('기존 실행 기록',denied['message'])
        resumed_ledger.pause()
        # An unknown outcome discovered after offering is checked again at the press.
        service,store,job,run,_=self.stopped()
        self.assertTrue(service.offer_budget_continue(run))
        with store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job,'browser_open','failed',json.dumps({'effect':'unknown','code':'timeout'}),time.time()))
        self.assertFalse(self.press(service,job)['resumed'])
        self.assertEqual(store.job(job)['status'],'partial')
        self.assertFalse(service.offer_budget_continue(run))

    def test_no_offer_for_other_stops_or_without_progress(self):
        for code,progress in (('stopped',True),('work_stopped',True),('needs_setup',True),('input_required',True),
                              ('approval_required',True),('login_required',True),('attempt_budget',False),('effect_stop',True)):
            with self.subTest(code=code,progress=progress):
                service,store,job,run,_=self.stopped(code,progress)
                self.assertFalse(service.offer_budget_continue(run))
                self.assertEqual(service.budget_continue_offer(job),{})
        service,store,job,run,_=self.stopped()
        store.put(WORK_STOP_KEY,[job])
        self.assertFalse(service.offer_budget_continue(run))

    def test_expired_wrong_nonce_stopped_and_corrupt_ledger_fail_closed(self):
        for change in ('expiry','nonce','stop','corrupt','active'):
            with self.subTest(change=change):
                service,store,job,run,old=self.stopped()
                self.assertTrue(service.offer_budget_continue(run))
                row=service.budget_continue_offer(job)
                body={'work_id':job,'nonce':row['nonce']}
                if change=='expiry':store.put('budget_continue:'+job,{**row,'deadline':0})
                elif change=='nonce':body['nonce']='wrong'
                elif change=='stop':store.put(WORK_STOP_KEY,[job])
                elif change=='corrupt':store.put(WORK_LEDGER_KEY+':'+job,{'attempts':-1})
                else:store.put(WORK_LEDGER_KEY+':'+job,{**store.config(WORK_LEDGER_KEY+':'+job),'active':True})
                self.assertFalse(service.budget_continue_decision(body)['resumed'])
                self.assertEqual(store.job(job)['status'],'partial')

    def test_notification_binding_and_telegram_single_button(self):
        service,store,job,run,_=self.stopped(channel='telegram:g',chat_id=77)
        store.put('telegram',{'enabled':True,'generation':'g','user_id':77})
        self.assertTrue(service.offer_budget_continue(run))
        note=store.notification_of(job,'budget_continue')
        bound=notice_binding(service,note)
        self.assertEqual(notice_text(service,note,bound),bound['text'])
        markup=service.telegram_surface._notice_markup(note,bound)
        self.assertEqual(len(markup['inline_keyboard'][0]),1)
        self.assertEqual(markup['inline_keyboard'][0][0]['text'],msg('button.continue'))
        store.update_notification(note['id'],'sent',message_id=123,delivered=True)
        def tap(message_id=123):
            service.ingest_callback({'id':'budget-tap','from':{'id':77},
                'data':markup['inline_keyboard'][0][0]['callback_data'],
                'message':{'message_id':message_id,'chat':{'id':77,'type':'private'}}},'g')
        tap(124)
        self.assertEqual(store.job(job)['status'],'partial','the button must name the sent message')
        tap();tap()
        self.assertEqual(store.job(job)['status'],'queued')
        self.assertEqual(len([e for e in store.task_events(job) if e['tool']=='action_continuation' and e['status']=='queued']),1)
        self.assertIsNone(notice_binding(service,note))
        self.assertIsNone(service.task_progress(job)['selected']['budget_continue'])

    def test_reported_cli_usage_is_taken_from_the_existing_audit(self):
        service,store,job,run,_=self.stopped()
        with store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job,'subscription_engine','succeeded',json.dumps({'engine':'codex','continuation_read_only':True,
                        'usage':{'input_tokens':1234,'output_tokens':56},'cli_tool_calls':7,'num_turns':3,'cost_usd':0.25}),time.time()))
        self.assertTrue(service.offer_budget_continue(run))
        text=service.budget_continue_offer(job)['text']
        # #1034: the reported figures in plain words, without the audit's key names.
        for value in ('USD 0.25',msg('budget_continue.tokens',count='1,290'),msg('budget_continue.used',usage='',count=7).split(' · ')[-1]):
            self.assertIn(value,text)
        for raw in ('input_tokens','num_turns','cli_tool_calls'):self.assertNotIn(raw,text)
        self.assertNotIn(msg('information_use.usage_not_reported'),text)
        self.assertIn('Continue?',service.task_progress(job)['selected']['budget_continue']['texts']['en'])

    def test_owner_needed_wins_even_when_a_budget_code_is_present(self):
        for wait in ('question','approval','login','setup','connection','unknown','unaccounted'):
            with self.subTest(wait=wait):
                service,store,job,run,_=self.stopped()
                if wait=='question':run.agency_report={'question':'Which source should I use?'}
                elif wait=='approval':run.context_approval_needed[0]=True
                elif wait=='login':run.waits_for_sign_in=True
                elif wait=='connection':
                    with store.db() as db:db.execute("UPDATE jobs SET status='awaiting_connection' WHERE id=?",(job,))
                else:
                    detail=({'code':'needs_setup','ran':False,'effect':'none'} if wait=='setup' else
                            {'effect':'unknown' if wait=='unknown' else 'changed'})
                    with store.db() as db:
                        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                   (job,'browser_open','failed' if wait!='unaccounted' else 'succeeded',json.dumps(detail),time.time()))
                self.assertFalse(service.offer_budget_continue(run))

    def test_eight_resumes_and_old_ledger_epoch_remain_bounded(self):
        service,store,job,run,old=self.stopped()
        row=store.config(WORK_LEDGER_KEY+':'+job)
        store.put(WORK_LEDGER_KEY+':'+job,{**row,'renewals':3})
        self.assertTrue(service.offer_budget_continue(run))
        self.assertTrue(self.press(service,job)['resumed'],'Continue has its own eight-resume cap')
        self.assertFalse(old.ledger.spend(200),'an old worker cannot spend the renewed allowance')
        fresh=service.work_budget(job)
        fresh.spend_attempt();fresh.ledger.pause()
        with store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?",(job,))
            for index in range(7):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job,'action_continuation','queued',json.dumps({'resumed':True,'offer_digest':str(index)}),time.time()))
        self.assertFalse(service.offer_budget_continue(run))

    def test_progress_from_an_earlier_run_does_not_qualify_a_zero_progress_run(self):
        service,store,job,run,_=self.stopped()
        run.claimed_at=time.time()+1
        with store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job,'model','stopped',json.dumps({'code':'turn_budget'}),run.claimed_at+1))
        self.assertFalse(service.offer_budget_continue(run))

    def test_judged_owner_reply_resumes_the_open_offer_in_context(self):
        service,store,job,run,_=self.stopped(channel='telegram:g',chat_id=77)
        store.put('telegram',{'enabled':True,'generation':'g','user_id':77})
        self.assertTrue(service.offer_budget_continue(run))
        note=store.notification_of(job,'budget_continue')
        store.update_notification(note['id'],'sent',message_id=123,delivered=True)
        acts=service.owner_acts
        items=acts.open_items(store.job(job))
        self.assertEqual([item['kind'] for item in items],['budget-continue'])
        judge=mock.Mock(return_value={'item':items[0]['id'],'answer':'approve','rest':''})
        with mock.patch.object(service.decision_judge,'owner_act_answer',judge):
            answer=acts.read(store.job(job),'Carry on from that comparison.',target=123)
        self.assertEqual(judge.call_args.args[0],'Carry on from that comparison.')
        self.assertIsNotNone(answer)
        result=acts.settle(answer,store.job(job))
        self.assertEqual(result['text'],msg('budget_continue.resumed'))
        self.assertEqual(store.job(job)['status'],'queued')
        self.assertEqual(acts.open_items(store.job(job)),[])

    def real_partial(self, script, *, photo=False, attempts=1):
        service,store=self.service(script)
        if attempts!=1:
            limited=service.work_budget
            def budget(work_id):
                value=limited(work_id)
                value.attempts=attempts
                return value
            service.work_budget=budget
        job=store.enqueue('Read the material and produce a comparison','real-budget')
        if photo:store.attach_telegram_photo(job,'photo-1')
        with mock.patch.object(service.telegram,'download_photo',return_value={'data':b'\x89PNG\r\n','mime_type':'image/png'}):
            self.assertTrue(service.run_one())
        self.assertIn(store.job(job)['status'],('partial','failed'))
        return service,store,job

    def test_photos_are_kept_across_the_budget_boundary_until_the_offer_settles(self):
        progress=lambda:loop.Script({'tool_calls':[loop.call('a','list_notes')]},
                                    {'tool_calls':[loop.call('b','find_files',query='remaining')]},
                                    {'content':'Compared A and B; C remains.'})
        # The terminal status trigger and the after-work cleanup both keep the photo for the offer.
        service,store,job=self.real_partial(progress(),photo=True)
        self.assertEqual(service.budget_continue_offer(job)['state'],'offered')
        self.assertEqual(store.telegram_photo_file_ids(job),['photo-1'])
        self.assertTrue(self.press(service,job)['resumed'])
        self.assertEqual(store.telegram_photo_file_ids(job),['photo-1'],'the resumed run reads the same photo')
        # A budget stop that does not become an offer releases the photo.
        service,store,job=self.real_partial(loop.Script({'tool_calls':[loop.call('a','list_notes')]},
                                                        {'content':'Nothing read yet.'}),photo=True,attempts=0)
        self.assertEqual(service.budget_continue_offer(job),{'state':'none'})
        self.assertEqual(store.telegram_photo_file_ids(job),[])
        # A declined or withheld offer releases it too.
        service,store,job=self.real_partial(progress(),photo=True)
        with store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job,'browser_open','failed',json.dumps({'effect':'unknown','code':'timeout'}),time.time()))
        self.assertFalse(self.press(service,job)['resumed'])
        self.assertEqual(store.telegram_photo_file_ids(job),[])

    def test_an_open_offer_keeps_a_scheduled_run_waiting_until_it_settles(self):
        service,store,job,run,_=self.stopped()
        self.assertFalse(service.work_has_pending_resume(job))
        self.assertTrue(service.offer_budget_continue(run))
        self.assertTrue(service.work_has_pending_resume(job),'the scheduler must not settle while Continue is open')
        store.put('budget_continue:'+job,{**service.budget_continue_offer(job),'deadline':0})
        self.assertFalse(service.work_has_pending_resume(job),'an expired offer no longer holds the run')
        service,store,job,run,_=self.stopped()
        self.assertTrue(service.offer_budget_continue(run))
        self.assertTrue(self.press(service,job)['resumed'])
        self.assertFalse(service.work_has_pending_resume(job))
