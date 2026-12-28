import importlib.util
from pathlib import Path
import json
import socket
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime
from unittest.mock import patch
from under_test import APP

def module(name,file):
    spec=importlib.util.spec_from_file_location(name,APP/file);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
s=module('schedules','phone-schedules.py')
dsh_rpc_mod=module('phone_dsh_rpc','phone-dsh-rpc.py')
dsh_runner_mod=module('phone_dsh_runner','phone-dsh-runner.py')
pw=module('power','phone-power.py')

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.now=datetime.fromisoformat('2026-10-01T12:00:00+00:00').timestamp()
        self.store=s.Schedules(Path(self.tmp.name)/'jobs.db',clock=lambda:self.now)
    def tearDown(self):self.store.db.close();self.tmp.cleanup()
    def create(self,**kw):
        body=dict(action='create',request_id=str(uuid.uuid4()),title='Test',prompt='Only test fixtures.',directory=self.tmp.name,model='muse',schedule={'type':'interval','minutes':5});body.update(kw);return self.store.mutate(body)
    def test_due_once_and_idempotent_tick(self):
        task=self.create();self.now+=300;self.store.tick();self.store.tick()
        self.assertEqual(len(self.store.snapshot()['runs']),1)
        self.assertEqual(self.store.snapshot()['runs'][0]['state'],'queued')
    def test_offline_collapses_and_no_overlap(self):
        self.create();self.now+=86400;self.store.tick();self.now+=86400;self.store.tick()
        self.assertEqual(len(self.store.snapshot()['runs']),1)
    def test_create_retry_and_manual_run_retry(self):
        key=str(uuid.uuid4());a=self.create(request_id=key);b=self.create(request_id=key);self.assertEqual(a,b)
        body={'action':'run_now','id':a['id'],'request_id':str(uuid.uuid4())}
        a=self.store.mutate(body);b=self.store.mutate(body);self.assertEqual(a,b)
    def test_pause_cancels_queue_resume_recalculates(self):
        task=self.create();self.now+=300;self.store.tick();self.store.mutate({'action':'pause','id':task['id']})
        self.assertEqual(self.store.snapshot()['runs'][0]['state'],'cancelled')
        self.now+=900;updated=self.store.mutate({'action':'resume','id':task['id']});self.assertEqual(updated['next_due'],self.now+300)
    def test_one_time_disables(self):
        self.create(schedule={'type':'once','at':'2026-10-01T12:01:00+00:00'});self.now+=60;self.store.tick()
        self.assertFalse(self.store.snapshot()['tasks'][0]['enabled']);self.assertEqual(len(self.store.snapshot()['runs']),1)
    def test_restart_never_replays_dispatch(self):
        self.create();self.now+=300;self.store.tick();run=self.store.snapshot()['runs'][0]
        self.store.update_run(run['id'],state='dispatching',session_id='ses_fixture')
        other=s.Schedules(self.store.path,clock=lambda:self.now)
        try:self.assertEqual(other.run(run['id'])['state'],'interrupted');self.assertEqual(other.run(run['id'])['session_id'],'ses_fixture')
        finally:other.db.close()
    def test_large_prompt_and_shell_metacharacters_preserved(self):
        prompt='Literal $(whoami); `text`\n'*5000
        task=self.create(title='<script>test</script>',prompt=prompt)
        self.assertEqual(task['prompt'],prompt)
        self.assertEqual(self.store.snapshot()['tasks'][0]['title'],'<script>test</script>')
    def test_invalid_schedule_and_directory(self):
        for schedule in [None,{'type':'interval','minutes':0},{'type':'daily','time':'25:00'},{'type':'weekly','time':'12:00','days':[8]},{'type':'once','at':'2026-10-02T12:00:00'},{'type':'once','at':'2020-01-01T00:00:00Z'}]:
            with self.assertRaises((ValueError,KeyError)):self.create(schedule=schedule)
        with self.assertRaises(ValueError):self.create(directory='relative')
    def test_prompt_only_update_allowed_while_run_active(self):
        # A task may rewrite its own prompt at the end of a run, while that run is still
        # 'running': a prompt-only update must succeed.
        task=self.create();self.now+=300;self.store.tick()
        run=self.store.snapshot()['runs'][0]
        self.store.update_run(run['id'],state='running')
        self.assertTrue(self.store._pending(task['id']))
        updated=self.store.mutate({'action':'update','id':task['id'],'prompt':'cursor: 2026-01-02','expected_revision':task['revision']})
        self.assertEqual(updated['prompt'],'cursor: 2026-01-02')
    def test_other_field_update_still_blocked_while_run_active(self):
        task=self.create();self.now+=300;self.store.tick()
        run=self.store.snapshot()['runs'][0]
        self.store.update_run(run['id'],state='running')
        with self.assertRaises(ValueError):
            self.store.mutate({'action':'update','id':task['id'],'schedule':{'type':'interval','minutes':7}})
    def test_daily_weekly_dst(self):
        stamp=lambda text:datetime.fromisoformat(text).timestamp()
        daily={'type':'daily','time':'02:30','timezone':'Europe/Berlin'}
        first=s.next_due(daily,stamp('2026-10-25T00:00:00+02:00'))
        self.assertEqual(first,stamp('2026-10-25T02:30:00+02:00'))
        self.assertEqual(s.next_due(daily,first),stamp('2026-10-26T02:30:00+01:00'))
        self.assertEqual(s.next_due(daily,stamp('2026-03-29T00:00:00+01:00')),stamp('2026-03-29T03:30:00+02:00'))
        self.assertEqual(s.next_due({'type':'weekly','time':'09:00','days':[0],'timezone':'Europe/Berlin'},self.now),stamp('2026-10-05T09:00:00+02:00'))

class FakeRuntime:
    def __init__(self,existing=False,fail_starts=0,fail_forever=False):self.existing=existing;self.calls=[];self.fail_starts=fail_starts;self.fail_forever=fail_forever
    def router(self):return object() if self.existing else None
    def gate(self):return {'request_serial':12,'phase':'idle','active_requests':0,'queued_requests':0}
    def start_scheduled(self,model,owner):
        self.calls.append(('start',model))
        if self.fail_forever or self.fail_starts:
            if self.fail_starts:self.fail_starts-=1
            raise RuntimeError('Scheduled model launcher exited. See phone-launch logs.')
        self.existing=True
    def stop_scheduled(self,owner,serial):self.calls.append(('stop',serial));return True

class RunnerTests(StoreTests):
    def execute(self,existing=False,other=False,permission=False,lost=False,fail_starts=0,fail_forever=False,cancel_after_sleep=False,loaded='muse'):
        task=self.create();run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        runtime=FakeRuntime(existing,fail_starts=fail_starts,fail_forever=fail_forever)
        class Controller:pass
        controller=Controller();controller.runtime=runtime;controller.current=None;controller.lock=threading.RLock()
        runner=s.OpenCodeRunner(controller,sleep=lambda _:None);count=[0];waiting_states=[]
        def api(path,body=None,directory=None):
            if path=='/session':return {'id':'ses_test'}
            if path.endswith('/prompt_async'):
                self.assertEqual(body['model']['modelID'],s.MODELS['muse'],'a scheduled run keeps the task model even when another model is loaded')
                if lost:raise RuntimeError('Lost response')
                return None
            if path=='/permission':
                count[0]+=1
                return [{'sessionID':'ses_test'}] if permission and count[0]==1 else []
            if path=='/question':return []
            if path=='/session/status':return {}
            if path.startswith('/session/ses_test/message'):
                return [{'info':{'role':'assistant','finish':'stop','time':{'completed':1}},'parts':[{'type':'text','text':'Completed fixture.'}]}]
            raise AssertionError(path)
        runner.api=api;runner.idle=lambda:True
        runner.global_sessions=lambda:[{'id':'other','time':{'updated':(self.now+1)*1000}}] if other else []
        cancelled=[False]
        def recording_sleep(seconds):
            waiting_states.append(self.store.run(run['id'])['state'])
            if cancel_after_sleep and not cancelled[0]:
                cancelled[0]=True
                self.store.update_run(run['id'],cancel_requested=True)
        runner.sleep=recording_sleep
        with patch.object(s,'rpc',return_value={'running':[{'model':s.MODELS.get(loaded) or s.DSH_MODELS[loaded]}]}):runner.execute(self.store,run)
        return self.store.run(run['id']),runtime,controller,waiting_states
    def test_cold_start_and_stop(self):
        run,rt,c,_=self.execute();self.assertEqual(run['state'],'succeeded');self.assertEqual(rt.calls,[('start','muse'),('stop',12)]);self.assertIsNone(c.current)
    # 2026-12-04 retirement: test_scheduled_run_switches_loaded_model was removed
    # with the 27B route. The OpenCode runner's MODELS map now holds a single key,
    # so "a different model is already loaded" cannot be expressed for it; the DSH
    # runner keeps its own model naming and the swap gateway loads on first request.
    def test_interactive_reply_adopts_loaded_model(self):
        # A manual reply continues on the model the user has loaded, not the task model.
        task=self.create();run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        run['interactive']=True;self.store.update_run(run['id'],interactive=True)
        runtime=FakeRuntime(existing=True)
        class Controller:pass
        controller=Controller();controller.runtime=runtime;controller.current=None;controller.lock=threading.RLock()
        runner=s.OpenCodeRunner(controller,sleep=lambda _:None)
        def api(path,body=None,directory=None):
            if path=='/session':return {'id':'ses_test'}
            if path.endswith('/prompt_async'):
                self.assertEqual(body['model']['modelID'],s.MODELS['muse'],'an interactive reply adopts the loaded model');return None
            if path=='/permission':return []
            if path=='/question':return []
            if path=='/session/status':return {}
            if path.startswith('/session/ses_test/message'):
                return [{'info':{'role':'assistant','finish':'stop','time':{'completed':1}},'parts':[{'type':'text','text':'Completed fixture.'}]}]
            raise AssertionError(path)
        runner.api=api;runner.idle=lambda:True;runner.global_sessions=lambda:[]
        with patch.object(s,'rpc',return_value={'running':[{'model':s.MODELS['muse']}]}):runner.execute(self.store,run)
        result=self.store.run(run['id'])
        self.assertEqual(result['state'],'succeeded');self.assertEqual(result['model'],'muse')
        self.assertFalse(result['owned_model']);self.assertEqual(runtime.calls,[])
    def test_other_chat_adopts_model(self):
        run,rt,_,_=self.execute(other=True);self.assertEqual(rt.calls,[('start','muse')]);self.assertIn('Another chat',run['cleanup'])
    def test_permission_visible_and_not_autoapproved(self):
        run,rt,_,waiting=self.execute(permission=True);self.assertEqual(waiting,['needs_approval']);self.assertEqual(run['state'],'succeeded')
    def test_lost_dispatch_not_replayed_or_stopped(self):
        run,rt,c,_=self.execute(lost=True);self.assertEqual(run['state'],'interrupted');self.assertEqual(rt.calls,[('start','muse')]);self.assertIsNone(c.current)
    def test_failed_launch_pends_and_retries(self):
        run,rt,c,waiting=self.execute(fail_starts=1)
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(rt.calls,[('start','muse'),('start','muse'),('stop',12)])
        self.assertIn('starting',waiting);self.assertIsNone(c.current)
    def test_failed_launch_scheduled_keeps_task_model(self):
        task=self.create();run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        class AdoptingRuntime(FakeRuntime):
            def __init__(self):
                super().__init__();self.starts=0
            def start_scheduled(self,model,owner):
                self.calls.append(('start',model));self.starts+=1
                if self.starts==1:
                    # The launch dies, but another model service comes up in the meantime.
                    self.existing=True
                    raise RuntimeError('Scheduled model launcher exited. See phone-launch logs.')
                self.existing=True
        runtime=AdoptingRuntime()
        class Controller:pass
        controller=Controller();controller.runtime=runtime;controller.current=None;controller.lock=threading.RLock()
        runner=s.OpenCodeRunner(controller,sleep=lambda _:None)
        def api(path,body=None,directory=None):
            if path=='/session':return {'id':'ses_test'}
            if path.endswith('/prompt_async'):
                self.assertEqual(body['model']['modelID'],s.MODELS['muse'],'a scheduled run keeps the task model even after a concurrent service starts');return None
            if path=='/permission':return []
            if path=='/question':return []
            if path=='/session/status':return {}
            if path.startswith('/session/ses_test/message'):
                return [{'info':{'role':'assistant','finish':'stop','time':{'completed':1}},'parts':[{'type':'text','text':'Completed fixture.'}]}]
            raise AssertionError(path)
        runner.api=api;runner.idle=lambda:True;runner.global_sessions=lambda:[]
        with patch.object(s,'rpc',return_value={'running':[{'model':s.MODELS['muse']}]}):runner.execute(self.store,run)
        result=self.store.run(run['id'])
        self.assertEqual(result['state'],'succeeded')
        self.assertEqual(runtime.calls,[('start','muse')])
        self.assertFalse(result['owned_model'])
        self.assertNotIn(('stop',12),runtime.calls)
    def test_failed_launch_interrupts_after_budget(self):
        run,rt,c,_=self.execute(fail_forever=True)
        self.assertEqual(run['state'],'failed')
        self.assertEqual(len(rt.calls),60)
        self.assertEqual(run['cleanup'],'Model launch never succeeded; nothing was started.')
        self.assertIn('launcher exited',run['message']);self.assertIsNone(c.current)
    def test_cancel_while_model_launch_pends(self):
        run,rt,c,_=self.execute(fail_starts=1,cancel_after_sleep=True)
        self.assertEqual(run['state'],'cancelled')
        self.assertEqual(rt.calls,[('start','muse')])
        self.assertIsNone(c.current)

class FakeDshRpc:
    """In-memory stand-in for the DSH web API used by the runner tests."""
    def __init__(self):
        self.sessions={}
        self.archived=[]
        self.cancelled=False
        self.request_id=None
        self.running=False
        self.list_reads=0
        self.online=True
        self.child_running=False
        self.extra_values={}
        self.records=None
    def ping(self):
        if not self.online:raise RuntimeError('offline')
        return None
    def rpc(self, method, args=None):
        args=args or {}
        req=args.get('request') or {}
        if method=='session/create':
            sid=req.get('sessionId') or 'dsh-ses-1'
            self.sessions.setdefault(sid,{});return {'sessionId':sid}
        if method=='session/selectModel':return {'selected':req}
        if method=='session/prompt':
            self.request_id=req.get('requestId');self.running=True;return {'accepted':True}
        if method=='session/list':
            self.list_reads+=1
            running_now=self.running
            if self.list_reads==1 and self.running:self.running=False
            items=[{'sessionId':s,'running':(running_now if s=='dsh-ses-1' else self.child_running)} for s in self.sessions]
            for item in items:
                if item['sessionId']=='dsh-ses-1' and self.extra_values:
                    item['projections']={'asOfSeq':40,'values':dict(self.extra_values)}
            return {'items':items}
        if method=='session/cancel':self.cancelled=True;return {}
        if method=='session/projections':
            return {'kind':'sequenced','asOfSeq':40,'values':{'userQuestions':{'active':[]},**self.extra_values}}
        if method=='session/page':
            records=self.records or [
                {'event':{'type':'user/message','seq':1,'time':1000,'data':{'role':'user','source':{'kind':'user','rpcId':self.request_id},'content':[{'type':'text','text':'Do the thing'}]}}},
                {'event':{'type':'user/message','seq':2,'time':1500,'data':{'role':'user','source':{'kind':'runtime-context','form':'snapshot'},'content':[{'type':'text','text':'Current runtime context.'}]}}},
                {'event':{'type':'assistant/message','seq':3,'time':2000,'data':{'message':{'role':'assistant','content':[{'type':'text','text':'SMOKE OK'}]}}}},
                {'event':{'type':'turn/end','seq':4,'time':3000,'data':{'reason':{'kind':'completed'}}}},
            ]
            return {'records':records,'hasMore':False}
        if method=='workspace/archiveSession':
            self.archived.append(req.get('sessionId'));return {'archivedSessionIds':[req.get('sessionId')]}
        raise AssertionError(method)

class DshRunnerTests(StoreTests):
    def tearDown(self):
        for store in getattr(self,'_dsh_stores',[]):
            try:store.db.close()
            except Exception:pass
        super().tearDown()
    def dsh_store(self, rpc):
        class Controller:pass
        controller=Controller();controller.current=None;controller.lock=threading.RLock()
        runner=dsh_runner_mod.DshRunner(controller,rpc,s.DSH_MODELS,s.DSH_PROVIDER,sleep=lambda _:None)
        store=s.Schedules(self.store.path,dsh_runner=runner)
        if not hasattr(self,'_dsh_stores'):self._dsh_stores=[]
        self._dsh_stores.append(store)
        return store,controller,runner,rpc
    def create_dsh(self, runner_key='dsh',**kw):
        rpc=FakeDshRpc()
        store,controller,r,fake=self.dsh_store(rpc)
        task=store.mutate({'action':'create','request_id':str(uuid.uuid4()),'title':'DSH task','prompt':'Only test fixtures.','directory':self.tmp.name,'model':kw.pop('model','muse'),'schedule':{'type':'interval','minutes':5},'runner':runner_key,**kw})
        return store,controller,r,fake,task
    def test_dsh_create_and_model_validation(self):
        store,_,_,_,task=self.create_dsh()
        self.assertEqual(task['runner'],'dsh');self.assertEqual(task['model'],'muse')
        self.create_dsh(model='dsv411214')
        with self.assertRaises(ValueError):self.create_dsh(model='bogus')
        with self.assertRaises(ValueError):self.create_dsh(runner_key='bogus')
        with self.assertRaises(ValueError):self.store.mutate({'action':'create','request_id':str(uuid.uuid4()),'title':'t','prompt':'p','directory':self.tmp.name,'model':'bogus','schedule':{'type':'interval','minutes':5},'runner':'dsh'})
        d=store.mutate({'action':'update','id':task['id'],'request_id':str(uuid.uuid4()),'model':'dsv411214','fields':['model']})
        self.assertEqual(d['model'],'dsv411214')
    def test_dsh_execute_success_and_report(self):
        store,controller,r,_,task=self.create_dsh()
        run=store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        r.execute(store,run)
        result=store.run(run['id'])
        self.assertEqual(result['state'],'succeeded')
        self.assertEqual(result['report'],'SMOKE OK')
        self.assertEqual(result['session_id'],'dsh-ses-1')
        self.assertEqual(store.task(task['id']).get('session_id'),'dsh-ses-1')
        self.assertIsNone(controller.current)
    def test_dsh_accepts_reasoning_prefixed_final(self):
        # Reasoning-looking prose is not a rejection reason any more: only
        # literal tool-call markup makes a completed turn non-final.
        store,controller,r,rpc,task=self.create_dsh()
        run=store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        rpc.records=[
            {'event':{'type':'user/message','seq':1,'time':1000,'data':{'role':'user','source':{'kind':'user','rpcId':run['id']},'content':[{'type':'text','text':'Do the thing'}]}}},
            {'event':{'type':'assistant/message','seq':2,'time':2000,'data':{'message':{'role':'assistant','content':[{'type':'text','text':'Final report for part 3. Space is tight. Keep it concise.# Part 3\n\nFinding'}]}}}},
            {'event':{'type':'turn/end','seq':3,'time':3000,'data':{'reason':{'kind':'completed'}}}},
        ]
        r.execute(store,run)
        result=store.run(run['id'])
        self.assertEqual(result['state'],'succeeded')
        self.assertIn('# Part 3',result['report'])
    def test_dsh_rejects_tool_markup_as_final(self):
        store,controller,r,rpc,task=self.create_dsh()
        run=store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        rpc.records=[
            {'event':{'type':'user/message','seq':1,'time':1000,'data':{'role':'user','source':{'kind':'user','rpcId':run['id']},'content':[{'type':'text','text':'Do the thing'}]}}},
            {'event':{'type':'assistant/message','seq':2,'time':2000,'data':{'message':{'role':'assistant','content':[{'type':'text','text':'Finding.\n\n<function=bash>\n</function>'}]}}}},
            {'event':{'type':'turn/end','seq':3,'time':3000,'data':{'reason':{'kind':'completed'}}}},
        ]
        r.execute(store,run)
        result=store.run(run['id'])
        self.assertEqual(result['state'],'interrupted')
        self.assertIsNone(result['report'],'tool-markup text must not be stored as a successful report')
    def test_dsh_cancel_marks_cancelled(self):
        rpc=FakeDshRpc()
        store,controller,r,fake=self.dsh_store(rpc)
        task=store.mutate({'action':'create','request_id':str(uuid.uuid4()),'title':'DSH task','prompt':'Only test fixtures.','directory':self.tmp.name,'model':'muse','schedule':{'type':'interval','minutes':5},'runner':'dsh'})
        run=store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        def sleeping(seconds):
            store.update_run(run['id'],cancel_requested=True)
        r.sleep=sleeping
        r.execute(store,run)
        self.assertEqual(store.run(run['id'])['state'],'cancelled')
        self.assertTrue(rpc.cancelled)
    def test_dsh_conversation_view_normalizes_messages(self):
        store,_,_,rpc,task=self.create_dsh()
        store.save_session(task['id'],'dsh-ses-1')
        rpc.request_id='rid-fixture'
        task=store.task(task['id'])
        view=store.dsh_runner.conversation_view(task,50,None)
        roles=[m['info']['role'] for m in view['messages']]
        self.assertEqual(roles.count('user'),1,'context-injection messages are not task conversation')
        self.assertIn('assistant',roles)
        self.assertEqual(view['session_state'],'idle')
        text=next(p['text'] for m in view['messages'] if m['info']['role']=='assistant' for p in m['parts'] if p['type']=='text')
        self.assertEqual(text,'SMOKE OK')
    def test_dsh_ready_starts_the_server(self):
        store,controller,r,rpc,_=self.create_dsh()
        rpc.online=False
        class Runtime:
            def __init__(self):self.calls=0
            def start_dsh(self):self.calls+=1;rpc.online=True
        runtime=Runtime();r.runtime=runtime
        self.assertTrue(r.ready({'id':'run-1'}))
        self.assertEqual(runtime.calls,1)
    def test_dsh_execute_waits_for_delegated_workers(self):
        rpc=FakeDshRpc()
        store,controller,r,fake=self.dsh_store(rpc)
        task=store.mutate({'action':'create','request_id':str(uuid.uuid4()),'title':'DSH task','prompt':'Only test fixtures.','directory':self.tmp.name,'model':'muse','schedule':{'type':'interval','minutes':5},'runner':'dsh'})
        run=store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        rpc.sessions['child-worker']={}
        rpc.extra_values={'subagentCatalog':[{'id':'child-worker','mode':'continuable','label':'worker'}],'inbox':{'next-turn':[],'next-step':[]}}
        rpc.child_running=True
        polls={'n':0}
        def sleeping(seconds):
            polls['n']+=1
            if polls['n']==2:self.assertEqual(store.run(run['id'])['state'],'running','an idle parent with a running worker is not finished')
            if polls['n']==3:rpc.child_running=False
        r.sleep=sleeping
        r.execute(store,run)
        result=store.run(run['id'])
        self.assertEqual(result['state'],'succeeded')
        self.assertEqual(result['report'],'SMOKE OK')
        self.assertGreaterEqual(polls['n'],4)
    def test_dsh_conversation_state_busy_while_child_runs(self):
        store,_,_,rpc,task=self.create_dsh()
        store.save_session(task['id'],'dsh-ses-1')
        rpc.sessions['dsh-ses-1']={}
        rpc.sessions['child-worker']={}
        rpc.extra_values={'subagentCatalog':[{'id':'child-worker','mode':'continuable','label':'worker'}],'inbox':{'next-turn':[],'next-step':[]}}
        rpc.child_running=True
        task=store.task(task['id'])
        self.assertEqual(store.dsh_runner.conversation_view(task,50,None)['session_state'],'busy')
        rpc.child_running=False
        self.assertEqual(store.dsh_runner.conversation_view(task,50,None)['session_state'],'idle')
    def test_dsh_delete_archives_session(self):
        store,_,_,rpc,task=self.create_dsh()
        store.save_session(task['id'],'dsh-ses-1')
        out=store.mutate({'action':'delete','id':task['id'],'request_id':str(uuid.uuid4()),'confirmation':'delete-task-and-chat'})
        self.assertEqual(out['deleted'],True)
        self.assertEqual(rpc.archived,['dsh-ses-1'])
    def test_dsh_runner_switch_rejected_with_session(self):
        store,_,_,_,task=self.create_dsh()
        store.save_session(task['id'],'dsh-ses-1')
        with self.assertRaises(ValueError):
            store.mutate({'action':'update','id':task['id'],'request_id':str(uuid.uuid4()),'runner':'opencode','fields':['runner']})

class HTTPTests(StoreTests):
    def test_removed_model_restart_action_is_rejected(self):
        c=module('control','phone-control.py')
        runtime=FakeRuntime();controller=c.Controller(runtime,Path(self.tmp.name)/'control.json')
        try:
            with self.assertRaises(c.Problem) as raised:controller.submit({'action':'restart','model':'next','request_id':str(uuid.uuid4())})
            self.assertEqual(raised.exception.status,400)
            self.assertEqual(runtime.calls,[])
        finally:controller.pool.shutdown()

    def test_schedule_api_origin_token_large_body_and_invalid_input(self):
        import json,urllib.request,urllib.error
        c=module('control','phone-control.py')
        controller=c.Controller(FakeRuntime(),Path(self.tmp.name)/'control.json');controller.schedules=self.store
        server=c.Server(('127.0.0.1',0),controller,[]);host='127.0.0.1:'+str(server.server_port);server.hosts.add(host)
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        def call(body=None,headers=None):
            req=urllib.request.Request('http://'+host+'/api/schedules',data=json.dumps(body).encode() if body is not None else None,headers=headers or {})
            try:
                with urllib.request.urlopen(req) as response:return response.status,json.load(response)
            except urllib.error.HTTPError as exc:return exc.code,json.load(exc)
        try:
            self.assertEqual(call()[0],200)
            headers={'Origin':'http://'+host,'X-Control-Token':controller.csrf,'Content-Type':'application/json'}
            body=dict(action='create',request_id=str(uuid.uuid4()),title='API fixture',prompt='x'*100000,directory=self.tmp.name,schedule={'type':'interval','minutes':5})
            self.assertEqual(call(body)[0],403)
            self.assertEqual(call(body,{**headers,'Origin':'http://evil.test'})[0],403)
            self.assertEqual(call(body,{**headers,'X-Control-Token':'invalid'})[0],403)
            self.assertEqual(call(body,headers)[0],200)
            self.assertEqual(call({**body,'request_id':None},headers)[0],400)
            self.assertEqual(call({**body,'prompt':'changed'},headers)[0],400)
            self.assertEqual(len(self.store.snapshot()['tasks']),1)
        finally:server.shutdown();server.server_close();worker.join();controller.pool.shutdown()

class PowerRunner:
    """Stand-in for OpenCodeRunner: the model service answers but no chat is active."""
    def __init__(self,port):self.port=port
    def idle(self):return True
    def global_sessions(self):return []
    def api(self,path,body=None,directory=None,timeout=15):return []
    def ready(self,run):return False

class PowerRuntime:
    def idle(self):return True

class PowerController:
    def __init__(self,schedules,current=None):
        self.schedules=schedules;self.current=current;self.lock=threading.RLock();self.runtime=PowerRuntime()

class PowerShutdownTests(unittest.TestCase):
    """Covers the wait-for-active-scheduled-tasks behavior of phone-power.Shutdown.run."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.now=datetime.fromisoformat('2026-10-01T12:00:00+00:00').timestamp()
        self._store=None
        self.listener=socket.socket();self.listener.bind(('127.0.0.1',0));self.listener.listen(1)
        self.live_port=self.listener.getsockname()[1]
    def tearDown(self):
        if self._store:self._store.db.close()
        self.listener.close();self.tmp.cleanup()
    def store(self):
        self._store=s.Schedules(Path(self.tmp.name)/'jobs.db',runner=PowerRunner(self.live_port),clock=lambda:self.now)
        return self._store
    def create_task(self,store):
        return store.mutate(dict(action='create',request_id=str(uuid.uuid4()),title='Power fixture',prompt='x',directory=self.tmp.name,model='muse',schedule={'type':'interval','minutes':60}))
    def make_active_run(self,store):
        task=self.create_task(store)
        store.mutate(dict(action='run_now',id=task['id'],request_id=str(uuid.uuid4())))
    def shutdown(self,store,current=None):
        calls=[]
        sh=pw.Shutdown(PowerController(store,current),Path(self.tmp.name)/'receipts.json',execute=lambda force:calls.append(force))
        return sh,calls
    def test_waits_while_scheduled_task_is_queued(self):
        store=self.store();self.make_active_run(store);sh,calls=self.shutdown(store)
        result=sh.run(dict(request_id=str(uuid.uuid4()),wait_for_tasks=True,confirmation='SCHEDULED SHUTDOWN'))
        self.assertEqual(result['state'],'waiting')
        self.assertEqual(result['message'],'Waiting for queued and running scheduled tasks.')
        self.assertEqual(calls,[])
    def test_dispatches_when_no_scheduled_tasks_active(self):
        store=self.store();sh,calls=self.shutdown(store)
        result=sh.run(dict(request_id=str(uuid.uuid4()),wait_for_tasks=True,confirmation='SCHEDULED SHUTDOWN'))
        self.assertEqual(result['state'],'sent')
        self.assertEqual(calls,[False],'wait_for_tasks=True dispatches a non-forced shutdown')
    def test_wait_disabled_forces_shutdown_past_active_tasks(self):
        store=self.store();self.make_active_run(store);sh,calls=self.shutdown(store)
        result=sh.run(dict(request_id=str(uuid.uuid4()),wait_for_tasks=False,confirmation='SCHEDULED SHUTDOWN'))
        self.assertEqual(result['state'],'sent')
        self.assertEqual(calls,[True],'wait_for_tasks=False forces the shutdown')
    def test_waits_while_desktop_task_active(self):
        store=self.store();sh,calls=self.shutdown(store,current='active desktop task')
        result=sh.run(dict(request_id=str(uuid.uuid4()),wait_for_tasks=True,confirmation='SCHEDULED SHUTDOWN'))
        self.assertEqual(result['state'],'waiting')
        self.assertEqual(result['message'],'Waiting for the active desktop task.')
        self.assertEqual(calls,[])
    def test_idempotent_replay_does_not_redispatch(self):
        store=self.store();sh,calls=self.shutdown(store)
        rid=str(uuid.uuid4())
        r1=sh.run(dict(request_id=rid,wait_for_tasks=True,confirmation='SCHEDULED SHUTDOWN'))
        r2=sh.run(dict(request_id=rid,wait_for_tasks=True,confirmation='SCHEDULED SHUTDOWN'))
        self.assertEqual(r1['state'],'sent');self.assertEqual(r1,r2)
        self.assertEqual(calls,[False],'the shutdown is dispatched exactly once')
    def test_rejects_unconfirmed_shutdown(self):
        store=self.store();sh,calls=self.shutdown(store)
        with self.assertRaises(ValueError):sh.run(dict(request_id=str(uuid.uuid4()),wait_for_tasks=True,confirmation='NOT A SHUTDOWN'))
        self.assertEqual(calls,[])

class UnattendedGuardrailTests(StoreTests):
    """Nobody answers a scheduled run, so it must not wait for an answer, and a reply
    that ends on an unexecuted tool call is not a success."""
    BROKEN=('All four subagents are back. The headline is a new release, v1.2.3. '
            'Checking it myself before reporting. <tool_call>\n<function=todo_write>\n</function>\n</tool_call>')
    GOOD=('Checked v1.2.3 on its release page: two bugs fixed, '
          'nothing else changed. Notes added to notes.md.')
    def msg(self,text,ident):
        return [{'info':{'id':ident,'role':'assistant','finish':'stop','time':{'completed':1}},'parts':[{'type':'text','text':text}]}]
    def drive(self,polls,limit=0,interactive=False):
        """polls: one (permissions, questions, messages) entry per monitor cycle."""
        task=self.create();run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        if interactive:run['interactive']=True;self.store.update_run(run['id'],interactive=True)
        runtime=FakeRuntime(existing=True)
        class Controller:pass
        controller=Controller();controller.runtime=runtime;controller.current=None;controller.lock=threading.RLock()
        runner=s.OpenCodeRunner(controller,sleep=lambda _:None)
        log={'prompts':[],'answers':[],'denials':[]};queue=list(polls)
        def api(path,body=None,directory=None,timeout=None):
            if path=='/session':return {'id':'ses_test'}
            if path.endswith('/prompt_async'):log['prompts'].append(body);return None
            if path=='/permission':return queue[0][0] if queue else []
            if path=='/question':return queue[0][1] if queue else []
            if path.startswith('/question/'):log['answers'].append((path,body));return None
            if path.startswith('/session/ses_test/permissions/'):log['denials'].append((path,body));return None
            if path=='/session/status':return {}
            if path.startswith('/session/ses_test/message'):
                entry=queue.pop(0) if queue else ([],[],[]);return entry[2]
            raise AssertionError(path)
        runner.api=api;runner.idle=lambda:True;runner.global_sessions=lambda:[]
        with patch.object(s,'rpc',return_value={'running':[{'model':s.MODELS['muse']}]}),patch.object(s,'AUTO_RESOLVE_SECONDS',limit):
            runner.execute(self.store,run)
        return self.store.run(run['id']),log
    def test_stub_reply_gets_one_nudge_then_succeeds(self):
        run,log=self.drive([([],[],[]),([],[],self.msg(self.BROKEN,'msg_1')),([],[],self.msg(self.GOOD,'msg_2'))])
        self.assertEqual(run['state'],'succeeded');self.assertEqual(run['message'],'Task completed.')
        self.assertIn(self.GOOD,run['report']);self.assertNotIn('<tool_call>',run['report'])
        self.assertEqual(len(log['prompts']),2,'the stub gets exactly one nudge')
        self.assertEqual(log['prompts'][1]['parts'][0]['text'],s.NUDGE)
        self.assertEqual(log['prompts'][1]['model']['modelID'],s.MODELS['muse'],'the nudge stays on the task model')
    def test_stub_reply_twice_is_interrupted_not_succeeded(self):
        run,log=self.drive([([],[],[]),([],[],self.msg(self.BROKEN,'msg_1')),([],[],self.msg(self.BROKEN,'msg_2'))])
        self.assertEqual(run['state'],'interrupted');self.assertIn('literal tool call',run['message'])
        self.assertFalse(run['report'],'a stub is never pushed as this run\u2019s answer')
        self.assertEqual(len(log['prompts']),2)
    def test_pending_question_is_answered_from_its_own_option(self):
        question=[{'id':'que_1','sessionID':'ses_test','questions':[{'question':'How should I proceed?','options':[{'label':'Use four subagents (Recommended)'},{'label':'Abort'}]}]}]
        run,log=self.drive([([],question,[]),([],[],self.msg(self.GOOD,'msg_1'))],limit=0)
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(log['answers'][0][1],{'answers':[['Use four subagents (Recommended)']]})
        self.assertIn('Unattended auto-resolve',run['message'])
        self.assertIn('unattended run',log['prompts'][0]['system'],'a scheduled run is told not to ask')
    def test_pending_permission_is_denied_and_the_run_continues(self):
        permission=[{'id':'per_1','sessionID':'ses_test','permission':'external_directory'}]
        run,log=self.drive([(permission,[],[]),([],[],self.msg(self.GOOD,'msg_1'))])
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(log['denials'][0][1],{'response':'reject'})
        self.assertIn('approval(s) denied',run['message'])
    def test_interactive_reply_may_still_ask(self):
        run,log=self.drive([([],[],self.msg(self.GOOD,'msg_1'))],interactive=True)
        self.assertEqual(run['state'],'succeeded')
        self.assertNotIn('unattended run',log['prompts'][0]['system'])
    def test_antml_tool_call_gets_nudge_then_succeeds(self):
        broken=('Verification results:\n\n1. A finding.\n\n<atem:function_calls>\n'
                '<atem:invoke name="bash">\n<atem:parameter name="command">echo hi</atem:parameter>\n'
                '</atem:invoke>\n</atem:function_calls>')
        run,log=self.drive([([],[],[]),([],[],self.msg(broken,'msg_1')),([],[],self.msg(self.GOOD,'msg_2'))])
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(len(log['prompts']),2,'AntML markup must trigger the same nudge as OpenCode markup')
        self.assertNotIn('<atem:',run['report'])
    def test_report_cleanup_removes_only_tool_markup(self):
        # Reasoning-looking prose is kept verbatim; only literal tool-call
        # blocks/tags are stripped. A search for reasoning words would discard
        # good reports over words such as "self-rewriting".
        raw=('Final report for part 3. Space is tight. Keep it concise — '
             'Must end with a complete final answer.# Part 3 — 2026-01-02\n\n'
             '**Finding:** keep this.')
        self.assertEqual(s.clean_report_text(raw),raw)
        probe=('Verification results:\n\n1. **Release confirmed.**\n'
               '   I still need the file names. Grep the saved copy. One bash grep.\n\n'
               '<atem:function_calls>\n<atem:invoke name="bash">\n'
               '<atem:parameter name="command">echo hi</atem:parameter>\n'
               '</atem:invoke>\n</atem:function_calls>')
        cleaned=s.clean_report_text(probe)
        self.assertIn('Verification results:',cleaned)
        self.assertIn('**Release confirmed.**',cleaned)
        self.assertIn('I still need',cleaned,'planning prose is kept; only tool markup is stripped')
        self.assertNotIn('<atem:',cleaned)
        ordinary='Verification results:\n\n1. I need to read the page carefully.\n\n```text\nI need to grep this example\n```'
        self.assertEqual(s.clean_report_text(ordinary),ordinary,'ordinary findings and fenced examples stay intact')
    def test_snapshot_preserves_report_text(self):
        task=self.create();run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        raw='Final report. Space is tight. Keep it concise.# Part 3\n\nFinding'
        self.store.update_run(run['id'],report=raw,state='succeeded')
        presented=self.store.snapshot()['runs'][0]['report']
        self.assertEqual(presented,raw,'snapshots must not rewrite report text')
        self.assertEqual(self.store.run(run['id'])['report'],raw,'the durable record remains unchanged')
    def test_reasoning_prefixed_text_is_accepted_without_nudge(self):
        reasoning=('All 12 checked. Final report — concise, covering the changes, open points, and cleanup. '
                   'The report is the final message.# Weekly check — nothing open\n\n'
                   '**Finding:** keep this.')
        run,log=self.drive([([],[],[]),([],[],self.msg(reasoning,'msg_1'))])
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(len(log['prompts']),1,'reasoning-looking prose must not trigger a regeneration')
        self.assertEqual(run['report'],reasoning,'the accepted final text is stored unchanged')
    def test_valid_report_is_stored_unchanged(self):
        raw='# Part 3 — 2026-01-02\n\n**Finding:** keep this.'
        run,log=self.drive([([],[],[]),([],[],self.msg(raw,'msg_1'))])
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(run['report'],raw,'valid final text must not be rewritten')
    def test_final_validator_only_rejects_tool_markup(self):
        # Reasoning-looking prose is final now; only literal tool markup rejects.
        self.assertTrue(s.report_is_final('Final report for part 3. Space is tight. Keep it concise.# Part 3\n\nFinding'))
        self.assertTrue(s.report_is_final('All 12 checked. Final report — concise, covering the changes. The report is the final message.# Weekly check\n\nFinding'))
        self.assertTrue(s.report_is_final('Verification results:\n\n1. Finding.\n   I still need files. Grep the saved copy. One bash grep.'))
        self.assertFalse(s.report_is_final('Verification results:\n\n<atem:invoke name="bash">\n</atem:invoke>'))
        self.assertTrue(s.report_is_final('```text\n<tool_call>example</tool_call>\n```'),'fenced examples are not live tool calls')
        self.assertTrue(s.report_is_final('Nothing new today.'))
    def test_final_validator_accepts_ordinary_words(self):
        # "Cleanup done", "final summary" or the "writing " in "self-rewriting"
        # do not make a finished report unfinished.
        first='Cleanup done. Final summary:\n\n# Weekly summary — 2026-01-02\n\nThree points; the self-rewriting notes are new.'
        retry='# Weekly summary — 2026-01-02\n\nThree points; the self-rewriting notes are new.'
        self.assertTrue(s.report_is_final(first))
        self.assertTrue(s.report_is_final(retry))
    def test_scheduled_prompt_requires_brief_clean_final_report(self):
        rules=s.run_rules(False,'muse')
        for text in (rules,s.NUDGE):
            self.assertIn('clean, simple, and brief',text)
            self.assertIn('reasoning',text)
            self.assertIn('tool-call markup',text)
            # A model may quote tool-call grammar when it reports a bug in it, so
            # every scheduled prompt must forbid pasting examples.
            self.assertIn('Never paste raw tool-call examples',text)
            self.assertIn('words only',text)
            self.assertIn('<invoke>',text)
            self.assertIn('<parameter>',text)
    def test_dsh_final_instruction_forbids_raw_tool_call_examples(self):
        rv=module('report_validation','report_validation.py')
        self.assertIn('Never paste raw tool-call examples',rv.FINAL_REPORT_INSTRUCTION)
        self.assertIn('words only',rv.FINAL_REPORT_INSTRUCTION)

    def test_report_validator_and_auto_answer(self):
        self.assertFalse(s.report_is_final(self.BROKEN));self.assertFalse(s.report_is_final('   \n '))
        self.assertFalse(s.report_is_final('<function=bash>\n</function>'))
        self.assertTrue(s.report_is_final('Nothing new today.'))
        self.assertTrue(s.report_is_final(self.GOOD))
        self.assertEqual(s.auto_answer([{'options':[{'label':'A'},{'label':'B'}]}]),[['A']])
        self.assertEqual(s.auto_answer([{'options':['Plain first option']}]),[['Plain first option']])
        self.assertEqual(len(s.auto_answer([{},{}])),2)
        self.assertIn('Unattended scheduled run',s.auto_answer([{}])[0][0])
        self.assertIn('question tool',s.UNATTENDED)

class ScheduledTaggingTests(unittest.TestCase):
    """Stage-5 scheduled-session tagging (2026-12-12): the browser-tools
    OpenCode adapter ratchets tagged sessions to the unattended posture."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = str(Path(self.tmp.name) / 'scheduled-sessions.json')
    def tearDown(self):
        self.tmp.cleanup()
    def test_tag_writes_entry_and_untag_removes_it(self):
        s.tag_scheduled_session('sess-1', 'task-9', 'Daily summary', registry_path=self.reg, ttl=3600)
        data = json.loads(Path(self.reg).read_text(encoding='utf-8'))
        self.assertIn('sess-1', data)
        e = data['sess-1']
        self.assertEqual(e['taskId'], 'task-9')
        self.assertEqual(e['title'], 'Daily summary')
        self.assertAlmostEqual(e['expiresAt'] - e['startedAt'], 3600, delta=5)
        s.untag_scheduled_session('sess-1', registry_path=self.reg)
        self.assertEqual(json.loads(Path(self.reg).read_text(encoding='utf-8')), {})
    def test_untag_missing_session_is_noop(self):
        s.tag_scheduled_session('sess-2', 't', 'x', registry_path=self.reg)
        s.untag_scheduled_session('nope', registry_path=self.reg)
        data = json.loads(Path(self.reg).read_text(encoding='utf-8'))
        self.assertIn('sess-2', data)  # only the tagged session is removed
    def test_corrupt_or_missing_registry_reads_empty(self):
        self.assertEqual(s._read_scheduled_registry(self.reg), {})  # missing
        Path(self.reg).write_text('{not json', encoding='utf-8')
        self.assertEqual(s._read_scheduled_registry(self.reg), {})  # corrupt -> fail open
    def test_multiple_sessions_coexist(self):
        s.tag_scheduled_session('a', 't1', 'A', registry_path=self.reg)
        s.tag_scheduled_session('b', 't2', 'B', registry_path=self.reg)
        data = json.loads(Path(self.reg).read_text(encoding='utf-8'))
        self.assertEqual(set(data), {'a', 'b'})
    def test_default_registry_path_is_browser_tools_dir(self):
        self.assertTrue(s.SCHEDULED_SESSION_REGISTRY.replace('\\', '/').endswith('/browser-tools/scheduled-sessions.json'))
        self.assertEqual(s.SCHEDULED_TAG_TTL_SECONDS, 6 * 3600)

if __name__=='__main__':unittest.main(verbosity=2)
