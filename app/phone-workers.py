"""Observe existing OpenCode child sessions and DSH subagent sessions; never create or start anything."""
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

# A DSH subagent is only live while its session file is still being written.
# Flags stuck from an interrupted run (killed mid-turn, model swap) must not
# masquerade as working workers; the file mtime is the liveness signal.
DSH_LIVE_WINDOW_SECONDS = 1800
# Same 7-day horizon the Metrics token chart uses: conversations whose last
# subagent activity is older than this drop out of the panel dropdown and
# per-chat list. Live work is never hidden by age.
SESSION_WINDOW_SECONDS = 7*24*3600
LIVE_STATES = ('busy', 'retry', 'needs_approval')
# DSH child sessions are stored as <uuid>.json; the id doubles as the filename,
# so it must be validated before any path is built from it: no separators, no dots.
DSH_CHILD_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{4,63}$')
# Children dispatched by a DSH main session whose catalog no longer names them
# (archived main session, trimmed catalog) still matter while live; they group here.
DSH_UNFILED = {'id': 'dsh-unfiled', 'title': 'Recorded subagent history'}


class Workers:
    def __init__(self, runner, database=None, dsh_sessions=None, dsh_runner=None, session_window=SESSION_WINDOW_SECONDS):
        self.runner = runner
        self.database = Path(database or Path.home()/'.local/share/opencode/opencode.db')
        if dsh_sessions is None:
            home = os.environ.get('DSH_HOME') or ''
            home = Path(home) if home.strip() else Path.home()/'.dsh'
            dsh_sessions = home/'storages'/'session_projcache'/'sessions'
        self.dsh_sessions = Path(dsh_sessions)
        self.dsh_runner = dsh_runner
        self.session_window = session_window

    def rows(self):
        if not self.database.exists(): return []
        with closing(sqlite3.connect(self.database.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute('''SELECT s.id,s.parent_id parent,s.title,s.directory,s.time_updated updated,s.time_created created,
                p.title parent_title FROM session s JOIN session p ON p.id=s.parent_id
                WHERE s.time_archived IS NULL ORDER BY s.time_updated DESC''')]

    def worker(self, ident):
        row = next((r for r in self.rows() if r['id']==ident), None)
        if not row: raise ValueError('This worker conversation is no longer available.')
        return row

    # --- DSH subagent projection (read-only disk scan) ---------------------
    # Subagent sessions are stored as <uuid>.json (no 'session-' prefix); parent
    # sessions as 'session-<uuid>.json' and list their dispatched children under
    # rows.subagentCatalog.val.head.values.
    def _dsh_child(self, path):
        data=json.loads(path.read_text(encoding='utf-8'))
        rows=(data.get('record') or {}).get('rows') or {}
        subagent=(rows.get('subagent') or {}).get('val')
        if not subagent: return None
        stats=(rows.get('sessionStats') or {}).get('val') or {}
        timing=(rows.get('subagentTiming') or {}).get('val') or {}
        model=((rows.get('modelSelection') or {}).get('val') or {}).get('lastUsed') or {}
        turns=((rows.get('turnOutline') or {}).get('val') or {}).get('turns') or []
        live=time.time()-path.stat().st_mtime<=DSH_LIVE_WINDOW_SECONDS
        state='busy' if (live and (stats.get('openStep') or timing.get('lastTurnCompleted') is False)) else ('done' if timing.get('lastTurnCompleted') is True else 'unknown')
        return {'id':path.stem,'source':'dsh',
            'label':(subagent.get('identity') or {}).get('label') or (rows.get('title') or {}).get('val') or path.stem,
            'model':model.get('model') or '','state':state,'turns':stats.get('turns') or 0,
            'created':((data.get('record') or {}).get('identity') or {}).get('createdAt',0)/1000.0,
            'updated':path.stat().st_mtime,'response':turns[-1].get('response') if turns else None,
            'parent':None,'parent_title':None}

    def _dsh_catalogs(self):
        # Every main session file that recorded a subagent catalog, newest first.
        # No file-count cap: a chat's own file may be months old while a reused
        # child inside it is live; recency is computed from the children below.
        catalogs={}
        for path in sorted(self.dsh_sessions.glob('session-*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
            try:
                data=json.loads(path.read_text(encoding='utf-8'))
                rows=(data.get('record') or {}).get('rows') or {}
                values=(((rows.get('subagentCatalog') or {}).get('val') or {}).get('head') or {}).get('values') or []
                if not values: continue
                catalogs[path.stem]=((rows.get('title') or {}).get('val') or path.stem,values,path.stat().st_mtime)
            except (OSError,ValueError): continue
        return catalogs

    def dsh_listing(self, since):
        if not self.dsh_sessions.is_dir(): return {'available':False,'error':None,'groups':[],'workers':[]}
        children={}
        for path in self.dsh_sessions.glob('*.json'):
            if path.name.startswith('session-'): continue
            try: child=self._dsh_child(path)
            except (OSError,ValueError): continue
            if child: children[path.stem]=child
        catalogs=self._dsh_catalogs()
        # First catalog (newest main session) claiming a child owns its grouping.
        parent_of={}
        for group_id,(title,values,updated) in catalogs.items():
            for entry in values:
                child_id=entry.get('childId')
                if child_id and child_id not in parent_of: parent_of[child_id]=(group_id,title,updated,entry.get('mode') or 'unknown')
        workers=[]
        for child in children.values():
            row=dict(child)
            info=parent_of.get(row['id'])
            if info: row['parent'],row['parent_title'],row['mode']=info[0],info[1],info[3]
            else: row['parent'],row['parent_title'],row['mode']=DSH_UNFILED['id'],DSH_UNFILED['title'],'unknown'
            workers.append(row)
        for group_id,(title,values,updated) in catalogs.items():
            for entry in values:
                child_id=entry.get('childId')
                if not child_id or child_id in children or parent_of.get(child_id,(None,))[0]!=group_id: continue
                workers.append({'id':child_id,'source':'dsh','label':entry.get('label') or child_id,'model':'','state':'unknown','turns':0,'mode':entry.get('mode') or 'unknown',
                    'created':(entry.get('childCreatedAt') or 0)/1000.0,'updated':updated,'response':None,'parent':group_id,'parent_title':title})
        # The list horizon: finished subagents older than the window drop out,
        # live work never does. A chat only earns its dropdown entry once at
        # least one of its subagents survives that filter.
        workers=[w for w in workers if w['state'] in LIVE_STATES or max(w['updated'] or 0,w['created'] or 0)>=since]
        workers.sort(key=lambda w:w['updated'],reverse=True)
        by_group={}
        for row in workers:
            entry=by_group.setdefault(row['parent'],{'title':row['parent_title'],'updated':0,'total':0,'working':0})
            entry['updated']=max(entry['updated'],row['updated'] or 0,row['created'] or 0)
            entry['total']+=1
            if row['state'] in LIVE_STATES: entry['working']+=1
        groups=[{'id':gid,'title':stats['title'] or gid,'source':'dsh','updated':stats['updated'],
                 'working':stats['working'],'attention':0,'total':stats['total']} for gid,stats in by_group.items()]
        groups.sort(key=lambda g:(g['updated'],g['id']),reverse=True)
        return {'available':True,'error':None,'groups':groups,'workers':workers}

    def dsh_child(self, ident):
        """One DSH child session by id, with its owning conversation when a catalog still names it."""
        if not self.dsh_sessions.is_dir() or not DSH_CHILD_ID.match(ident or ''): return None
        path=self.dsh_sessions/(ident+'.json')
        if not path.is_file(): return None
        try: child=self._dsh_child(path)
        except (OSError,ValueError): return None
        if not child: return None
        child['mode']='unknown'
        for group_id,(title,_values,_updated) in self._dsh_catalogs().items():
            entry=next((e for e in _values if e.get('childId')==ident),None)
            if entry: child['parent'],child['parent_title'],child['mode']=group_id,title,entry.get('mode') or 'unknown';break
        return child

    def dsh_conversation(self, ident, limit=100, before=None):
        child=self.dsh_child(ident)
        if child is None: raise ValueError('This worker conversation is no longer available.')
        if not self.dsh_runner: raise ValueError('Reading a DSH subagent conversation needs the DSH web server. Start it from the DSH card.')
        if not child['parent'] or child['parent']==DSH_UNFILED['id']: raise ValueError('This subagent conversation is no longer available: its parent chat left the 7-day window.')
        task={'session_id':ident,'subagent':{'parentSessionId':child['parent'],'childSessionId':ident,'mode':child.get('mode') or 'unknown'}}
        view=self.dsh_runner.conversation_view(task,limit,before)
        state=view.get('session_state') or 'idle'
        if child['state']=='busy': state='busy'
        return {'worker':{'id':ident,'title':child['label'],'directory':None,'parent':child['parent'],'parent_title':child['parent_title'] or 'DSH conversation'},
                'messages':view['messages'],'permissions':[],'questions':[],'session_state':state}

    # --- unified listing ----------------------------------------------------
    def pending(self, row):
        permissions = self.runner.api('/permission', directory=row['directory'])
        direct = [p for p in permissions if p.get('sessionID')==row['id']]
        mirrors = [p for p in permissions if p.get('sessionID')==row['parent']
                   and p.get('metadata',{}).get('workerSessionID')==row['id']]
        mirrored = {p.get('metadata',{}).get('workerRequestID') for p in mirrors}
        questions = self.runner.api('/question', directory=row['directory'])
        return mirrors+[p for p in direct if p['id'] not in mirrored], [q for q in questions if q.get('sessionID')==row['id']]

    def listing(self, parent=None):
        since=time.time()-self.session_window
        rows=self.rows()
        by_parent={}
        for row in rows: by_parent.setdefault(row['parent'],[]).append(row)
        available, error = True, None
        by_directory={}
        def state_of(row):
            nonlocal available,error
            directory=row['directory']
            if directory not in by_directory:
                try:
                    by_directory[directory] = (self.runner.api('/session/status',directory=directory),
                        self.runner.api('/permission',directory=directory),self.runner.api('/question',directory=directory))
                except (OSError,RuntimeError):
                    available=False;error='OpenCode is unavailable. Saved conversations remain available when it reconnects.'
                    by_directory[directory]=({},{},[])
            status,permissions,questions=by_directory[directory]
            waiting = any(p.get('sessionID')==row['id'] or
                (p.get('sessionID')==row['parent'] and p.get('metadata',{}).get('workerSessionID')==row['id'])
                for p in list(permissions)+list(questions))
            return 'needs_approval' if waiting else status.get(row['id'],{}).get('type','idle') if available else 'unavailable'
        workers=[]
        for children_rows in by_parent.values():
            for row in children_rows:
                row['source']='opencode';row['state']=state_of(row)
                # Finished subagents past the window drop out; live work always stays.
                if row['state'] in LIVE_STATES or max(row['updated'] or 0,row['created'] or 0)>=since: workers.append(row)
        dsh=self.dsh_listing(since)
        workers=workers+dsh['workers']
        # Dropdown choices are exactly the chats with a subagent in the window,
        # newest activity first; zero-subagent chats cannot appear by construction.
        stats={}
        for worker in workers:
            entry=stats.setdefault(worker['parent'],{'title':worker['parent_title'],'source':worker['source'],'updated':0,'total':0,'working':0,'attention':0})
            entry['updated']=max(entry['updated'],worker['updated'] or 0,worker['created'] or 0)
            entry['total']+=1
            if worker['state'] in ('busy','retry'): entry['working']+=1
            if worker['state']=='needs_approval': entry['attention']+=1
        groups=[{**g,'id':gid,'title':g['title'] or gid} for gid,g in stats.items()]
        groups.sort(key=lambda g:(g['updated'],g['id']),reverse=True)
        if error and dsh['available']: error=None
        selected=next((g for g in groups if g['id']==parent),None) if parent else None
        if selected:
            view=[w for w in workers if w['parent']==selected['id']]
            view.sort(key=lambda w:(w['state'] not in LIVE_STATES,-(w['updated'] or 0)))
        else:
            view=[w for w in workers if w['state'] in LIVE_STATES]
            view.sort(key=lambda w:(w['state']!='needs_approval',-(w['updated'] or 0)))
        return {'groups':groups,'parent':selected['id'] if selected else '','workers':view,
                'available':available,'error':error,'window_seconds':self.session_window}

    def conversation(self, ident, limit=100, before=None):
        limit=max(1,min(100,int(limit)))
        try: row=self.worker(ident)
        except ValueError: return self.dsh_conversation(ident,limit,before)
        path='/session/'+quote(ident,safe='')+'/message?limit='+str(limit)
        if before:path+='&before='+quote(before,safe='')
        messages=self.runner.api(path,directory=row['directory'])
        permissions,questions=self.pending(row)
        status=self.runner.api('/session/status',directory=row['directory']).get(ident,{}).get('type','idle')
        return {'worker':row,'messages':messages,'permissions':permissions,'questions':questions,'session_state':status}

    def action(self, body):
        row=self.worker(body.get('id'));permissions,questions=self.pending(row)
        if body.get('action')=='permission':
            request=next((p for p in permissions if p['id']==body.get('permission_id')),None)
            if not request:raise ValueError('This approval is no longer pending. Refresh the conversation.')
            if body.get('response') not in ('once','reject'):raise ValueError('Choose allow once or deny.')
            self.runner.api('/session/'+quote(request['sessionID'],safe='')+'/permissions/'+quote(request['id'],safe=''),
                            {'response':body['response']},row['directory'])
        elif body.get('action')=='question':
            request=next((q for q in questions if q['id']==body.get('question_id')),None)
            if not request:raise ValueError('This question is no longer pending. Refresh the conversation.')
            answers=body.get('answers')
            if not isinstance(answers,list) or len(answers)!=len(request['questions']) or any(not isinstance(a,list) or not a or any(not isinstance(x,str) or not x.strip() or len(x)>10000 for x in a) for a in answers):
                raise ValueError('Answer each question.')
            self.runner.api('/question/'+quote(request['id'],safe='')+'/reply',{'answers':answers},row['directory'])
        else:raise ValueError('Worker conversations support approvals and answers only.')
        return {'replied':True}
