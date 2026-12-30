"""Read-only dashboard projections. Never add overlapping telemetry ledgers."""
import base64
from datetime import datetime, timedelta
from contextlib import contextmanager
import http.client
import glob
import os
import re
import psutil
import json
import math
from pathlib import Path
import sqlite3
import sys
import zlib
import threading
import time
from phone_settings import SETTINGS

ROOT = Path(__file__).resolve().parent
MODELS = ('qwen4-35b-a3b', 'deepseek-v4.1-flash-1214', 'muse-glimmer', 'mistral-5-nano')  # 2026-12-23: qwen3.8-flash-next ('next') retired -- dropped from index 0; every MODELS[n] below renumbered (qwen4 [0], dsv411214 [1], muse [2], mistral [3]); flash-next history survives in HISTORICAL_MODELS.
# 2026-12-14: dsv41/dsv41u retired; 2026-12-16: dsv411214 retired too
# (Magnitude IQ2_XXS verification) - MODELS[0]/[1] are index-referenced below
# (flash-next, qwen4); the retired ids live in HISTORICAL_MODELS for ledger
# attribution (27B precedent).
# 2026-12-17: dsv411214 RETURNS (IQ2_XS pack on strata-dsv41 0.1.59) -- appended LAST
# (index 2; the index references stay on flash-next/qwen4 per the 12-04/12-05 pattern).
# 2026-12-05: MODELS is the LIVE roster (performance carousel, gateway pairing,
# context limits); HISTORICAL_MODELS adds retired routes whose real OpenCode
# history must stay in the Token usage ledger. A route dropped from both would
# silently take its tokens out of every range; a retired route belongs in the
# ledger, not the roster.
HISTORICAL_MODELS = MODELS + tuple(SETTINGS['retired_models'])
# 2026-12-09: delegate_35b workers run under the sub-agent-mode id
# (qwen4-35b-a3b-subagent) -- the qwen4 route itself (same engine/pack; the
# engine window is 147,456 during a batch). Attribute their usage to qwen4 so
# the ledger never fragments the route and the sub-agent id never reaches the
# UI roster; the id is fetched (LEDGER_MODELS) then folded at ingest.
MODEL_ALIASES = {'qwen4-35b-a3b-subagent': 'qwen4-35b-a3b'}
LEDGER_MODELS = HISTORICAL_MODELS + tuple(MODEL_ALIASES)


def normalize_model(model):
    return MODEL_ALIASES.get(model, model)
# 2026-11-16: flash-next serves the Basalt NVFP4-DQ6_K pack (262K window; the
# former UD-Q4_K_XL Strata build was replaced and deleted).
# 2026-12-04 retirement: qwen3.8-27b removed from MODELS with the route; the tuple
# is now (flash-next, dsv41, qwen4) and the index references below follow (q4 = [2]).
# silently relabel those two projections.
# 2026-12-04: qwen4-35b-a3b registered as a testing route (self-built Basalt then; official
# 0.7.0 + 34G pack since 2026-12-06); the ladder
# measured no hard bound through 1,262,144, and a warm A/B showed decode parity
# between windows.
# 2026-12-05: raised to 1,200,000 so DSH's 85% compaction threshold lands at
# ~1.02M metered tokens (true 1M+ usable context). Keep in lockstep with
# basalt-qwen4.json and context_preflight.py LIMITS.
CONTEXT_LIMITS = {'qwen4-35b-a3b':1200000, 'deepseek-v4.1-flash-1214':1200000, 'muse-glimmer':1048576, 'mistral-5-nano':1048576}  # 2026-12-17: dsv411214 returns; keep in lockstep with strata-dsv41-1214.json + context_preflight LIMITS. 2026-12-17: window back at 1,200,000. 2026-12-19: muse-glimmer at its engine hard cap 1,048,576 (basalt-muse.json + context_preflight LIMITS). 2026-12-23: mistral-5-nano at 1,048,576 (basalt-mistral.json + context_preflight LIMITS). 2026-12-23: qwen3.8-flash-next retired; its 262144 entry removed (unknown models fall back to 1048576 below).
HARNESS_DIR = Path(SETTINGS['service_desk_tests'] or ROOT / 'no-service-desk-tests')
HARNESS_STALL_S = 180


def read_heartbeat(path):
    try: row=json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError,ValueError): return None
    return row if isinstance(row,dict) else None


def harness_projection(now,directory):
    '''Idle vs working vs stalled for the service-desk stress harness.
    The harness beats atomically per turn with its pid; from that we
    know: working (fresh beats, live pid), stalled (live pid but no
    progress past the grace), crashed (running state, dead pid), or
    idle (suite finished or nothing recorded).'''
    suite=read_heartbeat(Path(directory)/'heartbeat-suite.json')
    desk=read_heartbeat(Path(directory)/'heartbeat-desk.json')
    def alive(row):
        try: return psutil.pid_exists(int(row.get('pid') or -1))
        except (TypeError,ValueError): return False
    def age_of(row): return max(0.0,now-float(row.get('updated_at') or 0))
    # A long-lived desk service that exits quietly is not a crash:
    # stale desk signals from dead pids are ignored. A SUITE heartbeat
    # stuck at 'running' with a dead pid IS a crash: suites end idle.
    if desk and not alive(desk): desk=None
    # A live desk that simply has no turns right now is not stalled
    # work either: an idle service is idle. Only the suite can stall.
    if desk and desk.get('state')=='running' and age_of(desk)>HARNESS_STALL_S: desk=None
    rows=[r for r in (suite,desk) if r]
    if not rows: return None
    age=age_of
    newest=max(rows,key=age)
    source='suite' if newest is suite else 'desk'
    def label_for(row):
        parts=[]
        if row.get('scenario'): parts.append(str(row['scenario']))
        if row.get('phase')=='turn' and row.get('seq') is not None: parts.append(f"turn {row['seq']}")
        if row.get('total'): parts.append(f"{row.get('completed',0)}/{row.get('total')} convs")
        if row.get('tag') is not None: parts.append(f"desk turn {row.get('turn')}")
        return ' · '.join(parts) or str(row.get('phase') or '')
    if newest.get('state')!='running':
        return {'state':'idle','label':None,'since_s':round(age(newest),1),'source':source,'phase':newest.get('phase')}
    try: pid_alive=psutil.pid_exists(int(newest.get('pid') or -1))
    except (TypeError,ValueError): pid_alive=False
    if not pid_alive: state='crashed'
    elif age(newest)>HARNESS_STALL_S: state='stalled'
    else: state='working'
    return {'state':state,'label':label_for(newest),'since_s':round(age(newest),1),'source':source,'phase':newest.get('phase')}


@contextmanager
def database(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=0.2)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    try: yield db
    finally: db.close()


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and math.isfinite(value) else 0


def _reverse_lines(path, chunk_size=1024*1024):
    """Yield journal lines from end to start without loading the whole file."""
    with Path(path).open('rb') as stream:
        stream.seek(0,2); position=stream.tell(); pending=b''
        while position:
            size=min(chunk_size,position); position-=size
            stream.seek(position); pending=stream.read(size)+pending
            parts=pending.split(b'\n'); pending=parts[0]
            for line in reversed(parts[1:]):
                if line.strip(): yield line
        if pending.strip(): yield pending


def usage(row):
    tokens = json.loads(row['tokens'] or '{}')
    if not isinstance(tokens, dict): tokens = {}
    cache = tokens.get('cache') or {}
    if not isinstance(cache, dict): cache = {}
    values = {name:number(tokens.get(name)) for name in ('input','output','reasoning')}
    values.update(cache_read=number(cache.get('read')), cache_write=number(cache.get('write')))
    # The provider's total can include reasoning differently. Keep each reported
    # component separate; the chart uses this explicitly labelled accounting sum.
    values['accounted'] = values['input'] + values['output'] + values['cache_read'] + values['cache_write']
    values['requests'] = 1
    return values


def empty():
    return dict(input=0, output=0, reasoning=0, cache_read=0, cache_write=0, accounted=0, requests=0)


# 2026-12-05: persistent token ledger. One row per completed response, keyed by
# message id so re-scans are idempotent. The Token usage card reads this store;
# totals therefore do not move when conversations are cleaned up on device.
LEDGER_SCHEMA = '''CREATE TABLE IF NOT EXISTS ledger(message_id TEXT PRIMARY KEY, model TEXT NOT NULL,
    ts REAL NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL, reasoning INTEGER NOT NULL,
    cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL)'''
# Work done on the laptop, in tables of its own: the desktop's rows stay exactly as they are.
# phone-laptop.py reads the laptop's DSH sessions (the shared chat's included) and its OpenCode
# answers over SSH; they are counted here, by the desktop's rules and with the desktop's keys.
LAPTOP_SCHEMA = (LEDGER_SCHEMA.replace('ledger(', 'laptop_ledger(', 1),
    'CREATE TABLE IF NOT EXISTS laptop_files(path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL)',
    'CREATE TABLE IF NOT EXISTS laptop_latest(model TEXT PRIMARY KEY, time REAL NOT NULL, data TEXT NOT NULL)')
LAPTOP_MODELS = {'glimmer-gsq-rco-iq3_xxs': 'muse-glimmer', 'qwen4-35b-a3b-ud-q4_k_xl': 'qwen4-35b-a3b',   # the names in laptop\llama-swap.yaml
    'muse-glimmer-1.5-30b-iq3-xxs': 'muse-glimmer', 'qwen4-35b-a3b-ud-q4-k-xl': 'qwen4-35b-a3b'}            # until 2026-12-29
# The windows the laptop's models are started with (their Strata profiles there).
LAPTOP_CONTEXT = {'muse-glimmer': 218112, 'qwen4-35b-a3b': 262144}
# Both devices. A response that is on both, because its session was copied, counts for the desktop only.
ALL_DEVICES = """(SELECT model,ts,input,output,reasoning,cache_read,cache_write FROM ledger UNION ALL
    SELECT 'laptop/'||model,ts,input,output,reasoning,cache_read,cache_write FROM laptop_ledger AS there WHERE NOT EXISTS
    (SELECT 1 FROM ledger AS here WHERE here.message_id=there.message_id AND here.ts=there.ts))"""
LEDGER_CURSOR_SCHEMA = '''CREATE TABLE IF NOT EXISTS ledger_cursors(source TEXT PRIMARY KEY,
    last_created_ms INTEGER NOT NULL)'''


def add(target, values):
    for key in target: target[key] += values[key]


def laptop_session(entry):
    """Ledger rows and the newest timing per model of one DSH session file from the laptop."""
    import zstandard as zstd
    raw = zstd.ZstdDecompressor().stream_reader(base64.b64decode(entry['data']), read_across_frames=True)
    text = b''
    try:
        while chunk := raw.read(1 << 20): text += chunk
    except zstd.ZstdError: pass     # still being written: the rest is in the next reading
    rows, latest, started, created = [], {}, {}, 0
    for line in text.decode('utf-8', 'replace').splitlines():
        if not any(kind in line for kind in ('"step/start"', '"assistant/message"', '"createdAt"')): continue
        try: event = json.loads(line)
        except ValueError: continue
        if event.get('type') == 'session': created = number(event.get('createdAt'))/1000
        data, stamp = event.get('data') or {}, number(event.get('time'))/1000
        step = (data.get('turn'), data.get('step'))
        if event.get('type') == 'step/start': started[step] = stamp
        if event.get('type') != 'assistant/message' or not isinstance(data.get('usage'), dict): continue
        tokens = {name:number(data['usage'].get(key)) for name,key in (('input','inputTokens'),('output','outputTokens'),
            ('reasoning','reasoningTokens'),('cache_read','cacheReadTokens'),('cache_write','cacheWriteTokens'))}
        source = ((data.get('message') or {}).get('source') or {}).get('model')
        model = LAPTOP_MODELS.get(source, normalize_model(source))
        if model not in HISTORICAL_MODELS: continue
        if stamp < created: continue    # history copied from the chat this one was forked from
        rows.append((f"dsh:{entry['session']}:{event.get('seq') or 0}", model, stamp, *tokens.values()))
        if source not in LAPTOP_MODELS: continue      # answered by the desktop's model: no laptop speed
        stream = [part.get('time') or part.get('time0') for part in data.get('stream') or []]
        begin, first, last = started.get(step), stream[0]/1000 if stream and stream[0] else None, stream[-1]/1000 if stream and stream[-1] else None
        latest[model] = laptop_timing(model, stamp, tokens, 'dsh', stamp-begin if begin else None,
            first-begin if begin and first and first > begin else None, last-first if first and last and last > first else None)
    return rows, latest


def laptop_answers(answers):
    """The same for OpenCode answers from the laptop."""
    rows, latest = [], {}
    for answer in answers:
        model = LAPTOP_MODELS.get(answer['model'], normalize_model(answer['model']))
        if model not in HISTORICAL_MODELS: continue
        tokens, begin, end = usage(answer), answer['time_created']/1000, answer['completed']/1000
        rows.append((answer['id'], model, begin, *(tokens[name] for name in ('input','output','reasoning','cache_read','cache_write'))))
        if answer['model'] in LAPTOP_MODELS: latest[model] = laptop_timing(model, end, tokens, 'opencode', end-begin)
    return rows, latest


def laptop_timing(model, stamp, tokens, source, total, first=None, decode=None):
    # The time to the first token includes waiting and starting up, so it says nothing about how fast
    # the prompt was read. That number comes from the engine, or not at all.
    return {'model':model, 'source':source, 'time':stamp, 'prompt_tokens':tokens['input']+tokens['cache_read']+tokens['cache_write'],
        'completion_tokens':tokens['output'], 'prefix_cache_hit_tokens':tokens['cache_read'],
        'prefill_seconds':None, 'prefill_tps':None, 'decode_seconds':decode, 'decode_tps':tokens['output']/decode if decode else None,
        'total_seconds':total, 'total_source':source if total else None,
        'ttft_seconds':first, 'ttft_source':source if first else None, 'context_limit':LAPTOP_CONTEXT[model]}


def engine_timing(timing, engine):
    """Adds the engine's own numbers for the same request, found by its token counts, from the log of the model."""
    fresh = timing['prompt_tokens']-timing['prefix_cache_hit_tokens']
    for row in reversed(engine):
        if row['model'] == timing['model'] and row['prompt'] == fresh and row['output'] == timing['completion_tokens']:
            timing.update(prefill_seconds=row['prompt_ms']/1000, prefill_tps=row['prompt']*1000/row['prompt_ms'] if row['prompt_ms'] else None,
                decode_seconds=row['output_ms']/1000, decode_tps=row['output']*1000/row['output_ms'] if row['output_ms'] else None)
            break
    return timing


class Metrics:
    def __init__(self, root=ROOT, opencode=None, legacy=None, ledger=None, dsh=None):
        self.root = Path(root)
        self.opencode = Path(opencode or Path.home()/'.local/share/opencode/opencode.db')
        self.legacy = Path(legacy or r'C:\ModelMetrics\metrics.db')
        # 2026-12-05: DSH session stores are a second ledger feed. DSH sessions live
        # outside the OpenCode store, so without this feed the ledger (and the card)
        # would never see harness activity - the growth-test gap found the same day.
        self.dsh_sessions = Path(dsh or Path.home()/'.dsh'/'sessions')
        # 2026-12-05: the ledger is the card's source of truth for totals; it is
        # append-only history, independent of conversation cleanup on device.
        self.ledger = Path(ledger or Path(root)/'logs/token-usage-ledger.sqlite3')
        # 2026-12-04 retirement: the ninfer (27B) ledger path is gone with the route.
        self.lock = threading.Lock()
        self.value = {'sources':{}, 'sampled_at':None}
        self.harness_dir = Path(os.environ.get('DESK_HARNESS_VAR') or HARNESS_DIR)
        self.laptop = None      # phone-laptop.py's Laptop, when there is one

    def sync_ledger(self):
        """Record each completed response ONCE in the persistent ledger. Idempotent by
        message id (INSERT OR IGNORE). Stream bounded batches from OpenCode's database
        and resume near the last seen timestamp so a large history never becomes one
        in-memory list and each 15 s cycle does not rescan the full database."""
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger = sqlite3.connect(self.ledger, timeout=0.5)
        try:
            with ledger:
                ledger.execute(LEDGER_SCHEMA)
                ledger.execute(LEDGER_CURSOR_SCHEMA)
                for schema in LAPTOP_SCHEMA: ledger.execute(schema)
            state = ledger.execute("SELECT last_created_ms FROM ledger_cursors WHERE source='opencode'").fetchone()
            last_created_ms = int(state[0]) if state else 0
            scan_from_ms = max(0, last_created_ms - 600_000)  # overlap 10 min for delayed writes
            inserted = 0
            with database(self.opencode) as source:
                in_list = ','.join('?' for _ in LEDGER_MODELS)
                rows = source.execute(f"""SELECT id,json_extract(data,'$.modelID') model,time_created,
                      json_extract(data,'$.tokens') tokens
                      FROM message WHERE json_extract(data,'$.role')='assistant'
                      AND json_extract(data,'$.time.completed') IS NOT NULL
                      AND json_extract(data,'$.modelID') IN ({in_list})
                      AND time_created >= ? ORDER BY time_created,id""", (*LEDGER_MODELS, scan_from_ms))
                while True:
                    batch = rows.fetchmany(256)
                    if not batch:
                        break
                    batch_max_ms = last_created_ms
                    with ledger:
                        for row in batch:
                            values = usage(row)
                            cursor = ledger.execute('INSERT OR IGNORE INTO ledger VALUES(?,?,?,?,?,?,?,?)',
                                (row['id'], normalize_model(row['model']), row['time_created']/1000, values['input'], values['output'],
                                 values['reasoning'], values['cache_read'], values['cache_write']))
                            inserted += cursor.rowcount
                            batch_max_ms = max(batch_max_ms, int(row['time_created']))
                        ledger.execute("INSERT OR REPLACE INTO ledger_cursors VALUES('opencode',?)", (batch_max_ms,))
                    last_created_ms = batch_max_ms
            return inserted
        finally:
            ledger.close()

    def sync_dsh_ledger(self, budget=25):
        """Feed the persistent ledger from DSH session stores: append-only event
        JSONL (zstd) under ~/.dsh/sessions/<workspace>/<session>/. Per-response usage
        comes from assistant/message events (data.usage, attributed by
        data.message.source.model against the same roster as the OpenCode feed), so
        harness runs and delegate workers count. Session files are skipped unless
        mtime/size changed and per-file seq offsets make resumes idempotent; unseen
        files are budgeted per cycle so the first backfill spreads across collector
        passes instead of blocking one. Rows survive session-file cleanup on device."""
        try:
            import zstandard as zstd
        except ImportError:
            return 0
        try:
            files = sorted(self.dsh_sessions.glob('*/*/session.v4.jsonl.zstd'),
                           key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return 0
        inserted = 0
        db = sqlite3.connect(self.ledger, timeout=0.5)
        try:
            with db:
                db.execute(LEDGER_SCHEMA)
                db.execute('CREATE TABLE IF NOT EXISTS dsh_offsets(path TEXT PRIMARY KEY, '
                           'mtime REAL NOT NULL, size INTEGER NOT NULL, max_seq INTEGER NOT NULL)')
                offsets = {row[0]: row for row in db.execute('SELECT path,mtime,size,max_seq FROM dsh_offsets')}
                fresh = 0
                for path in files:
                    key = str(path)
                    try: stat = path.stat()
                    except OSError: continue
                    seen = offsets.get(key)
                    if seen and (seen[1], seen[2]) == (stat.st_mtime, stat.st_size): continue
                    if seen is None:
                        if fresh >= budget: continue
                        fresh += 1
                    try:
                        with path.open('rb') as fh:
                            data = zstd.ZstdDecompressor().stream_reader(fh).read()
                    except OSError: continue
                    max_seq = seen[3] if seen else -1
                    rows = []
                    for line in data.decode('utf-8', 'replace').splitlines():
                        if '"assistant/message"' not in line: continue
                        try: ev = json.loads(line)
                        except ValueError: continue
                        payload = ev.get('data') or {}
                        seq = ev.get('seq') or 0
                        if seq <= max_seq: continue
                        max_seq = max(max_seq, seq)
                        usage = payload.get('usage') or {}
                        if not isinstance(usage, dict): continue
                        model = normalize_model(((payload.get('message') or {}).get('source') or {}).get('model'))
                        if model not in HISTORICAL_MODELS: continue
                        rows.append((f'dsh:{path.parent.name}:{seq}', model, ev.get('time', 0)/1000,
                                     number(usage.get('inputTokens')), number(usage.get('outputTokens')),
                                     number(usage.get('reasoningTokens')), number(usage.get('cacheReadTokens')),
                                     number(usage.get('cacheWriteTokens'))))
                    for row in rows:
                        inserted += db.execute('INSERT OR IGNORE INTO ledger VALUES(?,?,?,?,?,?,?,?)', row).rowcount
                    db.execute('INSERT OR REPLACE INTO dsh_offsets VALUES(?,?,?,?)',
                               (key, stat.st_mtime, stat.st_size, max_seq))
        finally:
            db.close()
        return inserted

    def sync_laptop_ledger(self):
        """Count what phone-laptop.py has read, then tell it what is counted. Rows and cursor are
        saved together, and a response has one key, so a repeated reading changes nothing."""
        if not self.laptop: return
        reading = self.laptop.usage
        if reading is None:
            if self.laptop.cursor is not None: return
            reading = {}        # first pass after a start: only tell it where counting stopped
        ledger = sqlite3.connect(self.ledger, timeout=0.5)
        names = zlib.crc32(' '.join(sorted(LAPTOP_MODELS)).encode())
        try:
            with ledger:
                # Answers under a name that was missing above were passed over. With new names, everything is read once more.
                if ledger.execute("SELECT last_created_ms FROM ledger_cursors WHERE source='laptop-models'").fetchone() != (names,):
                    ledger.execute('DELETE FROM laptop_files')
                    ledger.execute("DELETE FROM ledger_cursors WHERE source='laptop-opencode'")
                    ledger.execute("INSERT OR REPLACE INTO ledger_cursors VALUES('laptop-models',?)", (names,))
                for entry in reading.get('files', []):
                    self.save_laptop(ledger, *laptop_session(entry), reading['engine'])
                    ledger.execute('INSERT OR REPLACE INTO laptop_files VALUES(?,?,?)', (entry['path'], entry['mtime'], entry['size']))
                ledger.executemany('DELETE FROM laptop_files WHERE path=?', [(path,) for path in reading.get('gone', [])])
                self.save_laptop(ledger, *laptop_answers(reading.get('answers', [])), reading.get('engine', []))
                newest = max((int(answer['time_created']) for answer in reading.get('answers', [])), default=0)
                ledger.execute("""INSERT INTO ledger_cursors VALUES('laptop-opencode',?) ON CONFLICT(source)
                    DO UPDATE SET last_created_ms=MAX(last_created_ms,excluded.last_created_ms)""", (newest,))
            files = {path:[mtime, size] for path, mtime, size in ledger.execute('SELECT path,mtime,size FROM laptop_files')}
            newest = ledger.execute("SELECT last_created_ms FROM ledger_cursors WHERE source='laptop-opencode'").fetchone()[0]
        finally:
            ledger.close()
        # Ten minutes of overlap for answers that were written late, as on the desktop.
        self.laptop.counted({'files':files, 'since':max(0, newest-600_000)})

    def save_laptop(self, ledger, rows, latest, engine):
        ledger.executemany('INSERT OR IGNORE INTO laptop_ledger VALUES(?,?,?,?,?,?,?,?)', rows)
        for model, timing in latest.items():
            ledger.execute('INSERT INTO laptop_latest VALUES(?,?,?) ON CONFLICT(model) DO UPDATE SET time=excluded.time,data=excluded.data WHERE excluded.time>=time',
                           (model, timing['time'], json.dumps(engine_timing(timing, engine))))

    def laptop_requests(self):
        """The laptop's newest request per model, in the shape of strata_requests()."""
        with database(self.ledger) as db:
            by_model = {model:json.loads(data) for model, data in db.execute('SELECT model,data FROM laptop_latest')}
        return {'latest':max(by_model.values(), key=lambda row:row['time'], default=None), 'by_model':by_model}

    def ledger_projection(self, now):
        today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        week = today - timedelta(days=6)
        # In the order the page lists them: what runs today on either device, then the retired models.
        listed = (*MODELS, *('laptop/'+model for model in LAPTOP_CONTEXT), *HISTORICAL_MODELS)
        ranges = {name:{'totals':empty(), 'laptop':empty(), 'models':{model:empty() for model in listed}} for name in ('today','week','all')}
        days = {(week+timedelta(days=i)).strftime('%Y-%m-%d'):empty() for i in range(7)}
        with database(self.ledger) as db:
            for name, cutoff in (('all',None),('week',week.timestamp()),('today',today.timestamp())):
                where, params = ('', ()) if cutoff is None else ('WHERE ts >= ?', (cutoff,))
                row = db.execute(f"""SELECT COALESCE(SUM(input),0),COALESCE(SUM(output),0),COALESCE(SUM(reasoning),0),
                      COALESCE(SUM(cache_read),0),COALESCE(SUM(cache_write),0),COUNT(*) FROM {ALL_DEVICES} {where}""", params).fetchone()
                totals = dict(input=row[0], output=row[1], reasoning=row[2], cache_read=row[3], cache_write=row[4], requests=row[5])
                totals['accounted'] = totals['input']+totals['output']+totals['cache_read']+totals['cache_write']
                ranges[name]['totals'] = totals
                for model, mi, mo, mr, mc, mw, count in db.execute(f"""SELECT model,COALESCE(SUM(input),0),COALESCE(SUM(output),0),
                      COALESCE(SUM(reasoning),0),COALESCE(SUM(cache_read),0),COALESCE(SUM(cache_write),0),COUNT(*)
                      FROM {ALL_DEVICES} {where} GROUP BY model""", params):
                    if model not in ranges[name]['models']: ranges[name]['models'][model] = empty()
                    values = dict(input=mi, output=mo, reasoning=mr, cache_read=mc, cache_write=mw, requests=count)
                    values['accounted'] = mi+mo+mc+mw
                    add(ranges[name]['models'][model], values)
                    if model.startswith('laptop/'): add(ranges[name]['laptop'], values)
            for ts, mi, mo, mr, mc, mw in db.execute(f'SELECT ts,input,output,reasoning,cache_read,cache_write FROM {ALL_DEVICES} WHERE ts >= ?', (week.timestamp(),)):
                date = datetime.fromtimestamp(ts).strftime('%Y-%m-%d')
                if date in days:
                    values = dict(input=mi, output=mo, reasoning=mr, cache_read=mc, cache_write=mw, requests=1)
                    values['accounted'] = mi+mo+mc+mw
                    add(days[date], values)
        return {'ranges':ranges,'days':[{'date':key,**value} for key,value in days.items()]}

    def chats(self, now):
        # 2026-12-05: ranges and days come from the persistent ledger (synced from the
        # conversation store once per cycle); the live DB still answers the context card
        # and session list, which describe live conversations, not history.
        self.sync_ledger()
        self.sync_dsh_ledger()
        try: self.sync_laptop_ledger()
        except Exception as error:
            # The desktop's numbers never wait for the laptop's. What was not saved is read again.
            print('Laptop tokens were not counted, trying again:', repr(error), file=sys.stderr, flush=True)
            self.laptop.usage = None
        latest = None
        with database(self.opencode) as db:
            in_list = ','.join('?' for _ in LEDGER_MODELS)
            rows = db.execute(f"""SELECT session_id,time_created,json_extract(data,'$.modelID') model,
                  json_extract(data,'$.tokens') tokens,json_extract(data,'$.time.completed') completed
                  FROM message WHERE json_extract(data,'$.role')='assistant'
                  AND json_extract(data,'$.time.completed') IS NOT NULL
                  AND json_extract(data,'$.modelID') IN ({in_list}) ORDER BY time_created""", LEDGER_MODELS)
            for row in rows:
                values = usage(row)
                model = normalize_model(row['model'])
                latest = {'model':model, 'time':row['completed']/1000, 'session_id':row['session_id'],
                          **values, 'context_tokens':values['input']+values['cache_read']+values['cache_write'],
                          # Unknown/retired model: 1048576 fallback (all live routes are >=1M; the old 262144 was flash-next's window).
                          'context_limit':CONTEXT_LIMITS.get(model,1048576)}
            # Metadata only: no prompts, tool arguments, output, or file contents.
            recent = []
            sessions = db.execute("""SELECT id,parent_id,title,time_updated FROM session
              WHERE time_archived IS NULL ORDER BY time_updated DESC LIMIT 12""").fetchall()
            for session in sessions:
                msg = db.execute("""SELECT time_created,time_updated,json_extract(data,'$.modelID') model,
                  json_extract(data,'$.time.completed') completed,json_extract(data,'$.error.name') error
                  FROM message WHERE session_id=? AND json_extract(data,'$.role')='assistant'
                  ORDER BY time_created DESC LIMIT 1""", (session['id'],)).fetchone()
                if not msg: continue
                msg_model = normalize_model(msg['model'])
                if msg_model not in HISTORICAL_MODELS: continue
                part = db.execute("""SELECT time_updated,json_extract(data,'$.type') type,
                  json_extract(data,'$.tool') tool,json_extract(data,'$.state.status') status
                  FROM part WHERE session_id=? ORDER BY time_updated DESC LIMIT 1""", (session['id'],)).fetchone()
                stage = 'Error' if msg['error'] else 'Complete' if msg['completed'] else 'Model response'
                if part and part['type']=='tool' and part['status'] in ('pending','running'):
                    stage = 'Tool: '+str(part['tool'])
                recent.append({'id':session['id'],'parent':session['parent_id'], 'title':session['title'][:160],
                               'model':msg_model, 'stage':stage, 'updated':max(msg['time_updated'], part['time_updated'] if part else 0)/1000})
        ledger = self.ledger_projection(now)
        return {'ranges':ledger['ranges'],'days':ledger['days'],'latest':latest,'sessions':recent,
                 'scope':'Completed usage of all models from a persisted ledger, including workers and tests; models that no longer run stay counted. The laptop is included and also listed on its own. Cleaning up conversations on device does not change the totals.'}

    def historical(self):
        with database(self.legacy) as db:
            row = db.execute('SELECT prompt_tokens,generated_tokens FROM lifetime WHERE id=1').fetchone()
            stamp = db.execute('SELECT MAX(timestamp) FROM snapshots').fetchone()[0]
            # lifetime already accumulates deltas from state. Adding state again
            # repeats the current server's counters (as the old console script did).
            return {'input':row[0] if row else None,'output':row[1] if row else None,'last_update':stamp}

    def native_requests(self):
        # 2026-12-05 restoration: the NInfer 27B ledger (logs/ninfer-metrics.sqlite3)
        # was kept on disk when the route retired, but its projection was deleted
        # with it, leaving the "NInfer request ledger" card permanently blank.
        # Read-only aggregate over the retained ledger. Separate accounting source:
        # never added to the OpenCode totals, the same requests can appear in both.
        with database(self.root/'logs/ninfer-metrics.sqlite3') as db:
            row = db.execute('SELECT COUNT(*), SUM(prompt_tokens), SUM(completion_tokens), '
                             'SUM(prefix_cache_hit_tokens) FROM ninfer_requests').fetchone()
        return {'requests':row[0] or 0,'input':row[1] or 0,'output':row[2] or 0,'cache_read':row[3] or 0}

    def strata_requests(self):
        # Flash Next AND Qwen4 engine facts. Since 2026-11-16 the daily serves on Basalt
        # (serve-basalt.py); the rollback entry still serves on Strata
        # (serve-strata.py). Both speak the same /metrics contract. Only contact a
        # running backend process directly. Proxy routes can load/switch models.
        # 2026-12-04: two Basalt packs now exist (flash-next on released 0.6.2, Qwen4
        # on its own engine+pack; official 0.7.0 + 34G pack since 2026-12-06), so the
        # wrapper identifies which model these engine
        # facts belong to - they can no longer be assumed to be Flash Next. The
        # projection keeps ONE latest row per model (by_model); 'latest' is the newer
        # of the two so the context card still follows whichever engine ran last.
        # 2026-12-19: a third Basalt pack (muse-glimmer on 0.10.0) joins the target map (MODELS[2] after the 2026-12-23 flash-next renumber).
        # 2026-12-23: serve-strata.py / serve-basalt.py serve ONLY qwen3.8-flash-next
        # (legacy/rollback) -- dropped with the route. serve-dsv41.py is handled by
        # dsv411214_requests(), not here. Renumbered after the flash-next drop:
        # qwen4 MODELS[0], muse MODELS[2], mistral MODELS[3].
        targets = {os.path.normcase(str(self.root/'serve-basalt-qwen4.py')): MODELS[0],
                   os.path.normcase(str(self.root/'serve-basalt-muse.py')): MODELS[2],
                   os.path.normcase(str(self.root/'serve-basalt-mistral.py')): MODELS[3]}
        by_model = {}
        live_models = set()
        def live_row(owner, port):
            conn = None
            try:
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
                conn.request('GET', '/metrics'); response = conn.getresponse()
                if response.status != 200: return None
                data = json.loads(response.read())
                last = next((r for r in data.get('requests', []) if r.get('prompt_ms') is not None and r.get('finish') not in ('error', 'cancelled')), None)
                if not last: return None
                prefill = last['prompt_ms'] / 1000; decode = (last.get('decode_ms') or 0) / 1000
                return {'source': 'live', 'time': last.get('time'), 'prompt_tokens': last.get('prompt_tokens'),
                    'completion_tokens': last.get('output_tokens'), 'prefix_cache_hit_tokens': last.get('reused'),
                    'prefill_seconds': prefill, 'decode_seconds': decode, 'total_seconds': last.get('duration_s'),
                    'prefill_tps': max(0, last['prompt_tokens'] - last['reused']) / prefill if prefill and last.get('reused') is not None else None,
                    'decode_tps': last.get('decode_tok_s'), 'ttft_seconds': last.get('ttft_s'),
                    'ttft_source': 'engine' if last.get('ttft_s') is not None else None, 'model': owner}
            except (OSError, ValueError, KeyError, IndexError, http.client.HTTPException):
                return None
            finally:
                if conn: conn.close()
        for proc in psutil.process_iter(['cmdline']):
            args = proc.info.get('cmdline') or []
            owner = next((targets.get(os.path.normcase(os.path.abspath(arg))) for arg in args[1:]
                          if targets.get(os.path.normcase(os.path.abspath(arg)))), None)
            if owner is None or owner in by_model: continue
            if '--port' not in args: continue
            row = live_row(owner, int(args[args.index('--port') + 1]))
            if row:
                by_model[owner] = row
                live_models.add(owner)
        # Fill every Basalt model missing from the live scan from its engine log.
        # The per-model skip below merges cleanly; retained rows are merged afterwards.
        if len(live_models) < len(targets):
            # Last completed engine line also survives model unloads and Desktop restarts.
            # Basalt writes its engine log under ~/.cache/basalt/<hash>/engine.log; the
            # Strata build (and the 2026-11-16 rollback entry) logs to strata-q4kxl.engine.log.
            # Per model, the newest log of that pack carries its most recent completed request.
            try:
                candidates = [p for p in glob.glob(os.path.expanduser('~/.cache/basalt/*/engine.log')) if os.path.exists(p)]
            except OSError:
                candidates = []
            fixed = self.root / 'logs/strata-q4kxl.engine.log'
            if fixed.exists(): candidates.append(str(fixed))
            for path in (Path(c) for c in sorted(candidates, key=os.path.getmtime, reverse=True)):
                # With two Basalt packs there are two engine logs. Which model a log
                # carries is named by the pack in that log's own load lines (verified:
                # each log names its own .basalt and never the other's).
                # Explicit pack-name detection only. Safer than defaulting to
                # MODELS[0]: an unrecognised log (e.g. the retired flash-next
                # Basalt pack) must be SKIPPED, not misattributed to qwen4.
                log_model = None
                try:
                    with path.open('rb') as head:
                        probe = head.read(262144).decode('utf-8', errors='replace')
                    probe_lower = probe.lower()
                    if 'qwen4-35b-a3b' in probe_lower: log_model = MODELS[0]
                    # Basalt 0.11 labels this architecture `museglimmer`; older
                    # packs may instead contain the `Muse-Glimmer` pack name.
                    elif 'muse-glimmer' in probe_lower or 'museglimmer' in probe_lower: log_model = MODELS[2]
                    elif 'mistral-5-nano' in probe_lower or 'mistral5' in probe_lower: log_model = MODELS[3]
                except OSError:
                    pass
                if log_model is None: continue  # Unrecognised pack (incl. retired flash-next): skip, do not guess.
                if log_model in by_model: continue
                with path.open('rb') as stream:
                    stream.seek(0, 2); size = stream.tell(); stream.seek(max(0, size - 262144))
                    if size > 262144: stream.readline()
                    text = stream.read().decode('utf-8', errors='replace')
                # Basalt 0.11 inserts `net read` between prompt and generation;
                # older Strata logs omit it. Ignore cancelled/incomplete rows so
                # the fallback always describes the last completed request.
                pattern = re.compile(
                    r'(?:strata|basalt) serve: prompt (\d+) tokens = (\d+) reused \+ (\d+)(?: of \d+)? read in ([\d.]+) ms \(([\d.]+) tok/s\)'
                    r'(?:, net read in [\d.]+ ms \([\d.]+ tok/s\))?'
                    r', (\d+) generated in ([\d.]+) ms \(([\d.]+) tok/s\)')
                rows = []
                for line in text.splitlines():
                    if '(cancelled)' in line: continue
                    match = pattern.search(line)
                    if match: rows.append(match)
                if not rows: continue
                prompt, cached, computed, pm, pt, output, dm, dt = map(float, rows[-1].groups())
                # Engine log lines carry no timestamps, so the file's last-write time
                # approximates the last request's completion; a later unrelated log
                # write makes the entry appear slightly newer than it really is.
                by_model[log_model] = {'source': 'log', 'time': os.path.getmtime(path), 'prompt_tokens': int(prompt),
                    'completion_tokens': int(output), 'prefix_cache_hit_tokens': int(cached),
                    'prefill_seconds': pm / 1000, 'decode_seconds': dm / 1000,
                    'prefill_tps': pt if pm else None, 'decode_tps': dt if dm else None,
                    'ttft_seconds': None, 'total_seconds': None, 'model': log_model}
        # A model can be unloaded between polls. Keep its last known completed
        # request instead of blanking the slide; engine logs remain the durable
        # source when a newer row can be recovered.
        previous = ((self.value.get('strata') or {}).get('by_model') or {})
        for model, row in previous.items():
            if model in targets.values() and model not in by_model and isinstance(row, dict):
                by_model[model] = dict(row)
        latest = max(by_model.values(), key=lambda row: row.get('time') or 0, default=None)
        return {'latest': latest, 'by_model': by_model}
    # 2026-12-14: dsv41_requests/dsv41u_requests retired with the 1017 routes; the
    # engine logs remain on disk for history (readers gone; ledger attribution for
    # the retired ids lives in HISTORICAL_MODELS).

    # 2026-12-16: dsv411214_requests retired with the route (Magnitude IQ2_XXS
    # verification): the strata-dsv41-1214 engine log stays on disk for history.

    def dsv411214_requests(self):
        # 2026-12-17: returns with the route -- reads the 1214 engine log's last
        # completed serve line (the strata engine writes the same serve-line pattern
        # the basalt logs use; the file's last-write time approximates completion,
        # mirroring the strata_requests log fallback).
        path = self.root/'logs/strata-dsv41-1214.engine.log'
        model = 'deepseek-v4.1-flash-1214'
        try:
            with path.open('rb') as stream:
                stream.seek(0, 2); size = stream.tell(); stream.seek(max(0, size - 262144))
                if size > 262144: stream.readline()
                text = stream.read().decode('utf-8', errors='replace')
            # The dsv41 engine writes "maya ds4 serve:" lines (the route's engine log and
            # the 12-14-era fixtures both use that prefix -- NOT the basalt/strata one).
            pattern = r'maya ds4 serve: prompt (\d+) tokens = (\d+) reused \+ (\d+) read in ([\d.]+) ms \(([\d.]+) tok/s\), (\d+) generated in ([\d.]+) ms \(([\d.]+) tok/s\)'
            rows = list(re.finditer(pattern, text))
            if not rows:
                return {'latest': None, 'by_model': {}}
            prompt, cached, computed, pm, pt, output, dm, dt = map(float, rows[-1].groups())
            row = {'source': 'log', 'time': os.path.getmtime(path), 'prompt_tokens': int(prompt),
                   'completion_tokens': int(output), 'prefix_cache_hit_tokens': int(cached),
                   'prefill_seconds': pm / 1000, 'decode_seconds': dm / 1000,
                   'prefill_tps': pt if pm else None, 'decode_tps': dt if dm else None,
                   'ttft_seconds': None, 'total_seconds': None, 'model': model}
            return {'latest': row, 'by_model': {model: row}}
        except (OSError, ValueError):
            return {'latest': None, 'by_model': {}}

    def gateway(self):
        path = self.root/'logs/handoff-events.jsonl'
        with path.open('rb') as stream:
            stream.seek(0,2)
            length=stream.tell()
            stream.seek(max(0,length-2*1024*1024))
            if length>2*1024*1024: stream.readline()
            lines=stream.readlines()
        active, finished, warnings, switches = {}, [], [], []
        restore = {}
        for line in lines:
            try: row=json.loads(line)
            except (ValueError,UnicodeDecodeError):continue
            event=row.get('event')
            if event=='request_started':active[row['request_id']]=row
            elif event=='request_finished':
                active.pop(row['request_id'],None)
                if row.get('model') in MODELS:finished.append({'model':row['model'],'seconds':row['seconds'],'time':row['time'],'ttft':row.get('ttft')})
            elif event=='baseline_exceeded':warnings.append({'time':row['time'],'baseline_seconds':row['baseline_seconds']})
            elif event=='restore_started':restore[row['batch_id']]=row['time']
            elif event=='batch_finished' and row['batch_id'] in restore:
                switches.append({'time':row['time'],'seconds':row['time']-restore.pop(row['batch_id']),'restored':row.get('restored')})
        # Keep the latest completed gateway request for every model, not just the
        # eight requests that happen to fit in the recent tail. The journal is
        # append-only, so a reverse scan can stop as soon as all models are found.
        latest_by_model={row['model']:row for row in finished}
        if len(latest_by_model)<len(MODELS):
            for line in _reverse_lines(path):
                if b'request_finished' not in line: continue
                try: row=json.loads(line)
                except (ValueError,UnicodeDecodeError): continue
                model=row.get('model')
                if model not in MODELS or model in latest_by_model: continue
                latest_by_model[model]={'model':model,'seconds':row['seconds'],'time':row['time'],'ttft':row.get('ttft')}
                if len(latest_by_model)==len(MODELS): break
        # Gate status, not the journal, decides whether an old unfinished request is live.
        newest=max(active.values(),key=lambda r:r['time'],default=None)
        return {'latest_start':{'time':newest['time'],'model':newest.get('model')} if newest else None,
                'recent_requests':finished[-8:][::-1], 'warnings':warnings[-3:][::-1], 'restorations':switches[-3:][::-1],
                'latest_by_model':latest_by_model}

    def collect(self):
        now=time.time()
        with self.lock: value=dict(self.value);value['sources']=dict(value['sources'])
        for name,read in (('chats',lambda:self.chats(now)),('legacy',self.historical),('native',self.native_requests),('strata',self.strata_requests),('dsv411214',self.dsv411214_requests),('gateway',self.gateway),('harness',lambda:harness_projection(now,self.harness_dir))):
            try:
                value[name]=read()
                value['sources'][name]={'available':True,'read_at':now}
            except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):
                old=value['sources'].get(name,{})
                value['sources'][name]={'available':False,'read_at':old.get('read_at')}
        # Live Basalt rows use ttft_s directly. Saved engine logs and DeepSeek
        # logs lack these fields, so fill only missing values from the matching
        # model's latest completed gateway request.
        if value['sources'].get('gateway',{}).get('available'):
            latest_gateway=(value.get('gateway') or {}).get('latest_by_model') or {}
            def enrich_timing(entry):
                if not isinstance(entry,dict): return
                measured=latest_gateway.get(entry.get('model'))
                if not measured: return
                if entry.get('total_seconds') is None and measured.get('seconds') is not None:
                    entry['total_seconds']=measured['seconds'];entry['total_source']='gateway'
                if entry.get('ttft_seconds') is None and measured.get('ttft') is not None:
                    entry['ttft_seconds']=measured['ttft'];entry['ttft_source']='gateway'
            if value['sources'].get('strata',{}).get('available'):
                entries=list(((value.get('strata') or {}).get('by_model') or {}).values())
                entries.append((value.get('strata') or {}).get('latest'))
                for entry in entries: enrich_timing(entry)
            if value['sources'].get('dsv411214',{}).get('available'):
                enrich_timing((value.get('dsv411214') or {}).get('latest'))
        # The context card follows the latest completed response across harnesses,
        # not only OpenCode: the newest candidate by completion time wins.
        candidate=(value.get('chats') or {}).get('latest')
        for name in ('strata','dsv411214'):
            if not value['sources'].get(name,{}).get('available'): continue
            latest=(value.get(name) or {}).get('latest')
            if not isinstance(latest,dict): continue
            stamp=latest.get('time')
            if not (isinstance(stamp,(int,float)) and not isinstance(stamp,bool) and math.isfinite(stamp)): continue
            # 'strata' fallback is qwen4 (MODELS[0] after the flash-next retirement); made explicit so a future renumber cannot silently change it.
            model=latest.get('model') or {'strata':'qwen4-35b-a3b','dsv411214':'deepseek-v4.1-flash-1214'}[name]
            rival={'model':model,'time':stamp,'context_tokens':number(latest.get('prompt_tokens'))+number(latest.get('completion_tokens')),
                # Unknown/retired model: 1048576 fallback (all live routes are >=1M; the old 262144 was flash-next's window).
                'cache_read':number(latest.get('prefix_cache_hit_tokens')),'context_limit':CONTEXT_LIMITS.get(model,1048576)}
            if candidate is None or stamp>candidate.get('time',0): candidate=rival
        if isinstance(value.get('chats'),dict): value['chats']['latest']=candidate
        if self.laptop and value['sources']['chats']['available']:
            # Not among the sources: a laptop that is off is no fault, and this is on disk here.
            try:value['laptop']=self.laptop_requests()
            except (sqlite3.Error,ValueError,KeyError):pass
        value['sampled_at']=now
        with self.lock:self.value=value
        return value

    def snapshot(self):
        with self.lock:return self.value

    def run(self):
        while True:
            self.collect()
            time.sleep(15)
