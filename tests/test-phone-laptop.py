"""Backend tests for phone-laptop.py (mocked socket + SSH, never live-fire)."""
import base64, contextlib, importlib.util, json, os, pathlib, re, sqlite3, subprocess, tempfile, threading, time, uuid
from unittest import mock
from under_test import APP

spec = importlib.util.spec_from_file_location('phone_laptop', APP / 'phone-laptop.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

def test_wake_packet_shape():
    captured = {}
    class FakeSock:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def setsockopt(self, *a): pass
        def bind(self, addr): captured['bind'] = addr
        def sendto(self, data, addr):
            captured.setdefault('packets', []).append((data, addr))
    with mock.patch.object(m.socket, 'socket', FakeSock), mock.patch.object(m.time, 'sleep', lambda s: None):
        m.wake()
    assert captured['bind'] == ('192.0.2.10', 0), captured['bind']
    assert len(captured['packets']) == 3
    data, addr = captured['packets'][0]
    assert addr == ('192.0.2.255', 9)
    assert len(data) == 102 and data[:6] == b'\xff' * 6
    assert data[6:12] == bytes.fromhex('00005E005301')
    assert data[6:12] * 16 == data[6:]
    print('wake packet shape OK')

HERE = APP
SERVICES = (HERE / 'laptop' / 'phone-services.ps1').read_text(encoding='utf-8')

@contextlib.contextmanager
def raises(kind, text=''):
    try:
        yield
    except kind as exc:
        assert text in str(getattr(exc, 'message', exc)), (text, str(exc))
    else:
        raise AssertionError('nothing was raised')

class FakeLink:
    """Answers each command with (exit code, output, errors), or whatever `answers` says."""
    def __init__(self, **answers):
        self.calls, self.answers = [], answers
    def run(self, command, timeout, text='', by_lan=False, started=None):
        name = 'read' if command == m.READ else next(key for key, known in COMMANDS.items() if known == command)
        self.calls.append(name)
        answer = self.answers.get(name.replace(' ', '_'), (0, 'accepted', ''))
        if callable(answer):
            answer = answer(started)
        if isinstance(answer, Exception):
            raise answer
        return answer

COMMANDS = {**{'model ' + key: value for key, value in m.MODEL.items()}, **{' '.join(key): value for key, value in m.SERVICE.items()},
            **m.POWER, **{key + ' agent': value for key, value in m.CHAT_AGENT.items()}}
PLAIN = {'running': None, 'dsh': False, 'chat': False}
def reading(**now):
    return (0, json.dumps({**PLAIN, **now}), '')
SCRATCH = tempfile.TemporaryDirectory()     # gone when the tests end
def temp():
    return pathlib.Path(tempfile.mkdtemp(dir=SCRATCH.name)) / 'state.json'

def test_commands_are_fixed_and_known_on_the_laptop():
    allowed = re.findall(r"ValidateSet\((.*?)\)", SERVICES)
    actions, services = ([word.strip(" '") for word in group.split(',')] for group in allowed)
    for command in (*m.MODEL.values(), *m.SERVICE.values(), m.POWER['sleep']):
        words = command.split('phone-services.ps1 ')[1].split()
        assert words[0] in actions and (len(words) == 1 or words[1] in services), command
    assert m.CHAT_AGENT['start'].endswith(r'\bin\bridge-up.ps1') and m.CHAT_AGENT['stop'].endswith(r'\bin\bridge-down.ps1')
    assert 'New-ScheduledTaskTrigger' not in SERVICES and '-Trigger' not in SERVICES, 'nothing on the laptop may start by itself'
    assert '--bg' not in SERVICES, 'the address must end with the service'
    # DSH lowers the protection of the folder it works in: never the home folder.
    assert SERVICES.count('$DshFolder') == 4 and '$DshFolder = "$HomeFolder\\PycharmProjects"' in SERVICES
    print('fixed commands OK')

def test_laptop_scripts_parse():
    for name in ('phone-services.ps1', 'deploy-laptop.ps1'):
        check = f"$e=$null;[void][Management.Automation.Language.Parser]::ParseFile('{HERE / 'laptop' / name}',[ref]$null,[ref]$e);$e.Count"
        result = subprocess.run(['powershell', '-NoProfile', '-Command', check], capture_output=True, text=True)
        assert result.stdout.strip() == '0', (name, result.stdout, result.stderr)
    subprocess.run(['node', '--check', str(HERE / 'laptop' / 'phone-read.js')], check=True, capture_output=True)
    print('laptop scripts parse OK')

def test_looking_never_uses_the_lan():
    # A connection attempt on the LAN can wake a sleeping laptop.
    tried = []
    def connect(address, timeout):
        tried.append(address[0]); raise OSError('no route')
    with mock.patch.object(m.socket, 'create_connection', connect):
        for by_lan, expected in ((False, [m.LAPTOP_HOST]), (True, [m.LAPTOP_HOST, m.LAPTOP_LAN])):
            tried.clear()
            with raises(m.Unreachable, 'off, asleep or away'):
                m.Link().reach(by_lan)
            assert tried == expected, tried
    print('LAN only for power OK')

def test_power_over_ssh():
    # Windows may drop the connection first: that is a success once the command was accepted.
    for action in m.POWER:
        for answer in ((0, 'accepted\n', ''), (255, 'accepted\n', '')):
            link = FakeLink(**{action: answer}); m.Runtime(link).power(action); assert link.calls == [action]
        for answer, text in (((255, '', ''), 'could not be reached'), ((5, 'accepted\n', 'Access is denied.(5)\n'), 'Windows refused: Access is denied.(5)'),
                             (m.Unreachable('The laptop is off, asleep or away.'), 'off, asleep or away')):
            with raises(RuntimeError, text): m.Runtime(FakeLink(**{action: answer})).power(action)
    print('power over SSH OK')

class Clock:
    """Time that only passes when the code waits."""
    def __init__(self): self.now = 1000.0
    def monotonic(self): return self.now
    def sleep(self, seconds): self.now += seconds
    time = monotonic

class Laptop:
    """What a real one does: it answers when it is on, wakes from sleep only, and is away while it restarts."""
    def __init__(self, power='on', wakes_after=8, boots_after=40, obeys=True):
        self.clock, self.power, self.booted, self.sent, self.awake_at = Clock(), power, 0.0, [], None
        self.wakes_after, self.boots_after, self.obeys = wakes_after, boots_after, obeys
    def wake(self):
        self.sent.append('wake')
        if self.power == 'asleep' and self.awake_at is None and self.wakes_after is not None: self.awake_at = self.clock.now + self.wakes_after
    def on(self):
        if self.awake_at is not None and self.clock.now >= self.awake_at: self.power, self.awake_at = 'on', None
        return self.power == 'on'
    def reach(self, by_lan=False):
        if not self.on(): self.clock.now += 2; raise m.Unreachable('The laptop is off, asleep or away.')
    def run(self, command, timeout, text='', by_lan=False, started=None):
        self.reach()
        if command == m.READ: return 0, json.dumps({**PLAIN, 'up_s': self.clock.now - self.booted}), ''
        action = next(key for key, line in m.POWER.items() if line == command); self.sent.append(action)
        if self.obeys:
            self.power = {'sleep': 'asleep', 'shutdown': 'off', 'restart': 'restarting'}[action]
            if action == 'restart' and self.boots_after is not None: self.booted = self.awake_at = self.clock.now + self.boots_after
        return 0, 'accepted', ''
    def __call__(self, method):
        """Runs one power method of Runtime and returns (how it ended, what it said meanwhile, what was sent, seconds)."""
        said, began = [], self.clock.now
        with mock.patch.object(m, 'time', self.clock), mock.patch.object(m, 'wake', self.wake):
            try: ended = getattr(m.Runtime(self), method)(said.append)
            except RuntimeError as exc: ended = str(exc)
        return ended, said, self.sent, self.clock.now - began

def test_turning_on_waits_for_an_answer():
    ended, said, sent, took = Laptop('asleep')('turn_on'); assert ended is None and said == ['Waiting for it to answer…'] and set(sent) == {'wake'} and took < 15, (ended, sent, took)
    ended, said, sent, took = Laptop('on')('turn_on'); assert ended == 'The laptop was already on.' and sent == [] and said == []
    ended, said, sent, took = Laptop('off')('turn_on'); assert ended == 'No answer. If it was shut down, it only starts by hand.' and 85 < took < 110 and len(sent) > 3, (ended, took, sent)
    with mock.patch.object(m, 'wake', side_effect=OSError), mock.patch.object(m, 'time', Clock()), raises(RuntimeError, "Check the desktop's network cable"):
        m.Runtime(Laptop('asleep')).turn_on(lambda text: None)
    print('turn on OK')

def test_restart_wakes_first_and_waits_until_it_is_back():
    ended, said, sent, took = Laptop('on')('restart'); assert ended is None and sent == ['restart'] and said == ['Waiting for it to come back…'] and took >= 40, (ended, sent, took)
    ended, said, sent, took = Laptop('asleep')('restart'); assert ended is None and sent[-1] == 'restart' and 'wake' in sent and said == ['Waiting for it to answer…', 'Waiting for it to come back…']
    ended, said, sent, took = Laptop('off')('restart'); assert ended == 'No answer, so it was not restarted.' and 'restart' not in sent
    ended, said, sent, took = Laptop('on', boots_after=None)('restart'); assert ended == 'It was restarted, but has not answered since.' and 295 < took < 320, (ended, took)
    # A laptop that still answers with its old uptime has not restarted yet.
    ended, said, sent, took = Laptop('on', obeys=False)('restart'); assert ended == 'It was restarted, but has not answered since.'
    print('restart OK')

def test_sleep_and_shut_down_wait_for_silence():
    for method, action, text in (('sleep', 'sleep', 'It is still awake.'), ('shut_down', 'shutdown', 'It is still on.')):
        laptop = Laptop('on'); ended, said, sent, took = laptop(method); assert ended is None and sent == [action] and laptop.power != 'on' and took < 30, (ended, took)
        ended, said, sent, took = Laptop('on', obeys=False)(method); assert ended == text and 85 < took < 110
        ended, said, sent, took = Laptop('off')(method); assert ended == 'The laptop is off, asleep or away.' and sent == []
    # One lost connection is not a sleeping laptop.
    link = mock.Mock(reach=mock.Mock(side_effect=[None, m.Unreachable('x'), None, m.Unreachable('x'), m.Unreachable('x'), m.Unreachable('x')]))
    with mock.patch.object(m, 'time', Clock()): m.Runtime(link).wait_for_silence('never')
    assert link.reach.call_count == 6
    print('sleep and shut down OK')

def test_chat_agent_has_its_own_start_and_stop():
    link = FakeLink(start_agent=(0, 'started HarnessBridgeLaptopHeadless\n', '')); runtime = m.Runtime(link)
    assert runtime.start_agent() is None and runtime.stop_agent() is None and link.calls == ['start agent', 'stop agent'], 'the model is not touched'
    link.answers['start_agent'] = (0, 'already running\n', ''); assert 'already running' in runtime.start_agent()
    link.answers['stop_agent'] = (1, '', 'port 4101 is still in use\n')
    with raises(RuntimeError, 'port 4101 is still in use'): runtime.stop_agent()
    print('chat agent OK')

def test_start_guards_like_the_desktop():
    muse = {'model': 'muse', 'state': 'ready', 'busy': False}
    quiet = mock.patch.object(m, 'chat_agent_working', return_value=False)
    with quiet:
        link = FakeLink(read=reading()); assert m.Runtime(link).start('muse') is None and link.calls == ['read', 'model muse']
        link = FakeLink(read=reading(running=muse)); assert 'already' in m.Runtime(link).start('muse') and link.calls == ['read']
        link = FakeLink(read=reading(running=muse)); m.Runtime(link).start('qwen4'); assert link.calls == ['read', 'model qwen4'], 'a switch'
        link = FakeLink(read=reading(running={**muse, 'busy': True}))
        with raises(RuntimeError, 'working on something'): m.Runtime(link).start('qwen4')
        assert link.calls == ['read'], 'a busy model is left alone'
    with mock.patch.object(m, 'chat_agent_working', return_value=True), raises(RuntimeError, 'working on something'):
        m.Runtime(FakeLink(read=reading(running=muse))).start('qwen4')      # between two steps of a task
    print('start guards OK')

def test_start_errors_are_readable():
    with mock.patch.object(m, 'chat_agent_working', return_value=False):
        for answer, text in (((1, 'Stopped qwen4\n', "VRAM not freed (used 3174 MiB); refusing to start muse\nAt C:\\Users\n"), 'use 3.1 GB of its GPU memory'),
                             ((1, '', "Model 'muse' did not become healthy\nAt line 1\n"), "Model 'muse' did not become healthy"),
                             ((255, '', ''), 'connection to the laptop broke')):
            with raises(RuntimeError, text):
                m.Runtime(FakeLink(read=reading(), model_muse=answer)).start('muse')
    with raises(m.Unreachable, 'could not be read'):
        m.Runtime(FakeLink(read=(255, '', ''))).start('muse')
    print('readable errors OK')

def test_stop_cuts_a_loading_model_short():
    for early in (False, True):     # Stop during the load, or before it has even begun
        loading, killed = threading.Event(), threading.Event()
        process = mock.Mock(kill=killed.set)
        def load(started):
            started(process); loading.set()
            assert killed.wait(3)
            return (1, 'Stopped qwen4', '')
        link = FakeLink(read=reading(), model_muse=load); runtime = m.Runtime(link); caught = []
        def read_first(started):
            if early: runtime.stop()
            return reading()
        link.answers['read'] = read_first
        def start():
            try: runtime.start('muse')
            except RuntimeError as exc: caught.append(str(exc))
        with mock.patch.object(m, 'chat_agent_working', return_value=False):
            thread = threading.Thread(target=start); thread.start()
            assert loading.wait(3)
            if not early: runtime.stop()
            thread.join(3)
        assert caught == ['Stopped before the model was ready.'] and link.calls.count('model off') == 1, (caught, link.calls)
        assert runtime.loading is None
    print('stop during load OK')

def test_services_are_checked_the_way_the_phone_reaches_them():
    link = FakeLink(start_dsh=(0, 'started\n', '')); runtime = m.Runtime(link); reached = []
    with mock.patch.object(runtime, 'check_address', lambda name, port: reached.append((name, port))):
        assert runtime.start_dsh() is None
        link.answers['start_dsh'] = (0, 'already running\n', ''); assert 'already running' in runtime.start_dsh()
        runtime.start_chat()
    assert reached == [('DSH', 8445), ('DSH', 8445), ('OpenCode', 8443)]
    broken = mock.Mock(); broken.request.side_effect = OSError('refused')
    with mock.patch.object(m.http.client, 'HTTPSConnection', return_value=broken), raises(RuntimeError, 'Tailscale could not expose it'):
        runtime.check_address('DSH', 8445, patience=-1)
    link.answers['stop_dsh'] = (1, '', 'Port 3092 on the laptop is still in use after stopping DSH.\n')
    with raises(RuntimeError, 'still in use'): runtime.stop_dsh()
    print('services OK')

class FakeRuntime:
    def __init__(self):
        self.calls, self.hold, self.error, self.link, self.now = [], None, None, None, {'dsh': False}
    def read(self, mode):
        assert mode == 'once'
        if self.now is None: raise m.Unreachable('off')
        return dict(self.now)
    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, *(arg for arg in args if not callable(arg))))
            if self.hold: self.hold.wait(3)
            if self.error: raise RuntimeError(self.error)
        return call

def body(action, model='muse', **more):
    return {'action': action, 'model': model, 'request_id': str(uuid.uuid4()), 'confirmation': m.ACTIONS[action][1] if action in m.ACTIONS else None, **more}

def finished(laptop, job):
    deadline = time.monotonic() + 4
    while laptop.jobs[job['id']]['state'] == 'running' and time.monotonic() < deadline: time.sleep(.01)
    return laptop.jobs[job['id']]

def test_every_button_reaches_its_action():
    for action, (method, confirmation, message) in m.ACTIONS.items():
        runtime = FakeRuntime(); laptop = m.Laptop(temp(), runtime)
        job = finished(laptop, laptop.submit(body(action, 'qwen4')))
        assert (job['state'], job['message']) == ('done', message), job
        assert runtime.calls == [(method, 'qwen4') if action == 'start' else (method,)], runtime.calls
        assert (job['action'] in m.POWER_ACTIONS) == ('was_on' in job)
        if confirmation:
            for wrong in (None, '', 'STOP MODELS'):
                with raises(m.Problem, 'must be confirmed'): laptop.submit(body(action, confirmation=wrong))
        assert callable(getattr(m.Runtime, method)), method
    print('buttons OK')

def test_requests_are_checked_and_never_repeated():
    runtime = FakeRuntime(); path = temp(); laptop = m.Laptop(path, runtime)
    for wrong in (body('explode'), body('start', 'deepseek'), body('start', request_id='x'), body('start', request_id=None)):
        with raises(m.Problem): laptop.submit(wrong)
    request = body('start'); finished(laptop, laptop.submit(request))
    assert laptop.submit(request)['state'] == 'done' and len(runtime.calls) == 1
    with raises(m.Problem, 'already used'): laptop.submit({**request, 'action': 'dsh_start'})
    # Nor after a restart of the control page.
    again = m.Laptop(path, runtime); assert again.submit(request)['state'] == 'done' and len(runtime.calls) == 1
    print('request rules OK')

def test_one_action_at_a_time_but_stop_always_works():
    runtime = FakeRuntime(); runtime.hold = threading.Event(); laptop = m.Laptop(temp(), runtime)
    start = laptop.submit(body('start'))
    with raises(m.Problem, 'Another laptop action is still running (start'): laptop.submit(body('dsh_start'))
    stop = laptop.submit(body('stop'))
    deadline = time.monotonic() + 3
    while ('stop',) not in runtime.calls and time.monotonic() < deadline: time.sleep(.01)
    assert ('stop',) in runtime.calls, 'Stop does not wait for a loading model'
    runtime.hold.set(); finished(laptop, start); finished(laptop, stop); assert laptop.current is None
    runtime.error = 'Deliberate failure'; job = finished(laptop, laptop.submit(body('dsh_start')))
    assert (job['state'], job['message']) == ('error', 'Deliberate failure') and laptop.current is None
    print('one at a time OK')

def test_power_goes_first_and_alone():
    runtime = FakeRuntime(); runtime.hold = threading.Event(); laptop = m.Laptop(temp(), runtime)
    start = laptop.submit(body('start')); restart = laptop.submit(body('restart'))      # does not wait for a loading model
    for action in ('dsh_start', 'stop', 'shutdown', 'wake'):
        with raises(m.Problem, 'being turned on or off'): laptop.submit(body(action))
    assert laptop.status()['power']['id'] == restart['id'] and laptop.status()['job']['id'] == start['id'], 'each is shown in its own place'
    runtime.hold.set(); finished(laptop, start); finished(laptop, restart); assert laptop.status()['power'] is None, 'nothing left to say'
    # What it says while it works, and what went wrong, for a while.
    runtime.shut_down = lambda say: say('Waiting until it is off…') or time.sleep(.3) or (_ for _ in ()).throw(RuntimeError('It is still on.'))
    job = laptop.submit(body('shutdown')); time.sleep(.1); assert laptop.status()['power']['message'] == 'Waiting until it is off…'
    finished(laptop, job); assert laptop.status()['power']['message'] == 'It is still on.'
    laptop.jobs[job['id']]['finished'] -= 3600; assert laptop.status()['power'] is None
    print('power jobs OK')

def test_live_state_is_read_again_before_an_action_is_called_done():
    runtime = FakeRuntime(); laptop = m.Laptop(temp(), runtime)
    laptop.sample, laptop.sampled_at = {'dsh': True}, time.time()       # from just before the stop
    with mock.patch.object(m, 'chat_agent_working', return_value=False):
        finished(laptop, laptop.submit(body('dsh_stop'))); assert laptop.status()['dsh'] is False
        runtime.now = None; assert finished(laptop, laptop.submit(body('dsh_start')))['state'] == 'done', 'a failed reading changes nothing'
    print('fresh state OK')

def test_interrupted_action_is_not_resumed():
    path = temp(); path.write_text(json.dumps({'a': {'id': 'a', 'action': 'start', 'model': 'muse', 'state': 'running', 'started': 1}}))
    runtime = FakeRuntime(); laptop = m.Laptop(path, runtime)
    assert laptop.jobs['a']['state'] == 'interrupted' and runtime.calls == [] and laptop.current is None
    print('interrupted OK')

def test_states_of_the_laptop():
    runtime = FakeRuntime(); path = temp(); laptop = m.Laptop(path, runtime); now = time.time()
    assert laptop.status()['state'] == 'connecting'
    laptop.sample, laptop.sampled_at, laptop.answered_at = {'vram': 1}, now, now
    assert (laptop.status()['state'], laptop.status()['vram']) == ('online', 1)
    laptop.sampled_at = now - 60; assert laptop.status()['state'] == 'connecting', 'nobody looked for a minute: no verdict yet'
    laptop.problem = 'The laptop is off, asleep or away.'
    status = laptop.status(); assert (status['state'], status['vram'], status['problem']) == ('offline', 1, laptop.problem), 'the last values, marked as old'
    laptop.sampled_at = now - 3600; assert 'vram' not in laptop.status(), 'an hour later they say nothing'
    for action, state in (('sleep', 'asleep'), ('shutdown', 'off')):
        laptop.sampled_at = laptop.answered_at = time.time()
        finished(laptop, laptop.submit(body(action))); status = laptop.status()
        assert status['state'] == state and 'vram' not in status, 'at once, not when the last reading grows old'
        assert ('by hand' in (status['problem'] or '')) == (state == 'off')
        assert m.Laptop(path, runtime).status()['state'] == state, 'also after a restart of the control page'
        laptop.answered_at = laptop.sampled_at = time.time(); assert laptop.status()['state'] == 'online', 'until it answers again'
        laptop.sampled_at -= 60; assert laptop.status()['state'] == 'offline', 'the old action explains nothing any more'
    runtime.error = 'It is still awake.'; finished(laptop, laptop.submit(body('sleep'))); assert laptop.status()['state'] == 'offline', 'nor does one that failed'
    print('states OK')

def test_laptop_is_read_only_while_someone_looks():
    lines = threading.Event()
    class Process:
        def __init__(self): self.stdin, self.killed = mock.Mock(), False
        @property
        def stdout(self):
            for number in range(3):
                yield json.dumps({'running': {'model': 'muse', 'state': 'ready', 'busy': number == 2}, 'cpu_percent': number})
            lines.set(); looked[0] -= 100       # nobody has looked for a while
            yield json.dumps({'running': None, 'cpu_percent': 9})
            raise AssertionError('read on although nobody looks')
        def kill(self): self.killed = True
        def wait(self): pass
    process, opened, looked = Process(), [], [0]
    link = mock.Mock(open=lambda command: opened.append(command) or process)
    laptop = m.Laptop(temp(), mock.Mock(link=link))
    with mock.patch.object(m, 'chat_agent_working', return_value=False):
        laptop.status(); assert not laptop.look.is_set() and not laptop.looking(), 'a health check is not a look'
        laptop.status(looking=True); assert laptop.look.is_set() and laptop.looking()
        looked[0] = laptop.looked_at
        with mock.patch.object(laptop, 'looking', lambda: looked[0] == laptop.looked_at): laptop.follow()
    assert lines.is_set() and process.killed, 'the connection is closed, which ends the reader on the laptop'
    assert opened == [m.WATCH] and 'stay-awake.ps1' in m.WATCH
    assert process.stdin.write.call_args[0][0].startswith('const input = {"mode": "watch", "every_ms": 5000};') and process.stdin.close.called
    assert laptop.sample['cpu_percent'] == 9 and laptop.status()['state'] == 'online'
    print('reading on demand OK')

def test_busy_includes_the_shared_chat_between_two_steps():
    process = mock.Mock(stdout=iter([json.dumps({'running': {'model': 'muse', 'state': 'ready', 'busy': False}})]))
    laptop = m.Laptop(temp(), mock.Mock(link=mock.Mock(open=lambda command: process))); laptop.looked_at = time.monotonic()
    with mock.patch.object(m, 'chat_agent_working', return_value=True): laptop.follow()
    assert laptop.status()['busy'] is True
    def chat(status=200, text='{}', error=None):
        conn = mock.Mock(request=mock.Mock(side_effect=error)); conn.getresponse.return_value = mock.Mock(status=status, read=lambda: text.encode())
        with mock.patch.object(m.http.client, 'HTTPConnection', return_value=conn): return m.chat_agent_working()
    assert chat(text='{"presence": {"laptop": {"working": true}}}') is True
    for quiet in (dict(), dict(text='{"presence": {"laptop": null}}'), dict(text='[]'), dict(text='no json'), dict(status=401), dict(error=ConnectionRefusedError())): assert chat(**quiet) is False, quiet
    assert laptop.status()['agent_busy'] is True
    print('shared chat busy OK')

class Enough(Exception): pass

def test_tokens_are_read_seldom_and_caught_up():
    reply = {'files': [], 'answers': [], 'gone': [], 'more': False, 'loaded': False}
    def moments(answer, counting=True, looking=False, cursor={'files': {}, 'since': 7}):
        """When, in half an hour, the laptop is asked for its tokens."""
        clock, asked = [0], []
        def read(timeout, **request):
            assert request == {'mode': 'usage', 'files': {}, 'since': 7}
            asked.append(clock[0])
            if isinstance(answer, Exception): raise answer
            return dict(answer)
        laptop = m.Laptop(temp(), mock.Mock(read=read)); laptop.cursor = cursor
        def pause(seconds):
            clock[0] += seconds
            if clock[0] > 1800: raise Enough
            if counting and laptop.usage: laptop.counted(laptop.cursor)     # phone-metrics.py, on its own thread
        with mock.patch.object(m, 'chat_agent_working', lambda: False), mock.patch.object(laptop, 'looking', lambda: looking), \
             mock.patch.object(m.time, 'sleep', pause), mock.patch.object(m.time, 'monotonic', lambda: clock[0]):
            with contextlib.suppress(Enough): laptop.read_usage()
        return asked
    assert moments(reply) == [0, 600, 1200, 1800], 'an idle laptop is left in peace'
    assert moments(reply, looking=True)[:3] == [0, 60, 120] and moments({**reply, 'loaded': True})[:3] == [0, 60, 120]
    assert moments(m.Unreachable('off')) == [0, 600, 1200, 1800], 'off: tried again now and then, nothing is lost'
    assert moments({**reply, 'more': True})[:4] == [0, 10, 20, 30], 'a long backlog is read in one go'
    assert moments(reply, cursor=None) == [], 'not before it is known where counting stopped'
    assert moments(reply, counting=False) == [0], 'not again before the last reading is counted'
    print('token readings OK')

def test_reader_is_sent_with_its_request():
    script = m.reader(mode='usage', files={'C:\\a "b"': [1.5, 2]}, since=3)
    first, rest = script.split('\n', 1)
    assert json.loads(first.removeprefix('const input = ').rstrip(';')) == {'mode': 'usage', 'files': {'C:\\a "b"': [1.5, 2]}, 'since': 3}
    assert rest == (HERE / 'laptop' / 'phone-read.js').read_text(encoding='utf-8')
    print('reader OK')

def test_reader_finds_what_changed():
    home = pathlib.Path(tempfile.mkdtemp(dir=SCRATCH.name))
    def session(store, name, content):
        folder = home / store / 'sessions' / '--ws--' / name; folder.mkdir(parents=True, exist_ok=True)
        (folder / 'session.v4.jsonl.zstd').write_bytes(content); return str(folder / 'session.v4.jsonl.zstd')
    def usage(files={}, since=0):
        script = m.reader(mode='usage', files=files, since=since)
        result = subprocess.run(['node', '--no-warnings', '-'], input=script, capture_output=True, text=True, encoding='utf-8', env={**os.environ, 'USERPROFILE': str(home)})
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    empty = usage(); assert (empty['files'], empty['answers'], empty['engine'], empty['more']) == ([], [], [], False), 'a laptop that never ran any of it'
    own, chat = session('.dsh', 'one', b'first'), session('.dsh-bridge', 'two', b'second')
    found = {file['path']: file for file in usage()['files']}
    assert set(found) == {own, chat} and base64.b64decode(found[own]['data']) == b'first' and found[chat]['session'] == 'two'
    known = {path: [file['mtime'], file['size']] for path, file in found.items()}
    assert usage(known)['files'] == [], 'nothing changed'
    session('.dsh', 'one', b'first and more'); (home / '.dsh-bridge/sessions/--ws--/two/session.v4.jsonl.zstd').unlink()
    later = usage(known); assert [file['path'] for file in later['files']] == [own] and later['gone'] == [chat]
    store = home / '.local/share/opencode'; store.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(store / 'opencode.db')) as db, db:
        db.execute('CREATE TABLE message(id, time_created, data)')
        for ident, stamp, role, end in (('a', 100, 'assistant', 150), ('b', 200, 'assistant', None), ('c', 300, 'user', None), ('d', 400, 'assistant', 450)):
            db.execute('INSERT INTO message VALUES(?,?,?)', (ident, stamp, json.dumps({'role': role, 'modelID': 'x', 'time': {'completed': end}, 'tokens': {'input': 5}})))
    assert [answer['id'] for answer in usage()['answers']] == ['a', 'd'] and [answer['id'] for answer in usage(since=101)['answers']] == ['d']
    # The lines of llama-server's print_timing, with a start-up line and a request that is still being read.
    log = home / 'llm-control/logs'; log.mkdir(parents=True)
    (log / 'model-muse.log').write_text('main: server is listening\n'
        'slot print_timing: id  0 | task 12 | prompt eval time =     912.40 ms /  1198 tokens (    0.76 ms per token,  1313.02 tokens per second)\n'
        'slot print_timing: id  0 | task 12 |        eval time =    3710.55 ms /   128 tokens (   28.99 ms per token,    34.50 tokens per second)\n'
        'slot print_timing: id  0 | task 12 |       total time =    4622.95 ms /  1326 tokens\n'
        'slot print_timing: id  0 | task 90 | prompt eval time =      55.00 ms /    20 tokens (    2.75 ms per token,   363.64 tokens per second)\n')
    assert usage()['engine'] == [{'model': 'muse-glimmer', 'prompt': 1198, 'prompt_ms': 912.4, 'output': 128, 'output_ms': 3710.55}]
    print('reader OK (made-up laptop)')


if __name__ == '__main__':
    tests = [value for name, value in list(globals().items()) if name.startswith('test_')]
    for test in tests: test()
    print(len(tests), 'tests OK')
