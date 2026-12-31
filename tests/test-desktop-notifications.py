import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import unittest.mock
from under_test import APP

spec=importlib.util.spec_from_file_location('desktop_notifications',APP/'desktop-notifications.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'state.json';self.sent=[];self.now=1000
        self.n=m.DesktopNotifications(self.path,lambda *a,**kw:self.sent.append((a,kw)),lambda:self.now)
    def tearDown(self):self.temp.cleanup()
    def snapshot(self,state,**extra):return {'tasks':[{'id':'task1','session_id':'ses1','title':'Morning summary','model':'muse'}],'runs':[{'id':'r1','task_id':'task1','state':state,**extra}]}
    def test_initial_history_and_restart_dedupe(self):
        self.n.schedule_snapshot(self.snapshot('succeeded'));self.assertEqual(self.sent,[])
        self.n.schedule_snapshot({'tasks':[],'runs':[{'id':'r2','task_id':'task1','state':'running'}]})
        self.n.schedule_snapshot({'tasks':[],'runs':[{'id':'r2','task_id':'task1','state':'succeeded'}]})
        self.assertEqual(len(self.sent),2)
        n=m.DesktopNotifications(self.path,lambda *a,**kw:self.sent.append((a,kw)))
        n.schedule_snapshot({'tasks':[],'runs':[{'id':'r2','task_id':'task1','state':'succeeded'}]});self.assertEqual(len(self.sent),2)
    def test_an_agent_that_cannot_go_on_rings_once(self):
        message=lambda ident,sender,needs=False:{'id':ident,'sender':sender,'text':'Please plug in the laptop.','metadata':{'needs_you':True} if needs else {}}
        chat={'id':'c1','title':'Updates'};said=[message('1','desktop',True),message('2','human'),message('3','desktop'),message('4','laptop',True)]
        for _ in range(2):self.n.chat_asks(chat,said)
        self.assertEqual(len(self.sent),1);(title,body),options=self.sent[0]
        self.assertIn('Laptop needs you',title);self.assertIn('plug in',body);self.assertIn('chat=c1',options['click'])
        self.n.chat_asks({**chat,'with':'claude'},[message('9','claude',True)]);self.assertEqual(len(self.sent),1)
    def test_old_runs_never_ring_again(self):
        """Many jobs push old results out of the remembered list. They must not be told again because of that."""
        self.n.schedule_snapshot({'tasks':[],'runs':[]});day=86400;self.now=100*day
        run=lambda ident,end,state='succeeded':{'id':ident,'task_id':'task1','state':state,'started':end-60,'finished':end}
        self.n.schedule_snapshot({'tasks':[],'runs':[run('today',self.now-3600),run('old',self.now-20*day),dict(run('list',self.now-20*day),latest_turn={'id':'old reply','state':'failed','finished':self.now-2*day})]})
        self.assertEqual([body for (_,body),_ in self.sent if 'Completed' in body and '1m 00s' in body],[self.sent[0][0][1]]);self.assertEqual(len(self.sent),1)
        # Hundreds of jobs on the control page do not make the notifier forget it, also after a restart.
        for number in range(1200):self.now+=1;self.n.status_snapshot({'job':{'id':f'j{number}','state':'done','action':'start','started':self.now}})
        n=m.DesktopNotifications(self.path,lambda *a,**kw:self.sent.append((a,kw)),lambda:self.now);self.sent.clear()
        n.schedule_snapshot({'tasks':[],'runs':[run('today',100*day-3600)]});self.assertEqual(self.sent,[])
        jobs=[key for key in n.state['seen'] if key.startswith('job:')];self.assertLessEqual(len(jobs),100);self.assertIn('job:j1199',jobs)
    def test_worker_and_parent_approval_dedupe(self):
        self.n.schedule_snapshot(self.snapshot('succeeded'))
        child={'type':'permission.asked','properties':{'id':'child-perm','sessionID':'child','permission':'deletion'}}
        parent={'type':'permission.asked','properties':{'id':'parent-perm','sessionID':'ses1','metadata':{'workerSessionID':'child','workerRequestID':'child-perm'}}}
        self.n.attention(child,{'child':True});self.n.attention(parent,{'child':False})
        self.assertEqual(len(self.sent),1);self.assertIn('worker=child',self.sent[0][1]['click'])
    def test_reply_and_failure(self):
        self.n.schedule_snapshot(self.snapshot('succeeded'))
        self.n.schedule_snapshot(self.snapshot('succeeded',latest_turn={'id':'reply1','state':'failed'}))
        self.assertEqual(self.sent[0][0][0],'❌ Morning summary');self.assertIn('Failed',self.sent[0][0][1]);self.assertIn('task=task1',self.sent[0][1]['click'])
    def test_no_raw_prompt_and_memory_hysteresis(self):
        self.n.schedule_snapshot(self.snapshot('running',input='PRIVATE PROMPT',report='PRIVATE REPORT'))
        self.assertNotIn('PRIVATE',str(self.sent))
        self.n.status_snapshot({'ram':{'total_gb':64,'used_gb':63}});self.now+=61
        self.n.status_snapshot({'ram':{'total_gb':64,'used_gb':63}});self.n.status_snapshot({'ram':{'total_gb':64,'used_gb':63}})
        self.assertEqual(sum(a[0]=='⚠️ System memory low' for a,k in self.sent),1)
        self.assertIn('1.0 GB free of 64.0 GB',self.sent[-1][0][1])
    def test_named_task_result_duration_cleanup(self):
        self.n.schedule_snapshot(self.snapshot('running'))
        self.n.schedule_snapshot(self.snapshot('succeeded',started=1000,finished=1232,model='27b',report='**All read.** Nothing new today.',cleanup='Existing model left running.'))
        title,body=self.sent[-1][0]
        self.assertEqual(title,'✅ Morning summary')
        for text in ('Qwen 27B','3m 52s','All read. Nothing new today.','Existing model left running.'):self.assertIn(text,body)
        self.assertNotIn('**',body)
    def test_followup_named_and_error_readable(self):
        self.n.schedule_snapshot(self.snapshot('succeeded'))
        self.n.schedule_snapshot(self.snapshot('succeeded',latest_turn={'id':'reply2','state':'running','interactive':True}))
        self.assertIn('Reply started',self.sent[-1][0][1])
        self.n.schedule_snapshot(self.snapshot('succeeded',latest_turn={'id':'reply2','state':'failed','interactive':True,'message':'{"name":"APIError","data":{"message":"Model connection refused"}}'}))
        self.assertIn('Model connection refused',self.sent[-1][0][1])
    def test_deleted_task_name_fallback_and_unknown_duration(self):
        self.n.schedule_snapshot({'tasks':[],'runs':[{'id':'orphan','task_id':'missing','state':'running','task':{'title':'Saved name','model':'27b'}}]})
        self.assertIn('Saved name',self.sent[-1][0][0]);self.assertIn('Qwen 27B',self.sent[-1][0][1])
        self.assertEqual(m.duration({}),'')
    def test_permission_questions_in_the_chat(self):
        ask={'id':'a1','device':'laptop','tool':'pwsh','reason':'This removes a file. token=aaaabbbb11112222','command':'Remove-Item x'}
        for _ in range(2):self.n.chat_snapshot({'id':'c 1','title':'Tidy up'},[ask])
        self.assertEqual(len(self.sent),1);(title,body),options=self.sent[0][0][:2],self.sent[0][1]
        self.assertEqual((title,options['priority']),('✋ Laptop needs your permission',4));self.assertTrue(options['click'].endswith('/group/?chat=c+1'))
        self.assertIn('Tidy up\nThis removes a file.',body);self.assertNotIn('aaaabbbb11112222',body)
        self.n.chat_snapshot({'id':'c2','title':'Other'},[{'id':'a2','command':'Remove-Item y'}]);self.assertIn('Desktop needs',self.sent[-1][0][0]);self.assertIn('Remove-Item y',self.sent[-1][0][1])
    def test_work_that_has_stopped_is_told_once_if_nobody_goes_on(self):
        at=lambda second:m.datetime.fromtimestamp(second,m.datetime.now().astimezone().tzinfo).isoformat()
        turn=lambda state,end,device='laptop',**extra:{'message_id':'m1','device':device,'state':state,'detail':'503: Loading model','finished_at':end and at(end),**extra}
        chat={'id':'c 1','title':'Updates'};self.now=2000;tell=lambda *turns:(self.n.chat_stopped(chat,list(turns)),len(self.sent))[1]
        self.assertEqual(tell(),0)
        for quiet in ([turn('completed',1500)],[turn('cancelled',1500)],[turn('failed',1950)],[turn('failed',1500,retried=True)],[turn('failed',1500),turn('completed',1600)],[turn('failed',1500,'desktop')]):self.assertEqual(tell(*quiet),0,quiet)
        self.assertEqual([tell(turn('completed',1000),turn('failed',1500),turn('working',None)) for _ in range(2)],[1,1])
        (title,body),options=self.sent[0][0][:2],self.sent[0][1]
        self.assertEqual((title,body),('⚠️ Laptop has stopped working','Updates\n503: Loading model. Open the chat to let it go on.'));self.assertTrue(options['click'].endswith('/group/?chat=c+1'))
        self.assertEqual(tell(turn('interrupted',1500,'desktop')),2);self.assertIn('Desktop has stopped',self.sent[-1][0][0])
        self.now=1500+7*3600;self.assertEqual(tell(turn('failed',1500,message='old')),2)
    def test_waiting_in_the_browser_rings_once_and_leads_there(self):
        self.now=5000;one={'session':'session-1','reason':'Please sign in to the shop','since':self.now*1000}
        there=lambda *waits,device='desktop':{device:{'browser':list(waits)}};self.n.browser_waits(there(one));self.n.browser_waits(there(one));self.n.browser_waits(there());self.n.browser_waits({})
        self.assertEqual(len(self.sent),1);(title,text),options=self.sent[0]
        self.assertIn('Your turn',title);self.assertIn('Please sign in to the shop',text);self.assertTrue(options['click'].endswith('your-pc.your-tailnet.ts.net:8445/?browser=session-1'))
        self.n.browser_waits(there({**one,'since':(self.now-4000)*1000}));self.assertEqual(len(self.sent),1)
        self.n.browser_waits(there({**one,'session':'l-1'},device='laptop'));self.assertTrue(self.sent[-1][1]['click'].endswith('//your-laptop.your-tailnet.ts.net:8445/?browser=l-1'));self.n.browser_waits(there({**one,'session':'helper-1','parent':'session-1'}));self.assertTrue(self.sent[-1][1]['click'].endswith('?browser=helper-1&parent=session-1'))      # a helper's browser is found through the conversation that it belongs to

    def test_quiet_chats_stay_quiet(self):
        chats=[{'id':'test','needs_you':True,'quiet':True},{'id':'calm','needs_you':False,'working':['laptop']},{'id':'done','needs_you':False,'working':[]},{'id':'real','title':'Real','needs_you':True}];asked=[]
        class Answer(io.BytesIO):
            __enter__=lambda self:self
            __exit__=lambda *_:None
        def urlopen(url,timeout):
            asked.append(url.full_url.partition('?')[2]);return Answer(json.dumps({'conversations':chats,'approvals':[{'id':'x','device':'desktop','reason':'Why'}]}).encode())
        with unittest.mock.patch.object(m.urllib.request,'urlopen',urlopen):self.n.chats()
        self.assertEqual((asked,len(self.sent)),(['','limit=1','conversation=real'],1))
    def test_approval_and_question_details(self):
        self.n.schedule_snapshot(self.snapshot('succeeded'))
        self.n.attention({'type':'permission.asked','properties':{'id':'p','sessionID':'ses1','permission':'deletion','patterns':['C:/Downloads/old-report.txt']}},{})
        self.assertIn('Morning summary',self.sent[-1][0][0]);self.assertIn('Deletion approval needed',self.sent[-1][0][1]);self.assertIn('old-report.txt',self.sent[-1][0][1])
        self.n.attention({'type':'question.asked','properties':{'id':'q','sessionID':'worker','questions':[{'question':'Which report format should I use?'}]}},{'child':True,'title':'27B: Research'})
        self.assertIn('27B: Research',self.sent[-1][0][0]);self.assertIn('Which report format',self.sent[-1][0][1])
    def test_control_labels_error_and_reboot_truth(self):
        for i,action in enumerate(('start','stop','chat_start','chat_stop','reboot')):
            self.n.status_snapshot({'job':{'id':str(i),'action':action,'model':'muse','state':'sent' if action=='reboot' else 'done','started':1000,'finished':1005}})
        payload=str(self.sent)
        self.assertNotIn('Open Controls for details',payload);self.assertNotIn('Desktop action',payload)
        self.assertIn('Local model ready',payload)
        self.assertIn('Desktop restart requested',payload);self.assertNotIn('restart complete',payload)
        self.n.status_snapshot({'job':{'id':'failure','action':'start','model':'27b','state':'error','started':1000,'message':'Not enough memory'}})
        self.assertIn('Qwen 27B failed',self.sent[-1][0][0]);self.assertIn('Not enough memory',self.sent[-1][0][1])
    def test_no_stale_control_replay(self):
        self.n.state['started_at']=100
        self.n.status_snapshot({'job':{'id':'old','action':'reboot','state':'sent','started':999}})
        self.assertEqual(self.sent,[])
    def test_bounded_markdown_preview_and_redaction(self):
        text=m.excerpt('**Done** [report](https://example.org/?token=abc)\n```secret code```\npassword=hunter2 Authorization: Bearer abc123 '+('x'*400))
        self.assertLessEqual(len(text),240)
        for private in ('hunter2','abc123','secret code','https://'):self.assertNotIn(private,text)
        self.assertIn('Done report',text)
    def test_failed_delivery_can_retry(self):
        self.n.send=lambda *a,**k:False
        self.n.emit('x','Title','Body');self.assertNotIn('x',self.n.state['seen'])

if __name__=='__main__':unittest.main()
