import importlib.util
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from under_test import APP

spec=importlib.util.spec_from_file_location('workers',APP/'phone-workers.py')
w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)

NOW=time.time()

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Path(self.temp.name)/'test.db'
        with sqlite3.connect(self.db) as db:
            db.execute('CREATE TABLE session(id TEXT,parent_id TEXT,title TEXT,directory TEXT,time_updated INTEGER,time_created INTEGER,time_archived INTEGER)')
            db.execute('CREATE TABLE message(id TEXT,session_id TEXT,time_created INTEGER,data TEXT)')
            db.execute('CREATE TABLE part(message_id TEXT,data TEXT)')
            db.executemany('INSERT INTO session VALUES(?,?,?,?,?,?,NULL)',[
                ('parent',None,'Main chat',self.temp.name,1,1),('one','parent','Research',self.temp.name,3,3),
                ('two','parent','Review',self.temp.name,2,2),('other',None,'Unrelated',self.temp.name,4,4)])
        db.close()
        self.permissions=[];self.questions=[];self.calls=[];self.offline=False
        self.runner=SimpleNamespace(api=self.api,controller=SimpleNamespace(status=lambda:{'gate':{'owner_session':'parent'}}))
        # Toy epoch fixtures stay visible: these tests exercise the view/window logic, not the horizon.
        self.workers=w.Workers(self.runner,self.db,Path(self.temp.name)/'no-dsh',session_window=float('inf'))
    def tearDown(self):self.temp.cleanup()
    def api(self,path,body=None,directory=None):
        self.calls.append((path,body,directory))
        if self.offline:raise OSError('Disconnected')
        if path=='/permission':return self.permissions
        if path=='/question':return self.questions
        if path=='/session/status':return {'one':{'type':'busy'}}
        if '/message?' in path:return [{'info':{'id':'message'},'parts':[{'type':'text','text':'Working'}]}]
        return True
    def test_default_view_shows_only_running_right_now(self):
        result=self.workers.listing()
        self.assertEqual(result['parent'],'')
        # 'one' is busy via /session/status; the idle 'two' stays out of the running view.
        self.assertEqual([x['id'] for x in result['workers']],['one'])
        self.assertTrue(result['groups'],'chats with subagents still populate the dropdown')
        self.assertEqual(result['window_seconds'],float('inf'))
    def test_chat_view_lists_every_windowed_worker(self):
        with sqlite3.connect(self.db) as db:
            for i in range(10):
                db.execute('INSERT INTO message VALUES(?,?,?,?)',(str(i),'parent',100+i*100,'{"role":"user"}'))
                for j in range(2):
                    db.execute('INSERT INTO session VALUES(?,?,?,?,?,?,NULL)',(f'w{i}-{j}','parent','Worker',self.temp.name,101+i*100+j,101+i*100+j))
        db.close()
        result=self.workers.listing('parent')
        self.assertEqual(result['parent'],'parent')
        ids={x['id'] for x in result['workers']}
        self.assertIn('w0-0',ids);self.assertIn('w9-1',ids);self.assertEqual(ids,set(f'w{i}-{j}' for i in range(10) for j in range(2))|{'one','two'})
        self.assertEqual(result['workers'][0]['id'],'one','live worker first')
        self.assertTrue(all(x['parent']=='parent' for x in result['workers']))
        self.assertEqual([g['id'] for g in result['groups']],['parent'])
    def test_discovery_and_chat_view_do_not_create_or_start(self):
        result=self.workers.listing('parent')
        self.assertEqual(len(result['workers']),2)
        self.assertEqual(result['workers'][0]['state'],'busy')
        self.workers.conversation('one',100,'older')
        self.assertIn(('/session/one/message?limit=100&before=older',None,self.temp.name),self.calls)
        self.assertTrue(all(body is None for _,body,_ in self.calls))
    def test_offline_parent_only_gate_fallback_still_lists_and_allows_reply(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        (dsh/'session-main.json').write_text(json.dumps({'record':{'identity':{},'rows':{'title':{'val':'Greeting'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'gsh-1','label':'Check disk','childCreatedAt':1000,'mode':'one-shot'}]}}}}}}),encoding='utf-8')
        (dsh/'gsh-1.json').write_text(json.dumps({'record':{'identity':{'createdAt':1000},'rows':{'subagent':{'val':{'identity':{'label':'Check disk'}}},'sessionStats':{'val':{'openStep':{},'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':False}}}}}),encoding='utf-8')
        self.workers.dsh_sessions=dsh
        self.offline=True
        result=self.workers.listing()
        self.assertFalse(result['available'])
        self.assertIsNone(result['error'])
        # OpenCode offline: the busy DSH child is what the running view can show.
        self.assertEqual([x['id'] for x in result['workers']],['gsh-1'])
        self.assertEqual(len([x for x in self.workers.listing('parent')['workers']]),2)
        self.assertTrue(any(g['source']=='dsh' for g in result['groups']))
        self.permissions=[{'id':'p1','sessionID':'one','permission':'edit','patterns':['src/a.ts'],'metadata':{}}]
        self.runner.api=self.api
        self.offline=False
        self.runner.api=lambda path,body=None,directory=None:(self.calls.append((path,body,directory)) or True) if path.startswith('/session/one/permissions/p1') else self.api(path,body,directory)
        self.assertEqual(self.workers.action({'id':'one','action':'permission','permission_id':'p1','response':'once'}),{'replied':True})
        self.assertEqual(self.calls[-1][0],'/session/one/permissions/p1')
    def test_offline_no_gate_no_dsh(self):
        self.runner.controller.status=lambda:{}
        self.permissions=[]
        self.offline=True
        result=self.workers.listing()
        self.assertEqual(result['error'],'OpenCode is unavailable. Saved conversations remain available when it reconnects.')
        self.assertEqual(result['workers'],[],'unavailable rows are not running work')
        chat=self.workers.listing('parent')
        self.assertEqual([x['id'] for x in chat['workers']],['one','two'])
        self.assertEqual(chat['workers'][0]['state'],'unavailable')
    def test_week_window_drops_old_conversations_and_keeps_live_work(self):
        db=Path(self.temp.name)/'window.db'
        with sqlite3.connect(db) as conn:
            conn.execute('CREATE TABLE session(id TEXT,parent_id TEXT,title TEXT,directory TEXT,time_updated INTEGER,time_created INTEGER,time_archived INTEGER)')
            conn.execute('CREATE TABLE message(id TEXT,session_id TEXT,time_created INTEGER,data TEXT)')
            conn.execute('CREATE TABLE part(message_id TEXT,data TEXT)')
            hour=3600*1000
            conn.executemany('INSERT INTO session VALUES(?,?,?,?,?,?,NULL)',[
                ('old-chat',None,'Old chat','C:/w',NOW-8*24*hour,NOW-8*24*hour),
                ('old-idle','old-chat','Stale worker','C:/w',NOW-8*24*hour,NOW-8*24*hour),
                ('live-chat',None,'Live chat','C:/w',NOW-8*24*hour,NOW-8*24*hour),
                ('live-old','live-chat','Reused worker','C:/w',NOW-8*24*hour,NOW-8*24*hour),
                ('fresh-chat',None,'Fresh chat','C:/w',NOW,NOW),
                ('fresh-worker','fresh-chat','New worker','C:/w',NOW,NOW)])
        conn.close()
        def api(path,body=None,directory=None):
            if path=='/session/status':return {'live-old':{'type':'busy'}}
            if path in ('/permission','/question'):return []
            return {}
        runner=SimpleNamespace(api=api,controller=SimpleNamespace(status=lambda:{'gate':{}}))
        workers=w.Workers(runner,db,Path(self.temp.name)/'no-dsh')
        result=workers.listing()
        self.assertEqual({g['id'] for g in result['groups']},{'live-chat','fresh-chat'})
        self.assertEqual([x['id'] for x in result['workers']],['live-old'],'running view shows only the busy reused worker')
        live=workers.listing('live-chat')
        self.assertEqual([x['id'] for x in live['workers']],['live-old'])
        fresh=workers.listing('fresh-chat')
        self.assertEqual([x['id'] for x in fresh['workers']],['fresh-worker'])
    def test_groups_merge_sources_live_first(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        (dsh/'session-live.json').write_text(json.dumps({'record':{'identity':{},'rows':{'title':{'val':'Note apps'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'price-check','label':'price-check','childCreatedAt':int(NOW*1000),'mode':'continuable'}]}}}}}}),encoding='utf-8')
        (dsh/'price-check.json').write_text(json.dumps({'record':{'identity':{'createdAt':int(NOW*1000)},'rows':{'subagent':{'val':{'identity':{'label':'price-check'}}},'sessionStats':{'val':{'openStep':{},'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':False}}}}}),encoding='utf-8')
        os.utime(dsh/'session-live.json',(NOW,NOW));os.utime(dsh/'price-check.json',(NOW,NOW))
        self.workers.dsh_sessions=dsh
        result=self.workers.listing()
        dsh_group=next(g for g in result['groups'] if g['id']=='session-live')
        self.assertEqual(dsh_group['source'],'dsh');self.assertEqual(dsh_group['working'],1);self.assertEqual(dsh_group['title'],'Note apps')
        oc_group=next(g for g in result['groups'] if g['id']=='parent')
        self.assertEqual(oc_group['working'],1)
        # Newest activity first: the DSH chat just ran; the opencode fixture's rows are epoch-old.
        self.assertEqual(result['groups'][0]['id'],'session-live')
        running=next(x for x in result['workers'] if x['id']=='price-check')
        self.assertEqual(running['source'],'dsh');self.assertEqual(running['parent_title'],'Note apps')
    def test_chat_without_subagents_never_lists(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        # A main session whose catalog entries name no actual child (archived
        # shell) owns zero subagents and must not appear in the dropdown.
        (dsh/'session-empty.json').write_text(json.dumps({'record':{'identity':{},'rows':{'title':{'val':'No workers ever'},'subagentCatalog':{'val':{'head':{'values':[{'label':'broken entry'}]}}}}}}),encoding='utf-8')
        (dsh/'session-plain.json').write_text(json.dumps({'record':{'identity':{},'rows':{'title':{'val':'Plain chat'}}}}),encoding='utf-8')
        # OpenCode parent whose only child is outside the 7-day window drops out too.
        self.workers.dsh_sessions=dsh
        result=self.workers.listing()
        self.assertNotIn('session-empty',[g['id'] for g in result['groups']])
        self.assertNotIn('session-plain',[g['id'] for g in result['groups']])
        self.assertNotIn('other',[g['id'] for g in result['groups']],'a parent with no child rows is not a group')
    def test_dsh_conversation_reads_child_via_runner(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        (dsh/'session-main.json').write_text(json.dumps({'record':{'identity':{},'rows':{'title':{'val':'Greeting'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'price-check','label':'price-check','childCreatedAt':1000,'mode':'continuable'}]}}}}}}),encoding='utf-8')
        (dsh/'price-check.json').write_text(json.dumps({'record':{'identity':{'createdAt':1000},'rows':{'subagent':{'val':{'identity':{'label':'price-check'}}},'sessionStats':{'val':{'openStep':{},'turns':2}},'subagentTiming':{'val':{'lastTurnCompleted':False}}}}}),encoding='utf-8')
        seen={}
        def conversation_view(task,limit,before):
            seen.update(task=task,limit=limit,before=before)
            return {'messages':[{'info':{'id':'a2','role':'assistant','time':{'created':2}},'parts':[{'type':'text','text':'Found twelve prices'}]}],'session_state':'idle','permissions':[],'questions':[]}
        self.workers.dsh_sessions=dsh
        self.workers.dsh_runner=SimpleNamespace(conversation_view=conversation_view)
        result=self.workers.conversation('price-check','100',None)  # HTTP passes strings through
        self.assertEqual(seen['task']['session_id'],'price-check')
        self.assertEqual(seen['task']['subagent'],{'parentSessionId':'session-main','childSessionId':'price-check','mode':'continuable'})
        self.assertEqual(seen['limit'],100)
        self.assertEqual(result['worker']['title'],'price-check')
        self.assertEqual(result['worker']['parent_title'],'Greeting')
        self.assertEqual(result['messages'][0]['parts'][0]['text'],'Found twelve prices')
        self.assertEqual(result['session_state'],'busy')
        self.assertEqual(result['permissions'],[])
    def test_dsh_conversation_requires_child_and_runner(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        (dsh/'session-main.json').write_text(json.dumps({'record':{'identity':{},'rows':{'title':{'val':'Greeting'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'price-check','label':'price-check','childCreatedAt':1000,'mode':'continuable'}]}}}}}}),encoding='utf-8')
        (dsh/'price-check.json').write_text(json.dumps({'record':{'identity':{'createdAt':1000},'rows':{'subagent':{'val':{'identity':{'label':'price-check'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}}}}),encoding='utf-8')
        (dsh/'orphan-kid.json').write_text(json.dumps({'record':{'identity':{'createdAt':1000},'rows':{'subagent':{'val':{'identity':{'label':'Orphan'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}}}}),encoding='utf-8')
        self.workers.dsh_sessions=dsh
        with self.assertRaisesRegex(ValueError,'no longer available'):self.workers.conversation('../escape',100,None)
        with self.assertRaisesRegex(ValueError,'no longer available'):self.workers.conversation('missing-uuid',100,None)
        with self.assertRaisesRegex(ValueError,'DSH web server'):self.workers.conversation('price-check',100,None)
        self.workers.dsh_runner=SimpleNamespace(conversation_view=lambda task,limit,before:{'messages':[],'session_state':'idle','permissions':[],'questions':[]})
        result=self.workers.conversation('price-check',100,None)
        self.assertEqual(result['session_state'],'idle')
        with self.assertRaisesRegex(ValueError,'no longer available'):self.workers.conversation('orphan-kid',100,None)
    def test_dsh_child_projection_without_touching_dsh_state(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        def write(name,rows,modified_offset=0):
            p=dsh/name
            p.write_text(json.dumps({'record':{'identity':{'createdAt':1000},'rows':rows}}),encoding='utf-8')
            os.utime(p,(NOW-modified_offset,NOW-modified_offset))
        write('session-main.json',{'title':{'val':'Greeting'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'price-check','label':'price-check','childCreatedAt':1000}]}}}})
        write('price-check.json',{'subagent':{'val':{'identity':{'label':'price-check'}}},'sessionStats':{'val':{'openStep':{'turn':1},'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':False}},'modelSelection':{'val':{'lastUsed':{'model':'qwen3.8-27b'}}}})
        self.workers.dsh_sessions=dsh
        view=self.workers.dsh_listing(-1)
        self.assertTrue(view['available'])
        self.assertEqual(view['groups'][0]['title'],'Greeting')
        self.assertEqual(view['groups'][0]['source'],'dsh')
        row=view['workers'][0]
        self.assertEqual(row['id'],'price-check');self.assertEqual(row['label'],'price-check')
        self.assertEqual(row['model'],'qwen3.8-27b');self.assertEqual(row['state'],'busy')
        self.assertEqual(row['turns'],1);self.assertEqual(row['created'],1.0)
        self.assertEqual(row['parent'],'session-main');self.assertEqual(row['parent_title'],'Greeting')
        self.assertEqual(row['source'],'dsh')
    def test_dsh_listing_groups_children_by_catalog(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        def write(name,rows,modified_offset=0):
            p=dsh/name
            p.write_text(json.dumps({'record':{'identity':{'createdAt':NOW-modified_offset},'rows':rows}}),encoding='utf-8')
            os.utime(p,(NOW-modified_offset,NOW-modified_offset))
        write('session-older.json',{'title':{'val':'Greeting'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'done-1','label':'Check C: disk and .dsh size','childCreatedAt':NOW*1000}]}}}},3600)
        write('session-newer.json',{'title':{'val':'Morning'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'done-2','label':'Earlier DSH worker','childCreatedAt':NOW*1000}]}}}})
        write('done-1.json',{'subagent':{'val':{'identity':{'label':'Check C: disk and .dsh size'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}},3600)
        write('done-2.json',{'subagent':{'val':{'identity':{'label':'Earlier DSH worker'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}})
        write('orphan-3.json',{'subagent':{'val':{'identity':{'label':'Unlisted'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}})
        self.workers.dsh_sessions=dsh
        view=self.workers.dsh_listing(-1)
        self.assertEqual([g['id'] for g in view['groups']],['session-newer','dsh-unfiled','session-older'])
        self.assertEqual(next(x for x in view['workers'] if x['id']=='done-1')['parent'],'session-older')
        self.assertEqual(next(x for x in view['workers'] if x['id']=='done-2')['parent'],'session-newer')
        self.assertEqual(next(x for x in view['workers'] if x['id']=='orphan-3')['parent'],'dsh-unfiled')
        self.assertEqual(view['groups'][0]['total'],1)
        self.assertEqual(view['groups'][0]['attention'],0)
    def test_dsh_week_window_drops_finished_history(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        def write(name,rows,modified_offset=0):
            p=dsh/name
            p.write_text(json.dumps({'record':{'identity':{'createdAt':NOW-modified_offset},'rows':rows}}),encoding='utf-8')
            os.utime(p,(NOW-modified_offset,NOW-modified_offset))
        write('session-old.json',{'title':{'val':'Ancient chat'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'old-done','label':'Ancient worker','childCreatedAt':(NOW-8*86400)*1000}]}}}},8*86400)
        write('old-done.json',{'subagent':{'val':{'identity':{'label':'Ancient worker'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}},8*86400)
        write('session-kept.json',{'title':{'val':'Old but reused'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'old-child','label':'Reused worker','childCreatedAt':(NOW-8*86400)*1000}]}}}},8*86400)
        write('old-child.json',{'subagent':{'val':{'identity':{'label':'Reused worker'}}},'sessionStats':{'val':{'openStep':None,'turns':3}},'subagentTiming':{'val':{'lastTurnCompleted':True}}},60)
        self.workers.dsh_sessions=dsh
        view=self.workers.dsh_listing(NOW-7*86400)
        self.assertEqual([g['id'] for g in view['groups']],['session-kept'])
        self.assertEqual([x['id'] for x in view['workers']],['old-child'])
    def test_dsh_listing_handles_corrupt_and_untracked(self):
        dsh=Path(self.temp.name)/'dsh';dsh.mkdir()
        (dsh/'corrupt.json').write_text('{nope',encoding='utf-8')
        (dsh/'plain.json').write_text(json.dumps({'record':{'rows':{'title':{'val':'A chat'}}}}),encoding='utf-8')
        write=lambda name,rows,modified_offset=0:(dsh/name).write_text(json.dumps({'record':{'identity':{'createdAt':NOW-modified_offset},'rows':rows}}),encoding='utf-8')
        write('done-no-cat.json',{'subagent':{'val':{'identity':{'label':'No catalog'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':True}}})
        write('session-dead.json',{'title':{'val':'Greeting'},'subagentCatalog':{'val':{'head':{'values':[{'childId':'dead','label':'Dead worker','childCreatedAt':1000}]}}}})
        write('dead.json',{'subagent':{'val':{'identity':{'label':'Dead worker'}}},'sessionStats':{'val':{'openStep':None,'turns':1}},'subagentTiming':{'val':{'lastTurnCompleted':False}}})
        stale=dsh/'dead.json';old=stale.stat().st_mtime-7200
        os.utime(stale,(old,old))
        view=w.Workers(self.runner,self.db,dsh).dsh_listing(-1)
        self.assertTrue(any(x['id']=='dead' and x['parent']=='session-dead' for x in view['workers']))
        self.assertTrue(any(x['label']=='No catalog' and x['parent']=='dsh-unfiled' for x in view['workers']))
        dead=next(x for x in view['workers'] if x['id']=='dead')
        self.assertEqual(dead['state'],'unknown')
    def test_dsh_listing_unavailable_without_directory(self):
        view=self.workers.dsh_listing(-1)
        self.assertFalse(view['available']);self.assertEqual(view['workers'],[]);self.assertIsNone(view['error'])
    def test_dropdown_groups_carry_counts(self):
        result=self.workers.listing()
        parent_group=next(g for g in result['groups'] if g['id']=='parent')
        self.assertEqual(parent_group['total'],2)
        self.assertEqual(parent_group['working'],1)
        self.assertEqual(parent_group['attention'],0)
        self.assertEqual(result['groups'][0]['id'],'parent','newest activity first')
        result=self.workers.listing('parent')
        self.assertEqual(result['parent'],'parent')
        self.assertEqual([x['id'] for x in result['workers']],['one','two'],'live worker listed first in the chat view')
        result=self.workers.listing('does-not-exist')
        self.assertEqual(result['parent'],'','an unknown chat falls back to the running view')
        self.assertEqual([x['id'] for x in result['workers']],['one'])

if __name__=='__main__':unittest.main(verbosity=2)
