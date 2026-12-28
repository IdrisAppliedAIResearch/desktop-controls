"""The laptop half of Desktop Controls.

The laptop is an ordinary laptop: nothing of this runs there until someone asks for it here,
and everything goes through its OpenSSH server, with the fixed commands below only.

Turn on/wake: standard 102-byte Wake-on-LAN magic packet broadcast over the LAN
(to its broadcast address, bound to the desktop's Ethernet interface so the
packet cannot egress via Tailscale), until the laptop answers. That works from
sleep only: it is on Wi-Fi, which is off once the laptop is shut down.
Sleep/restart/shutdown: a job is saved BEFORE it is carried out, so a lost
answer never repeats one.
Model, DSH and OpenCode: llm-control\\phone-services.ps1 there, from the laptop folder here.
Chat agent: the shared chat's own bin\\bridge-up.ps1 and bridge-down.ps1.
Live readings: laptop\\phone-read.js, sent over a connection that is open only while
someone looks at the page. Tokens: the same script, reading what is already on disk.
"""
import concurrent.futures, contextlib, http.client, json, os, re, socket, subprocess, threading, time, uuid
from pathlib import Path
from phone_settings import SETTINGS

ROOT = Path(__file__).resolve().parent
LAPTOP = SETTINGS['laptop']
LAPTOP_MAC = LAPTOP['mac']
LAPTOP_BROADCAST = LAPTOP['broadcast']
LAPTOP_HOST = LAPTOP['address']
LAPTOP_LAN = LAPTOP['lan']
LAPTOP_NAME = LAPTOP['host']
LAPTOP_HOME = LAPTOP['home']
DESKTOP_LAN_INTERFACE = SETTINGS['desktop']['ethernet']
WOL_PORT = 9
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
SSH = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'OpenSSH', 'ssh.exe')
SHARED_CHAT_PORT = 4100     # the shared chat runs inside the desktop's DSH

POWERSHELL = 'powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass '
SERVICES = POWERSHELL + rf'-File {LAPTOP_HOME}\llm-control\phone-services.ps1 '
POWER = {'sleep': SERVICES + 'sleep', 'shutdown': 'echo accepted & shutdown /s /t 0 /f', 'restart': 'echo accepted & shutdown /r /t 0 /f'}
MODEL = {key: SERVICES + 'model ' + key for key in ('muse', 'qwen4', 'off')}
SERVICE = {(verb, name): f'{SERVICES}{verb} {name}' for verb in ('start', 'stop') for name in ('dsh', 'opencode')}
CHAT_AGENT = {'start': POWERSHELL + rf'-File {LAPTOP_HOME}\bin\bridge-up.ps1', 'stop': POWERSHELL + rf'-File {LAPTOP_HOME}\bin\bridge-down.ps1'}
READ = 'node --no-warnings -'
# Unattended, Windows would go back to sleep two minutes after a remote wake, in front of the viewer.
WATCH = POWERSHELL + rf'-Command ". {LAPTOP_HOME}\bin\stay-awake.ps1; {READ}"'

SAMPLE_EVERY_S = 5          # the desktop's own rate (Controller.monitor)
LIVE_FOR_S = 15             # an older sample is history, not the present
KEEP_SAMPLE_S = 600         # how long history is still worth showing
LOOKING_FOR_S = 20          # the page asks every five seconds while it is visible
WAKE_WITHIN_S = 90          # from the first wake packet to an answer
SILENT_WITHIN_S = 90        # from Sleep or Shut down to no answer
RESTART_WITHIN_S = 300      # until Windows is back
READ_USAGE_BUSY_S = 60      # while the laptop works, or someone looks
READ_USAGE_IDLE_S = 600


def wake(mac=LAPTOP_MAC, broadcast=LAPTOP_BROADCAST, port=WOL_PORT,
         interface=DESKTOP_LAN_INTERFACE):
    raw = bytes.fromhex(mac.replace('-', '').replace(':', ''))
    packet = b'\xff' * 6 + raw * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind((interface, 0))
        for _ in range(3):
            s.sendto(packet, (broadcast, port))
            time.sleep(0.3)


class Unreachable(RuntimeError):
    pass


class Link:
    """Runs one of the fixed commands above on the laptop."""

    def __init__(self, host=LAPTOP_HOST, lan=LAPTOP_LAN, port=22):
        self.host, self.lan, self.port = host, lan, port

    def reach(self, by_lan=False):
        # Only power actions fall back to the LAN address. A plain connection attempt there can wake
        # a sleeping laptop, and looking at this page must never do that.
        for host in (self.host, self.lan) if by_lan else (self.host,):
            try:
                with socket.create_connection((host, self.port), timeout=2):
                    return host
            except OSError:
                continue
        raise Unreachable('The laptop is off, asleep or away.')

    def open(self, command, by_lan=False):
        host = self.reach(by_lan)
        return subprocess.Popen(
            [SSH, '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', '-o', 'ServerAliveInterval=5',
             '-o', 'ServerAliveCountMax=2', '-p', str(self.port), '-i', os.path.expanduser(LAPTOP['ssh_key']),
             LAPTOP['user'] + '@' + host, command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace', creationflags=NO_WINDOW)

    def run(self, command, timeout, text='', by_lan=False, started=None):
        """(exit code, output, errors). Exit code 255 is ssh's own: the connection failed or broke."""
        process = self.open(command, by_lan)
        if started:
            started(process)
        try:
            output, errors = process.communicate(text, timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise RuntimeError('The laptop did not finish in time. Check its live status before trying again.') from None
        return process.returncode, output, errors


def reader(**request):
    """laptop/phone-read.js with its request in front, ready to be piped to node on the laptop."""
    return 'const input = ' + json.dumps(request) + ';\n' + (ROOT / 'laptop' / 'phone-read.js').read_text(encoding='utf-8')


def first_line(text):
    return next((line.strip() for line in text.splitlines() if line.strip()), '')


def chat_agent_working():
    """What the shared chat says about its laptop agent. False when the chat is not running."""
    conn = http.client.HTTPConnection('127.0.0.1', SHARED_CHAT_PORT, timeout=1)
    try:
        conn.request('GET', '/api/state')
        response = conn.getresponse()
        state = json.loads(response.read()) if response.status == 200 else {}
        return bool(((state.get('presence') or {}).get('laptop') or {}).get('working'))
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


class Runtime:
    """What the buttons do on the laptop."""

    def __init__(self, link=None):
        self.link = link or Link()
        self.lock = threading.Lock()
        self.loading = None     # the connection that is loading a model, for Stop to cut short
        self.stops = 0

    def command(self, command, timeout, started=None):
        code, output, errors = self.link.run(command, timeout, started=started)
        if code == 255:
            raise Unreachable('The connection to the laptop broke. Check its live status before trying again.')
        if code:
            raise RuntimeError(first_line(errors) or first_line(output) or f'The laptop reported error {code}.')
        return output

    def read(self, timeout=20, **request):
        code, output, errors = self.link.run(READ, timeout, reader(**request))
        if code:
            raise Unreachable('The laptop could not be read. ' + first_line(errors))
        return json.loads(output)

    def start(self, model):
        stops = self.stops
        now = self.read(mode='once')
        running = now.get('running') or {}
        if running.get('model') == model and running.get('state') == 'ready':
            return 'Laptop model was already running. No action was taken.'
        if running.get('busy') or chat_agent_working():
            raise RuntimeError('The laptop is working on something. Wait for it to finish, then try again.')

        def started(process):
            with self.lock:
                self.loading = process
                if self.stops != stops:
                    process.kill()
        try:
            self.command(MODEL[model], 480, started)
        except RuntimeError as exc:
            if self.stops != stops:
                raise RuntimeError('Stopped before the model was ready.') from None
            taken = re.search(r'VRAM not freed \(used (\d+) MiB\)', str(exc))
            if taken:
                raise RuntimeError('Other programs on the laptop use %.1f GB of its GPU memory, so the model was not started. '
                                   'Close them and try again.' % (int(taken[1]) / 1024)) from None
            raise
        finally:
            with self.lock:
                self.loading = None

    def stop(self):
        with self.lock:
            self.stops += 1
            if self.loading:
                self.loading.kill()     # ends the loading script on the laptop too
        self.command(MODEL['off'], 240)

    def start_dsh(self):
        return self.serve('dsh', 'DSH', 8445)

    def start_chat(self):
        return self.serve('opencode', 'OpenCode', 8443)

    def stop_dsh(self):
        self.command(SERVICE['stop', 'dsh'], 60)

    def stop_chat(self):
        self.command(SERVICE['stop', 'opencode'], 60)

    def serve(self, service, name, port):
        already = 'already' in self.command(SERVICE['start', service], 120)
        self.check_address(name, port)
        return f'Laptop {name} was already running. No action was taken.' if already else None

    def check_address(self, name, port, patience=90):
        """Goes the phone's own way in. The very first time, the laptop has to fetch its certificate."""
        deadline = time.monotonic() + patience
        while True:
            conn = http.client.HTTPSConnection(LAPTOP_NAME, port, timeout=30)
            try:
                conn.request('GET', '/')
                if conn.getresponse().status in (200, 401):     # 401: it is there, and asks for its password
                    return
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            if time.monotonic() > deadline:
                raise RuntimeError(f'{name} started on the laptop, but Tailscale could not expose it to the phone.')
            time.sleep(2)

    def start_agent(self):
        if 'already' in self.command(CHAT_AGENT['start'], 90):
            return 'Chat agent was already running. No action was taken.'

    def stop_agent(self):
        self.command(CHAT_AGENT['stop'], 60)

    # ---- power ----

    def answers(self):
        """The laptop's state when it answers, None when it does not."""
        try:
            return self.read(mode='once')
        except (RuntimeError, ValueError):
            return None

    def turn_on(self, say):
        if self.answers():
            return 'The laptop was already on.'
        say('Waiting for it to answer…')
        deadline = time.monotonic() + WAKE_WITHIN_S
        while time.monotonic() < deadline:
            try:
                wake()
            except OSError:
                raise RuntimeError("The wake signal could not be sent. Check the desktop's network cable.") from None
            for _ in range(4):
                time.sleep(1)
                if self.answers():
                    return None
        raise Unreachable('No answer. If it was shut down, it only starts by hand.')

    def restart(self, say):
        if not self.answers():
            try:
                self.turn_on(say)
            except Unreachable:
                raise Unreachable('No answer, so it was not restarted.') from None
        self.power('restart')
        sent = time.monotonic()
        say('Waiting for it to come back…')
        while time.monotonic() - sent < RESTART_WITHIN_S:
            time.sleep(3)
            now = self.answers()
            # It still answers for a moment on its way down. Afterwards it has been up for less time than this took.
            if now and now['up_s'] < time.monotonic() - sent + 5:
                return
        raise Unreachable('It was restarted, but has not answered since.')

    def sleep(self, say):
        self.power('sleep')
        say('Waiting until it is asleep…')
        self.wait_for_silence('It is still awake.')

    def shut_down(self, say):
        self.power('shutdown')
        say('Waiting until it is off…')
        self.wait_for_silence('It is still on.')

    def power(self, action):
        code, output, errors = self.link.run(POWER[action], 30, by_lan=True)
        # Windows may close the connection before it reports back: 255 after 'accepted' is a success.
        if code not in (0, 255):
            raise RuntimeError('Windows refused: ' + first_line(errors))
        if 'accepted' not in output:
            raise Unreachable('The laptop could not be reached over SSH.')

    def wait_for_silence(self, otherwise):
        deadline, silent = time.monotonic() + SILENT_WITHIN_S, 0
        while silent < 3:       # one lost connection is not a sleeping laptop
            if time.monotonic() > deadline:
                raise RuntimeError(otherwise)
            time.sleep(2)
            try:
                self.link.reach()
                silent = 0
            except Unreachable:
                silent += 1


ACTIONS = {
    # action: (Runtime method, what the page must confirm, what it says afterwards)
    'start': ('start', None, 'Laptop model ready.'),
    'stop': ('stop', 'STOP LAPTOP MODEL', 'Laptop model stopped.'),
    'chat_start': ('start_chat', None, 'Laptop OpenCode ready.'),
    'chat_stop': ('stop_chat', 'STOP LAPTOP OPENCODE', 'Laptop OpenCode stopped.'),
    'dsh_start': ('start_dsh', None, 'Laptop DSH ready.'),
    'dsh_stop': ('stop_dsh', 'STOP LAPTOP DSH', 'Laptop DSH stopped.'),
    'agent_start': ('start_agent', None, 'Chat agent ready.'),
    'agent_stop': ('stop_agent', 'STOP CHAT AGENT', 'Chat agent stopped.'),
    'turn_on': ('turn_on', None, 'The laptop is on.'),
    'wake': ('turn_on', None, 'The laptop is on.'),
    'restart': ('restart', 'RESTART LAPTOP', 'The laptop is back on.'),
    'sleep': ('sleep', 'SLEEP LAPTOP', 'The laptop is asleep.'),
    'shutdown': ('shut_down', 'SHUT DOWN LAPTOP', 'The laptop is off.'),
}
POWER_ACTIONS = ('turn_on', 'wake', 'restart', 'sleep', 'shutdown')
PRIORITY = ('stop', 'chat_stop', 'dsh_stop', 'agent_stop', *POWER_ACTIONS)


class Problem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Laptop:
    """Jobs, live readings and token readings, by the same rules as the desktop's Controller."""

    def __init__(self, state_path, runtime=None):
        self.runtime = runtime or Runtime()
        self.state_path = Path(state_path)
        self.lock = threading.RLock()
        # A stop must never wait behind a model that is loading.
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.current = None
        self.sample = self.sampled_at = self.answered_at = self.problem = self.looked_at = None
        self.look = threading.Event()
        self.cursor = None      # what phone-metrics.py has counted; None until it says so
        self.usage = None       # a reading that waits to be counted
        self.loaded = False     # a model was loaded at the last reading, so more tokens are likely
        self.jobs = json.loads(self.state_path.read_text(encoding='utf-8')) if self.state_path.exists() else {}
        for job in self.jobs.values():
            if job['state'] == 'running':
                job.update(state='interrupted', message='Control page restarted; check live status before retrying.')

    def run(self):
        for loop in (self.watch, self.read_usage):
            threading.Thread(target=loop, daemon=True).start()

    # ---- actions ----

    def save(self):
        self.state_path.parent.mkdir(exist_ok=True, parents=True)
        temp = self.state_path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.jobs, indent=2), encoding='utf-8')
        temp.replace(self.state_path)

    def submit(self, body):
        action, model, key = body.get('action'), body.get('model', 'muse'), body.get('request_id')
        if action not in ACTIONS or model not in ('muse', 'qwen4'):
            raise Problem(400, 'Unknown action or model.')
        try:
            uuid.UUID(key)
        except (ValueError, TypeError, AttributeError):
            raise Problem(400, 'A valid request ID is required.')
        confirmation = ACTIONS[action][1]
        if confirmation and body.get('confirmation') != confirmation:
            raise Problem(400, 'This laptop action must be confirmed.')
        with self.lock:
            if key in self.jobs:
                previous = self.jobs[key]
                if (previous['action'], previous['model']) != (action, model):
                    raise Problem(409, 'This request ID was already used for a different action.')
                return dict(previous)
            if any(job['state'] == 'running' and job['action'] in POWER_ACTIONS for job in self.jobs.values()):
                raise Problem(409, 'The laptop is being turned on or off. Wait for it to finish.')
            if self.current and action not in PRIORITY:
                blocker = self.jobs.get(self.current) or {}
                raise Problem(409, 'Another laptop action is still running (%s, %d s in). Wait for it, or stop it.' % (
                    blocker.get('action', '?'), max(0, time.time() - blocker.get('started', time.time()))))
            job = {'id': key, 'action': action, 'model': model, 'state': 'running', 'started': time.time(), 'message': 'Working…'}
            if action in POWER_ACTIONS:
                job.update(was_on=self.status()['state'] == 'online', message='')
            self.jobs[key] = job
            if action not in PRIORITY:
                self.current = key
            self.jobs = dict(list(self.jobs.items())[-100:])
            self.save()
            self.pool.submit(self.perform, job)
            return dict(job)

    def perform(self, job):
        method, _, message = ACTIONS[job['action']]
        try:
            action = getattr(self.runtime, method)
            if job['action'] in POWER_ACTIONS:
                skipped = action(lambda text: job.update(message=text))
            else:
                skipped = action(job['model']) if job['action'] == 'start' else action()
            result = {'state': 'done', 'message': skipped or message, **({'no_op': True} if skipped else {})}
        except Exception as exc:
            result = {'state': 'error', 'message': str(exc)}
        # Read again before saying so: a page that says "stopped" must not still offer to open it.
        # Not after Sleep or Shut down, where silence is the result.
        if job['action'] not in ('sleep', 'shutdown'):
            with contextlib.suppress(Exception):
                self.take(self.runtime.read(mode='once'))
        with self.lock:
            job.update(result, finished=time.time())
            if self.current == job['id']:
                self.current = None
            self.save()

    # ---- live readings ----

    def status(self, looking=False):
        if looking:
            self.looked_at = time.monotonic()
            self.look.set()
        with self.lock:
            age = time.time() - self.sampled_at if self.sampled_at else None
            state, problem = self.put_down(), None
            if state == 'off':
                problem = 'It only starts by hand now: its Wi-Fi is off.'
            elif not state and age is not None and age < LIVE_FOR_S:
                state = 'online'
            elif not state and self.problem:
                state, problem = 'offline', self.problem
            return {**(self.sample if age is not None and age < KEEP_SAMPLE_S and state not in ('asleep', 'off') else {}),
                    'state': state or 'connecting', 'problem': problem, 'sampled_at': self.sampled_at,
                    'job': self.newest(lambda job: job['action'] not in POWER_ACTIONS),
                    # Running, or gone wrong just now. That it went well shows by itself.
                    'power': self.newest(lambda job: job['action'] in POWER_ACTIONS, lambda job: job['state'] == 'running'
                                         or job['state'] != 'done' and time.time() - job.get('finished', 0) < KEEP_SAMPLE_S)}

    def newest(self, kind, shown=lambda job: True):
        job = next((job for job in reversed(self.jobs.values()) if kind(job)), None)
        return dict(job) if job and shown(job) else None

    def put_down(self):
        """'asleep' or 'off' when it was sent there from here and has not answered since."""
        last = self.newest(lambda job: job['action'] in POWER_ACTIONS and job['state'] == 'done')
        if last and (self.answered_at or 0) < last['finished']:
            return {'sleep': 'asleep', 'shutdown': 'off'}.get(last['action'])

    def looking(self):
        return self.looked_at is not None and time.monotonic() - self.looked_at < LOOKING_FOR_S

    def watch(self):
        while True:
            self.look.wait()
            self.look.clear()
            while self.looking():
                try:
                    self.follow()
                    problem = 'The connection to the laptop broke.'
                except Exception as exc:
                    problem = str(exc)
                with self.lock:
                    self.problem = problem
                time.sleep(SAMPLE_EVERY_S)
            with self.lock:
                self.problem = None     # nobody has looked for a while: the next look starts afresh

    def take(self, sample):
        # The shared chat's agent counts as busy between two steps too, when its model is idle.
        sample['agent_busy'] = chat_agent_working()
        sample['busy'] = bool((sample.get('running') or {}).get('busy')) or sample['agent_busy']
        with self.lock:
            self.sample, self.problem = sample, None
            self.sampled_at = self.answered_at = time.time()

    def follow(self):
        process = self.runtime.link.open(WATCH)
        try:
            process.stdin.write(reader(mode='watch', every_ms=SAMPLE_EVERY_S * 1000))
            process.stdin.close()
            for line in process.stdout:
                self.take(json.loads(line))
                if not self.looking():
                    return
        finally:
            process.kill()              # ends the reader on the laptop too
            process.wait()

    # ---- tokens ----

    def read_usage(self):
        """Fetches what phone-metrics.py has not counted yet: often while the laptop works, seldom
        otherwise. While the laptop is off nothing is lost, it is read when it is back."""
        read_at = None
        while True:
            every = READ_USAGE_BUSY_S if self.loaded or self.looking() or chat_agent_working() else READ_USAGE_IDLE_S
            if self.cursor is not None and self.usage is None and (read_at is None or time.monotonic() - read_at >= every):
                read_at = time.monotonic()
                try:
                    usage = self.runtime.read(90, mode='usage', **self.cursor)
                    self.answered_at = time.time()
                    self.loaded = usage['loaded']
                    self.usage = usage
                    if usage['more']:
                        read_at = None
                except Exception:
                    self.loaded = False     # off, asleep or away
            time.sleep(10)

    def counted(self, cursor):
        self.cursor, self.usage = cursor, None
