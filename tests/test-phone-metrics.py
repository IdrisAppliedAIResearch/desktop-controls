import base64
import importlib.util
from contextlib import contextmanager, closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock
from under_test import APP

spec=importlib.util.spec_from_file_location('metrics',APP/'phone-metrics.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

@contextmanager
def fixture_db(path):
    with closing(sqlite3.connect(path)) as db:
        with db: yield db


def dsh_event(seq, model, ts, usage):
    return {'type':'assistant/message','seq':seq,'time':ts,
            'data':{'usage':usage,'message':{'source':{'provider':'local','model':model}}}}


def write_dsh_session(directory, events):
    import zstandard as zstd
    path = directory/'session.v4.jsonl.zstd'
    path.write_bytes(zstd.ZstdCompressor().compress('\n'.join(json.dumps(e) for e in events).encode()))
    return path


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.chat=self.root/'chat.db';self.legacy=self.root/'legacy.db'
        self.now=datetime.now().replace(hour=12,minute=0,second=0,microsecond=0).timestamp()
        with fixture_db(self.chat) as db:
            db.executescript('CREATE TABLE message(id,session_id,time_created,time_updated,data); CREATE TABLE session(id,parent_id,title,time_updated,time_archived); CREATE TABLE part(session_id,time_updated,data);')
            for i,(days,model,complete) in enumerate(((0,m.MODELS[0],True),(2,'deepseek-v4.1-flash-1214',True),(10,m.MODELS[0],True),(0,'gpt-4o',True),(0,m.MODELS[0],False),(10,'qwen3.8-27b',True))):
                stamp=int((self.now-days*86400)*1000)
                data={'role':'assistant','modelID':model,'tokens':{'input':100,'output':20,'reasoning':5,'cache':{'read':50,'write':0}},'time':{'completed':stamp+1000} if complete else {},'text':'PRIVATE PROMPT MUST NOT LEAK'}
                db.execute('INSERT INTO message VALUES(?,?,?,?,?)',(str(i),'session',stamp,stamp+1000,json.dumps(data)))
            db.execute('INSERT INTO session VALUES(?,?,?,?,NULL)',('session',None,'My task',int(self.now*1000)))
            db.execute('INSERT INTO part VALUES(?,?,?)',('session',int(self.now*1000),json.dumps({'type':'tool','tool':'read','state':{'status':'running','input':'PRIVATE TOOL ARG'}})))
        with fixture_db(self.legacy) as db:
            db.executescript('CREATE TABLE lifetime(id,prompt_tokens,generated_tokens);CREATE TABLE state(id,last_prompt,last_generated);CREATE TABLE snapshots(timestamp);INSERT INTO lifetime VALUES(1,1000,200);INSERT INTO state VALUES(1,500,50);INSERT INTO snapshots VALUES("2026-09-28T12:00:00");')
        # 2026-12-05: the retained NInfer ledger fixture is back with its projection.
        (self.root/'logs').mkdir()
        with fixture_db(self.root/'logs/ninfer-metrics.sqlite3') as db:
            db.executescript('CREATE TABLE ninfer_requests(server_instance_id TEXT, request_id TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, prefix_cache_hit_tokens INTEGER); INSERT INTO ninfer_requests VALUES("s1","1",100,30,80),("s1","2",50,10,40);')
        events=[{'event':'request_started','request_id':'a','model':m.MODELS[0],'time':100},{'event':'request_finished','request_id':'a','model':m.MODELS[0],'time':105,'seconds':5,'ttft':1.2},{'event':'restore_started','batch_id':'b','time':110},{'event':'batch_finished','batch_id':'b','time':116,'restored':True}]
        (self.root/'logs/handoff-events.jsonl').write_text('\n'.join(json.dumps(x) for x in events)+'\n{"partial":')
        # The Flash Next engine-log source also globs the machine's ~/.cache/basalt;
        # tests are hermetic unless a case patches it deliberately (see the basalt tests).
        self._engineGlob=patch.object(m.glob,'glob',return_value=[]);self._engineGlob.start()
        # 2026-12-05: hermetic DSH session store; tests must never scan the real ~/.dsh.
        self.dsh=self.root/'dsh-sessions'
        (self.dsh/'--ws--'/'session-dsh1').mkdir(parents=True)
        self.metrics=m.Metrics(self.root,self.chat,self.legacy,dsh=self.dsh)
    def tearDown(self):self._engineGlob.stop();self.tmp.cleanup()
    def test_ranges_and_reasoning_not_double_counted(self):
        value=self.metrics.chats(self.now)
        self.assertEqual(value['ranges']['today']['totals']['requests'],1)
        self.assertEqual(value['ranges']['week']['totals']['requests'],2)
        self.assertEqual(value['ranges']['all']['totals']['requests'],4)
        self.assertEqual(value['ranges']['today']['totals']['accounted'],170)
        self.assertEqual(value['ranges']['today']['totals']['reasoning'],5)
    def test_context_includes_cache_and_excludes_output(self):
        self.assertEqual(self.metrics.chats(self.now)['latest']['context_tokens'],150)
    def test_chart_has_seven_days_including_zero_days(self):
        days=self.metrics.chats(self.now)['days'];self.assertEqual(len(days),7)
        self.assertEqual(sum(day['accounted'] for day in days),340)
        self.assertEqual(sum(day['accounted']==0 for day in days),5)
    def test_no_prompt_or_tool_content_exported(self):
        data=json.dumps(self.metrics.collect());self.assertNotIn('PRIVATE',data)
        self.assertEqual(self.metrics.chats(self.now)['sessions'][0]['stage'],'Tool: read')
    def test_legacy_does_not_add_current_counters_twice(self):
        data=self.metrics.historical();self.assertEqual(data['input']+data['output'],1200)
    def test_retired_27b_history_stays_in_the_ledger(self):
        # Insert the retired-route row BEFORE the first sync: the OpenCode ledger
        # cursor is incremental (10-min overlap), so an old-dated message inserted
        # after the cursor has advanced is by design never rescanned.
        with fixture_db(self.chat) as db:
            stamp=int((self.now-3*86400)*1000)
            data={'role':'assistant','modelID':'qwen3.8-27b','tokens':{'input':7,'output':3,'reasoning':0,'cache':{'read':5,'write':0}},'time':{'completed':stamp+1000}}
            db.execute('INSERT INTO message VALUES(?,?,?,?,?)',('hist27','session',stamp,stamp+1000,json.dumps(data)))
        value=self.metrics.chats(self.now)
        self.assertEqual(value['ranges']['all']['models']['qwen3.8-27b']['output'],23)
        self.assertEqual(value['ranges']['all']['totals']['output'],83)
        self.assertEqual(value['ranges']['today']['models']['qwen3.8-27b']['requests'],0)
        self.assertEqual(value['ranges']['week']['models']['qwen3.8-27b']['requests'],1)
        self.assertNotIn('qwen3.8-27b',m.MODELS,'the live roster stays retired')
        days={day['date']:day for day in value['days']}
        self.assertEqual(days[datetime.fromtimestamp(self.now-3*86400).strftime('%Y-%m-%d')]['accounted'],15)
    def test_subagent_worker_usage_attributes_to_qwen4(self):
        # 2026-12-09: delegate_35b workers run under the sub-agent-mode id; their
        # usage belongs to the qwen4 route (same engine/pack), not a roster slot.
        stamp=int((self.now-86400)*1000)
        with fixture_db(self.chat) as db:
            data={'role':'assistant','modelID':'qwen4-35b-a3b-subagent','tokens':{'input':40,'output':8,'reasoning':0,'cache':{'read':20,'write':0}},'time':{'completed':stamp+1000}}
            db.execute('INSERT INTO message VALUES(?,?,?,?,?)',('sub1','session',stamp,stamp+1000,json.dumps(data)))
        value=self.metrics.chats(self.now)
        self.assertNotIn('qwen4-35b-a3b-subagent',value['ranges']['all']['models'],'the sub-agent id never appears as its own model')
        # setUp seeds two completed MODELS[0] (=qwen4 since the flash-next retirement)
        # rows at output 20 each; the worker's 8 must fold on top of them, not appear alone.
        self.assertEqual(value['ranges']['all']['models']['qwen4-35b-a3b']['output'],48,'worker output folds into the qwen4 route')
        self.assertEqual(value['ranges']['all']['models']['qwen4-35b-a3b']['requests'],3)
        now_ms=int(self.now*1000)
        write_dsh_session(self.dsh/'--ws--'/'session-dsh1',[
            dsh_event(1,'qwen4-35b-a3b-subagent',now_ms-5000,{'inputTokens':30,'outputTokens':6,'cacheReadTokens':10})])
        value=self.metrics.chats(self.now)
        self.assertEqual(value['ranges']['all']['models']['qwen4-35b-a3b']['output'],54,'DSH worker output folds into qwen4 too')
        self.assertNotIn('qwen4-35b-a3b-subagent',value['ranges']['all']['models'])
    def test_dsh_feed_counts_harness_runs_and_survives_cleanup(self):
        now_ms=int(self.now*1000)
        path=write_dsh_session(self.dsh/'--ws--'/'session-dsh1',[
            dsh_event(1,'qwen4-35b-a3b',now_ms-5000,{'inputTokens':100,'outputTokens':10,'cacheReadTokens':50}),
            dsh_event(2,'gpt-4o',now_ms-4000,{'inputTokens':10,'outputTokens':1}),
            dsh_event(3,'qwen3.8-27b',now_ms-3000,{'inputTokens':7,'outputTokens':3,'cacheReadTokens':5})])
        value=self.metrics.chats(self.now)
        # setUp seeds two completed qwen4 rows (output 20, cache_read 50 each);
        # the DSH event adds output 10 / cache_read 50 on top of them.
        self.assertEqual(value['ranges']['all']['models']['qwen4-35b-a3b']['output'],50)
        self.assertEqual(value['ranges']['all']['models']['qwen4-35b-a3b']['cache_read'],150)
        self.assertEqual(value['ranges']['all']['models']['qwen3.8-27b']['output'],23,'fixture 20 + dsh 3')
        self.assertNotIn('gpt-4o',value['ranges']['all']['models'],'attribution roster unchanged')
        self.assertEqual(self.metrics.sync_dsh_ledger(),0,'unchanged session file must not re-insert')
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['models']['qwen4-35b-a3b']['output'],50)
        path.unlink()
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['models']['qwen4-35b-a3b']['output'],50,
                         'cleaning up session files must not move the ledger')
    def test_ledger_totals_survive_conversation_cleanup(self):
        before=self.metrics.chats(self.now)['ranges']['all']['totals']
        self.assertEqual(before['requests'],4)
        self.metrics.sync_ledger()
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['totals'],before,'re-scans must not double count')
        with fixture_db(self.chat) as db:
            db.execute('DELETE FROM message')
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['totals'],before,'cleanup on device must not move the ledger')
        days={day['date']:day['accounted'] for day in self.metrics.chats(self.now)['days']}
        self.assertEqual(days[datetime.fromtimestamp(self.now).strftime('%Y-%m-%d')],170)
        self.assertEqual(days[datetime.fromtimestamp(self.now-2*86400).strftime('%Y-%m-%d')],170)
    def test_native_ledger_aggregates_the_retained_ninfer_database(self):
        value=self.metrics.native_requests()
        self.assertEqual(value,{'requests':2,'input':150,'output':40,'cache_read':120})
        self.assertTrue(self.metrics.collect()['sources']['native']['available'])
    def test_strata_saved_log_rates_and_unknown_timings(self):
        (self.root/'logs/strata-q4kxl.engine.log').write_text('pack Qwen4-35B-A3B-NVFP4 loaded\nstrata serve: prompt 100 tokens = 80 reused + 20 read in 500 ms (40.0 tok/s), 30 generated in 1000 ms (30.0 tok/s)\nstrata serve: prompt unfinished')
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[]):data=self.metrics.strata_requests()['latest']
        self.assertEqual(data['prefill_tps'],40);self.assertEqual(data['decode_tps'],30)
        self.assertEqual(data['prefix_cache_hit_tokens'],80)
        self.assertIsNone(data['ttft_seconds']);self.assertIsNone(data['total_seconds'])
        self.assertIsInstance(data['time'],float);self.assertGreater(data['time'],0)
    def test_strata_reads_running_backend_directly(self):
        proc=MagicMock();proc.info={'cmdline':['python',str(self.root/'serve-basalt-qwen4.py'),'--port','10001']}
        payload={'requests':[{'time':1,'finish':'stop','prompt_tokens':100,'reused':80,'output_tokens':30,'prompt_ms':500,'decode_ms':1000,'decode_tok_s':30,'duration_s':1.7,'ttft_s':0.25}]}
        with patch.object(m.psutil,'process_iter',return_value=[proc]),patch.object(m.http.client,'HTTPConnection') as connection:
            connection.return_value.getresponse.return_value.status=200
            connection.return_value.getresponse.return_value.read.return_value=json.dumps(payload).encode()
            data=self.metrics.strata_requests()['latest']
            connection.assert_called_once_with('127.0.0.1',10001,timeout=1)
            connection.return_value.request.assert_called_once_with('GET','/metrics')
            self.assertEqual(data['prefill_tps'],40);self.assertEqual(data['total_seconds'],1.7)
            self.assertEqual(data['ttft_seconds'],0.25);self.assertEqual(data['ttft_source'],'engine')
    def test_basalt_saved_log_rates(self):
        fake=self.root/'basalt-engine.log'
        fake.write_text('pack Qwen4-35B-A3B-NVFP4 loaded\nbasalt serve: prompt 100 tokens = 80 reused + 20 read in 500 ms (40.0 tok/s), 30 generated in 1000 ms (30.0 tok/s)\n')
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[str(fake)]):
            data=self.metrics.strata_requests()['latest']
        self.assertEqual(data['source'],'log');self.assertEqual(data['model'],m.MODELS[0]);self.assertEqual(data['prefill_tps'],40);self.assertEqual(data['decode_tps'],30)
    def test_basalt_reads_running_backend_directly(self):
        proc=MagicMock();proc.info={'cmdline':['python',str(self.root/'serve-basalt-qwen4.py'),'--config','x.json','--host','127.0.0.1','--port','10001']}
        payload={'requests':[{'time':1,'finish':'stop','prompt_tokens':100,'reused':80,'output_tokens':30,'prompt_ms':500,'decode_ms':1000,'decode_tok_s':30,'duration_s':1.7}]}
        with patch.object(m.psutil,'process_iter',return_value=[proc]),patch.object(m.http.client,'HTTPConnection') as connection:
            connection.return_value.getresponse.return_value.status=200
            connection.return_value.getresponse.return_value.read.return_value=json.dumps(payload).encode()
            data=self.metrics.strata_requests()['latest']
            connection.assert_called_once_with('127.0.0.1',10001,timeout=1)
            connection.return_value.request.assert_called_once_with('GET','/metrics')
            self.assertEqual(data['prefill_tps'],40);self.assertEqual(data['total_seconds'],1.7)
    def test_strata_by_model_separates_packs(self):
        q4=self.root/'qwen4-engine.log';q4.write_text('pack Qwen4-35B-A3B-NVFP4 loaded\nbasalt serve: prompt 500 tokens = 0 reused + 500 read in 40000 ms (12.5 tok/s), 10 generated in 50 ms (200.0 tok/s)\n')
        muse=self.root/'muse-engine.log';muse.write_text('pack Muse-Glimmer-1.5-30B-NVFP4.basalt loaded\nbasalt serve: prompt 100 tokens = 80 reused + 20 read in 500 ms (40.0 tok/s), 30 generated in 1000 ms (30.0 tok/s)\n')
        flash=self.root/'flash-engine.log';flash.write_text('pack Qwen3.8-FN loaded\nbasalt serve: prompt 999 tokens = 0 reused + 999 read in 1000 ms (999.0 tok/s), 99 generated in 1000 ms (99.0 tok/s)\n')
        os.utime(flash,(self.now-10,self.now-10));os.utime(muse,(self.now-8,self.now-8));os.utime(q4,(self.now-5,self.now-5))
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[str(flash),str(muse),str(q4)]):data=self.metrics.strata_requests()
        self.assertEqual(set(data['by_model']),{m.MODELS[0],m.MODELS[2]})
        self.assertNotIn('qwen3.8-flash-next',data['by_model'],'retired flash-next pack must be skipped, not defaulted to MODELS[0]')
        self.assertEqual(data['by_model'][m.MODELS[0]]['decode_tps'],200)
        self.assertEqual(data['by_model'][m.MODELS[2]]['decode_tps'],30)
        self.assertIs(data['latest'],data['by_model'][m.MODELS[0]],'newest pack wins latest')
    def test_strata_by_model_muse_log(self):
        muse=self.root/'muse-engine.log';muse.write_text('pack Muse-Glimmer-1.5-30B-NVFP4.basalt loaded\nbasalt serve: prompt 65698 tokens = 0 reused + 65698 read in 6645 ms (9839.7 tok/s), 1200 generated in 4070 ms (294.8 tok/s)\n')
        mistral=self.root/'mistral-engine.log';mistral.write_text('pack Mistral-5-Nano loaded\nbasalt serve: prompt 200 tokens = 40 reused + 160 read in 800 ms (200.0 tok/s), 25 generated in 500 ms (50.0 tok/s)\n')
        flash=self.root/'flash-muse.log';flash.write_text('pack Qwen3.8-FN loaded\nbasalt serve: prompt 999 tokens = 0 reused + 999 read in 1000 ms (999.0 tok/s), 99 generated in 1000 ms (99.0 tok/s)\n')
        os.utime(flash,(self.now-10,self.now-10));os.utime(mistral,(self.now-8,self.now-8));os.utime(muse,(self.now-5,self.now-5))
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[str(flash),str(mistral),str(muse)]):data=self.metrics.strata_requests()
        self.assertEqual(set(data['by_model']),{m.MODELS[2],m.MODELS[3]})
        self.assertNotIn('qwen3.8-flash-next',data['by_model'],'retired flash-next pack must be skipped')
        self.assertEqual(data['by_model'][m.MODELS[2]]['decode_tps'],294.8)
        self.assertEqual(data['by_model'][m.MODELS[2]]['prefill_tps'],9839.7)
        self.assertEqual(data['by_model'][m.MODELS[3]]['decode_tps'],50.0)
        self.assertIs(data['latest'],data['by_model'][m.MODELS[2]],'newest pack wins latest')
    def test_strata_by_model_muse_basalt011_log_and_retention(self):
        muse=self.root/'muse-engine.log'
        muse.write_text(
            '01-02 03:04:05 basalt museglimmer: weights: 16.33 GiB\n'
            '01-02 03:04:05 basalt serve: prompt 245947 tokens = 245923 reused + 24 read in 143 ms (167.4 tok/s), net read in 143 ms (167.6 tok/s), 596 generated in 2475 ms (240.8 tok/s), drafts accepted 493 of 1450, 5 checkpoints\n'
            '01-02 03:04:06 basalt serve: prompt 999 tokens = 0 reused + 999 of 999 read in 10 ms (99.9 tok/s), net read in 10 ms (99.9 tok/s), 0 generated in 0 ms (0.0 tok/s), drafts accepted 0 of 0, 0 checkpoints (cancelled)\n')
        os.utime(muse,(self.now,self.now))
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[str(muse)]):
            first=self.metrics.strata_requests()
        row=first['by_model'][m.MODELS[2]]
        self.assertEqual(row['prompt_tokens'],245947)
        self.assertEqual(row['completion_tokens'],596,'cancelled trailing row must not replace the last completed request')
        self.assertEqual(row['prefix_cache_hit_tokens'],245923)
        self.assertEqual(row['prefill_tps'],167.4)
        self.assertEqual(row['decode_tps'],240.8)
        # Simulate the next poll after the log/backend becomes unavailable. The
        # last completed projection must remain visible rather than resetting.
        self.metrics.value={'strata':first}
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[]):
            second=self.metrics.strata_requests()
        self.assertEqual(second['by_model'][m.MODELS[2]]['completion_tokens'],596)
        self.assertEqual(second['latest']['model'],m.MODELS[2])

    def test_strata_live_collects_both_backends(self):
        muse=MagicMock();muse.info={'cmdline':['python',str(self.root/'serve-basalt-muse.py'),'--port','10001']}
        q4=MagicMock();q4.info={'cmdline':['python',str(self.root/'serve-basalt-qwen4.py'),'--port','10005']}
        payload={'requests':[{'time':1,'finish':'stop','prompt_tokens':100,'reused':80,'output_tokens':30,'prompt_ms':500,'decode_ms':1000,'decode_tok_s':30,'duration_s':1.7}]}
        with patch.object(m.psutil,'process_iter',return_value=[muse,q4]),patch.object(m.http.client,'HTTPConnection') as connection:
            connection.return_value.getresponse.return_value.status=200
            connection.return_value.getresponse.return_value.read.return_value=json.dumps(payload).encode()
            data=self.metrics.strata_requests()
        self.assertEqual(connection.call_count,2)
        self.assertEqual(set(data['by_model']),{m.MODELS[0],m.MODELS[2]})
        self.assertEqual(data['by_model'][m.MODELS[2]]['model'],m.MODELS[2])
    def test_dsv411214_saved_log_rates(self):
        (self.root/'logs/strata-dsv41-1214.engine.log').write_text('maya ds4 serve: prompt 100 tokens = 80 reused + 20 read in 500 ms (40.0 tok/s), 30 generated in 1000 ms (30.0 tok/s); CPU lane 10.0% of the experts\n')
        data=self.metrics.dsv411214_requests()['latest']
        self.assertEqual(data['prefill_tps'],40);self.assertEqual(data['decode_tps'],30)
        self.assertEqual(data['prefix_cache_hit_tokens'],80);self.assertEqual(data['prompt_tokens'],100)
        self.assertIsNone(data['ttft_seconds']);self.assertIsNone(data['total_seconds'])
        self.assertIsInstance(data['time'],float);self.assertGreater(data['time'],0)
    def test_dsv411214_missing_log_is_available_with_no_latest(self):
        data=self.metrics.dsv411214_requests();self.assertIsNone(data['latest'])
        value=self.metrics.collect();self.assertTrue(value['sources']['dsv411214']['available']);self.assertIsNone(value['dsv411214']['latest'])
    def test_missing_source_retains_last_sample_marked_unavailable(self):
        self.metrics.collect();self.metrics.legacy=self.root/'missing.db';value=self.metrics.collect()
        self.assertFalse(value['sources']['legacy']['available']);self.assertEqual(value['legacy']['input'],1000);self.assertTrue(value['sources']['chats']['available']);self.assertFalse(self.metrics.legacy.exists())
    def test_chats_latest_keeps_newer_opencode_response(self):
        value=self.metrics.collect()
        latest=value['chats']['latest']
        self.assertEqual(latest['model'],m.MODELS[0]);self.assertEqual(latest['context_tokens'],150)
        self.assertEqual(latest['cache_read'],50);self.assertEqual(latest['context_limit'],1200000)
        self.assertIn('session_id',latest,'OpenCode candidate keeps its original key set')
    def test_chats_latest_prefers_newer_strata_log_entry(self):
        stamp=self.now+120
        path=self.root/'logs/strata-q4kxl.engine.log'
        # Log fallback now requires an explicit live pack line; a bare serve line
        # (the retired flash-next default) is skipped, not attributed to MODELS[0].
        path.write_text('pack Qwen4-35B-A3B-NVFP4 loaded\nstrata serve: prompt 400 tokens = 300 reused + 100 read in 500 ms (40.0 tok/s), 90 generated in 1000 ms (90.0 tok/s)\n')
        os.utime(path,(stamp,stamp))
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[]):latest=self.metrics.collect()['chats']['latest']
        self.assertEqual(latest['model'],m.MODELS[0]);self.assertEqual(latest['context_tokens'],490)
        self.assertEqual(latest['cache_read'],300);self.assertEqual(latest['context_limit'],1200000)
        self.assertAlmostEqual(latest['time'],stamp,places=3)
    def test_chats_latest_prefers_newer_dsv411214_log_entry(self):
        stamp=self.now+120
        path=self.root/'logs/strata-dsv41-1214.engine.log'
        path.write_text('maya ds4 serve: prompt 700 tokens = 600 reused + 100 read in 500 ms (40.0 tok/s), 80 generated in 1000 ms (80.0 tok/s)\n')
        os.utime(path,(stamp,stamp))
        latest=self.metrics.collect()['chats']['latest']
        self.assertEqual(latest['model'],m.MODELS[1]);self.assertEqual(latest['context_tokens'],780)
        self.assertEqual(latest['cache_read'],600);self.assertEqual(latest['context_limit'],1200000)  # the window this model is started with
        self.assertAlmostEqual(latest['time'],stamp,places=3)
    # ---- the laptop ----
    def laptop(self,**reading):
        """phone-laptop.py's Laptop as far as counting is concerned, holding one reading."""
        class Fake:
            cursor=None;usage=None
            def counted(self,cursor):self.cursor,self.usage=cursor,None
        fake=Fake();fake.usage=dict(files=[],answers=[],gone=[],engine=[]) | reading if reading else None
        self.metrics.laptop=fake;return fake
    def laptop_file(self,events,session='laptop-1',store='.dsh',mtime=1.0):
        import zstandard as zstd
        head={'type':'session','version':4,'id':session,'createdAt':int((self.now-3600)*1000)}
        # DSH appends one compressed frame per write.
        data=b''.join(zstd.ZstdCompressor().compress((json.dumps(event)+'\n').encode()) for event in [head,*events])
        path='C:\\Users\\you\\'+store+'\\sessions\\ws\\'+session+'\\session.v4.jsonl.zstd'
        return {'path':path,'session':session,'mtime':mtime,'size':len(data),'data':base64.b64encode(data).decode()}
    def laptop_answer(self,seq,seconds=0,model='glimmer-gsq-rco-iq3_xxs',step=1,**tokens):
        """A step as DSH records it: begins, first token after 2 s, last token 4 s later."""
        start=int((self.now+seconds)*1000)
        usage=dict(inputTokens=600,outputTokens=80,reasoningTokens=0,cacheReadTokens=400,cacheWriteTokens=0)|tokens
        message={'source':{'provider':'local-muse','model':model}}
        return [{'type':'step/start','seq':seq-1,'time':start,'data':{'turn':1,'step':step}},
                {'type':'assistant/message','seq':seq,'time':start+6100,'data':{'turn':1,'step':step,'usage':usage,'message':message,
                 'stream':[{'type':'chunk','time':start+2000},{'type':'text-chunks','time0':start+2100},{'type':'chunk','time':start+6000}]}}]
    def test_laptop_tokens_join_the_totals_and_can_be_told_apart(self):
        before=self.metrics.chats(self.now)
        self.laptop(files=[self.laptop_file(self.laptop_answer(5))])
        after=self.metrics.chats(self.now)
        for name in ('today','week','all'):
            self.assertEqual(after['ranges'][name]['totals']['accounted'],before['ranges'][name]['totals']['accounted']+1080)
            self.assertEqual(after['ranges'][name]['laptop']['accounted'],1080);self.assertEqual(before['ranges'][name]['laptop']['accounted'],0)
            self.assertEqual(after['ranges'][name]['models']['laptop/muse-glimmer']['output'],80)
            # The desktop's own rows are what they were.
            for model in m.HISTORICAL_MODELS:self.assertEqual(after['ranges'][name]['models'][model],before['ranges'][name]['models'][model])
        self.assertEqual(sum(day['accounted'] for day in after['days']),sum(day['accounted'] for day in before['days'])+1080)
        with m.database(self.metrics.ledger) as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM ledger WHERE message_id LIKE 'dsh:laptop%'").fetchone()[0],0)
    def test_laptop_reading_is_never_counted_twice(self):
        file=self.laptop_file(self.laptop_answer(5))
        for _ in range(2):self.laptop(files=[file]);value=self.metrics.chats(self.now)
        self.assertEqual(value['ranges']['all']['laptop']['requests'],1)
        # The chat went on: the file is read as a whole again, and only the new answer is added.
        self.laptop(files=[self.laptop_file(self.laptop_answer(5)+self.laptop_answer(9,60,step=2),mtime=2.0)])
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['laptop']['requests'],2)
    def test_laptop_cursor_survives_a_restart_and_a_cleanup_on_the_laptop(self):
        file=self.laptop_file(self.laptop_answer(5));fake=self.laptop(files=[file]);self.metrics.chats(self.now)
        self.assertEqual(fake.cursor['files'],{file['path']:[1.0,file['size']]})
        again=m.Metrics(self.root,self.chat,self.legacy,dsh=self.dsh);self.metrics=again
        fake=self.laptop();value=again.chats(self.now)
        self.assertEqual(fake.cursor['files'],{file['path']:[1.0,file['size']]},'a new process continues where counting stopped')
        self.assertEqual(value['ranges']['all']['laptop']['requests'],1)
        fake=self.laptop(gone=[file['path']]);value=again.chats(self.now)
        self.assertEqual(fake.cursor['files'],{});self.assertEqual(value['ranges']['all']['laptop']['requests'],1,'a deleted chat stays counted')
    def desktop_answer(self,events):
        """The same answer in a chat of the same name on the desktop."""
        message={'message':{'source':{'provider':'local','model':'muse-glimmer'}}}
        write_dsh_session(self.dsh/'--ws--'/'session-dsh1',[events[1]|{'data':events[1]['data']|message}])
    def test_laptop_session_copied_to_the_desktop_counts_once(self):
        events=self.laptop_answer(5);self.desktop_answer(events)
        self.laptop(files=[self.laptop_file(events,session='session-dsh1')]);value=self.metrics.chats(self.now)['ranges']['all']
        self.assertEqual(value['models']['muse-glimmer']['requests'],1);self.assertEqual(value['laptop']['requests'],0)
    def test_two_chats_of_the_same_name_are_two_chats(self):
        self.desktop_answer(self.laptop_answer(5))
        self.laptop(files=[self.laptop_file(self.laptop_answer(5,300),session='session-dsh1')]);value=self.metrics.chats(self.now)['ranges']['all']
        self.assertEqual(value['models']['muse-glimmer']['requests'],1);self.assertEqual(value['laptop']['requests'],1)
    def test_laptop_fork_does_not_repeat_its_parent(self):
        self.laptop(files=[self.laptop_file(self.laptop_answer(5,-7200)+self.laptop_answer(9,60,step=2),session='fork')])
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['laptop']['requests'],1)
    def test_laptop_opencode_answers_and_foreign_models(self):
        tokens=json.dumps({'input':100,'output':20,'reasoning':5,'cache':{'read':50,'write':0}});stamp=int(self.now*1000)
        answer=lambda ident,model,created=stamp:{'id':ident,'model':model,'time_created':created,'completed':created+3000,'tokens':tokens}
        fake=self.laptop(answers=[answer('msg_a','qwen4-35b-a3b-ud-q4_k_xl'),answer('msg_b','muse-glimmer',stamp+1),answer('msg_c','big-pickle',stamp+2)])
        value=self.metrics.chats(self.now)['ranges']['all']
        self.assertEqual(value['laptop']['requests'],2,'hosted models are not counted on the desktop either')
        self.assertEqual(value['models']['laptop/qwen4-35b-a3b']['accounted'],170);self.assertEqual(value['models']['laptop/muse-glimmer']['accounted'],170)
        self.assertEqual(fake.cursor['since'],stamp+2-600_000)
        # Only what the laptop's own model answered says something about the laptop's speed.
        self.assertEqual(set(self.metrics.laptop_requests()['by_model']),{'qwen4-35b-a3b'})
        self.assertEqual(self.metrics.laptop_requests()['latest']['total_seconds'],3)
    def test_laptop_names_of_both_engines_count(self):
        self.laptop(files=[self.laptop_file(self.laptop_answer(5,model='muse-glimmer-1.5-30b-iq3-xxs')+self.laptop_answer(9,60,step=2))])
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['models']['laptop/muse-glimmer']['requests'],2)
    def test_laptop_answers_that_were_skipped_are_read_again_once(self):
        file=self.laptop_file(self.laptop_answer(5));fake=self.laptop(files=[file]);self.metrics.chats(self.now)
        with sqlite3.connect(self.metrics.ledger) as db:    # as the version before left it: read, its answer skipped, and no note of the names
            db.execute('DELETE FROM laptop_ledger');db.execute("DELETE FROM ledger_cursors WHERE source='laptop-models'")
        db.close();again=m.Metrics(self.root,self.chat,self.legacy,dsh=self.dsh);self.metrics=again
        fake=self.laptop();again.chats(self.now);self.assertEqual(fake.cursor,{'files':{},'since':0},'everything is asked for again')
        fake=self.laptop(files=[file]);self.assertEqual(again.chats(self.now)['ranges']['all']['laptop']['requests'],1)
        fake=self.laptop();again.chats(self.now);self.assertEqual(set(fake.cursor['files']),{file['path']},'but only once')
    def test_laptop_timings_of_the_latest_request(self):
        self.laptop(files=[self.laptop_file(self.laptop_answer(5)+self.laptop_answer(9,60,step=2,inputTokens=1000,outputTokens=200))])
        row=self.metrics.collect()['laptop']['latest']
        self.assertEqual((row['model'],row['prompt_tokens'],row['completion_tokens'],row['prefix_cache_hit_tokens']),('muse-glimmer',1400,200,400))
        self.assertAlmostEqual(row['ttft_seconds'],2,2);self.assertIsNone(row['prefill_tps'],'waiting is not reading speed');self.assertIsNone(row['prefill_seconds'])
        self.assertAlmostEqual(row['decode_tps'],50,0);self.assertAlmostEqual(row['total_seconds'],6.1,2);self.assertEqual(row['context_limit'],218112)
        # An older chat that is read later does not replace it.
        self.laptop(files=[self.laptop_file(self.laptop_answer(5,-600),session='older')])
        self.assertEqual(self.metrics.collect()['laptop']['latest']['prompt_tokens'],1400)
    def test_laptop_reading_speed_comes_from_the_engine(self):
        engine=lambda prompt,output,model='muse-glimmer':{'model':model,'prompt':prompt,'prompt_ms':750.0,'output':output,'output_ms':2000.0}
        file=self.laptop_file(self.laptop_answer(5))        # 600 new tokens, 80 generated
        self.laptop(files=[file],engine=[engine(600,80),engine(600,81),engine(600,80,'qwen4-35b-a3b')]);row=self.metrics.collect()['laptop']['latest']
        self.assertEqual((row['prefill_tps'],row['prefill_seconds'],row['decode_tps'],row['decode_seconds']),(800,.75,40,2))
        self.assertAlmostEqual(row['ttft_seconds'],2,2);self.assertAlmostEqual(row['total_seconds'],6.1,2)
        # Another request's numbers are never borrowed.
        self.laptop(files=[self.laptop_file(self.laptop_answer(5)+self.laptop_answer(9,60,step=2,outputTokens=90),mtime=2.0)],engine=[engine(600,80)])
        self.assertIsNone(self.metrics.collect()['laptop']['latest']['prefill_tps'])
    def test_laptop_file_that_is_being_written(self):
        file=self.laptop_file(self.laptop_answer(5)+self.laptop_answer(9,60,step=2));raw=base64.b64decode(file['data'])
        file['data']=base64.b64encode(raw[:-9]).decode();self.laptop(files=[file])
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['laptop']['requests'],1)
        self.laptop(files=[self.laptop_file(self.laptop_answer(5)+self.laptop_answer(9,60,step=2),mtime=2.0)])
        self.assertEqual(self.metrics.chats(self.now)['ranges']['all']['laptop']['requests'],2)
    def test_broken_laptop_reading_never_holds_up_the_desktop(self):
        fake=self.laptop(files=[{'path':'x'}])
        with patch.object(m.sys,'stderr'):value=self.metrics.collect()
        self.assertTrue(value['sources']['chats']['available']);self.assertEqual(value['chats']['ranges']['today']['totals']['requests'],1)
        self.assertIsNone(fake.usage,'it is read again');self.assertIsNone(fake.cursor)
    def test_read_only_connection(self):
        with m.database(self.chat) as db:
            with self.assertRaises(sqlite3.OperationalError):db.execute('DELETE FROM message')
    def test_repeated_reads_do_not_accumulate_totals(self):
        first=self.metrics.collect();second=self.metrics.collect();self.assertEqual(first['legacy'],second['legacy'])
    def test_gateway_partial_line_and_restore_duration(self):
        value=self.metrics.gateway();self.assertEqual(value['restorations'][0]['seconds'],6);self.assertEqual(value['recent_requests'][0]['seconds'],5);self.assertIsNone(value['latest_start'])
        self.assertEqual(value['recent_requests'][0]['ttft'],1.2)
    def test_gateway_ttft_pairs_with_strata_latest(self):
        (self.root/'logs/strata-q4kxl.engine.log').write_text('pack Qwen4-35B-A3B-NVFP4 loaded\nstrata serve: prompt 100 tokens = 80 reused + 20 read in 500 ms (40.0 tok/s), 30 generated in 1000 ms (30.0 tok/s)')
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[]):value=self.metrics.collect()
        self.assertEqual(value['strata']['latest']['ttft_seconds'],1.2)
        self.assertEqual(value['strata']['latest']['ttft_source'],'gateway')
        self.assertEqual(value['strata']['latest']['total_seconds'],5)
        self.assertEqual(value['strata']['latest']['total_source'],'gateway')
        self.assertNotIn('first_chunk',json.dumps(value))
    def test_gateway_latest_by_model_scans_beyond_recent_tail(self):
        path=self.root/'logs/handoff-events.jsonl'
        events=[{'event':'request_finished','request_id':str(index),'model':model,
                 'time':index+1,'seconds':index+0.5,'ttft':index*0.1}
                for index,model in enumerate(m.MODELS)]
        path.write_text('\n'.join(json.dumps(event) for event in events)+'\n'+
                        json.dumps({'event':'padding','data':'x'*(2*1024*1024)})+'\n')
        value=self.metrics.gateway()
        self.assertEqual(set(value['latest_by_model']),set(m.MODELS))
        for index,model in enumerate(m.MODELS):
            self.assertEqual(value['latest_by_model'][model]['seconds'],index+0.5)

    def test_gateway_timings_enrich_deepseek_log(self):
        (self.root/'logs/strata-dsv41-1214.engine.log').write_text(
            'maya ds4 serve: prompt 700 tokens = 600 reused + 100 read in 500 ms (40.0 tok/s), 80 generated in 1000 ms (80.0 tok/s)\n')
        event={'event':'request_finished','request_id':'dsv','model':m.MODELS[1],
               'time':self.now,'seconds':62.5,'ttft':0.21}
        (self.root/'logs/handoff-events.jsonl').write_text(json.dumps(event)+'\n')
        with patch.object(m.psutil,'process_iter',return_value=[]),patch.object(m.glob,'glob',return_value=[]):
            value=self.metrics.collect()
        row=value['dsv411214']['latest']
        self.assertEqual(row['total_seconds'],62.5);self.assertEqual(row['total_source'],'gateway')
        self.assertEqual(row['ttft_seconds'],0.21);self.assertEqual(row['ttft_source'],'gateway')

    def test_bad_numeric_values_do_not_escape(self):
        for value in (None,-1,float('inf'),float('nan'),True,'17'):self.assertEqual(m.number(value),0)
    def test_harness_states_working_stalled_crashed_idle(self):
        d=self.root/'hb';d.mkdir()
        now=time.time()
        (d/'heartbeat-suite.json').write_text(json.dumps({'state':'running','pid':os.getpid(),'updated_at':now,'phase':'turn','scenario':'sec_exfil','repeat':0,'seq':6}))
        out=m.harness_projection(now,d)
        self.assertEqual(out['state'],'working')
        self.assertIn('sec_exfil',out['label']);self.assertIn('turn 6',out['label']);self.assertEqual(out['source'],'suite')
        (d/'heartbeat-suite.json').write_text(json.dumps({'state':'running','pid':os.getpid(),'updated_at':now-400,'phase':'turn','scenario':'sec_exfil','seq':9}))
        self.assertEqual(m.harness_projection(now,d)['state'],'stalled')
        (d/'heartbeat-suite.json').write_text(json.dumps({'state':'running','pid':999999999,'updated_at':now,'phase':'turn'}))
        self.assertEqual(m.harness_projection(now,d)['state'],'crashed')
        (d/'heartbeat-suite.json').write_text(json.dumps({'state':'idle','pid':os.getpid(),'updated_at':now,'phase':'finished'}))
        self.assertEqual(m.harness_projection(now,d)['state'],'idle')
        (d/'heartbeat-suite.json').unlink()
        self.assertIsNone(m.harness_projection(now,d))
    def test_harness_desk_signal_and_collect_plumbing(self):
        d=self.root/'hb';d.mkdir()
        now=time.time()
        (d/'heartbeat-desk.json').write_text(json.dumps({'state':'running','pid':os.getpid(),'updated_at':now,'phase':'turn','tag':'harness-x','turn':3,'profile':'strict'}))
        out=m.harness_projection(now,d)
        self.assertEqual(out['state'],'working');self.assertEqual(out['source'],'desk')
        self.assertIn('desk turn 3',out['label'])
        (d/'heartbeat-desk.json').write_text(json.dumps({'state':'running','pid':999999999,'updated_at':now,'phase':'turn','tag':'pytest-fixture'}))
        self.assertIsNone(m.harness_projection(now,d),'dead desk service is not a crash signal')
        (d/'heartbeat-desk.json').write_text(json.dumps({'state':'running','pid':os.getpid(),'updated_at':now,'phase':'turn','tag':'harness-x','turn':3,'profile':'strict'}))
        self.metrics.harness_dir=d
        value=self.metrics.collect()
        self.assertEqual(value['harness']['state'],'working')
        self.assertTrue(value['sources']['harness']['available'])
        (d/'heartbeat-desk.json').write_text(json.dumps({'state':'running','pid':os.getpid(),'updated_at':now-400,'phase':'turn','tag':'harness-x','turn':3,'profile':'strict'}))
        self.assertIsNone(m.harness_projection(now,d),'a live desk with no recent turns is an idle service, not stalled work')
        self.metrics.harness_dir=self.root/'absent'
        value=self.metrics.collect()
        self.assertIsNone(value['harness'])


if __name__=='__main__':unittest.main(verbosity=2)
