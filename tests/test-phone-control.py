import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, MagicMock
import urllib.request
import urllib.error
import uuid
from under_test import APP

spec = importlib.util.spec_from_file_location('phone_control', APP/'phone-control.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class FakeRuntime:
    def __init__(self): self.calls = []; self.failure = False; self.hold = None
    def record(self, *args):
        self.calls.append(args)
        if self.hold: self.hold.wait(3)
        if self.failure: raise RuntimeError('Deliberate failure')
    def start(self, model): self.record('start', model)
    def stop(self): self.record('stop')
    def chat(self): self.record('chat')
    def stop_chat(self): self.record('stop_chat')
    def serve_route(self): return False
    def reboot(self): self.record('reboot')
    def shutdown(self): self.record('shutdown')


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = FakeRuntime()
        self.path = Path(self.temp.name) / 'jobs.json'
        self.c = m.Controller(self.runtime, self.path)
    def tearDown(self):
        if self.runtime.hold: self.runtime.hold.set()
        self.c.pool.shutdown()
        self.temp.cleanup()
    def body(self, action='start', **kwargs): return dict(action=action, model='muse', request_id=str(uuid.uuid4()), **kwargs)
    def wait(self, job):
        deadline = time.monotonic() + 4
        # Power jobs never claim the lock, so wait on the submitted job's own state too.
        while (self.c.current or self.c.jobs[job['id']]['state'] in ('running', 'sent')) and time.monotonic() < deadline: time.sleep(.01)
        return self.c.jobs[job['id']]
    def test_start(self):
        job=self.wait(self.c.submit(self.body()));self.assertEqual(job['state'],'done');self.assertEqual(self.runtime.calls,[('start','muse')])
    def test_restart_order(self):
        self.wait(self.c.submit(self.body('stop',confirmation='STOP MODELS')));self.wait(self.c.submit(self.body('start')));self.assertEqual(self.runtime.calls,[('stop',),('start','muse')])
    def test_opencode_actions_do_not_control_models(self):
        self.assertEqual(self.wait(self.c.submit(self.body('chat_start')))['state'],'done')
        self.assertEqual(self.wait(self.c.submit(self.body('chat_stop',confirmation='STOP OPENCODE')))['state'],'done')
        self.assertEqual(self.runtime.calls,[('chat',),('stop_chat',)])
    def test_priority_stop_preempts_schedule_lock(self):
        self.c.current='schedule:active'
        job=self.c.submit(self.body('chat_stop',confirmation='STOP OPENCODE'));self.c.current=None
        self.assertEqual(self.wait(job)['state'],'done')
        self.assertEqual(self.runtime.calls,[('stop_chat',)])
    def test_relay_start_passes_schedule_lock(self):
        # 2026-12-06: the delegate relay's own START carries relay:true so the
        # schedule sentinel cannot deadlock it (the failed-scheduled-batch bug).
        self.c.current='schedule:active'
        job=self.c.submit(self.body('start',relay=True));self.c.current=None
        self.assertEqual(self.wait(job)['state'],'done')
        self.assertEqual(self.runtime.calls,[('start','muse')])
    def test_quiet_restart_is_marked_so_that_the_phone_hears_only_of_failures(self):
        self.assertTrue(self.wait(self.c.submit(self.body('start',quiet=True)))['no_op'])
        self.assertNotIn('no_op',self.wait(self.c.submit(self.body('start'))))
        with patch.object(self.runtime,'start',side_effect=RuntimeError('no')):job=self.wait(self.c.submit(self.body('start',quiet=True)))
        self.assertEqual((job['state'],job.get('no_op')),('error',None))
    def test_plain_start_refused_under_schedule_lock(self):
        # The guard still refuses a plain (phone-tap) start mid-run.
        self.c.current='schedule:active'
        with self.assertRaises(m.Problem):self.c.submit(self.body('start'))
        self.c.current=None
    def test_relay_start_refused_under_other_job(self):
        # The marker overrides the schedule sentinel only, never a real in-flight job.
        self.runtime.hold=threading.Event();self.c.submit(self.body())
        with self.assertRaises(m.Problem):self.c.submit(self.body('start',relay=True))
        self.runtime.hold.set()
    @patch.object(m, 'LOCK', Path('no-lock-here'))
    def test_chat_reuses_running_service_and_notifier(self):
        runtime=m.Runtime()
        notifier=MagicMock();notifier.info={'cmdline':['python',str(m.ROOT/'notify-watcher.py')]}
        with patch.object(m,'listening',return_value=True),patch.object(m,'request',return_value={'healthy':True}),patch.object(m.psutil,'process_iter',return_value=[notifier]),patch.object(runtime,'launch') as launch,patch.object(m.subprocess,'run') as run,patch.object(runtime,'start') as start:
            run.return_value.returncode=0
            runtime.chat()
            launch.assert_not_called();start.assert_not_called()
            self.assertEqual(run.call_args.args[0][-3:],['--bg','--https=8443','http://127.0.0.1:4096'])
    def test_notifier_with_older_code_is_replaced(self):
        runtime=m.Runtime();changed=max((m.ROOT/name).stat().st_mtime for name in ('notify-watcher.py','desktop-notifications.py'))
        for started,replaced in ((changed-60,True),(changed+60,False)):
            notifier=MagicMock();notifier.info={'cmdline':['python',str(m.ROOT/'notify-watcher.py')],'create_time':started}
            with patch.object(m.psutil,'process_iter',return_value=[notifier]),patch.object(runtime,'launch') as launch:runtime.ensure_notifier()
            self.assertEqual((notifier.terminate.called,launch.called),(replaced,replaced))
    def test_chat_tailnet_failure_is_visible(self):
        runtime=m.Runtime()
        with patch.object(m,'listening',return_value=True),patch.object(m,'request',return_value={'healthy':True}),patch.object(m.psutil,'process_iter',return_value=[]),patch.object(runtime,'launch') as launch,patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=1
            with self.assertRaisesRegex(RuntimeError,'Tailscale'):runtime.chat()
            launch.assert_called_once_with('serve-notify.ps1')
    def test_chat_stop_forces_past_active_chat_and_preserves_model(self):
        runtime=m.Runtime()
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=123);conn.laddr.port=4096;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=123);proc.exe.return_value=str(Path.home()/'AppData/Roaming/npm/node_modules/opencode-ai/bin/opencode.exe');proc.cmdline.return_value=['opencode.exe','web','--port','4096'];proc.children.return_value=[]
        with patch.object(runtime,'idle') as idle,patch.object(runtime,'stop') as model_stop,patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m,'request') as request,patch.object(m.psutil,'wait_procs') as wait,patch.object(m,'listening',return_value=False),patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=0
            runtime.stop_chat()
            idle.assert_not_called();model_stop.assert_not_called();request.assert_not_called();wait.assert_called_once()
            proc.terminate.assert_called_once();run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-3:],['serve','--https=8443','off'])
    def test_chat_stop_accepts_headless_and_legacy_servers(self):
        for mode in ('serve', 'web'):
            with self.subTest(mode=mode):
                runtime=m.Runtime()
                conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=123);conn.laddr.port=4096;conn.laddr.ip='127.0.0.1'
                proc=MagicMock(pid=123);proc.exe.return_value=str(Path.home()/'AppData/Roaming/npm/node_modules/opencode-ai/bin/opencode.exe');proc.cmdline.return_value=['opencode.exe',mode,'--port','4096'];proc.children.return_value=[]
                with patch.object(runtime,'idle') as idle,patch.object(runtime,'stop') as model_stop,patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'wait_procs'),patch.object(m,'listening',return_value=False),patch.object(m.subprocess,'run') as run:
                    run.return_value.returncode=0
                    runtime.stop_chat()
                    idle.assert_not_called();proc.terminate.assert_called_once();model_stop.assert_not_called()
                    self.assertEqual(run.call_args.args[0][-3:],['serve','--https=8443','off'])
    def test_chat_stop_ignores_foreign_listener(self):
        runtime=m.Runtime()
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=123);conn.laddr.port=4096;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=123);proc.exe.return_value='C:\\other.exe';proc.cmdline.return_value=['other.exe'];proc.children.return_value=[]
        with patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'wait_procs') as wait,patch.object(m,'listening',return_value=False),patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=0
            runtime.stop_chat()
            proc.terminate.assert_not_called();wait.assert_not_called()
            self.assertEqual(run.call_args.args[0][-3:],['serve','--https=8443','off'])
    def test_chat_stop_tolerates_already_disabled_route(self):
        runtime=m.Runtime()
        with patch.object(m.psutil,'net_connections',return_value=[]),patch.object(m,'listening',return_value=False),patch.object(runtime,'serve_route',return_value=False),patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=1
            run.return_value.stderr=b'failed to remove web serve: handler does not exist'
            runtime.stop_chat()
            run.assert_called_once()
    def test_chat_stop_reports_route_that_survives(self):
        runtime=m.Runtime()
        with patch.object(m.psutil,'net_connections',return_value=[]),patch.object(m,'listening',return_value=False),patch.object(runtime,'serve_route',return_value=True),patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=1
            run.return_value.stderr=b'permission denied'
            with self.assertRaisesRegex(RuntimeError,'permission denied'):runtime.stop_chat()
    def kernel_hold_setup(self,port,pid,live):
        clock={'t':0.0}
        def monotonic():return clock['t']
        def sleep(s):clock['t']+=s
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=pid);conn.laddr.port=port;conn.laddr.ip='127.0.0.1'
        patches=[patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'pid_exists',return_value=live),patch.object(m.psutil,'wait_procs'),patch.object(m,'listening',return_value=True),patch.object(m.time,'monotonic',monotonic),patch.object(m.time,'sleep',sleep)]
        for p in patches:p.start()
        return clock,patches
    def test_chat_stop_waits_out_kernel_port_hold(self):
        runtime=m.Runtime()
        clock,patches=self.kernel_hold_setup(4096,5708,False)
        try:
            with patch.object(m.subprocess,'run') as run:
                run.return_value.returncode=0
                with self.assertRaisesRegex(RuntimeError,'still in use')as cm:runtime.stop_chat()
                self.assertIn('no live owning process',str(cm.exception))
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][-3:],['serve','--https=8443','off'])
                self.assertGreaterEqual(clock['t'],m.STOP_PORT_GRACE_S)
        finally:
            for p in reversed(patches):p.stop()
    def test_chat_stop_names_live_port_holder(self):
        runtime=m.Runtime()
        clock,patches=self.kernel_hold_setup(4096,5708,True)
        try:
            with patch.object(m.subprocess,'run')as run:
                run.return_value.returncode=0
                with self.assertRaisesRegex(RuntimeError,'holding PID 5708'):runtime.stop_chat()
                run.assert_called_once()
        finally:
            for p in reversed(patches):p.stop()
    def test_dsh_stop_waits_out_kernel_port_hold(self):
        runtime=m.Runtime()
        clock,patches=self.kernel_hold_setup(3081,7580,False)
        proc=MagicMock(pid=7580);proc.exe.return_value='C:\\Program Files\\nodejs\\node.exe';proc.cmdline.return_value=['node.exe','C:\\dsh\\lib\\bin.js','web','--port','3081'];proc.children.return_value=[]
        with patch.object(m.subprocess,'run'),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'process_iter',return_value=[]):
            with self.assertRaisesRegex(RuntimeError,'still in use')as cm:
                runtime.stop_dsh()
            self.assertIn('no live owning process',str(cm.exception))
            self.assertGreaterEqual(clock['t'],m.STOP_PORT_GRACE_S)
        for p in reversed(patches):p.stop()
    def test_dsh_stop_terminates_phone_proxy(self):
        runtime=m.Runtime()
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=7580);conn.laddr.port=3081;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=7580);proc.exe.return_value='C:\\Program Files\\nodejs\\node.exe';proc.cmdline.return_value=['node.exe','C:\\dsh\\lib\\bin.js','web','--port','3081'];proc.children.return_value=[]
        proxy=MagicMock(pid=1234);proxy.info={'name':'node.exe','cmdline':['node.exe','C:\\llm-control\\dsh-phone-proxy.mjs','8445']}
        foreign=MagicMock(pid=99);foreign.info={'name':'python.exe','cmdline':['python.exe','other.py']}
        with patch.object(m.subprocess,'run'),patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'wait_procs'),patch.object(m.psutil,'process_iter',return_value=[proxy,foreign]),patch.object(m,'listening',return_value=False):
            runtime.stop_dsh()
            proxy.terminate.assert_called_once();proc.terminate.assert_called_once()
    def test_dsh_stop_spares_a_model_engine_in_its_tree(self):
        # 2026-12-17: STOP DSH used to recursive-kill every descendant of the web
        # server, taking down a Magnitude engine that a chat session had launched
        # inside that tree. Only DSH-identified processes may be terminated.
        runtime=m.Runtime()
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=7580);conn.laddr.port=3081;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=7580);proc.exe.return_value='C:\\Program Files\\nodejs\\node.exe';proc.cmdline.return_value=['node.exe','C:\\dsh\\lib\\bin.js','web','--port','3081']
        engine=MagicMock(pid=4242);engine.info={'name':'magnitude-service.exe','cmdline':['magnitude-service.exe']}
        proc.children.return_value=[engine]
        with patch.object(m.subprocess,'run'),patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.psutil,'wait_procs'),patch.object(m,'listening',return_value=False):
            runtime.stop_dsh()
            proc.terminate.assert_called_once()
            engine.terminate.assert_not_called()
    def test_dsh_stop_kills_runners_but_not_foreign_nodes(self):
        runtime=m.Runtime()
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=7580);conn.laddr.port=3081;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=7580);proc.exe.return_value='C:\\Program Files\\nodejs\\node.exe';proc.cmdline.return_value=['node.exe','C:\\dsh\\lib\\bin.js','web','--port','3081']
        runner=MagicMock(pid=555);runner.info={'name':'node.exe','cmdline':['node.exe','C:\\npm\\node_modules\\@deepseek-ai\\dsh\\node_modules\\@deepseek-ai\\dsh-subprocess-local\\lib\\runner.js']}
        usernode=MagicMock(pid=666);usernode.info={'name':'node.exe','cmdline':['node.exe','C:\\scripts\\worker.js']}
        foreign=MagicMock(pid=99);foreign.info={'name':'python.exe','cmdline':['python.exe','other.py']}
        procs=[runner,usernode,foreign]
        with patch.object(m.subprocess,'run'),patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'process_iter',return_value=procs),patch.object(m.psutil,'wait_procs'),patch.object(m,'listening',return_value=False):
            runtime.stop_dsh()
            proc.terminate.assert_called_once()
            runner.terminate.assert_called_once()
            usernode.terminate.assert_not_called()
            foreign.terminate.assert_not_called()
    def test_dsh_may_end_by_itself_before_it_is_killed(self):
        runtime=m.Runtime();order=[]
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=7580);conn.laddr.port=3081;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=7580);proc.exe.return_value='C:\\Program Files\\nodejs\\node.exe';proc.cmdline.return_value=['node.exe','C:\\dsh\\lib\\bin.js','web','--port','3081']
        proc.terminate.side_effect=lambda:order.append('killed')
        for trouble in (None,m.subprocess.TimeoutExpired('node',20)):
            order.clear()
            def ask(command,**_):
                order.append(command[2:])
                if trouble:raise trouble
            with patch.object(m.subprocess,'run',side_effect=ask) as run,patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.psutil,'wait_procs'),patch.object(m,'listening',return_value=False):
                runtime.stop_dsh()
            self.assertTrue(Path(run.call_args.args[0][1]).is_file())
            self.assertEqual(order,[['7580','8'],'killed'])
    def test_dsh_start_ensures_phone_proxy(self):
        for web_up,proxy_up in ((False,False),(True,False),(True,True)):
            with self.subTest(web_up=web_up,proxy_up=proxy_up):
                runtime=m.Runtime()
                state={'web':web_up,'proxy':proxy_up};launched=[]
                def listening(port):
                    return state['web'] if port==3081 else state['proxy']
                def launch(script,*args):
                    launched.append(script)
                    if script=='serve-dsh-web.ps1':state['web']=True
                    if script=='serve-dsh-phone-proxy.ps1':state['proxy']=True
                    proc=MagicMock();proc.poll.return_value=None
                    return proc
                with patch.object(m,'listening',side_effect=listening),patch.object(runtime,'launch',side_effect=launch),patch.object(runtime,'ensure_notifier'):
                    marker=runtime.start_dsh()
                if web_up and proxy_up:
                    self.assertEqual(marker,'no-op');self.assertEqual(launched,[])
                else:
                    self.assertIsNone(marker)
                    self.assertIn('serve-dsh-phone-proxy.ps1',launched)
                    self.assertEqual('serve-dsh-web.ps1' in launched,not web_up)
    def test_status_rechecks_chat_and_route(self):
        self.c.snapshot={'chat':True,'chat_route':True,'opencode_activity':{'session':'busy'},'router':False}
        with patch.object(m,'listening',return_value=False):
            result=self.c.status()
        self.assertFalse(result['chat']);self.assertFalse(result['chat_route']);self.assertIsNone(result['opencode_activity'])
        with patch.object(m,'listening',return_value=True),patch.object(self.runtime,'serve_route',return_value=True):
            result=self.c.status()
        self.assertTrue(result['chat']);self.assertTrue(result['chat_route'])
    def test_duplicate_does_not_repeat(self):
        body=self.body();self.wait(self.c.submit(body));self.c.submit(body);self.assertEqual(len(self.runtime.calls),1)
    def test_duplicate_other_action_rejected(self):
        body=self.body();self.wait(self.c.submit(body));body['action']='chat'
        with self.assertRaises(m.Problem):self.c.submit(body)
    def test_conflicting_action_rejected(self):
        self.runtime.hold=threading.Event();self.c.submit(self.body())
        with self.assertRaises(m.Problem):self.c.submit(self.body('chat'))
    def test_busy_rejection_names_the_running_action(self):
        # The rejection names the action that is running, and the way out.
        self.runtime.hold=threading.Event()
        self.c.submit(self.body('start'))
        with self.assertRaises(m.Problem) as cm:
            self.c.submit(self.body('chat'))
        self.runtime.hold.set()
        message=str(cm.exception)
        self.assertIn('start',message)
        self.assertIn('priority',message.lower())
    def test_stop_preempts_busy_lock(self):
        self.runtime.hold=threading.Event()
        self.c.submit(self.body())
        job=self.c.submit(self.body('stop',confirmation='STOP MODELS'))
        self.runtime.hold.set()
        deadline=time.monotonic()+4
        while self.c.jobs[job['id']]['state']=='running' and time.monotonic()<deadline:time.sleep(.01)
        self.assertEqual(self.c.jobs[job['id']]['state'],'done')
        self.assertIn(('stop',),self.runtime.calls)
    def test_failure_releases_lock(self):
        self.runtime.failure=True;self.assertEqual(self.wait(self.c.submit(self.body()))['state'],'error');self.assertIsNone(self.c.current)
        self.runtime.failure=False;self.assertEqual(self.wait(self.c.submit(self.body('stop',confirmation='STOP MODELS')))['state'],'done')
    def test_reboot_requires_confirmation(self):
        with self.assertRaises(m.Problem):self.c.submit(self.body('reboot'))
        self.assertEqual(self.runtime.calls,[])
    def test_stop_requires_confirmation(self):
        with self.assertRaises(m.Problem):self.c.submit(self.body('stop'))
        with self.assertRaises(m.Problem):self.c.submit(self.body('stop',confirmation='STOP OPENCODE'))
        self.assertEqual(self.runtime.calls,[])
    def test_chat_stop_requires_confirmation(self):
        with self.assertRaises(m.Problem):self.c.submit(self.body('chat_stop'))
        self.assertEqual(self.runtime.calls,[])
    def test_power_off_confirmed_idempotent(self):
        with self.assertRaises(m.Problem):self.c.submit(self.body('shutdown'))
        body=self.body('shutdown',confirmation='SHUT DOWN DESKTOP')
        self.wait(self.c.submit(body));self.c.submit(body)
        self.assertEqual(self.runtime.calls,[('shutdown',)])
    def test_power_off_forces_without_hybrid_shutdown(self):
        runtime=m.Runtime()
        with patch.object(m,'listening',return_value=False),patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=0;runtime.shutdown()
            command=run.call_args.args[0]
            self.assertEqual(command[-4:],['/s','/t','0','/f']);self.assertNotIn('/hybrid',command)
    def test_power_off_forces_past_active_chat(self):
        runtime=m.Runtime()
        def response(port,path,headers=None):
            if path.startswith('/experimental/session'):return [{'directory':'C:\\Documents'}]
            if path=='/session/status':return {}
            return [{'id':'permission'}]
        with patch.object(m,'listening',return_value=True),patch.object(m,'request',side_effect=response),patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=0;runtime.shutdown()
            self.assertEqual(run.call_args.args[0][-4:],['/s','/t','0','/f'])
    def test_power_action_preempts_busy_lock(self):
        self.runtime.hold=threading.Event()
        self.c.submit(self.body())
        job=self.c.submit(self.body('reboot',confirmation='RESTART DESKTOP'))
        # The fake runtime holds up to 3 s per call, so allow past that.
        deadline=time.monotonic()+8
        while self.c.jobs[job['id']]['state'] in ('running','sent') and time.monotonic()<deadline:time.sleep(.01)
        self.assertEqual(self.c.jobs[job['id']]['state'],'done');self.assertEqual(self.runtime.calls[-1],('reboot',))
        self.runtime.hold.clear()
    def test_reboot_uses_injected_runner_once(self):
        body=self.body('reboot',confirmation='RESTART DESKTOP');self.wait(self.c.submit(body));self.c.submit(body);self.assertEqual(self.runtime.calls,[('reboot',)])
    def test_restart_recovers_journal_without_replay(self):
        self.path.write_text(json.dumps({'old':{'state':'running','action':'start','model':'muse','id':'old'}}))
        other=m.Controller(self.runtime,self.path)
        self.assertEqual(other.jobs['old']['state'],'interrupted');self.assertEqual(self.runtime.calls,[]);other.pool.shutdown()
    def test_invalid_input(self):
        for body in ({'action':'shell','model':'muse','request_id':str(uuid.uuid4())},{'action':'start','model':'next; shutdown','request_id':str(uuid.uuid4())},{'action':'stop','request_id':'bad'},{'action':'chat_stop','model':'muse','request_id':str(uuid.uuid4())}):
            with self.assertRaises(m.Problem):self.c.submit(body)
    def test_busy_model_rejected(self):
        runtime=m.Runtime()
        for gate in ({'phase':'workers','active_requests':0,'queued_requests':0},{'phase':'idle','active_requests':1,'queued_requests':0},{'phase':'idle','active_requests':0,'queued_requests':1}):
            with patch.object(runtime,'router',return_value=object()),patch.object(runtime,'gate',return_value=gate):
                with self.assertRaises(RuntimeError):runtime.idle()
    def test_foreign_process_not_claimed(self):
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=123);conn.laddr.port=8000;conn.laddr.ip='127.0.0.1'
        with patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process') as proc:
            proc.return_value.cmdline.return_value=['python','other-server.py']
            with self.assertRaises(RuntimeError):m.Runtime().router()
            proc.return_value.terminate.assert_not_called()
    def test_stop_forces_past_foreign_listener_and_router(self):
        runtime=m.Runtime()
        foreign_conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=123);foreign_conn.laddr.port=8000;foreign_conn.laddr.ip='127.0.0.1'
        router_conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=456);router_conn.laddr.port=8000;router_conn.laddr.ip='127.0.0.1'
        foreign=MagicMock(pid=123);foreign.cmdline.return_value=['python','-m','http.server','8000']
        router=MagicMock(pid=456);router.cmdline.return_value=['python',str(m.ROOT/'handoff-router.py'),'--config','x']
        calls={'n':0}
        def connections(kind=None):
            calls['n']+=1
            return [foreign_conn,router_conn] if calls['n']==1 else []
        with patch.object(runtime,'idle',side_effect=AssertionError('idle must not gate stop')),patch.object(m.psutil,'net_connections',side_effect=connections),patch.object(m.psutil,'Process',side_effect=lambda pid:{123:foreign,456:router}[pid]),patch.object(m,'listening',return_value=False),patch.object(m.time,'sleep'):
            runtime.stop()
        router.terminate.assert_called_once();foreign.terminate.assert_called_once()
    def test_stop_clears_a_foreign_listener(self):
        runtime=m.Runtime()
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=123);conn.laddr.port=8000;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=123);proc.cmdline.return_value=['python','-m','http.server','8000']
        responses=iter([[conn],[]])
        with patch.object(m.psutil,'net_connections',side_effect=lambda kind=None:next(responses,[])),patch.object(m.psutil,'Process',return_value=proc),patch.object(m,'listening',return_value=False),patch.object(m.time,'sleep'):
            runtime.stop()
        proc.terminate.assert_called_once()
    def test_stop_names_a_listener_it_cannot_terminate(self):
        # 2026-12-17: the retry loop only caught NoSuchProcess; an AccessDenied
        # listener killed the job with the cryptic "(pid=N)" (str of psutil's
        # exception). Now the stubborn pid and process name are reported.
        runtime=m.Runtime()
        clock={'t':0.0}
        conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=20120);conn.laddr.port=8001;conn.laddr.ip='127.0.0.1'
        proc=MagicMock(pid=20120);proc.name.return_value='llama-swap.exe';proc.cmdline.return_value=['llama-swap.exe','--config','x']
        proc.terminate.side_effect=m.psutil.AccessDenied(pid=20120)
        def monotonic():return clock['t']
        def sleep(s):clock['t']+=s
        with patch.object(m.psutil,'net_connections',return_value=[conn]),patch.object(m.psutil,'Process',return_value=proc),patch.object(m,'listening',return_value=False),patch.object(m.time,'monotonic',monotonic),patch.object(m.time,'sleep',sleep):
            with self.assertRaisesRegex(RuntimeError,'20120.*llama-swap')as cm:runtime.stop()
            self.assertIn('did not exit',str(cm.exception))
    # 2026-12-17 (cleanup phase): the stop-time Magnitude unload tests were removed
    # with the machinery -- stop() is now just the full-tree llama-swap teardown.
    def test_shutdown_command_only_mocked(self):
        with patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=0;m.Runtime().reboot()
            self.assertEqual(run.call_args.args[0][-4:],['/g','/t','0','/f'])
    def test_shutdown_failure_reported(self):
        with patch.object(m.subprocess,'run') as run:
            run.return_value.returncode=5;run.return_value.stderr=b'access denied'
            with self.assertRaisesRegex(RuntimeError,'refused'):m.Runtime().reboot()
    def test_start_gives_up_when_the_service_is_stopped_meanwhile(self):
        # Waiting on would block every other start for a quarter of an hour.
        runtime=object.__new__(m.Runtime);up=[True,True,False]
        with patch.object(runtime,'idle'),patch.object(runtime,'router',return_value=True),patch.object(runtime,'_loaded_llama_swap_model',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',return_value=False) as probe,patch.object(m,'listening',side_effect=lambda port:up.pop(0)),patch.object(m.time,'sleep'):
            with self.assertRaisesRegex(RuntimeError,'was stopped before the model was ready'):runtime.start('muse')
        launch.assert_not_called();self.assertEqual(probe.call_count,2)
    def test_start_waits_for_a_real_completion(self):
        # The gate is a real completion through the router, not backend health:
        # the serve layer answers /health while the pack is still loading, so a
        # health check would call a cold start ready after a few seconds.
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'router',return_value=None),patch.object(runtime,'_loaded_llama_swap_model',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',side_effect=[False,False,True]) as probe,patch.object(m,'listening',return_value=True),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=None
            runtime.start('qwen4')
            self.assertEqual(probe.call_count,3)
    def test_start_reports_when_model_never_serves(self):
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'router',return_value=None),patch.object(runtime,'_loaded_llama_swap_model',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',return_value=False),patch.object(m,'START_HEALTH_DEADLINE_S',0),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=None
            with self.assertRaisesRegex(RuntimeError,'still not serving'):runtime.start('qwen4')
    def test_start_switch_stops_the_loaded_stack_first(self):
        # Switching tears the running backend down completely before launching,
        # so that the new model finds the memory free.
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'_loaded_llama_swap_model',return_value='muse-glimmer'),patch.object(runtime,'_stop_llama_swap') as stack_stop,patch.object(runtime,'router',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',return_value=True),patch.object(m,'listening',return_value=True),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=None
            runtime.start('qwen4')
            stack_stop.assert_called_once()
    def test_start_same_model_does_not_tear_down_the_stack(self):
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'_loaded_llama_swap_model',return_value='qwen4-35b-a3b'),patch.object(runtime,'_stop_llama_swap') as stack_stop,patch.object(runtime,'router',return_value=object()),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',return_value=True),patch.object(m,'listening',return_value=True),patch.object(m.time,'sleep'):
            runtime.start('qwen4')
            stack_stop.assert_not_called()
            launch.assert_not_called()
    def test_stop_kills_the_whole_backend_tree(self):
        # terminate() on the router is NOT graceful -- the router's own tree
        # cleanup (finally block) never runs -- so the stack must be collected
        # here: gateway -> llama-swap -> serve layer -> engine.
        runtime=m.Runtime()
        router_conn=MagicMock(status=m.psutil.CONN_LISTEN,pid=456);router_conn.laddr.port=8000;router_conn.laddr.ip='127.0.0.1'
        router=MagicMock(pid=456);router.cmdline.return_value=['python',str(m.ROOT/'handoff-router.py')]
        swap=MagicMock(pid=789);serve=MagicMock(pid=321);engine=MagicMock(pid=654)
        router.children.return_value=[swap,serve,engine]
        responses=iter([[router_conn],[]])
        with patch.object(m.psutil,'net_connections',side_effect=lambda kind=None:next(responses,[])),patch.object(m.psutil,'Process',side_effect=lambda pid:{456:router,789:swap,321:serve,654:engine}[pid]),patch.object(m,'listening',return_value=False),patch.object(m.time,'sleep'):
            runtime.stop()
        for victim in (router,swap,serve,engine):
            victim.terminate.assert_called_once()
    def test_start_fails_when_launcher_exits(self):
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'router',return_value=None),patch.object(runtime,'launch') as launch,patch.object(m,'listening',return_value=False),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=1
            with self.assertRaisesRegex(RuntimeError,'launcher exited'):runtime.start('qwen4')
    def test_start_deepseek_is_a_normal_llama_swap_model(self):
        # 2026-12-17: the deepseek tile returns to the llama-swap roster (IQ2_XS on
        # strata-dsv41 0.1.59) -- start() takes the normal path: launch serve-swap
        # with -Preload dsv411214 (the registry key PRELOAD_KEY maps the 'deepseek'
        # card key onto) and gate the job on a real completion through the router
        # (never backend health -- the 2026-12-04/12-17 rule). The verbatim card key
        # is not in serve-swap's ValidateSet ("Model launcher exited"); this
        # assertion pins the translation.
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'router',return_value=None),patch.object(runtime,'_loaded_llama_swap_model',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',side_effect=[False,True]) as probe,patch.object(m,'listening',return_value=True),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=None
            runtime.start('deepseek')
            launch.assert_called_once_with('serve-swap.ps1','-Preload','dsv411214','-RegisterOwner')
            probe.assert_called_with('deepseek-v4.1-flash-1214')
    def test_start_deepseek_stacks_like_other_models(self):
        # A switch onto deepseek tears the running stack down completely first (the
        # card's promise, 2026-12-17) -- no Magnitude-era gateway-keepalive special case.
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'_loaded_llama_swap_model',return_value='qwen4-35b-a3b'),patch.object(runtime,'_stop_llama_swap') as stack_stop,patch.object(runtime,'router',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',return_value=True),patch.object(m,'listening',return_value=True),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=None
            runtime.start('deepseek')
            stack_stop.assert_called_once()
    # 2026-12-17 (cleanup phase): test_free_backends_keeps_router_and_swap_alive was
    # removed with _free_llama_swap_backends (it existed only for the Magnitude
    # deepseek flow; a switch onto deepseek now takes the normal full-teardown path).
    def test_start_deepseek_reports_load_timeout(self):
        # 2026-12-17: the normal-path failure mode -- the completion probe never
        # passes within the deadline.
        runtime=m.Runtime()
        with patch.object(runtime,'idle'),patch.object(runtime,'router',return_value=None),patch.object(runtime,'_loaded_llama_swap_model',return_value=None),patch.object(runtime,'launch') as launch,patch.object(runtime,'_completion_probe_ok',return_value=False),patch.object(m,'START_HEALTH_DEADLINE_S',0),patch.object(m,'listening',return_value=True),patch.object(m.time,'sleep'):
            launch.return_value.poll.return_value=None
            with self.assertRaisesRegex(RuntimeError,'still not serving'):runtime.start('deepseek')
    @unittest.skipUnless((m.ROOT/'serve-swap.ps1').exists(),'the model launcher is not part of this project')
    def test_preload_key_namespaces_match_serve_swap_validate_set(self):
        # The card key 'deepseek' passed through as -Preload would die on
        # serve-swap's ValidateSet. Pin both namespaces against the real ps1 set and
        # against each other so a future rename cannot silently reopen the hole.
        text=(m.ROOT/'serve-swap.ps1').read_text(encoding='utf-8',errors='replace')
        line=next(ln for ln in text.splitlines() if 'ValidateSet(' in ln)
        allowed={tok.strip().strip("'\"") for tok in line.split('ValidateSet(')[1].split(')')[0].split(',')}
        self.assertEqual(set(m.PRELOAD_KEY),set(m.MODELS))
        self.assertTrue(set(m.PRELOAD_KEY.values())<=allowed,sorted(set(m.PRELOAD_KEY.values())-allowed))
        self.assertEqual(m.PRELOAD_KEY['deepseek'],m.PRELOAD_KEY['dsv411214'])
        self.assertEqual(m.MODELS['deepseek'],m.MODELS['dsv411214'])
    def test_start_scheduled_translates_the_registry_key_for_preload(self):
        runtime=m.Runtime()
        with patch.object(runtime,'router',side_effect=[None,object()]),patch.object(runtime,'launch') as launch,patch.object(m,'listening',return_value=True),patch.object(runtime,'gate',return_value={'scheduler_owner':'our-run'}),patch.object(m,'request') as request:
            launch.return_value.poll.return_value=None
            request.return_value={'healthy':True}
            runtime.start_scheduled('dsv411214','our-run')
            launch.assert_called_once_with('serve-swap.ps1','-Preload','dsv411214','-RegisterOwner','-SchedulerOwner','our-run')
            request.assert_called_with(8000,'/upstream/deepseek-v4.1-flash-1214/health',timeout=None)
    # 2026-12-17 (cleanup phase): the Magnitude service-launch AND direct
    # _ensure_magnitude_service tests were removed with the machinery.
    # 2026-12-17 (cleanup phase): the direct _ensure_magnitude_service tests were
    # removed with the machinery (see the comment below for the residency tests).
    # 2026-12-17 (cleanup phase): the Magnitude residency-gating AND direct
    # residency-flag tests were removed with the machinery.
    def test_scheduled_launch_does_not_touch_concurrent_service(self):
        runtime=m.Runtime()
        with patch.object(runtime,'router',side_effect=[None,object()]),patch.object(runtime,'launch') as launch,patch.object(m,'listening',return_value=True),patch.object(runtime,'gate',return_value={'scheduler_owner':'someone-else'}),patch.object(m,'request') as request:
            launch.return_value.poll.return_value=None
            with self.assertRaisesRegex(RuntimeError,'left untouched'):runtime.start_scheduled('dsv411214','our-run')
            request.assert_not_called()
    def test_http_boundaries(self):
        server=m.Server(('127.0.0.1',0),self.c,[])
        host='127.0.0.1:'+str(server.server_port);server.hosts.add(host)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def call(path='/api/action',body=None,**headers):
            raw=None if body is None else json.dumps(body).encode()
            req=urllib.request.Request('http://'+host+path,data=raw,headers=headers)
            try:
                with urllib.request.urlopen(req) as response:return response.status,json.loads(response.read())
            except urllib.error.HTTPError as exc:return exc.code,json.loads(exc.read())
        try:
            self.assertEqual(call('/api/status')[0],200)
            self.assertEqual(call(body=self.body())[0],403)
            headers={'Origin':'http://'+host,'X-Control-Token':self.c.csrf,'Content-Type':'application/json'}
            self.assertEqual(call(body=self.body(),**{**headers,'Origin':'http://evil.test'})[0],403)
            self.assertEqual(call(body=self.body(),**{**headers,'Host':'evil.test'})[0],403)
            self.assertEqual(call(body={'payload':'x'*5000},**headers)[0],413)
            body=self.body();code,job=call(body=body,**headers);self.assertEqual(code,202);self.wait(job)
            self.assertEqual(call('/api/jobs/'+body['request_id'])[1]['state'],'done')
            self.assertEqual(call('/api/jobs/missing')[0],404)
            self.assertEqual(call('/../state/handoff-key.txt')[0],404)
        finally:server.shutdown();server.server_close();thread.join()

    def test_laptop_routes_have_the_same_boundaries(self):
        runtime=MagicMock();runtime.start_dsh.return_value=None
        self.c.laptop=laptop=m.laptop_module.Laptop(Path(self.temp.name)/'laptop.json',runtime)
        server=m.Server(('127.0.0.1',0),self.c,[])
        host='127.0.0.1:'+str(server.server_port);server.hosts.add(host)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def call(path,body=None,**headers):
            req=urllib.request.Request('http://'+host+path,data=None if body is None else json.dumps(body).encode(),headers=headers)
            try:
                with urllib.request.urlopen(req) as response:return response.status,json.loads(response.read())
            except urllib.error.HTTPError as exc:return exc.code,json.loads(exc.read())
        try:
            # Only the open page counts as someone looking; the supervisor's and the notifier's checks do not.
            self.assertEqual(call('/api/status')[1]['laptop']['state'],'connecting');self.assertFalse(laptop.looking())
            call('/api/status?laptop=1');self.assertTrue(laptop.looking())
            headers={'Origin':'http://'+host,'X-Control-Token':self.c.csrf,'Content-Type':'application/json'}
            body=lambda action,**more:dict(action=action,model='muse',request_id=str(uuid.uuid4()),**more)
            route='/api/laptop-action'
            self.assertEqual(call(route,body('dsh_start'))[0],403)
            self.assertEqual(call(route,body('dsh_start'),**{**headers,'X-Control-Token':'x'})[0],403)
            self.assertEqual(call(route,body('dsh_start'),**{**headers,'Origin':'http://evil.test'})[0],403)
            self.assertEqual(call(route,body('dsh_start'),**{**headers,'Host':'evil.test'})[0],403)
            self.assertEqual(call(route,body('dsh_start',padding='x'*5000),**headers)[0],413)
            self.assertEqual(call(route,body('format'),**headers)[0],400)
            self.assertEqual(call(route,{**body('start'),'model':'muse & shutdown'},**headers)[0],400)
            code,reply=call(route,body('dsh_stop'),**headers);self.assertEqual((code,runtime.method_calls),(400,[]));self.assertIn('confirmed',reply['error'])
            self.assertEqual(call('/api/laptop-power',body('wake'),**headers)[0],404,'power is a laptop action like the others')
            request=body('dsh_start');self.assertEqual(call(route,request,**headers)[0],202)
            deadline=time.monotonic()+4
            while call('/api/jobs/'+request['request_id'])[1]['state']=='running' and time.monotonic()<deadline:time.sleep(.01)
            self.assertEqual(call('/api/jobs/'+request['request_id'])[1]['message'],'Laptop DSH ready.')
            self.assertEqual(call('/api/status')[1]['laptop']['job']['state'],'done')
            self.assertEqual(self.c.jobs,{},'laptop actions never occupy the desktop')
            self.assertIsNone(self.c.current)
        finally:server.shutdown();server.server_close();thread.join();laptop.pool.shutdown()
    def test_status_without_a_laptop(self):
        self.assertIsNone(self.c.status()['laptop'])


class Retention(unittest.TestCase):
    def test_it_is_called_once_an_hour_and_not_right_at_the_start(self):
        runtime = m.Runtime()
        with patch.object(m.subprocess, 'Popen') as started, patch.object(m.time, 'monotonic') as clock:
            clock.return_value = runtime.next_retention - 1
            self.assertFalse(runtime.retire_old_chats())
            clock.return_value += 2
            self.assertTrue(runtime.retire_old_chats())
            self.assertFalse(runtime.retire_old_chats())
            clock.return_value += 3601
            self.assertTrue(runtime.retire_old_chats())
        self.assertEqual(started.call_count, 2)
        self.assertTrue(started.call_args.args[0][1].endswith('chat-retention.py'))


class OwnerLock(unittest.TestCase):
    """The lock in front of the pages. Without it, everything is as before."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.live = Path(self.folder.name)/'live'
        self.live.mkdir()
        patcher = patch.object(m, 'LOCK', Path(self.folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def switch(self, text):
        (self.live/'live.json').write_text(text if isinstance(text, str) else json.dumps(text), encoding='utf-8')

    def test_not_installed_or_off_shares_the_service_itself(self):
        self.assertEqual(m.door('opencode', 4096), 4096)
        self.switch({'on': False, 'doors': {'opencode': 4123}})
        self.assertEqual(m.door('opencode', 4096), 4096)

    def test_on_shares_the_lock(self):
        self.switch({'on': True, 'port': 4120, 'doors': {'opencode': 4123}})
        self.assertEqual(m.door('opencode', 4096), 4123)

    def test_unreadable_or_without_an_address_shares_nothing(self):
        for text in ('', '{"on": tr', 'null', '[]', '{}', '{"on": "false"}', '{"on": true}', '{"on": true, "doors": {"dsh": 4121}}'):
            self.switch(text)
            with self.assertRaises(RuntimeError, msg=text):
                m.door('opencode', 4096)

    def test_the_program_is_started_only_while_the_lock_is_on_and_it_is_missing(self):
        runtime = m.Runtime(self.folder.name)
        with patch.object(m.subprocess, 'Popen') as start, patch.object(m, 'listening', return_value=False) as up:
            self.assertFalse(runtime.ensure_lock())
            self.switch({'on': False, 'port': 4120})
            self.assertFalse(runtime.ensure_lock())
            self.switch('{"on": tr')
            self.assertFalse(runtime.ensure_lock())
            start.assert_not_called()
            self.switch({'on': True, 'port': 4120})
            self.assertTrue(runtime.ensure_lock())
            self.assertEqual(start.call_args.args[0][1:], [str(Path(self.folder.name)/'app'/'live.mjs'), str(self.live)])
            up.return_value = True
            self.assertFalse(runtime.ensure_lock())
            self.assertEqual(start.call_count, 1)


if __name__=='__main__':unittest.main(verbosity=2)
