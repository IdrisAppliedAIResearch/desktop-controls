import importlib.util
from pathlib import Path
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch
from under_test import APP

spec=importlib.util.spec_from_file_location('schedules',APP/'phone-schedules.py')
s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.now=1790890000
        self.store=s.Schedules(Path(self.temp.name)/'tasks.db',clock=lambda:self.now)
        self.task=self.store.mutate({'action':'create','request_id':str(uuid.uuid4()),'title':'Chat fixture','prompt':'Scheduled assignment','directory':self.temp.name,'model':'muse','schedule':{'type':'interval','minutes':60}})
        self.calls=[];self.messages=[];self.permissions=[];self.questions=[]
        class Runtime:
            def router(_):return None
            def start_scheduled(_,model,owner):pass
            def stop_scheduled(_,owner,serial):return True
            def gate(_):return {'request_serial':1}
        class Controller:pass
        c=Controller();c.runtime=Runtime();c.current=None;c.lock=threading.RLock()
        self.runner=s.OpenCodeRunner(c,sleep=lambda _:None);self.runner.api=self.api;self.runner.idle=lambda:True;self.runner.global_sessions=lambda:[];self.runner.ensure_chat=lambda:None;self.store.runner=self.runner
    def tearDown(self):self.store.db.close();self.temp.cleanup()
    def api(self,path,body=None,directory=None,**extra):
        self.calls.append((path,body))
        if path=='/session':return {'id':'ses_fixture'}
        if path.endswith('/prompt_async'):
            self.assertNotIn('tools',body,'Normal OpenCode tool capabilities must remain enabled')
            i=len(self.messages)
            self.messages.extend([{'info':{'id':'msg_user'+str(i),'role':'user','time':{'created':i}},'parts':body['parts']}, {'info':{'id':'msg_assistant'+str(i),'role':'assistant','finish':'stop','time':{'created':i+1,'completed':1}},'parts':[{'type':'text','text':'Reply '+str(i)}]}]);return None
        if '/message?' in path:return self.messages
        if path=='/permission':return self.permissions
        if path=='/question':return self.questions
        if path=='/session/status':return {}
        if '/permissions/' in path or '/question/' in path:return True
        if path.endswith('/abort'):return True
        if path.endswith('/summarize'):
            self.assertEqual(False,body['auto'],'manual compaction must not request auto-continuation')
            return True
        raise AssertionError(path)
    def run_now(self):
        self.now+=1;run=self.store.mutate({'action':'run_now','id':self.task['id'],'request_id':str(uuid.uuid4())});self.runner.execute(self.store,run);return self.store.run(run['id'])
    def test_monitor_timeout_reconnects_without_replay(self):
        original=self.api;failed=[False];observed=[]
        def unreliable(path,body=None,directory=None):
            if path=='/session/status' and not failed[0]:
                failed[0]=True;raise TimeoutError('timed out')
            return original(path,body,directory)
        self.runner.api=unreliable
        self.runner.sleep=lambda _:observed.append(self.store.snapshot()['runs'][0])
        run=self.run_now()
        self.assertEqual(run['state'],'succeeded')
        self.assertEqual(len([c for c in self.calls if c[0].endswith('/prompt_async')]),1)
        self.assertEqual(observed[0]['state'],'running')
        self.assertIn('Reconnecting',observed[0]['message'])
        self.assertIsNone(run.get('monitor_error'))
    def test_incomplete_tool_turn_never_completed(self):
        original=self.api
        def denied(path,body=None,directory=None):
            result=original(path,body,directory)
            if '/message?' in path:
                result[-1]['info']['finish']='tool-calls'
            return result
        self.runner.api=denied
        run=self.run_now();self.assertEqual(run['state'],'interrupted');self.assertIsNone(run['report'])
        self.assertIn('before a final response',run['message'])
    def test_truncated_response_never_completed(self):
        original=self.api
        def truncated(path,body=None,directory=None):
            result=original(path,body,directory)
            if '/message?' in path:result[-1]['info']['finish']='length'
            return result
        self.runner.api=truncated
        self.assertEqual(self.run_now()['state'],'interrupted')

    def test_two_tasks_cannot_use_model_concurrently(self):
        first=self.store.mutate({'action':'run_now','id':self.task['id'],'request_id':str(uuid.uuid4())})
        second_task=self.store.mutate({'action':'create','request_id':str(uuid.uuid4()),'title':'Second task','prompt':'Second assignment','directory':self.temp.name,'model':'muse','schedule':{'type':'interval','minutes':60}})
        second=self.store.mutate({'action':'run_now','id':second_task['id'],'request_id':str(uuid.uuid4())})
        entered=threading.Event();release=threading.Event();original=self.api
        def busy(path,body=None,directory=None):
            if path=='/session/status' and not entered.is_set():
                entered.set();assert release.wait(5)
            return original(path,body,directory)
        self.runner.api=busy
        worker=threading.Thread(target=self.runner.execute,args=(self.store,first))
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            self.assertFalse(self.runner.ready(second))
            self.runner.execute(self.store,second)
            self.assertEqual(self.store.run(second['id'])['state'],'queued')
            self.assertEqual(len([c for c in self.calls if c[0].endswith('/prompt_async')]),1)
        finally:release.set();worker.join(5)
        self.assertFalse(worker.is_alive())
        self.runner.execute(self.store,second)
        self.assertEqual(self.store.run(first['id'])['state'],'succeeded')
        self.assertEqual(self.store.run(second['id'])['state'],'succeeded')
        self.assertEqual(len([c for c in self.calls if c[0].endswith('/prompt_async')]),2)

    def test_scheduled_runs_and_reply_share_one_session(self):
        first=self.run_now();self.assertEqual(first['state'],'succeeded')
        self.now+=1
        body={'action':'reply','id':self.task['id'],'request_id':str(uuid.uuid4()),'text':'Remember orchard-47.'}
        queued=self.store.mutate(body);self.assertEqual(self.store.mutate(body)['id'],queued['id'])
        self.runner.execute(self.store,queued)
        third=self.run_now()
        self.assertEqual(third['session_id'],first['session_id'])
        self.assertEqual(len([c for c in self.calls if c[0]=='/session']),1)
        self.assertEqual(len(self.store.conversation(self.task['id'])['messages']),6)
        self.assertEqual([m['parts'][0]['text'] for m in self.messages if m['info']['role']=='user'],['Scheduled assignment','Remember orchard-47.','Scheduled assignment'])
    def test_first_reply_can_create_saved_chat_before_schedule(self):
        body={'action':'reply','id':self.task['id'],'request_id':str(uuid.uuid4()),'text':'Hello'}
        queued=self.store.mutate(body);self.runner.execute(self.store,queued)
        self.assertEqual(self.store.task(self.task['id'])['session_id'],'ses_fixture')
        self.assertEqual(self.store.task(self.task['id'])['next_due'],self.task['next_due'])
    def test_chat_idempotency_and_busy_guard(self):
        body={'action':'reply','id':self.task['id'],'request_id':str(uuid.uuid4()),'text':'Hello'}
        queued=self.store.mutate(body)
        with self.assertRaises(ValueError):self.store.mutate({**body,'text':'different'})
        with self.assertRaises(ValueError):self.store.mutate({**body,'request_id':str(uuid.uuid4())})
        self.store.mutate({'action':'stop_run','id':self.task['id']})
        self.assertEqual(self.store.run(queued['id'])['state'],'cancelled')
        self.assertEqual(self.calls,[])
    def test_archive_hides_only_selected_task_and_its_runs(self):
        self.run_now();self.store.mutate({'action':'archive','id':self.task['id']})
        self.assertEqual(self.store.snapshot()['tasks'],[]);self.assertEqual(self.store.snapshot()['runs'],[])
        self.assertEqual(len(self.store.task_runs(self.task['id'])),1,'Archive is recoverable')
        with self.assertRaises(ValueError):self.store.conversation(self.task['id'])
    def test_permission_reply_cannot_target_other_chat(self):
        self.run_now();self.permissions=[{'id':'per_other','sessionID':'ses_other'},{'id':'per_own','sessionID':'ses_fixture'}]
        self.assertEqual(len(self.store.conversation(self.task['id'])['permissions']),1)
        with self.assertRaises(ValueError):self.store.mutate({'action':'permission','id':self.task['id'],'permission_id':'per_other','response':'once'})
        self.store.mutate({'action':'permission','id':self.task['id'],'permission_id':'per_own','response':'reject'})
        self.assertEqual(self.calls[-1],('/session/ses_fixture/permissions/per_own',{'response':'reject'}))
    def test_question_and_history_pagination(self):
        self.run_now();self.questions=[{'id':'q_test','sessionID':'ses_fixture','questions':[{'question':'Which?'}]}]
        self.store.mutate({'action':'question','id':self.task['id'],'question_id':'q_test','answers':[['Blue']]})
        self.assertEqual(self.calls[-1],('/question/q_test/reply',{'answers':[['Blue']]}))
        self.store.conversation(self.task['id'],100,'msg_older')
        self.assertTrue(any('/message?limit=100&before=msg_older' in p for p,b in self.calls))
    def test_session_survives_store_restart_and_directory_cannot_change(self):
        self.run_now();other=s.Schedules(self.store.path)
        try:self.assertEqual(other.task(self.task['id'])['session_id'],'ses_fixture')
        finally:other.db.close()
        with self.assertRaises(ValueError):self.store.mutate({'action':'update','id':self.task['id'],'directory':str(Path(self.temp.name).parent)})

    def test_manual_compaction_guardrails_and_summarize_call(self):
        with self.assertRaises(ValueError):self.store.mutate({'action':'compact','id':self.task['id']})
        self.assertEqual(self.calls,[],'guard failures must not call OpenCode')
        self.run_now()
        with self.assertRaises(ValueError):self.store.mutate({'action':'compact','id':self.task['id']})
        self.runner.runtime.router=lambda:'http://127.0.0.1:8000'
        with patch.object(s,'rpc',return_value={'running':[]}):
            with self.assertRaises(ValueError):self.store.mutate({'action':'compact','id':self.task['id']})
        with patch.object(s,'rpc',return_value={'running':[{'model':'muse-glimmer'}]}):
            self.assertEqual(self.store.mutate({'action':'compact','id':self.task['id']}),{'compacted':True})
        path,body=self.calls[-1]
        self.assertEqual(path,'/session/ses_fixture/summarize')
        self.assertEqual(body,{'providerID':'unsloth-desktop','modelID':'muse-glimmer','auto':False})
        original=self.runner.api
        self.runner.api=lambda path,body=None,directory=None,**kw:({'ses_fixture':{'type':'busy'}} if path=='/session/status' else original(path,body,directory,**kw))
        with patch.object(s,'rpc',return_value={'running':[{'model':'muse-glimmer'}]}):
            with self.assertRaises(ValueError):self.store.mutate({'action':'compact','id':self.task['id']})
    def test_compact_waits_for_a_queued_reply(self):
        self.run_now()
        self.store.mutate({'action':'reply','id':self.task['id'],'request_id':str(uuid.uuid4()),'text':'Hello'})
        before=len(self.calls)
        with self.assertRaises(ValueError):self.store.mutate({'action':'compact','id':self.task['id']})
        self.assertEqual(self.calls[:before],self.calls)

if __name__=='__main__':unittest.main(verbosity=2)
