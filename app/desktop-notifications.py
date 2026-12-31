"""Readable desktop notifications: task names, short outcomes and actionable status."""
from datetime import datetime
import html
import json
import re
from pathlib import Path
import time
import threading
import urllib.request
from urllib.parse import urlencode
from phone_settings import SETTINGS, sign_in

BASE = 'http://127.0.0.1:4098'
CLICK = f"http://{SETTINGS['desktop']['name']}:4098/"
# The shared chat: its app as the phone reaches it, and its state.
CHAT = f"https://{SETTINGS['desktop']['host']}:8446/group/"
DSH, LAPTOP_DSH = (f"https://{SETTINGS[device]['host']}:8445/" for device in ('desktop', 'laptop'))
CHAT_API = 'http://127.0.0.1:4100/api/state'
ACTIVE = {'queued','starting','dispatching','running','needs_approval','finishing'}

def excerpt(value, limit=240):
    text = str(value or '')
    text = re.sub(r'```.*?(?:```|$)', ' [code omitted] ', text, flags=re.S)
    text = re.sub(r'!?\[([^\]]+)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._+/=-]+', r'\1 [redacted]', text)
    text = re.sub(r'(?i)(\b(?:api[_-]?key|token|password|secret|authorization)\b[\s\"\x27:=]+)[^\s,;\"\x27}]+', r'\1[redacted]', text)
    text = re.sub(r'https?://\S+', '[link]', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'(?m)^\s*[#>*-]+\s*', '', text)
    text = html.unescape(text).replace('**','').replace('`','')
    text = ' '.join(text.split())
    return text if len(text)<=limit else text[:limit-1].rstrip()+'…'

def model_name(value):
    value = str(value or '').lower()
    if '27b' in value:return 'Qwen 27B'
    if 'deepseek' in value or 'dsv41' in value:return 'DeepSeek V4.1'
    # 'next' / qwen3.8-flash-next retired 2026-12-23: no special case; other routes use the generic fallback below.
    return 'Local model'

def duration(item):
    start, end = item.get('started'), item.get('finished')
    if not isinstance(start,(float,int)) or not isinstance(end,(float,int)):return ''
    seconds = max(0,int(end-start))
    if seconds<60:return f'{seconds}s'
    if seconds<3600:return f'{seconds//60}m {seconds%60:02d}s'
    return f'{seconds//3600}h {(seconds%3600)//60:02d}m'

def failure_text(value):
    if isinstance(value,str):
        try:value=json.loads(value)
        except ValueError:pass
    if isinstance(value,dict):
        data=value.get('data') or {}
        value=value.get('message') or (data.get('message') if isinstance(data,dict) else '') or value.get('name')
    return excerpt(value) or 'No error detail was recorded. Open the conversation to inspect the run.'

def stamp(text):
    """Seconds of a time as the chat writes it, such as 2026-12-28T21:01:00.777Z."""
    try:return datetime.fromisoformat(str(text).replace('Z','+00:00')).timestamp()
    except ValueError:return 0

def get(path):
    with urllib.request.urlopen(BASE+path, timeout=8) as response:
        return json.load(response)

def link(task=None, worker=None):
    return CLICK+'?'+urlencode({'task':task} if task else {'worker':worker} if worker else {'view':'controls'})

class DesktopNotifications:
    def __init__(self, path, send, clock=time.time):
        self.path, self.send, self.clock = Path(path), send, clock
        try: self.state = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError): self.state = {'seen':{},'initialized':False}
        self.tasks = {}; self.task_details = {}; self.down = 0; self.low_memory_since = None; self.memory_alerted = False
        self.started_at = self.clock()
        self.lock = threading.RLock()

    def emit(self, key, title, text, priority=3, click=CLICK):
        with self.lock:
            if key in self.state['seen']: return
            if self.send(title,text,priority=priority,click=click) is False:return
            self.state['seen'][key] = self.clock()
            self.save()

    def save(self):
        # Every start and stop of a model is a job. Counted together, they push the runs out, and those then ring again.
        seen = sorted(self.state['seen'].items(),key=lambda x:x[1]); jobs = [item for item in seen if item[0].startswith('job:')]
        self.state['seen'] = dict([item for item in seen if not item[0].startswith('job:')][-900:]+jobs[-100:])
        self.path.parent.mkdir(exist_ok=True,parents=True)
        temp = self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.state),encoding='utf-8');temp.replace(self.path)

    def schedule_snapshot(self, data):
        self.tasks = {t['session_id']:t['id'] for t in data.get('tasks',[]) if t.get('session_id')}
        self.task_details = {t['id']:t for t in data.get('tasks',[])}
        first = not self.state.get('initialized')
        runs=list(data.get('runs',[]))
        runs += [dict(r['latest_turn'],task_id=r['task_id']) for r in runs if r.get('latest_turn')]
        for run in runs:
            state, ident = run.get('state'),run['id'];task=run.get('task_id')
            if first and state not in ACTIVE:
                for suffix in ('started','finished'):self.state['seen'][ident+':'+suffix]=self.clock()
                continue
            ended=run.get('finished')
            if state not in ACTIVE and isinstance(ended,(float,int)) and self.clock()-ended>86400:continue      # no news any more
            details=self.task_details.get(task) or run.get('task') or {}
            label=excerpt(details.get('title') or run.get('title') or 'Scheduled task',80)
            model=model_name(run.get('model') or details.get('model'))
            reply=bool(run.get('interactive'))
            if state in {'starting','dispatching','running','needs_approval','finishing'}:
                status='Preparing OpenCode and the model.' if state=='starting' else 'Continuing your conversation.' if reply else 'Working on the scheduled assignment.'
                self.emit(ident+':started','▶ '+label,model+' · '+('Reply started' if reply else 'Task started')+'\n'+status,click=link(task))
            if state in {'succeeded','failed','cancelled','interrupted'}:
                status={'succeeded':'Reply ready' if reply else 'Completed','failed':'Failed','cancelled':'Stopped','interrupted':'Interrupted'}[state]
                icon={'succeeded':'✅','failed':'❌','cancelled':'⏹','interrupted':'⚠️'}[state]
                heading=' · '.join(v for v in (status,model,duration(run)) if v)
                outcome=excerpt(run.get('report')) if state=='succeeded' else failure_text(run.get('message'))
                if not outcome:outcome='Finished. Open the conversation to see the response.'
                body='\n'.join(v for v in (heading,outcome,excerpt(run.get('cleanup'),140)) if v)
                self.emit(ident+':finished',icon+' '+label,body,priority=4 if state in {'failed','interrupted'} else 3,click=link(task))
        if first:self.state['initialized']=True;self.save()

    def attention(self, event, info):
        props=event.get('properties') or {};sid=props.get('sessionID');rid=props.get('id');kind=event.get('type','')
        if not rid:return
        task=self.tasks.get(sid)
        worker=bool(info.get('child')) or props.get('metadata',{}).get('workerSessionID')
        worker_id=props.get('metadata',{}).get('workerSessionID') or (sid if worker else None)
        if not task and not worker:return False
        rid=props.get('metadata',{}).get('workerRequestID') or rid
        label=excerpt((self.task_details.get(task) or {}).get('title') or info.get('title') or info.get('slug') or ('Subagent' if worker else 'Scheduled task'),80)
        permission=kind.startswith('permission')
        if permission:
            category=props.get('permission','action')
            action='Deletion approval needed' if category=='deletion' else 'Approval needed: '+excerpt(category,60)
            patterns=props.get('patterns') or []
            detail=excerpt(', '.join(str(p) for p in patterns),180) if isinstance(patterns,list) else excerpt(patterns,180)
            detail=detail or 'Review the requested action in the conversation.'
        else:
            action='Waiting for your answer'
            questions=props.get('questions') or []
            detail=excerpt(questions[0].get('question') if questions and isinstance(questions[0],dict) else '',180) or 'Open the conversation to answer.'
        self.emit('attention:'+rid,('✋ ' if permission else '💬 ')+label,
                  action+'\n'+detail,priority=4,click=link(worker=worker_id) if worker_id else link(task))
        return True

    def status_snapshot(self, data):
        job=data.get('job') or {};ident=job.get('id');state=job.get('state');action=job.get('action')
        # No-op jobs (e.g. a DSH start while DSH is already running) changed
        # nothing; a "finished" push for them only duplicates the turn-done
        # notification the watcher already sent, so success pushes for them
        # are suppressed (failures still notify).
        if ident and action!='chat' and state in {'done','error','interrupted','sent'} and job.get('started',0)>=self.started_at \
                and not (job.get('no_op') and state in {'done','sent'}):
            model=model_name(job.get('model'))
            labels={'start':model+' ready','stop':'Models stopped','reboot':'Desktop restart requested','shutdown':'Desktop shutdown requested',
                    'chat_start':'OpenCode ready','chat_stop':'OpenCode stopped',
                    'dsh_start':'DSH ready','dsh_stop':'DSH stopped'}
            bodies={'shutdown':'Windows is shutting down. Use Power on from the Pi dashboard to start it again. Unsaved applications may delay shutdown.','start':'Ready for chats and scheduled tasks.','stop':'Model memory has been released.',
                    'reboot':'Windows accepted the restart request. Desktop Controls will reconnect after sign-in.',
                    'chat_start':'Your phone chat UI is available. Model state is unchanged.',
                    'chat_stop':'Your phone chat UI is offline. Model state is unchanged.',
                    'dsh_start':'The DSH web UI is running. Your sessions are safe; reopen the chat to continue.',
                    'dsh_stop':'The DSH web UI is offline. Sessions are safe on disk; start DSH to continue.'}
            failed=state in {'error','interrupted'}
            operation={'start':'Start '+model,'stop':'Stop models','reboot':'Restart desktop','shutdown':'Shut down desktop',
                       'chat_start':'Start OpenCode','chat_stop':'Stop OpenCode',
                       'dsh_start':'Start DSH','dsh_stop':'Stop DSH'}.get(action,'Desktop action')
            title=('❌ '+operation+(' interrupted' if state=='interrupted' else ' failed')) if failed else ('🔄 ' if action=='reboot' else '✅ ')+labels.get(action,'Desktop action finished')
            body=failure_text(job.get('message')) if failed else bodies.get(action,excerpt(job.get('message')))
            if duration(job):body+='\nTook '+duration(job)+'.'
            self.emit('job:'+ident,title,body,priority=4 if failed else 3,click=link())
        ram=data.get('ram') or {};free=ram.get('total_gb',0)-ram.get('used_gb',0)
        if ram.get('total_gb') and free<2:
            if self.low_memory_since is None:self.low_memory_since=self.clock()
            if self.clock()-self.low_memory_since>=60 and not self.memory_alerted:
                self.emit('memory:'+str(int(self.low_memory_since)),'⚠️ System memory low',f"{max(0,free):.1f} GB free of {ram['total_gb']:.1f} GB for over a minute. Model work may slow down; review memory use in Metrics.",4,CLICK+'?view=metrics');self.memory_alerted=True
        elif free>4:self.low_memory_since=None;self.memory_alerted=False

    def chat_snapshot(self, chat, approvals):
        """Permission questions that wait in the shared chat, from either computer's agent."""
        for ask in approvals:
            device='Laptop' if ask.get('device')=='laptop' else 'Desktop'
            detail=excerpt(ask.get('reason') or ask.get('command') or 'Open the chat to answer.',180)
            self.emit('chat-approval:'+str(ask.get('id')),f'✋ {device} needs your permission',excerpt(chat.get('title') or 'Chat',60)+'\n'+detail,
                      priority=4,click=CHAT+'?'+urlencode({'chat':chat.get('id')}))

    def chat_asks(self, chat, messages):
        """An agent has written that it cannot go on without the person. Claude, in its own chat, rings by itself."""
        if chat.get('with'):return
        last=max((n for n,m in enumerate(messages) if m.get('sender')=='human'),default=-1)
        for message in messages[last+1:]:
            if not (message.get('metadata') or {}).get('needs_you'):continue
            device='Laptop' if message.get('sender')=='laptop' else 'Desktop'
            self.emit('chat-asks:'+str(message.get('id')),f'🙋 {device} needs you',excerpt(chat.get('title') or 'Chat',60)+'\n'+excerpt(message.get('text'),300),
                      priority=4,click=CHAT+'?'+urlencode({'chat':chat.get('id')}))

    def browser_waits(self, presence):
        """An agent cannot get any further in its browser, and nobody is looking at it."""
        for home,one in [(home,one) for home,device in ((DSH,'desktop'),(LAPTOP_DSH,'laptop')) for one in (presence.get(device) or {}).get('browser') or []]:
            if self.clock()-one.get('since',0)/1000>1800:continue
            self.emit(f"browser:{one.get('session')}:{one.get('since')}",'🙋 Your turn in the browser',excerpt(one.get('reason'),200)+'\nThe agent goes on when you are done.',
                      priority=4,click=home+'?'+urlencode({'browser':one.get('session'),**({'parent':one['parent']} if one.get('parent') else {})}))

    def chat_stopped(self, chat, turns):
        """Work in the shared chat that has ended halfway, with nobody going on with it. The other agent gets a moment to do that."""
        ended=[(stamp(turn.get('finished_at')),turn) for turn in turns if turn.get('finished_at')]
        if not ended:return
        when,turn=max(ended,key=lambda item:item[0]);device='Laptop' if turn.get('device')=='laptop' else 'Desktop'
        # When the desktop's agent fails, the notifier of its DSH tells that already.
        told=turn.get('state')=='failed' and device=='Desktop'
        if turn.get('state') not in {'failed','interrupted'} or told or turn.get('retried') or not 90<=self.clock()-when<=6*3600:return
        why=excerpt(turn.get('detail'),120).rstrip('.')
        self.emit('chat-stopped:'+str(turn.get('message_id'))+':'+device,f'⚠️ {device} has stopped working',excerpt(chat.get('title') or 'Chat',60)+'\n'+(why+'. ' if why else '')+'Open the chat to let it go on.',
                  priority=4,click=CHAT+'?'+urlencode({'chat':chat.get('id')}))

    def chats(self):
        with urllib.request.urlopen(urllib.request.Request(CHAT_API,headers=sign_in(4100)),timeout=5) as response:state=json.load(response)
        self.browser_waits(state.get('presence') or {})
        for chat in state.get('conversations',[]):
            # Chats of tests and scripts are quiet.
            if chat.get('quiet'):continue
            if chat.get('needs_you'):
                with urllib.request.urlopen(urllib.request.Request(CHAT_API+'?'+urlencode({'conversation':chat['id']}),headers=sign_in(4100)),timeout=5) as response:one=json.load(response)
                self.chat_snapshot(chat,one.get('approvals',[]));self.chat_asks(chat,one.get('messages',[]))
            elif not chat.get('working'):
                with urllib.request.urlopen(urllib.request.Request(CHAT_API.replace('/state','/conversations/'+chat['id']+'/messages?limit=1'),headers=sign_in(4100)),timeout=5) as response:one=json.load(response)
                self.chat_stopped(chat,one.get('turns',[]))

    def poll(self):
        while True:
            try:
                data=get('/api/schedules');self.schedule_snapshot(data)
                if self.down>=3:self.emit('desktop-up:'+str(int(self.clock())),'Desktop controls back online','Controls and scheduled tasks are available.',2,link())
                self.down=0
                self.status_snapshot(get('/api/status'))
            except Exception:
                self.down+=1
                if self.down==3:self.emit('desktop-down:'+str(int(self.clock())),'Desktop controls unavailable','The control service has not responded for three checks.',4,link())
            # The chat runs inside the desktop's DSH, which may be off.
            try:self.chats()
            except Exception:pass
            # OpenCode can be intentionally stopped while Desktop remains available.
            try:
                for endpoint in ('permission','question'):
                    with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:4096/'+endpoint,headers=sign_in(4096)),timeout=5) as response:requests=json.load(response)
                    for request in requests:
                        sid=request.get('sessionID')
                        if sid in self.tasks or request.get('metadata',{}).get('workerSessionID'):
                            self.attention({'type':endpoint+'.asked','properties':request},{'child':False})
                        elif sid:
                            with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:4096/session/'+sid,headers=sign_in(4096)),timeout=5) as response:session=json.load(response)
                            if session.get('parentID'):self.attention({'type':endpoint+'.asked','properties':request},{'child':True,'title':session.get('title'),'slug':session.get('slug')})
            except Exception:pass
            time.sleep(10)
