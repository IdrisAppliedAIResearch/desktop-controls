"""Power-schedule bridge and fixed shutdown action for the always-on Pi."""
import http.client,json,os,socket,subprocess,threading,time,uuid
from pathlib import Path
from phone_settings import SETTINGS
PI=SETTINGS['power_scheduler']

def pi_request(body=None):
 conn=http.client.HTTPConnection(PI,timeout=12)
 try:
  token=None
  if body is not None:
   conn.request('GET','/power/status');r=conn.getresponse();data=json.loads(r.read())
   if r.status!=200:raise RuntimeError('Pi scheduler unavailable.')
   token=data['csrf']
  headers={'Content-Type':'application/json','Origin':'http://'+PI}
  if token:headers['X-Control-Token']=token
  conn.request('POST' if body is not None else 'GET','/api/power-schedules',json.dumps(body).encode() if body is not None else None,headers)
  r=conn.getresponse();data=json.loads(r.read())
  if r.status>=400:raise ValueError(data.get('error','Pi scheduler unavailable.'))
  return data
 finally:conn.close()

class Shutdown:
 def __init__(self,controller,path,execute=None):
  self.controller=controller;self.path=Path(path);self.lock=threading.RLock();self.execute=execute or self.windows_shutdown
 def windows_shutdown(self,force):
  command=[os.path.join(os.environ.get('SystemRoot',r'C:\Windows'),'System32','shutdown.exe'),'/s','/t','0']
  if force:command.append('/f')
  done=subprocess.run(command,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=15)
  if done.returncode:raise RuntimeError('Windows refused the shutdown request.')
 def run(self,body):
  ident=body.get('request_id');uuid.UUID(ident)
  wait=body.get('wait_for_tasks',True)
  if type(wait) is not bool or body.get('confirmation')!='SCHEDULED SHUTDOWN':raise ValueError('Invalid scheduled shutdown request.')
  c=self.controller
  with self.lock,c.lock:
   saved=json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
   if ident in saved:return saved[ident]
   if wait:
    if c.current:return {'state':'waiting','message':'Waiting for the active desktop task.'}
    c.schedules.tick()
    with c.schedules.lock:
     if c.schedules.db.execute("SELECT 1 FROM runs WHERE state IN ('queued','starting','dispatching','running','needs_approval','finishing') LIMIT 1").fetchone():
      return {'state':'waiting','message':'Waiting for queued and running scheduled tasks.'}
    runner=c.schedules.runner
    try:
     chat_running=True
     try:
      with socket.create_connection(('127.0.0.1',runner.port),timeout=.5):pass
     except ConnectionRefusedError:chat_running=False
     if chat_running:
      if not runner.idle():return {'state':'waiting','message':'Waiting for active OpenCode chats or subagents.'}
      for directory in {s['directory'] for s in runner.global_sessions()}|{str(Path.home())}:
       if runner.api('/permission',directory=directory) or runner.api('/question',directory=directory):return {'state':'waiting','message':'Waiting for pending approvals or questions.'}
     c.runtime.idle()
    except (OSError,RuntimeError):return {'state':'waiting','message':'Cannot confirm idle state. Shutdown is waiting.'}
   result={'state':'sent','message':'Shutdown sent to Windows.','at':time.time()}
   saved[ident]=result;saved=dict(list(saved.items())[-64:]);self.path.parent.mkdir(parents=True,exist_ok=True)
   def persist():
    temporary=self.path.with_suffix('.tmp');temporary.write_text(json.dumps(saved),encoding='utf-8');temporary.replace(self.path)
   # Persist before dispatch: loss of the HTTP response must never replay shutdown after reboot.
   persist()
   try:self.execute(force=not wait)
   except Exception as exc:
    result={'state':'failed','message':str(exc),'at':time.time()};saved[ident]=result;persist()
   return result
