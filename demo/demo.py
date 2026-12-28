"""The page with made-up data: python demo/demo.py, then open http://127.0.0.1:4198

It is the real server, with stand-ins for everything behind it. Nothing of this PC is read, started or stopped.
"""
import importlib.util
import os
from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
APP = HERE.parent / 'app'
os.environ['PHONE_SETTINGS'] = str(APP / 'phone-settings.example.json')
sys.path.insert(0, str(APP))
spec = importlib.util.spec_from_file_location('phone_control', APP / 'phone-control.py')
page = importlib.util.module_from_spec(spec)
spec.loader.exec_module(page)
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 4198
NOW = time.time()
MODELS = ('muse-glimmer', 'qwen4-35b-a3b', 'mistral-5-nano', 'deepseek-v4.1-flash-1214')


def tokens(millions, share=1.0):
    value = {'input': int(millions * share * 210_000), 'output': int(millions * share * 34_000), 'reasoning': int(millions * share * 12_000), 'cache_read': int(millions * share * 750_000), 'cache_write': 0, 'requests': int(millions * share * 46)}
    return {**value, 'accounted': value['input'] + value['output'] + value['cache_read']}


def usage(millions):
    shares = dict(zip((*MODELS, 'laptop/muse-glimmer'), (.52, .2, .08, .05, .15)))
    return {'totals': tokens(millions), 'laptop': tokens(millions, .15), 'models': {model: tokens(millions, share) for model, share in shares.items()}}


def timing(model, prompt, read, wrote, ago, limit=1_048_576):
    return {'model': model, 'source': 'live', 'time': NOW - ago, 'prompt_tokens': prompt, 'completion_tokens': 840, 'prefix_cache_hit_tokens': int(prompt * .93), 'prefill_tps': read, 'decode_tps': wrote,
            'prefill_seconds': prompt * .07 / read, 'decode_seconds': 840 / wrote, 'ttft_seconds': prompt * .07 / read + .2, 'ttft_source': 'engine', 'total_seconds': prompt * .07 / read + 840 / wrote + .3, 'context_limit': limit}


def metrics():
    desktop = {model: timing(model, prompt, read, wrote, ago) for model, prompt, read, wrote, ago in
               ((MODELS[0], 61_200, 3900, 88, 40), (MODELS[1], 48_000, 5200, 131, 4000), (MODELS[2], 22_500, 4100, 104, 90_000))}
    laptop = {MODELS[0]: timing(MODELS[0], 34_800, 620, 27, 20, 218_112), MODELS[1]: timing(MODELS[1], 12_400, 540, 33, 80_000, 131_072)}
    days = [{'date': time.strftime('%Y-%m-%d', time.localtime(NOW - 86_400 * (6 - i))), **tokens(size)} for i, size in enumerate((3.1, 4.4, 1.2, 5.8, 3.9, 2.2, 2.7))]
    return {'chats': {'ranges': {'today': usage(2.7), 'week': usage(23.3), 'all': usage(412)}, 'days': days,
                      'latest': {'model': MODELS[0], 'time': NOW - 40, 'context_tokens': 61_200, 'cache_read': 57_000, 'context_limit': 1_048_576},
                      'sessions': [{'title': 'Duplicate finder tool', 'stage': 'Complete', 'updated': NOW - 40}, {'title': 'Compare two backup programs', 'stage': 'Tool: read', 'updated': NOW - 300}]},
            'strata': {'latest': desktop[MODELS[0]], 'by_model': desktop}, 'dsv411214': {'latest': timing(MODELS[3], 8_000, 240, 13, 400_000)}, 'laptop': {'latest': laptop[MODELS[0]], 'by_model': laptop},
            'legacy': {'input': 91_000_000, 'output': 4_200_000, 'last_update': None}, 'native': {'requests': 5120, 'input': 66_000_000, 'output': 3_100_000, 'cache_read': 41_000_000},
            'gateway': {'recent_requests': [{'model': MODELS[0], 'seconds': 12.4, 'time': NOW - 40}], 'warnings': [], 'restorations': []}, 'harness': None,
            'sources': {name: {'available': True, 'read_at': NOW} for name in ('chats', 'legacy', 'native', 'strata', 'dsv411214', 'gateway', 'harness')}, 'sampled_at': time.time() - 3}


TASKS = [{'id': f'00000000-0000-4000-8000-00000000000{i}', 'title': title, 'prompt': prompt, 'directory': 'C:\\Users\\you\\Documents', 'model': 'muse', 'runner': runner, 'enabled': True, 'revision': 1,
          'session_id': f'session-{i}', 'next_due': page.schedule_module.next_due(schedule, NOW), 'schedule': schedule} for i, (title, prompt, runner, schedule) in enumerate((
    ('Morning news in five lines', 'Summarize what is new in home automation. Five lines, with links.', 'opencode', {'type': 'daily', 'time': '07:30', 'timezone': 'UTC'}),
    ('Check the backups', 'See whether last night\'s backup finished, and say what is missing.', 'dsh', {'type': 'weekly', 'days': [0], 'time': '18:00', 'timezone': 'UTC'})), 1)]
RUNS = [{'id': f'run-{i}', 'task_id': task['id'], 'title': task['title'], 'state': 'succeeded', 'due': task['next_due'] - every, 'started': task['next_due'] - every, 'finished': task['next_due'] - every + 95,
         'report': report, 'message': 'Task completed.', 'cleanup': 'Existing model left running.'}
        for i, (task, every, report) in enumerate(zip(TASKS, (86_400, 7 * 86_400), ('**Three things today.** A new release of the bridge, a fix for slow sensors, and a sale on plugs.', 'All 3 backups finished. Nothing is missing.')))]


class Schedules:
    def snapshot(self): return {'tasks': TASKS, 'runs': RUNS, 'timezone': 'UTC', 'now': time.time(), 'default_directory': 'C:\\Users\\you\\Documents'}
    def mutate(self, body): raise ValueError('This is the demo. Tasks cannot be changed here.')

    def conversation(self, ident, limit=100, before=None):
        task, run = next((task, run) for task, run in zip(TASKS, RUNS) if task['id'] == ident)
        said = lambda i, role, text: {'info': {'id': f'm{i}', 'role': role, 'finish': 'stop', 'time': {'created': run['due'] * 1000, 'completed': run['finished'] * 1000}}, 'parts': [{'type': 'text', 'text': text}]}
        return {'task': task, 'turns': [run], 'messages': [said(1, 'user', task['prompt']), said(2, 'assistant', run['report'])], 'limit': limit, 'session_state': 'idle', 'permissions': [], 'questions': []}


class Workers:
    def listing(self, parent=None):
        rows = [{'id': f'worker-{i}', 'title': title, 'state': state, 'parent': 'chat', 'parent_title': 'Compare two backup programs', 'updated': NOW} for i, (title, state) in enumerate((('Restore speed', 'busy'), ('Encryption', 'busy')))]
        return {'groups': [{'id': 'chat', 'title': 'Compare two backup programs', 'total': 2, 'working': 2, 'attention': 0, 'updated': NOW}], 'parent': parent or '', 'workers': rows, 'available': True, 'error': None}
    def conversation(self, *_): raise ValueError('The demo has no subagent conversations.')
    def action(self, body): raise ValueError('This is the demo.')


class Laptop:
    jobs = {}
    def submit(self, body): raise page.laptop_module.Problem(409, 'This is the demo. Nothing was sent to a laptop.')

    def status(self, looking=False):
        return {'state': 'online', 'problem': None, 'sampled_at': time.time(), 'running': {'model': 'muse', 'state': 'ready', 'busy': True, 'context': 218_112}, 'busy': True, 'agent_busy': True, 'agent': True, 'dsh': True, 'chat': False,
                'cpu_percent': 23, 'gpu': {'utilization': 91, 'temperature': 66, 'watts': 84}, 'vram': {'used_gb': 10.9, 'total_gb': 12.0}, 'ram': {'used_gb': 13.2, 'total_gb': 32.0}, 'job': None, 'power': None}


class Shutdown:
    def run(self, body): return {'state': 'failed', 'message': 'This is the demo. Nothing was shut down.'}


class Files(page.artifact_module.Artifacts):
    def select(self, body):
        if body.get('absolute'): raise page.artifact_module.ArtifactError(403, 'This is the demo. It opens only its own files.')
        return super().select(body)


class Controller:
    def __init__(self):
        self.lock, self.jobs, self.csrf = threading.RLock(), {}, 'demo'
        self.schedules, self.workers, self.laptop = Schedules(), Workers(), Laptop()
        self.power_shutdown = Shutdown()

    def submit(self, body): raise page.Problem(409, 'This is the demo. Nothing was started or stopped.')

    def status(self, looking=False):
        return {'router': True, 'chat': True, 'chat_route': True, 'chat_controls': True, 'shutdown_controls': True, 'dsh': True, 'running': [{'model': MODELS[0], 'state': 'ready'}], 'opencode_activity': {},
                'gate': {'phase': 'idle', 'active_requests': 0, 'queued_requests': 0, 'worker_sessions': 0}, 'ram': {'used_gb': 22.4, 'total_gb': 64.0}, 'cpu_percent': 6.0, 'vram': {'used_gb': 21.8, 'total_gb': 24.0},
                'gpu': {'utilization': 2, 'temperature': 41, 'watts': 58}, 'sampled_at': time.time(), 'boot_id': 'demo', 'csrf': self.csrf, 'job': None, 'schedule_active': None, 'metrics': metrics(), 'laptop': self.laptop.status()}


page.power_module.pi_request = lambda body=None: {'schedules': [], 'items': [], 'timezone': 'UTC', 'now': time.time()}
artifacts = Files({'downloads': HERE / 'files', 'desktop': HERE / 'files', 'documents': HERE / 'files'})
server = page.Server(('127.0.0.1', PORT), Controller(), [f'127.0.0.1:{PORT}', f'localhost:{PORT}'], artifacts=artifacts)
if __name__ == '__main__':
    print(f'Demo with made-up data: http://127.0.0.1:{PORT}   Ctrl+C ends it.', flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
