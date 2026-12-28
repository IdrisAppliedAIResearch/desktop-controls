"""Persistent local OpenCode schedules. No browser or inference process owns the clock."""
import base64
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
import re
from pathlib import Path
from phone_settings import SETTINGS, sign_in
from report_validation import TOOL_MARKS, report_is_final
import sqlite3
import threading
import time
import uuid
from urllib.parse import quote
from zoneinfo import ZoneInfo

# 2026-12-04 retirement: 27B route deleted. 2026-12-05: qwen4 added - the daily
# scheduled tasks moved from flash-next onto Qwen4-35B-A3B (1.2M context, delegate_35b pool).
# 2026-12-23: delegate_35b retired; the scheduled tasks moved to muse-glimmer
# (delegate_muse pool, 5 x 300,000).
# 2026-12-17: dsv411214 returns (IQ2_XS pack on strata-dsv41 0.1.59) - both dicts re-add it.
# 2026-12-19: muse added (Muse Glimmer 1.5 30B NVFP4 on official Basalt 0.10.0; receipt muse-glimmer-registration-20261219\).
MODELS = {'qwen4': 'qwen4-35b-a3b', 'dsv411214': 'deepseek-v4.1-flash-1214', 'muse': 'muse-glimmer', 'mistral': 'mistral-5-nano'}  # 2026-12-23: 'next' (qwen3.8-flash-next) retired.
# DSH tasks run inside the DSH web harness (its sessions, subagents, and model
# switcher) instead of the OpenCode gateway. Models are served by llama-swap
# and loaded on demand; dsv41 + dsv41u ran the native vision tower in this
# deployment; 2026-12-16: dsv411214
# retired with the route (Magnitude IQ2_XXS verification). 2026-12-17: returns
# (IQ2_XS on strata 0.1.59; the card key in phone-control is 'deepseek', the
# schedule/runner key is 'dsv411214' -- phone-dsh-runner's banner dict keys on it).
DSH_MODELS = {'qwen4': 'qwen4-35b-a3b', 'dsv411214': 'deepseek-v4.1-flash-1214', 'muse': 'muse-glimmer', 'mistral': 'mistral-5-nano'}  # 2026-12-23: 'next' (qwen3.8-flash-next) retired.
DSH_PROVIDER = 'local'
ACTIVE = ('queued', 'starting', 'dispatching', 'running', 'needs_approval', 'finishing')

def request_key(value):
    if not isinstance(value,str):raise ValueError('A UUID request_id is required.')
    uuid.UUID(value)
    return value

def next_due(schedule, after):
    if not isinstance(schedule,dict):raise ValueError('schedule must be an object.')
    kind = schedule.get('type')
    if kind == 'once':
        at = datetime.fromisoformat(schedule['at'].replace('Z', '+00:00'))
        if at.tzinfo is None: raise ValueError('One-time schedules require a time-zone offset.')
        return at.timestamp() if at.timestamp() > after else None
    if kind == 'interval':
        minutes = schedule['minutes']
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 5 <= minutes <= 525600:
            raise ValueError('Intervals must be 5 minutes to one year.')
        return after + minutes * 60
    if kind not in ('daily', 'weekly'): raise ValueError('Use once, interval, daily, or weekly.')
    zone = ZoneInfo(schedule.get('timezone', SETTINGS['time_zone']))
    hour, minute = map(int, schedule['time'].split(':'))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59: raise ValueError('Invalid local time.')
    days = schedule.get('days') if kind == 'weekly' else list(range(7))
    if not isinstance(days, list) or not days or any(type(d) is not int or d not in range(7) for d in days):
        raise ValueError('Weekly days use Monday=0 through Sunday=6.')
    start = datetime.fromtimestamp(after, zone).date()
    for offset in range(9):
        day = start + timedelta(days=offset)
        if day.weekday() not in days: continue
        local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone, fold=0)
        stamp = local.timestamp()
        # Spring-forward gaps run at the corresponding valid time after the jump.
        # Fall-back runs once, at the first occurrence.
        if stamp > after: return stamp
    raise ValueError('Could not calculate the next occurrence.')

class TransientServiceError(RuntimeError):
    pass

def rpc(port, path, body=None, headers=None, timeout=15, method=None, missing_ok=False):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        conn.request(method or ('POST' if body is not None else 'GET'), path,
                     json.dumps(body).encode() if body is not None else None,
                     {'Content-Type': 'application/json', **sign_in(port), **(headers or {})})
        response = conn.getresponse(); raw = response.read()
        if response.status == 404 and missing_ok:return None
        if response.status in (408, 429, 500, 502, 503, 504): raise TransientServiceError(f'Local service temporarily unavailable (HTTP {response.status})')
        if response.status >= 300: raise RuntimeError(f'Local service returned HTTP {response.status}: {raw[:200].decode(errors="replace")}')
        return json.loads(raw) if raw else None
    finally: conn.close()

class Schedules:
    def __init__(self, path, runner=None, clock=time.time, single_process=False, dsh_runner=None):
        self.path, self.runner, self.dsh_runner, self.clock = Path(path), runner, dsh_runner, clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.process_lock = None
        if single_process:
            import msvcrt
            self.process_lock = self.path.with_suffix('.lock').open('a+b')
            self.process_lock.seek(0); self.process_lock.write(b'0'); self.process_lock.flush(); self.process_lock.seek(0)
            try: msvcrt.locking(self.process_lock.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:
                self.process_lock.close()
                raise RuntimeError('Another scheduler process already owns this queue.') from None
        self.lock = threading.RLock(); self.wake = threading.Event()
        self.delete_lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.execute('PRAGMA journal_size_limit=1048576')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, data TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, task_id TEXT, due REAL, state TEXT, data TEXT);
          CREATE UNIQUE INDEX IF NOT EXISTS occurrence ON runs(task_id,due);
          CREATE TABLE IF NOT EXISTS deleted_tasks(id TEXT PRIMARY KEY, deleted REAL NOT NULL);''')
        # A crash must never silently repeat a prompt that might have made changes.
        with self.db:
            for row in self.db.execute("SELECT * FROM runs WHERE state NOT IN ('queued','succeeded','failed','cancelled','interrupted')").fetchall():
                data = json.loads(row['data']); data.update(state='interrupted', finished=self.clock(),
                    message='Scheduler restarted. This run was not replayed; inspect its OpenCode session before retrying. Model left running for safety.')
                self._save_run(data)
        self.migrate_sessions()

    def runner_for(self, task):
        """The runner a task's runs and conversation flow through."""
        if isinstance(task, dict) and task.get('runner') == 'dsh':
            if not self.dsh_runner: raise ValueError('DSH tasks are not enabled on this device.')
            return self.dsh_runner
        return self.runner

    def migrate_sessions(self):
        with self.lock,self.db:
            for row in self.db.execute('SELECT data FROM tasks').fetchall():
                task=json.loads(row[0])
                if task.get('session_id'):continue
                prior=[r for r in self.task_runs(task['id']) if r.get('session_id')]
                if prior:task['session_id']=prior[-1]['session_id'];self._save_task(task)

    def _save_task(self, task):
        self.db.execute('INSERT OR REPLACE INTO tasks VALUES (?,?)', (task['id'], json.dumps(task)))

    def _save_run(self, run):
        self.db.execute('INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?)',
                        (run['id'], run['task_id'], run['due'], run['state'], json.dumps(run)))

    def update_run(self, ident, **values):
        with self.lock, self.db:
            row = self.db.execute('SELECT data FROM runs WHERE id=?', (ident,)).fetchone()
            data = json.loads(row[0]); data.update(values); self._save_run(data)
            return data

    def run(self, ident):
        with self.lock:
            row = self.db.execute('SELECT data FROM runs WHERE id=?', (ident,)).fetchone()
            if not row: raise ValueError('Run not found.')
            return json.loads(row[0])

    def snapshot(self):
        with self.lock:
            tasks = [json.loads(r[0]) for r in self.db.execute('SELECT data FROM tasks')]
            runs = [json.loads(r[0]) for r in self.db.execute('SELECT data FROM runs ORDER BY due DESC')]
        hidden={t['id'] for t in tasks if t.get('archived')}
        tasks=[t for t in tasks if t['id'] not in hidden]
        visible=[r for r in runs if r['task_id'] not in hidden and not r.get('conversation_id')]
        for root in visible:
            turns=[r for r in runs if r.get('conversation_id')==root['id']]
            if turns:
                root['latest_turn']=turns[0]
                root['conversation_state']=turns[0]['state']
        runs=visible[:100]
        # Preserve report text exactly as stored. Final-response validation happens
        # before a run is saved; snapshots never rewrite the durable transcript.
        return {'tasks': sorted(tasks, key=lambda t: (not t['enabled'], t.get('next_due') or float('inf'))),
                'runs': runs, 'timezone': SETTINGS['time_zone'], 'now': self.clock(),
                'default_directory':str(Path.home()/'Documents')}

    def mutate(self, body):
        action = body.get('action'); now = self.clock()
        if action == 'delete':return self.delete_task(body)
        if action in ('reply','stop_run','permission','question','compact'):return self.chat_action(body)
        with self.lock, self.db:
            ident = body.get('id')
            row = self.db.execute('SELECT data FROM tasks WHERE id=?', (ident,)).fetchone() if ident else None
            old = json.loads(row[0]) if row else None
            if action in ('create', 'update'):
                if action == 'update' and not old: raise ValueError('Task not found.')
                key = body.get('request_id')
                if action == 'create':
                    request_key(key)
                    if self.db.execute('SELECT 1 FROM deleted_tasks WHERE id=?',(key,)).fetchone():
                        raise ValueError('This task was deleted. Start a new task instead of retrying its old save.')
                    existing = self.db.execute('SELECT data FROM tasks WHERE id=?', (key,)).fetchone()
                    if existing:
                        previous=json.loads(existing[0])
                        incoming={**body}
                        if 'directory' in incoming:incoming['directory']=str(Path(incoming['directory']).resolve())
                        if any(incoming.get(k,previous.get(k))!=previous.get(k) for k in ('title','prompt','directory','model','schedule','enabled','runner')):
                            raise ValueError('This request_id already belongs to a different task. Use its ID to update it.')
                        return previous
                if old and (old.get('archived') or old.get('deleting')):raise ValueError('This task is archived or being deleted.')
                fields=('title','prompt','directory','model','schedule','enabled','runner','auto_resolve_seconds')
                # 2026-12-18: prompt-only updates are safe while a run is ACTIVE - the running agent
                # already holds its own task copy, and a task that rewrites its own prompt at the end
                # of a run does exactly this. Every other editable field still
                # requires the task to have no queued/active run.
                prompt_only=action=='update' and 'prompt' in body and set(k for k in fields if k in body)<= {'prompt'}
                if old and self._pending(ident) and not prompt_only:raise ValueError('Stop or finish this task’s queued or active run before editing it.')
                task = {**(old or {}), **{k:body[k] for k in fields if k in body}}
                task.setdefault('enabled',True)
                if type(task['enabled']) is not bool:raise ValueError('enabled must be true or false.')
                for field, limit in [('title',120),('prompt',200000)]:
                    if not isinstance(task.get(field), str) or not 1 <= len(task[field].strip()) <= limit: raise ValueError(f'{field} is required (maximum {limit} characters).')
                directory = Path(task.get('directory', ''))
                if not directory.is_absolute() or not directory.is_dir() or str(directory).startswith('\\\\'):
                    raise ValueError('Choose an existing local absolute working directory.')
                task['directory'] = str(directory.resolve())
                if old and old.get('session_id') and task['directory']!=old['directory']:
                    raise ValueError('This conversation belongs to its original folder. Create a new task to use another folder.')
                task.setdefault('model', 'muse')  # DSH agent default; 'next' retired 2026-12-23.
                task.setdefault('runner', 'opencode')
                if task['runner'] not in ('opencode', 'dsh'): raise ValueError('Runner must be opencode or dsh.')
                if task['runner'] == 'dsh':
                    if not self.dsh_runner: raise ValueError('DSH tasks are not enabled on this device.')
                    if task['model'] not in DSH_MODELS: raise ValueError('Model must be one of: ' + ', '.join(DSH_MODELS) + ' for DSH tasks.')
                elif task['model'] not in MODELS: raise ValueError('Model must be one of: ' + ', '.join(MODELS) + '.')
                if old and old.get('session_id') and old.get('runner', 'opencode') != task['runner']:
                    raise ValueError('This conversation belongs to its original harness. Create a new task to run it in ' + ('DSH' if task['runner'] == 'dsh' else 'OpenCode') + '.')
                # Both runners read the unattended auto-resolve timer as
                # int(task.get('auto_resolve_seconds') or AUTO_RESOLVE_SECONDS), but until
                # 2026-11-17 nothing could set it - it was not a mutable field and no form
                # exposed it, so a run that stalled on a question always paid the full
                # default. Send null to fall back to the default.
                if task.get('auto_resolve_seconds') is not None:
                    limit=task['auto_resolve_seconds']
                    if isinstance(limit,bool) or not isinstance(limit,int) or not 60 <= limit <= 3600:
                        raise ValueError('auto_resolve_seconds must be whole seconds from 60 to 3600, or null for the default.')
                # A metadata edit must not postpone an interval or revive a completed run.
                unchanged_schedule=old and task['schedule']==old['schedule']
                if old and all(task.get(k)==old.get(k) for k in fields):return old
                if old and 'expected_revision' in body and body['expected_revision']!=old.get('revision',0):
                    raise ValueError('This task changed while you were editing. Close this form and reopen Edit for the latest version.')
                due=old.get('next_due') if unchanged_schedule else next_due(task['schedule'],now)
                if task['enabled'] and old and not old['enabled']:due=next_due(task['schedule'],now)
                if due is None and (not unchanged_schedule or task['enabled']):raise ValueError('Choose a future time for a one-time task.')
                task.update(id=old['id'] if old else key,revision=(old or {}).get('revision',0)+1,
                            created=old['created'] if old else now, updated=now, next_due=due)
                self._save_task(task); self.wake.set(); return task
            if not old: raise ValueError('Task not found.')
            if action == 'archive':
                if self._pending(ident):raise ValueError('Wait for active runs to finish before archiving.')
                old.update(archived=True,enabled=False,updated=now);self._save_task(old);return old
            if old.get('archived'):raise ValueError('This task is archived.')
            if old.get('deleting'):raise ValueError('Deletion is pending. Retry Delete to finish cleanup.')
            if action in ('pause','resume'):
                old['enabled'] = action == 'resume'; old['updated'] = now
                old['revision']=old.get('revision',0)+1
                if action == 'resume':
                    old['next_due'] = next_due(old['schedule'], now)
                    if old['next_due'] is None: raise ValueError('This one-time schedule has passed. Set a new time or use Run now.')
                if action == 'pause':
                    for row in self.db.execute("SELECT data FROM runs WHERE task_id=? AND state='queued'", (ident,)).fetchall():
                        run=json.loads(row[0]);run.update(state='cancelled',finished=now,message='Schedule paused before this run started.');self._save_run(run)
                self._save_task(old); self.wake.set(); return old
            if action == 'run_now':
                key=request_key(body.get('request_id'))
                row=self.db.execute('SELECT data FROM runs WHERE id=?',(key,)).fetchone()
                if row:return json.loads(row[0])
                if self._pending(ident):raise ValueError('This task already has a queued or active run.')
                return self._enqueue(old, now, key)
            raise ValueError('Unknown schedule action.')

    def delete_task(self,body):
        ident=request_key(body.get('id'))
        if body.get('confirmation')!='delete-task-and-chat':raise ValueError('Confirm deletion of this task and its saved conversation.')
        # Serialize cleanup while keeping network calls outside the store transaction.
        # A persisted disabled marker makes partial cleanup safe across process restarts.
        with self.delete_lock:
            with self.lock,self.db:
                row=self.db.execute('SELECT data FROM tasks WHERE id=?',(ident,)).fetchone()
                if not row:
                    if self.db.execute('SELECT 1 FROM deleted_tasks WHERE id=?',(ident,)).fetchone():return {'deleted':True,'id':ident}
                    raise ValueError('Task not found.')
                task=json.loads(row[0])
                if self._pending(ident):raise ValueError('Stop or finish this task’s queued or active run before deleting it.')
                if not task.get('deleting') and 'expected_revision' in body and body['expected_revision']!=task.get('revision',0):
                    raise ValueError('This task changed. Refresh and review it before deleting.')
                sessions={r['session_id']:r.get('task',{}).get('directory',task['directory']) for r in self.task_runs(ident) if r.get('session_id')}
                if task.get('session_id'):sessions[task['session_id']]=task['directory']
                sessions.update(task.get('deletion_sessions',{}))
                task.update(deleting=True,archived=False,enabled=False,updated=self.clock(),revision=task.get('revision',0)+1)
                self._save_task(task)
            try:
                if sessions:
                    runner=self.runner_for(task)
                    if not runner:raise RuntimeError('Chat cleanup is unavailable.')
                    sessions=runner.deletion_sessions(sessions)
                    with self.lock,self.db:
                        others=[json.loads(r[0]) for r in self.db.execute('SELECT data FROM tasks WHERE id!=?',(ident,))]
                        others += [json.loads(r[0]) for r in self.db.execute('SELECT data FROM runs WHERE task_id!=?',(ident,))]
                        if any(r.get('session_id') in sessions for r in others):raise RuntimeError('A conversation is shared with another task; no chats were deleted.')
                        task['deletion_sessions']=sessions;self._save_task(task)
                    runner.delete_sessions(sessions)
                with self.lock,self.db:
                    self.db.execute('DELETE FROM runs WHERE task_id=?',(ident,))
                    self.db.execute('DELETE FROM tasks WHERE id=?',(ident,))
                    # Bounded UUID-only receipts prevent retries from recreating deleted tasks.
                    self.db.execute('INSERT OR REPLACE INTO deleted_tasks VALUES (?,?)',(ident,self.clock()))
                    self.db.execute('DELETE FROM deleted_tasks WHERE id NOT IN (SELECT id FROM deleted_tasks ORDER BY deleted DESC LIMIT 1000)')
                return {'deleted':True,'id':ident}
            except Exception as exc:
                with self.lock,self.db:
                    task['delete_error']='Cleanup incomplete: '+str(exc)[:400]+'. Retry Delete to finish.'
                    self._save_task(task)
                raise RuntimeError(task['delete_error']) from None

    def task(self, ident):
        with self.lock:
            row=self.db.execute('SELECT data FROM tasks WHERE id=?',(ident,)).fetchone()
            if not row:
                run=self.run(ident)
                row=self.db.execute('SELECT data FROM tasks WHERE id=?',(run['task_id'],)).fetchone()
            if not row:raise ValueError('Task not found.')
            task=json.loads(row[0])
            if task.get('archived'):raise ValueError('This task is archived.')
            return task

    def task_runs(self, ident):
        with self.lock:
            return [json.loads(r[0]) for r in self.db.execute('SELECT data FROM runs WHERE task_id=? ORDER BY due',(ident,))]

    def save_session(self, ident, session):
        with self.lock,self.db:
            task=self.task(ident);task['session_id']=session;self._save_task(task)

    def conversation(self, ident, limit=100, before=None):
        task=self.task(ident);session=task.get('session_id');directory=task['directory']
        turns=self.task_runs(task['id']);limit=max(10,min(500,int(limit)))
        if task.get('runner')=='dsh' and self.dsh_runner:
            view=self.dsh_runner.conversation_view(task,limit,before) if session else {'messages':[],'session_state':'idle','permissions':[],'questions':[]}
            return {'task':task,'turns':turns,'messages':view['messages'],'limit':limit,'session_state':view['session_state'],
                    'permissions':view['permissions'],'questions':view['questions']}
        if session:self.runner.ensure_chat()
        messages=self.runner.api('/session/'+session+'/message?limit='+str(limit)+('&before='+quote(before,safe='') if before else ''),directory=directory) if session else []
        permissions=self.runner.api('/permission',directory=directory) if session else []
        questions=self.runner.api('/question',directory=directory) if session else []
        status=self.runner.api('/session/status',directory=directory).get(session,{}).get('type','idle') if session else 'idle'
        return {'task':task,'turns':turns,'messages':messages,'limit':limit,'session_state':status,
                'permissions':[p for p in permissions if p.get('sessionID')==session],
                'questions':[q for q in questions if q.get('sessionID')==session]}

    def chat_action(self, body):
        task=self.task(body.get('id'));session=task.get('session_id');directory=task['directory']
        action=body['action']
        if action=='reply':
            key=request_key(body.get('request_id'));text=body.get('text')
            if not isinstance(text,str) or not 1<=len(text.strip())<=200000:raise ValueError('Message must contain 1–200,000 characters.')
            with self.lock,self.db:
                task=self.task(task['id'])
                if task.get('deleting'):raise ValueError('This task is being deleted. Retry Delete to finish cleanup.')
                existing=self.db.execute('SELECT data FROM runs WHERE id=?',(key,)).fetchone()
                if existing:
                    previous=json.loads(existing[0])
                    if previous['task_id']!=task['id'] or previous.get('input')!=text:raise ValueError('Request ID belongs to another message.')
                    return previous
                if self._pending(task['id']):raise ValueError('Wait for this response to finish, or stop it first.')
                run={'id':key,'task_id':task['id'],'title':task['title'],'due':self.clock(),'created':self.clock(),
                     'task':task,'state':'queued','session_id':session,'interactive':True,
                     'input':text,'message':'Your reply is queued. The model will start if needed.'}
                self._save_run(run);self.wake.set();return run
        if action=='stop_run':
            with self.lock,self.db:
                active=next((r for r in self.task_runs(task['id']) if r['state'] in ACTIVE),None)
                if active:
                    active['cancel_requested']=True
                    if active['state']=='queued':active.update(state='cancelled',finished=self.clock(),message='Cancelled before sending.')
                    self._save_run(active)
            if session:
                if task.get('runner')=='dsh':self.runner_for(task).stop(session,directory)
                else:self.runner.api('/session/'+session+'/abort',{},directory)
            self.wake.set();return {'stopped':True}
        if action=='compact':
            # Manual compaction is OpenCode's own /compact path (auto:false, so no
            # auto-continuation prompt is fed back). It runs inline against the
            # loaded model, so require an idle session and a warm gateway.
            if task.get('deleting'):raise ValueError('This task is being deleted. Retry Delete to finish cleanup.')
            if not session:raise ValueError('Session not available.')
            if task.get('runner')=='dsh':
                if not self.dsh_runner:raise ValueError('DSH tasks are not enabled on this device.')
                return self.dsh_runner.compact(task,session)
            if self._pending(task['id']):raise ValueError('Wait for this task’s run to finish, or stop it first, before compacting.')
            self.runner.ensure_chat()
            status=self.runner.api('/session/status',directory=directory).get(session,{}).get('type','idle')
            if status!='idle':raise ValueError('This conversation is still responding. Stop it before compacting.')
            if not self.runner.runtime.router():raise ValueError('The model gateway is not running. Load a model from Controls before compacting.')
            rows=rpc(8000,'/running',timeout=10).get('running',[])
            loaded=next((r['model'] for r in rows if r.get('model') in MODELS.values()),None)
            if not loaded:raise ValueError('No local model is loaded. Load one from Controls before compacting.')
            return {'compacted':bool(self.runner.api('/session/'+session+'/summarize',
                {'providerID':'unsloth-desktop','modelID':loaded,'auto':False},directory=directory,timeout=600))}
        if not session:raise ValueError('Session not available.')
        if action in ('permission','question') and task.get('runner')=='dsh':
            if not self.dsh_runner:raise ValueError('DSH tasks are not enabled on this device.')
            return {'replied':self.dsh_runner.answer_permission(task,session,body) if action=='permission' else self.dsh_runner.answer_question(task,session,body)}
        if action=='permission':
            pending=self.runner.api('/permission',directory=directory)
            request=next((p for p in pending if p['id']==body.get('permission_id') and p.get('sessionID')==session),None)
            if not request:raise ValueError('This approval is no longer pending in this conversation.')
            response=body.get('response')
            if response not in ('once','reject'):raise ValueError('Choose allow once or deny.')
            self.runner.api('/session/'+session+'/permissions/'+request['id'],{'response':response},directory)
            return {'replied':True}
        if action=='question':
            pending=self.runner.api('/question',directory=directory)
            request=next((q for q in pending if q['id']==body.get('question_id') and q.get('sessionID')==session),None)
            if not request:raise ValueError('This question is no longer pending in this conversation.')
            answers=body.get('answers')
            if not isinstance(answers,list) or len(answers)!=len(request['questions']) or any(not isinstance(a,list) or not a or any(not isinstance(x,str) or len(x)>10000 for x in a) for a in answers):raise ValueError('Answer each question.')
            self.runner.api('/question/'+request['id']+'/reply',{'answers':answers},directory);return {'replied':True}
        raise ValueError('Unknown conversation action.')

    def _pending(self, ident):
        return self.db.execute("SELECT 1 FROM runs WHERE task_id=? AND state IN ('queued','starting','dispatching','running','needs_approval','finishing')",(ident,)).fetchone()

    def _enqueue(self, task, due, ident=None):
        run={'id':ident or str(uuid.uuid4()),'task_id':task['id'],'title':task['title'],'due':due,'state':'queued',
             'message':'Waiting for an available model and an idle OpenCode session.','task':task.copy(),'created':self.clock()}
        self._save_run(run);self.wake.set();return run

    def tick(self):
        now=self.clock()
        with self.lock,self.db:
            for row in self.db.execute('SELECT data FROM tasks').fetchall():
                task=json.loads(row[0]);due=task.get('next_due')
                if task.get('deleting') or not task['enabled'] or due is None or due>now:continue
                if not self._pending(task['id']):self._enqueue(task,due)
                task['next_due']=next_due(task['schedule'],now)
                if task['next_due'] is None:task['enabled']=False
                self._save_task(task)

    def loop(self):
        while True:
            try:
                self.tick()
                with self.lock:
                    row=self.db.execute("SELECT data FROM runs WHERE state='queued' ORDER BY due LIMIT 1").fetchone()
                    pending=json.loads(row[0]) if row else None
                if pending:
                    runner=self.runner_for(pending['task'])
                    if runner.ready(pending):runner.execute(self,pending)
            except Exception as exc:
                # Fail closed on unavailable control APIs. Queued tasks remain durable.
                if 'pending' in locals() and pending:
                    with self.lock:
                        if self.db.execute('SELECT 1 FROM runs WHERE id=?',(pending['id'],)).fetchone():
                            self.update_run(pending['id'],message='Waiting: '+str(exc)[:400])
            self.wake.wait(5);self.wake.clear()

class OpenCodeRunner:
    def __init__(self, controller, port=4096, sleep=time.sleep):
        self.controller=controller;self.runtime=controller.runtime;self.port=port;self.sleep=sleep
        self.chat_lock=threading.Lock()
        self.launch_wait=1800;self.launch_max_attempts=60;self.launch_retry_sleep=30

    def api(self,path,body=None,directory=None,timeout=15):
        return rpc(self.port,path,body,{'x-opencode-directory':quote(directory,safe='') } if directory else {},timeout=timeout)

    def deletion_sessions(self,sessions):
        self.ensure_chat()
        found=dict(sessions);todo=list(found)
        while todo:
            ident=todo.pop();directory=found[ident]
            children=rpc(self.port,'/session/'+quote(ident,safe='')+'/children',
                         headers={'x-opencode-directory':quote(directory,safe='')},missing_ok=True) or []
            for child in children:
                if child.get('parentID')!=ident:raise RuntimeError('Unexpected child-session ownership.')
                if child['id'] not in found:
                    found[child['id']]=child.get('directory') or directory;todo.append(child['id'])
        return found

    def delete_sessions(self,sessions):
        # Refuse to remove a chat currently being used through another client.
        for directory in set(sessions.values()):
            status=self.api('/session/status',directory=directory)
            if any(status.get(ident,{}).get('type','idle')!='idle' for ident in sessions):
                raise RuntimeError('A saved chat is still running. Stop or finish it before retrying deletion')
        for ident,directory in reversed(list(sessions.items())):
            headers={'x-opencode-directory':quote(directory,safe='')}
            result=rpc(self.port,'/session/'+quote(ident,safe=''),headers=headers,method='DELETE',missing_ok=True)
            if result is False:raise RuntimeError('OpenCode did not confirm conversation deletion')
            if rpc(self.port,'/session/'+quote(ident,safe=''),headers=headers,missing_ok=True) is not None:
                raise RuntimeError('The saved conversation still exists after deletion')

    def global_sessions(self):
        return self.api('/experimental/session?limit=1000')

    def idle(self):
        sessions=self.global_sessions()
        directories={s['directory'] for s in sessions};directories.add(str(Path.home()))
        for directory in directories:
            if any(v.get('type')!='idle' for v in self.api('/session/status',directory=directory).values()):return False
        return True

    def ensure_chat(self):
        # Opening saved history may start OpenCode, but never loads a model.
        from socket import create_connection
        with self.chat_lock:
            try:
                with create_connection(('127.0.0.1',self.port),timeout=.3):pass
            except OSError:self.runtime.chat()

    def ready(self, run):
        with self.controller.lock:
            if self.controller.current:return False
        self.ensure_chat()
        if not self.idle():return False
        if self.runtime.router():
            gate=self.runtime.gate()
            if gate['phase']!='idle' or gate['active_requests'] or gate['queued_requests']:return False
        return True

    def execute(self, store, run):
        ident=run['id'];task=run['task'];owned=False;started=store.clock();result='failed';message=''
        with self.controller.lock:
            if self.controller.current:return
            with store.lock:
                row=store.db.execute('SELECT state FROM runs WHERE id=?',(ident,)).fetchone()
                if not row or row['state']!='queued':return
                session=store.task(run['task_id']).get('session_id')
                store.update_run(ident,state='starting',started=started,message='Preparing OpenCode and the model.')
                self.controller.current='schedule:'+ident
        try:
            model=task['model']
            launched=False
            # A failed launch (for example the previous model still shutting down) is not
            # terminal: the run stays queued until a model is up or the retry budget is spent.
            attempt=0
            deadline=started+self.launch_wait
            while True:
                attempt+=1
                existing=self.runtime.router()
                if existing:
                    rows=rpc(8000,'/running').get('running',[])
                    loaded=next((r['model'] for r in rows if r.get('model') in MODELS.values()),None)
                    owned=False
                    if loaded:
                        loaded_key=next(k for k,v in MODELS.items() if v==loaded)
                        if loaded_key!=model:
                            if run.get('interactive'):
                                # A manual reply continues on the model the user has loaded.
                                model=loaded_key
                            else:
                                # Scheduled runs keep the task's configured model even when
                                # another model is loaded: the swap gateway loads it on the
                                # first request, so model-specific task prompts (for example
                                # the Flash-Next 27b delegation) behave as designed.
                                store.update_run(ident,message='The loaded model is %s; this scheduled run switches it to %s (the swap loads on the first request).'%(MODELS[loaded_key],MODELS[model]))
                    break
                # Ownership is conveyed to the new gateway before it accepts traffic.
                owned=True
                try:
                    self.runtime.start_scheduled(model,ident)
                    launched=True
                    break
                except Exception as exc:
                    if store.run(ident).get('cancel_requested'):
                        result='cancelled';message='Cancelled before the model started.';return
                    if store.clock()>=deadline or attempt>=self.launch_max_attempts:
                        raise
                    store.update_run(ident,state='starting',
                        message='Model launch failed (attempt %d); waiting for a free model: %s'%(attempt,str(exc)[:200]))
                    for _ in range(self.launch_retry_sleep):
                        self.sleep(1)
                    if store.run(ident).get('cancel_requested'):
                        result='cancelled';message='Cancelled before the model started.';return
            if store.run(ident).get('cancel_requested'):
                result='cancelled';message='Cancelled before sending.';return
            store.update_run(ident,model=model,owned_model=owned,message='Opening the conversation.')
            previous_ids=set()
            if session:
                previous_ids={m['info']['id'] for m in self.api('/session/'+session+'/message?limit=10',directory=task['directory'])}
            else:
                session=self.api('/session',{'title':'Scheduled: '+task['title']},task['directory'])['id']
                store.save_session(task['id'],session)
            store.update_run(ident,session_id=session,state='dispatching',message='Sending the scheduled prompt.')
            # Stage-5 tagging: register this session as an unattended scheduled
            # run for the browser-tools adapter (posture ratchet). Best-effort:
            # a failed tag write leaves the run on the documented day-0 posture.
            if not run.get('interactive'):
                try: tag_scheduled_session(session, task['id'], task.get('title', ''))
                except OSError: pass
            self.api('/session/'+session+'/prompt_async',{
                'model':{'providerID':'unsloth-desktop','modelID':MODELS[model]},'agent':'build',
                'system':('The user is continuing this task conversation. Respond to the latest message using the saved conversation context.' if run.get('interactive') else 'This is a scheduled continuation of the saved task. Perform the latest assignment using the conversation history. Report results and any blockers.')+' Use the normal available tools and permissions. The desktop scheduler handles model lifecycle; do not run model-start or model-stop commands yourself.'+('' if run.get('interactive') else UNATTENDED)+run_rules(run.get('interactive'),model),
                'parts':[{'type':'text','text':run.get('input',task['prompt'])}]},task['directory'])
            store.update_run(ident,state='running',message='Running in OpenCode.')
            waited=None;nudged=False;auto_resolved=[]
            limit=int(task.get('auto_resolve_seconds') or AUTO_RESOLVE_SECONDS)
            while True:
                if store.run(ident).get('cancel_requested'):
                    self.api('/session/'+session+'/abort',{},task['directory'])
                    result='cancelled';message='Stopped by you.';break
                try:
                    permissions=self.api('/permission',directory=task['directory'])
                    questions=self.api('/question',directory=task['directory'])
                    waiting=any(x.get('sessionID')==session for x in permissions+questions)
                    messages=self.api('/session/'+session+'/message?limit=10',directory=task['directory'])
                    # Check activity after reading messages so a just-started continuation is not terminal.
                    status=self.api('/session/status',directory=task['directory']).get(session,{}).get('type','idle')
                except (OSError, http.client.HTTPException, TransientServiceError) as exc:
                    # Only retry observation; never replay a prompt or stop its model on a read timeout.
                    store.update_run(ident,state='running',message='Reconnecting to the OpenCode session. The task may still be running; its prompt will not be resent.',monitor_error=str(exc)[:500])
                    self.sleep(15)
                    continue
                if waiting:
                    if waited is None:waited=store.clock()
                    if store.clock()-waited>=limit:
                        # Nobody is coming to answer. Resolve it the safe way and say so.
                        mine=[x for x in questions if x.get('sessionID')==session]
                        theirs=[x for x in permissions if x.get('sessionID')==session]
                        for pending in mine:
                            try:self.api('/question/'+pending['id']+'/reply',{'answers':auto_answer(pending.get('questions'))},task['directory'])
                            except Exception:pass
                        for pending in theirs:
                            try:self.api('/session/'+session+'/permissions/'+pending['id'],{'response':'reject'},task['directory'])
                            except Exception:pass
                        auto_resolved.append('after %ds: %d question(s) answered from their own options, %d approval(s) denied'%(limit,len(mine),len(theirs)))
                        store.update_run(ident,state='running',message='Nobody answered within %d s, so the scheduler resolved the pending prompt itself and the task continues.'%limit,monitor_error=None)
                        waited=None;self.sleep(5);continue
                else:waited=None
                assistants=[m for m in messages if m.get('info',{}).get('role')=='assistant' and m.get('info',{}).get('id') not in previous_ids]
                last=assistants[-1] if assistants else None
                if not waiting and status=='idle' and last and last['info'].get('time',{}).get('completed'):
                    error=last['info'].get('error')
                    raw_report='\n'.join(p.get('text','') for p in last.get('parts',[]) if p.get('type')=='text')
                    # Validate the raw reply and preserve validated final text unchanged.
                    report=raw_report
                    final=(last['info'].get('finish')=='stop' and not last['info'].get('summary') and report_is_final(raw_report)
                           and not any(p.get('type')=='tool' and p.get('state',{}).get('status') in ('pending','running') for p in last.get('parts',[])))
                    if error:
                        result='failed';message=json.dumps(error)[:2000]
                    elif final:
                        result='succeeded';message='Task completed.'
                    elif not nudged:
                        # A reply that ends on an unexecuted tool call, a stub or mid-sentence
                        # is not a completed task. Ask for the report once, then be honest.
                        nudged=True
                        store.update_run(ident,state='running',message='The last reply was not a final report, so the scheduler asked for the report once more.')
                        self.api('/session/'+session+'/prompt_async',{'model':{'providerID':'unsloth-desktop','modelID':MODELS[model]},'agent':'build',
                            'parts':[{'type':'text','text':NUDGE}]},task['directory'])
                        self.sleep(15);continue
                    else:
                        result='interrupted'
                        message='OpenCode stopped before a final response.'+(' Its reply contained a literal tool call that nothing executed.' if any(mark in raw_report.lower() for mark in REPORT_MARKS) else '')+' Intermediate updates are not a completed task.'
                    if auto_resolved:message+=' Unattended auto-resolve: '+'; '.join(auto_resolved)+'.'
                    store.update_run(ident,report=report[:60000] if final else None,monitor_error=None);break
                store.update_run(ident,state='needs_approval' if waiting else 'running',
                    message='Open the session to approve or deny the request.' if waiting else 'Running in OpenCode. No elapsed-time cutoff.',monitor_error=None)
                self.sleep(15)
        except Exception as exc:
            message=str(exc)[:2000]
            # A lost dispatch/monitor response is not proof the agent stopped.
            if session:
                result='interrupted';message+=' Inspect the OpenCode session; the prompt was not replayed.'
        finally:
            # Stage-5: clear the scheduled-session tag (browser-tools adapter
            # posture ratchet) — the run is over, whatever its outcome.
            if session and not run.get('interactive'):
                try: untag_scheduled_session(session)
                except OSError: pass
            cleanup='Existing model left running.'
            if owned:
                if not launched:
                    cleanup='Model launch never succeeded; nothing was started.'
                else:
                    cleanup='Model left running because ownership or idle state could not be confirmed.'
                    try:
                        store.update_run(ident,state='finishing',message='Checking whether the model can be stopped.')
                        serial=self.runtime.gate().get('request_serial')
                        changed=[s for s in self.global_sessions() if s['id']!=session and s.get('time',{}).get('updated',0)>started*1000]
                        if not changed and self.idle() and result!='interrupted':
                            stopped=self.runtime.stop_scheduled(ident,serial)
                            cleanup='Model started for this task was stopped.' if stopped else 'Model was used elsewhere or is busy; left running.'
                        elif changed:cleanup='Another chat used OpenCode during this run; model left running.'
                    except Exception:pass
            store.update_run(ident,state=result,finished=store.clock(),message=message,cleanup=cleanup)
            with self.controller.lock:self.controller.current=None

def session_path(directory,session):
    encoded=base64.urlsafe_b64encode(directory.encode()).decode().rstrip('=')
    return '/'+encoded+'/session/'+session

# A scheduled run has no human on the other end, so nothing may wait for one.
# After this many seconds of a pending question or approval the runner answers it
# itself: a question takes the model's own first (recommended) option, an approval
# is denied, which is the safe answer - the task keeps running and reports what it
# could not do. Otherwise one unanswered question holds up the run and every task
# behind it. Override per task with auto_resolve_seconds.
AUTO_RESOLVE_SECONDS=600
NUDGE='Your previous reply was not the final report of this scheduled run: it stopped mid-work or contained a literal tool call that nothing executed. Finish the remaining work with tools if it is still owed, then reply with only the report the user asked for. Keep it clean, simple, and brief, with no reasoning or tool-call markup. Never paste raw tool-call examples into the report - no <atem:> blocks, <invoke> or <parameter> tags, or <tool_call> markup, not even as a quoted example; describe formats in words only, with no angle-bracket tags. Do not restate progress and do not end on an intention.'
REPORT_MARKS=TOOL_MARKS
UNATTENDED=(' This is an unattended run: nobody is watching to answer, so never call the question tool. Pick the option you would have recommended, do the work, and state the deviation in your report. '
    'If an approval is denied, leave that file alone and list it as left behind rather than stopping.')

# Stage-5 scheduled-session tagging (2026-12-12): the OpenCode browser-tools
# adapter ratchets sessions listed in this registry to the UNATTENDED posture
# (no human to approve; fail-closed gates) for the duration of a scheduled run.
# Written at run dispatch, cleared in the run's finally block. The adapter
# fails OPEN on an unreadable/missing/expired entry (= the documented day-0
# posture): tagging only ever ADDS restriction, never removes it. Writes are
# atomic (temp + os.replace) so a concurrent adapter read never sees a partial
# file. Manual replies (run['interactive']) are NOT tagged — a human is present.
SCHEDULED_SESSION_REGISTRY = str(Path(__file__).parent / 'browser-tools' / 'scheduled-sessions.json')
SCHEDULED_TAG_TTL_SECONDS = 6 * 3600  # safety net for crashed runs; the finally clears its own tag

def _read_scheduled_registry(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def _write_scheduled_registry(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(tmp, path)

def tag_scheduled_session(session, task_id, title, registry_path=SCHEDULED_SESSION_REGISTRY, ttl=SCHEDULED_TAG_TTL_SECONDS):
    data = _read_scheduled_registry(registry_path)
    data[str(session)] = {'taskId': str(task_id), 'title': str(title), 'startedAt': time.time(), 'expiresAt': time.time() + ttl}
    _write_scheduled_registry(registry_path, data)

def untag_scheduled_session(session, registry_path=SCHEDULED_SESSION_REGISTRY):
    data = _read_scheduled_registry(registry_path)
    if str(session) in data:
        del data[str(session)]
        _write_scheduled_registry(registry_path, data)

# Every scheduled run is told, in its own system context, which model it is actually
# running on and how delegation works for that model. The scheduler knows the model it
# launched (MODELS[model]), so it states it here once. In a task's own prompt it would be
# wrong as soon as the task moves to another model.
MODEL_BANNER = {  # 'next' (qwen3.8-flash-next) banner deleted 2026-12-23; MODEL_BANNER_UNKNOWN covers any unlisted key.
    'qwen4': (
        'RUN MODEL: this chat runs on Qwen4-35B-A3B (qwen4-35b-a3b: official Basalt 0.7.1 + '
        '34G pack - answers differ from the other routes, quality publisher-measured - 1.2M context '
        'window). The worker pool is delegate_muse: ONE batch of up to five self-contained '
        'assignments on Muse Glimmer (300,000-token ceiling); the relay card-stops the stack '
        'and restores this chat\'s main model afterwards. Put every independent assignment in ONE batch call, then '
        'issue no other request from this chat - no process sampling, no log peeking, no progress '
        'narration - until that call returns.'),
    'muse': (
        'RUN MODEL: this chat runs on muse-glimmer (Muse Glimmer 1.5 30B NVFP4, Meta '
        'Superintelligence Labs, Apache 2.0, official Basalt 0.10.0 + the official jesdga '
        'pack with the DFlash-2 drafter). Window 1,048,576 -- the engine HARD cap for this '
        'architecture (no 1.2M ladder); DSH compaction 0.85 fires ~891K. Dense model: no '
        'expert tiers. Worker work goes in ONE delegate_muse batch (5 lanes at 300,000; '
        'compaction 255,000); the relay card-stops the stack and restores this route '
        'afterwards. Reasoning is always on (effort low/medium/high/xhigh, default xhigh).'),
    'mistral': (
        'RUN MODEL: this chat runs on mistral-5-nano (Mistral 5 Nano, NemoChonk-95B-A7B-'
        'Preview, 95.2B total / 6.7B active MoE, MXFP4 + MTP drafter, official Basalt '
        '0.11.0). Window 1,048,576 -- the model training length / engine hard cap. '
        'Reasoning is always on (effort low/high/max, default high; HF sampling '
        'temp 1.0 / top-p 1.0 / min-p 0.005). Main route only: no delegate pool of '
        'its own -- worker work goes through delegate_muse like the other routes.'),
}
MODEL_BANNER_UNKNOWN=('RUN MODEL: the scheduler could not name the model this run is on. Read the '
    'model banner in your own system context before making any claim about which model you are, '
    'and delegate with ONE worker in delegate_muse until you know.')
DELEGATION_RULES=(
    ' DELEGATION: all subagent work goes through a batch handoff - delegate_muse (Muse Glimmer '
    '1.5 30B workers, one to five at a 300,000 ceiling; delegate_35b and the 27B route were '
    'retired 2026-12-23/2026-12-04); the '
    'built-in '
    'task tool is refused for these chats. One call carries the whole batch: one to five self-contained '
    'assignments, each restating the brief, its own non-overlapping scope, the verification '
    'rules, the notes file it owns, and "reply under about 4 KB plus your notes file path". Wait '
    'for that call to return; never start a second batch while one is running. If it errors, '
    'report the exact error in your final report - do not retry with fewer assignments, do not '
    'do the delegated sweep yourself on the main model, and never start or stop a model backend.')
RUN_RULES=(
    ' SCHEDULED RUN RULES: never read a long log or notes file whole - read the last 60 lines '
    '(Get-Content -Tail 60) or grep for today\'s date or the item name, then open only those '
    'lines; when research_fetch says its output was saved to a file, grep that file instead of '
    're-reading the blob. Your final message must be the report itself: never stop at thinking, '
    'a tool call or an intention, because nothing executes text after your last tool call; if you '
    'are running out of room, compress the report instead of omitting it, and when nothing meets '
    'the bar a one-line note of what you checked is a complete, valid answer. Keep the final text clean, '
    'simple, and brief: start directly with the report title or first finding and include only the requested '
    'result. Do not include reasoning, planning, progress notes, or literal tool-call markup in the final message. '
    'Never paste raw tool-call examples into your final report: no <atem:> blocks, no <invoke> or '
    '<parameter> tags, no <tool_call> markup, and no tool-call syntax at all - not even as a '
    'quoted example of a bug. If you must describe a tool-call format, describe it in words only '
    '(for example: it addressed an empty message instead of calling the tool), with no angle-bracket tags. A worker\'s report '
    'is a lead, not verified fact: reopen the source for anything you state and name what stayed '
    'unverified. An access block (403, login wall, robots denial, a search that omits something '
    'you saw before) is never proof that it is gone - record it as unverifiable. '
    'Before finishing: write the deliverable, update the continuity '
    'notes, then clean up only this run\'s own scratch, and get deliverable filenames right the '
    'first time so no rename needs a deletion approval.')

def run_rules(interactive, model):
    """Model identity + delegation + run hygiene for one scheduled OpenCode run."""
    return (MODEL_BANNER.get(model) or MODEL_BANNER_UNKNOWN) + DELEGATION_RULES + ('' if interactive else RUN_RULES)

RAW_TOOL_BLOCK=re.compile(
    r'<(?P<tag>tool_call|tool-use|tool_call_result|atem:function_calls|atem:invoke|atem:parameter|function|parameter)\b[^>]*>.*?(?:</(?P=tag)\s*>|$)',
    re.IGNORECASE|re.DOTALL,
)
RAW_TOOL_TAG=re.compile(
    r'</?(?:tool_call|tool-use|tool_call_result|atem:function_calls|atem:invoke|atem:parameter|function|parameter)\b[^>]*>',
    re.IGNORECASE,
)

def clean_report_text(text):
    """Strip raw tool-call blocks/tags from report text, leaving the prose intact.

    Reasoning-looking prose is deliberately kept: substring/regex checks for it
    false-fired on ordinary report words and discarded good reports. Only
    literal tool-call markup -- which nothing executed -- is removed here.
    """
    if not isinstance(text,str):return text
    return RAW_TOOL_TAG.sub('',RAW_TOOL_BLOCK.sub('',text)).strip()

def auto_answer(questions):
    """One answer per question: the model's own first option, else a directive."""
    answers=[]
    for question in (questions or [{}]):
        options=question.get('options') or []
        label=None
        for option in options:
            if isinstance(option,str):label=option
            elif isinstance(option,dict) and option.get('label'):label=str(option['label'])
            if label:break
        answers.append([label or 'Unattended scheduled run: use the option you recommended, continue without asking again, and record the deviation in your final report.'])
    return answers
