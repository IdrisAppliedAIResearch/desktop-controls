import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
import uuid
from under_test import APP

spec=importlib.util.spec_from_file_location('s',APP/'phone-schedules.py')
s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)

class CRUD(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.work=self.root/'workspace';self.work.mkdir()
        self.now=1790890000;self.store=s.Schedules(self.root/'schedules.sqlite3',clock=lambda:self.now)
    def tearDown(self):self.store.db.close();self.tmp.cleanup()
    def body(self,**kw):
        return dict(action='create',request_id=str(uuid.uuid4()),title='Task',prompt='Assignment',directory=str(self.work),model='muse',schedule={'type':'interval','minutes':60},**kw)
    def delete(self,task):return self.store.mutate({'action':'delete','id':task['id'],'confirmation':'delete-task-and-chat','expected_revision':task.get('revision',0)})
    def test_failed_create_and_cancel_do_not_write_rows_or_files(self):
        before={p.relative_to(self.root) for p in self.root.rglob('*')}
        for change in [{'directory':str(self.work/'missing')},{'title':' '},{'prompt':''},{'enabled':'yes'},{'schedule':{'type':'weekly','days':[],'time':'09:00'}},{'schedule':{'type':'daily','time':'12:00','timezone':'Invalid/Zone'}}]:
            with self.assertRaises((ValueError,KeyError)):self.store.mutate({**self.body(),**change})
        self.assertEqual(self.store.snapshot()['tasks'],[]);self.assertEqual(self.store.snapshot()['runs'],[])
        self.assertEqual(before,{p.relative_to(self.root) for p in self.root.rglob('*')});self.assertEqual(list(self.work.iterdir()),[])
    def test_create_retry_does_not_duplicate_and_edit_preserves_due(self):
        body=self.body();first=self.store.mutate(body);self.assertEqual(first,self.store.mutate(body));self.now+=100
        edit={'action':'update','id':first['id'],'title':'Revised','expected_revision':first['revision']}
        updated=self.store.mutate(edit);self.assertEqual(updated['next_due'],first['next_due']);self.assertEqual(updated,self.store.mutate(edit))
        self.assertEqual(len(self.store.snapshot()['tasks']),1)
        with self.assertRaises(ValueError):self.store.mutate({**edit,'title':'Stale overwrite'})
        self.assertEqual(list(self.work.iterdir()),[])
    def test_completed_once_can_edit_without_rescheduling(self):
        body=self.body();body['schedule']={'type':'once','at':s.datetime.fromtimestamp(self.now+60,s.timezone.utc).isoformat()}
        task=self.store.mutate(body);self.now+=61;self.store.tick();run=self.store.task_runs(task['id'])[0];self.store.update_run(run['id'],state='succeeded')
        updated=self.store.mutate({'action':'update','id':task['id'],'prompt':'Changed assignment'})
        self.assertFalse(updated['enabled']);self.assertIsNone(updated['next_due'])
    def test_create_paused_all_schedule_types(self):
        for schedule in [{'type':'daily','time':'09:00'},{'type':'weekly','time':'09:00','days':[0,6]},{'type':'interval','minutes':5},{'type':'once','at':s.datetime.fromtimestamp(self.now+60,s.timezone.utc).isoformat()}]:
            if schedule['type']=='once':schedule['at']=s.datetime.fromtimestamp(self.now+60,s.timezone.utc).isoformat()
            task=self.store.mutate({**self.body(),'schedule':schedule,'enabled':False});self.now+=100000;self.store.tick();self.assertEqual(self.store.task_runs(task['id']),[]);self.delete(task)
    def test_delete_busy_is_rejected_without_changing_task(self):
        task=self.store.mutate(self.body());run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        for action in [{'action':'update','id':task['id'],'title':'changed'},{'action':'delete','id':task['id'],'confirmation':'delete-task-and-chat'}]:
            with self.assertRaises(ValueError):self.store.mutate(action)
        self.assertEqual(self.store.task(task['id']),task);self.assertEqual(self.store.run(run['id'])['state'],'queued')
    def test_delete_removes_runs_retains_outputs_and_blocks_old_create_retry(self):
        body=self.body();task=self.store.mutate(body);self.work.joinpath('result.txt').write_text('Keep generated artifacts')
        run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())});self.store.update_run(run['id'],state='cancelled')
        self.assertTrue(self.delete(task)['deleted']);self.assertTrue(self.delete(task)['deleted'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM tasks').fetchone()[0],0);self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0],0)
        self.assertEqual(self.work.joinpath('result.txt').read_text(),'Keep generated artifacts')
        with self.assertRaises(ValueError):self.store.mutate(body)
    def test_partial_chat_delete_is_visible_paused_and_retryable_after_restart(self):
        task=self.store.mutate(self.body());self.store.save_session(task['id'],'ses_main')
        class Runner:
            fail=True
            def deletion_sessions(_,sessions):return {**sessions,'ses_child':str(self.work)}
            def delete_sessions(_,sessions):
                if _.fail:raise RuntimeError('Temporary chat service error')
        runner=Runner();self.store.runner=runner
        with self.assertRaises(RuntimeError):self.delete(task)
        failed=self.store.snapshot()['tasks'][0];self.assertTrue(failed['deleting']);self.assertFalse(failed['enabled']);self.assertIn('ses_child',failed['deletion_sessions'])
        with self.assertRaises(ValueError):self.store.mutate({'action':'reply','id':task['id'],'request_id':str(uuid.uuid4()),'text':'race'})
        self.now+=9999;self.store.tick();self.assertEqual(self.store.task_runs(task['id']),[])
        self.store.db.close();self.store=s.Schedules(self.root/'schedules.sqlite3',runner=runner,clock=lambda:self.now);runner.fail=False
        self.assertTrue(self.delete(task)['deleted']);self.assertEqual(self.store.snapshot()['tasks'],[])
    def test_shared_session_is_never_deleted(self):
        first=self.store.mutate(self.body());second=self.store.mutate(self.body());self.store.save_session(first['id'],'ses_shared');self.store.save_session(second['id'],'ses_shared')
        class Runner:
            def deletion_sessions(_,sessions):return sessions
            def delete_sessions(_,sessions):raise AssertionError('Must not delete shared session')
        self.store.runner=Runner()
        with self.assertRaisesRegex(RuntimeError,'shared'):self.delete(first)
        self.assertEqual(self.store.task(second['id'])['session_id'],'ses_shared')
    def test_repeated_crud_has_bounded_storage_and_no_sidecar_files(self):
        for _ in range(40):
            task=self.store.mutate({**self.body(),'prompt':'x'*100000});self.delete(task)
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.assertLess(self.store.path.stat().st_size,500000)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM tasks').fetchone()[0],0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0],0)
        self.assertEqual(list(self.work.iterdir()),[])
        self.assertTrue(all(p.name.startswith('schedules.sqlite3') or p==self.work for p in self.root.iterdir()))
    def test_stale_scheduler_pick_after_cancel_and_delete_never_starts_model(self):
        task=self.store.mutate(self.body());run=self.store.mutate({'action':'run_now','id':task['id'],'request_id':str(uuid.uuid4())})
        self.store.update_run(run['id'],state='cancelled');self.delete(task)
        class Controller:current=None;lock=threading.RLock();runtime=object()
        runner=s.OpenCodeRunner(Controller());runner.execute(self.store,run)

if __name__=='__main__':unittest.main(verbosity=2)
