"""Tailnet-only phone controls. Fixed actions, same-origin writes, no shell input."""
import argparse
import concurrent.futures
import http.client
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, parse_qs, quote
import uuid
import psutil
from phone_settings import SETTINGS, for_page, sign_in

ROOT = Path(__file__).resolve().parent
MODELS = {'qwen4': 'qwen4-35b-a3b', 'deepseek': 'deepseek-v4.1-flash-1214', 'dsv411214': 'deepseek-v4.1-flash-1214', 'muse': 'muse-glimmer', 'mistral': 'mistral-5-nano'}  # 2026-12-04: 27B retired; 2026-12-14: dsv41/dsv41u retired; 2026-12-16: dsv411214 strata route retired (Magnitude IQ2_XXS served the tile 12-16..17); 2026-12-17: deepseek RETURNS to the llama-swap roster -- IQ2_XS pack on strata-dsv41 0.1.59 (rollback verdict: deep decode 11.6-13.4 tok/s @ ~73K; receipt deepseek-1214-strata-rollback-20261217\). The tile is a normal llama-swap model; the Magnitude machinery was removed in the cleanup phase the same day. 2026-12-19: muse-glimmer added (official Basalt 0.10.0 + the official jesdga NVFP4 pack; receipt muse-glimmer-registration-20261219\). 2026-12-23: mistral-5-nano added (Basalt 0.11.0, MXFP4). 2026-12-23: qwen3.8-flash-next ('next') retired.
# serve-swap.ps1 -Preload validates against the model-profiles.ps1 registry keys
# (next,qwen4,dsv411214,none) and the card radio key is NOT always that key: the
# deepseek tile sends 'deepseek'. Two namespaces meet here -- the schedules runner
# and the OpenCode relay CARD_MODELS send the registry key 'dsv411214', the card
# sends 'deepseek' -- so MODELS carries both as aliases and every launch boundary
# translates through PRELOAD_KEY. The card key itself is not in serve-swap's
# ValidateSet, so passing it through as -Preload would end every deepseek start
# with "Model launcher exited".
PRELOAD_KEY = {'qwen4': 'qwen4', 'deepseek': 'dsv411214', 'dsv411214': 'dsv411214', 'muse': 'muse', 'mistral': 'mistral'}
PRIORITY = ('reboot', 'shutdown', 'stop', 'chat_stop')
# How long a start job waits for a model to become healthy. Must outlast llama-swap's
# own healthCheckTimeout (600s in llama-swap.yaml) plus launcher startup.
START_HEALTH_DEADLINE_S = 900
# How long stop_* waits for the kernel to release a service port after the process is
# terminated. Windows can hold the listen socket (and its TIME_WAIT backlog) briefly after
# exit; probing a fresh bind inside that window is a race, not a port collision.
STOP_PORT_GRACE_S = 15
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
PS = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
TAILSCALE = r'C:\Program Files\Tailscale\tailscale.exe'
NODE = r'C:\Program Files\nodejs\node.exe'
# The owner's lock (owner-lock): Face ID or a password in front of the pages, for every device except the PCs.
LOCK = Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData'/'Local')/'owner-lock'
# 2026-12-17 (cleanup phase): the Magnitude integration constants were removed -- the
# deepseek tile is a normal llama-swap model again (IQ2_XS on strata-dsv41 0.1.59);
# Magnitude has no registered models and its 568 GB store + registry entry are deleted
# (receipt: deepseek-1214-registration-20261217\). MAGNITUDE_PORT/DEEPSEEK_ID/STATE_TTL_S gone.
artifact_spec = importlib.util.spec_from_file_location('phone_artifacts', ROOT/'phone-artifacts.py')
artifact_module = importlib.util.module_from_spec(artifact_spec)
artifact_spec.loader.exec_module(artifact_module)
schedule_spec = importlib.util.spec_from_file_location('phone_schedules', ROOT/'phone-schedules.py')
schedule_module = importlib.util.module_from_spec(schedule_spec)
schedule_spec.loader.exec_module(schedule_module)
worker_spec = importlib.util.spec_from_file_location("phone_workers", ROOT/"phone-workers.py")
worker_module = importlib.util.module_from_spec(worker_spec)
worker_spec.loader.exec_module(worker_module)

dsh_rpc_spec = importlib.util.spec_from_file_location("phone_dsh_rpc", ROOT/"phone-dsh-rpc.py")
dsh_rpc_module = importlib.util.module_from_spec(dsh_rpc_spec)
dsh_rpc_spec.loader.exec_module(dsh_rpc_module)
dsh_runner_spec = importlib.util.spec_from_file_location("phone_dsh_runner", ROOT/"phone-dsh-runner.py")
dsh_runner_module = importlib.util.module_from_spec(dsh_runner_spec)
dsh_runner_spec.loader.exec_module(dsh_runner_module)

power_spec=importlib.util.spec_from_file_location('phone_power',ROOT/'phone-power.py')
power_module=importlib.util.module_from_spec(power_spec);power_spec.loader.exec_module(power_module)
laptop_spec=importlib.util.spec_from_file_location('phone_laptop',ROOT/'phone-laptop.py')
laptop_module=importlib.util.module_from_spec(laptop_spec);laptop_spec.loader.exec_module(laptop_module)
# Everything about the laptop goes over SSH (phone-laptop.py); nothing of it runs
# there until a button here asks for it. Nobody is signed in by a restart: a remote
# one ends at the login screen, like one by hand.


class Problem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def request(port, path, headers=None, timeout=3):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        conn.request('GET', path, headers={**sign_in(port), **(headers or {})})
        response = conn.getresponse()
        data = response.read()
        if response.status != 200:
            raise RuntimeError(f'Service returned HTTP {response.status}')
        return json.loads(data) if data else {}
    finally:
        conn.close()


def listening(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.3):
            return True
    except OSError:
        return False


def lock_state():
    """What the switch of the owner's lock says. Only a missing file means off: one that cannot be read counts as on."""
    try:
        state = json.loads((LOCK/'live'/'live.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'on': False}
    except (OSError, ValueError):
        return {'on': True}
    return state if isinstance(state, dict) and isinstance(state.get('on'), bool) else {'on': True}


def door(service, port):
    """The port to share in the private network for a service: the lock's while it is on, otherwise the service's own."""
    state = lock_state()
    if not state['on']:
        return port
    found = (state.get('doors') or {}).get(service)
    if not isinstance(found, int):
        raise RuntimeError("The owner's lock is on, but it does not say where. The page was not shared.")
    return found


class Runtime:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.chat_lock = threading.RLock()
        # A minute after the start, which in the morning is before the first scheduled task.
        self.next_retention = time.monotonic() + 60

    def _is_router(self, proc):
        try:
            args = proc.cmdline()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        target = os.path.normcase(str(self.root / 'handoff-router.py'))
        return any(os.path.normcase(os.path.abspath(arg)) == target for arg in args[1:])

    def _model_listeners(self):
        found = {}
        for conn in psutil.net_connections(kind='tcp'):
            if conn.status == psutil.CONN_LISTEN and conn.laddr.port in (8000, 8001) and conn.laddr.ip in ('127.0.0.1', '0.0.0.0', '::', '::1'):
                if not conn.pid or conn.pid in found:
                    continue
                try:
                    found[conn.pid] = psutil.Process(conn.pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        return list(found.values())

    def router(self):
        for conn in psutil.net_connections(kind='tcp'):
            if conn.status == psutil.CONN_LISTEN and conn.laddr.port == 8000 and conn.laddr.ip in ('127.0.0.1', '0.0.0.0', '::', '::1'):
                if not conn.pid:
                    raise RuntimeError('Cannot identify the service on port 8000.')
                proc = psutil.Process(conn.pid)
                if not self._is_router(proc):
                    raise RuntimeError('Port 8000 belongs to another service. It was left running.')
                proc.create_time()  # Bind process identity before any later termination.
                return proc
        return None

    def serve_route(self, port=8443):
        """True/False when Tailscale can report the port, None when it cannot."""
        try:
            result = subprocess.run([TAILSCALE, 'serve', 'status', '--json'], capture_output=True,
                                    creationflags=NO_WINDOW, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode:
            return None
        try:
            data = json.loads(result.stdout.decode('utf-8-sig'))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        web = data.get('Web')
        if not isinstance(web, dict):
            return None
        return any(str(host).endswith(f':{port}') for host in web)

    def gate(self):
        secret = (self.root / 'state' / 'handoff-key.txt').read_text().strip()
        return request(8000, '/handoff/status', {'X-Handoff-Key': secret})

    def idle(self):
        if not self.router():
            return
        state = self.gate()
        if state['phase'] != 'idle' or state['active_requests'] or state['queued_requests']:
            raise RuntimeError('A chat or worker batch is active. Wait for it to finish, then try again.')

    def launch(self, script, *args):
        logdir = self.root / 'logs'
        logdir.mkdir(exist_ok=True)
        with (logdir / ('phone-launch-' + str(time.time_ns()) + '.log')).open('ab') as log:
            return subprocess.Popen([PS, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(self.root / script), *args],
                                    cwd=self.root, stdout=log, stderr=log, creationflags=NO_WINDOW)

    def _tree_children(self, proc, victims):
        try:
            return [child for child in proc.children(recursive=True)
                    if all(child.pid != victim.pid for victim in victims)]
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError):
            return []

    def _stop_llama_swap(self):
        # Deterministic teardown of the model stack: the gateway, llama-swap, and
        # EVERY backend hanging off llama-swap (serve layer -> engine). The router
        # only cleans up its tree on a GRACEFUL exit (handoff-router.py finally
        # block); terminate() is not graceful, so without this the backend chain
        # can survive as orphans that keep the GPU memory after a stop or a switch.
        listeners = self._model_listeners()
        router = next((proc for proc in listeners if self._is_router(proc)), None)
        victims = []
        if router:
            victims.append(router)
            victims.extend(self._tree_children(router, victims))
        for proc in listeners:
            if proc is router:
                continue
            if all(proc.pid != victim.pid for victim in victims):
                victims.append(proc)
                victims.extend(self._tree_children(proc, victims))
        for proc in victims:
            try:
                proc.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        deadline = time.monotonic() + 30
        while True:
            remaining = self._model_listeners()
            for proc in remaining:
                try:
                    proc.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass  # 2026-12-17: AccessDenied leaked from here and the job died
                         # with a cryptic "(pid=N)" (str(psutil.AccessDenied)) instead of
                         # finishing the stop or naming the stubborn listener.
            if not remaining:
                break
            if time.monotonic() > deadline:
                stuck = []
                for proc in remaining:
                    try:
                        stuck.append('PID %d (%s)' % (proc.pid, proc.name()))
                    except Exception:
                        stuck.append('PID %d' % proc.pid)
                raise RuntimeError('The model service is still stopping: %s did not exit (Windows may deny access to it). Check its logs before trying again.' % ', '.join(stuck))
            time.sleep(.5)

    def stop(self):
        self._stop_llama_swap()
        # Let the owning PowerShell launcher finish its collector cleanup.
        time.sleep(1)

    def start(self, model):
        self.idle()
        # 2026-12-17: the deepseek tile is a normal llama-swap model again (IQ2_XS pack
        # on strata-dsv41 0.1.59) -- the Magnitude start special case AND the whole
        # Magnitude machinery were removed in the cleanup phase (receipt:
        # deepseek-1214-registration-20261217\); a switch onto deepseek takes the
        # normal path below (full teardown when a different model is loaded).
        target = MODELS[model]
        # Switching tears the running stack down completely before the fresh
        # launch, so that the new model finds the memory free. Never a lazy swap.
        loaded = self._loaded_llama_swap_model()
        if loaded is not None and loaded != target:
            self._stop_llama_swap()
        child = None
        if not self.router():
            child = self.launch('serve-swap.ps1', '-Preload', PRELOAD_KEY[model], '-RegisterOwner')
        # Gate on a REAL completion through the router, not backend health: the
        # serve layer answers /health while the pack is still loading, so a
        # health check would call a cold start ready after a few seconds.
        # The probe also triggers the lazy load, and each attempt is bounded so
        # a stalled request cannot pin the controller lock indefinitely.
        deadline = time.monotonic() + START_HEALTH_DEADLINE_S
        while True:
            if child is not None and child.poll() is not None:
                raise RuntimeError('Model launcher exited. See the latest phone-launch log.')
            if listening(8000):
                self.router()  # Raises when the port belongs to a foreign service.
                if self._completion_probe_ok(target):
                    return
            elif child is None:
                # The service that was already running has been stopped meanwhile. Waiting on would only block the next start.
                raise RuntimeError('The model service was stopped before the model was ready. Start it again.')
            if time.monotonic() >= deadline:
                raise RuntimeError('Model still not serving after %d minutes; the load likely failed. Check the swap logs.' % (START_HEALTH_DEADLINE_S // 60))
            time.sleep(3)

    def _loaded_llama_swap_model(self):
        # The llama-swap model the router reports as loaded; None when the stack
        # is down, foreign, or the state cannot be read.
        try:
            if not self.router():
                return None
            running = request(8000, '/running', timeout=2).get('running', [])
            return next((r.get('model') for r in running if isinstance(r, dict) and r.get('model')), None)
        except (RuntimeError, OSError, ValueError):
            return None

    def _completion_probe_ok(self, model):
        # A real 200 completion = the model is fully resident and serving.
        try:
            conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=30)
            try:
                conn.request('POST', '/v1/chat/completions',
                             body=json.dumps({'model': model,
                                              'messages': [{'role': 'user', 'content': 'Reply with the single word: pong'}],
                                              'max_tokens': 16, 'stream': False}),
                             headers={'Content-Type': 'application/json'})
                response = conn.getresponse()
                response.read()
                return response.status == 200
            finally:
                conn.close()
        except OSError:
            return False

    # 2026-12-17 (cleanup phase): the six Magnitude methods were removed --
    # _magnitude_exe, start_magnitude, _magnitude_serve_exe,
    # _ensure_magnitude_service, _magnitude_model_loaded, _stop_magnitude (plus
    # _free_llama_swap_backends above). The deepseek tile is a normal llama-swap
    # model (IQ2_XS on strata-dsv41 0.1.59); Magnitude has no registered models.
    # The 12-17 fixes that survive: full-tree stop, real-completion start gate,
    # AccessDenied catch (receipt: deepseek-1214-registration-20261217\).

    def chat(self):
        with self.chat_lock:
            self.start_chat()

    def start_chat(self):
        if not listening(4096):
            child = self.launch('serve-opencode.ps1', '-SkipModelWait')
            deadline = time.monotonic() + 60
            while not listening(4096):
                if child.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('Chat did not start. See the latest phone-launch log.')
                time.sleep(0.5)
        # A just-stopped server can leave the kernel holding the port for a while: connects
        # succeed but nothing answers, so retry the health probe through that window.
        health_deadline = time.monotonic() + 30
        while True:
            try:
                request(4096, '/global/health', timeout=5)
                break
            except Exception:
                if time.monotonic() >= health_deadline:
                    raise RuntimeError('Chat port not healthy; a just-stopped instance may still be releasing the port, retry in a minute.')
                time.sleep(2)
        self.ensure_notifier()
        result = subprocess.run([TAILSCALE, 'serve', '--bg', '--https=8443', f'http://127.0.0.1:{door("opencode", 4096)}'], capture_output=True, creationflags=NO_WINDOW, timeout=30)
        if result.returncode:
            raise RuntimeError('Chat started locally, but Tailscale could not expose it to the phone.')

    def stop_chat(self):
        with self.chat_lock:
            candidates = []
            for conn in psutil.net_connections(kind='tcp'):
                if conn.status == psutil.CONN_LISTEN and conn.laddr.port == 4096 and conn.laddr.ip in ('127.0.0.1', '0.0.0.0', '::', '::1'):
                    try:
                        candidate = psutil.Process(conn.pid)
                        args = candidate.cmdline()
                        exe = candidate.exe()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                    if Path(exe).name.lower() != 'opencode.exe' or not any(mode in args for mode in ('serve', 'web')):
                        continue
                    if all(proc.pid != candidate.pid for proc in candidates):
                        candidates.append(candidate)
            for candidate in candidates:
                try:
                    children = candidate.children(recursive=True)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    children = []
                for proc in reversed(children):
                    try:
                        proc.terminate()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                try:
                    candidate.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                psutil.wait_procs(children + [candidate], timeout=30)
            # The kernel can keep the listen socket (and its TIME_WAIT backlog) for a while
            # after the process dies: wait out a grace window instead of reporting the race
            # as a stuck port.
            grace = time.monotonic() + STOP_PORT_GRACE_S
            while listening(4096) and time.monotonic() < grace:
                time.sleep(1)
            # Turn the Tailscale route off before judging the port: the local server is stopped
            # either way, and a dangling route would keep the phone app dialing a dead port.
            # A fresh start re-registers the route.
            result = subprocess.run([TAILSCALE, 'serve', '--https=8443', 'off'], capture_output=True, creationflags=NO_WINDOW, timeout=30)
            if listening(4096):
                holder = next((conn for conn in psutil.net_connections(kind='tcp')
                               if conn.status == psutil.CONN_LISTEN and conn.laddr.port == 4096 and conn.pid and psutil.pid_exists(conn.pid)), None)
                note = f' (holding PID {holder.pid})' if holder else ' (no live owning process; the kernel is still releasing it, retry in a minute)'
                raise RuntimeError('Port 4096 is still in use after stopping OpenCode.' + note)
            if result.returncode:
                detail = (result.stderr or result.stdout).decode(errors='replace').strip()
                route = self.serve_route()
                if route is False or (route is None and 'handler does not exist' in detail.lower()):
                    return
                raise RuntimeError('OpenCode stopped, but its Tailscale route could not be disabled.' + (f' {detail}' if detail else ''))

    def start_dsh(self):
        web_was_up = listening(3081)
        proxy_was_up = listening(8445)
        if not web_was_up:
            child = self.launch('serve-dsh-web.ps1')
            deadline = time.monotonic() + 30
            while not listening(3081):
                if child.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('DSH did not start. See the latest phone-launch log.')
                time.sleep(0.5)
        if not proxy_was_up:
            # The token-free phone URL (tailscale 8445 -> 127.0.0.1:8445) depends on the
            # phone proxy, which nothing else starts: after a reboot or a proxy crash the
            # URL stays dead even while the DSH web server runs. The proxy also self-heals
            # backend restarts, so a tap revives it. Its launcher is idempotent (mutex +
            # loopback port guard), so starting it when already up is a no-op.
            child = self.launch('serve-dsh-phone-proxy.ps1')
            deadline = time.monotonic() + 30
            while not listening(8445):
                # The launcher ends as soon as it has started the proxy, often before the port is open.
                if child.poll() not in (None, 0) or time.monotonic() > deadline:
                    raise RuntimeError('DSH phone proxy did not start. See the latest phone-launch log.')
                time.sleep(0.5)
        self.ensure_notifier()
        if web_was_up and proxy_was_up:
            # Nothing changed: mark the job no-op so the notification poller does not
            # push a redundant "finished" notice.
            return 'no-op'
        return None

    def ensure_lock(self):
        """While the owner's lock is on, the pages are only reachable through its program, so it has to run."""
        state = lock_state()
        if not state['on'] or not isinstance(state.get('port'), int) or listening(state['port']):
            return False
        with (LOCK/'live'/'lock.log').open('ab') as log:
            subprocess.Popen([NODE, str(LOCK/'app'/'live.mjs'), str(LOCK/'live')], cwd=LOCK/'live', stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=NO_WINDOW)
        return True

    def ensure_notifier(self):
        # DSH turn results/questions reach the phone through the ntfy watcher, so a
        # DSH start guarantees the watcher is running (same pattern as start_chat).
        notifier = os.path.normcase(str(self.root / 'notify-watcher.py'))
        changed = max((self.root / name).stat().st_mtime for name in ('notify-watcher.py', 'desktop-notifications.py'))
        current = False
        for p in psutil.process_iter(['cmdline', 'create_time']):
            if not any(os.path.normcase(os.path.abspath(arg)) == notifier for arg in p.info.get('cmdline') or []):
                continue
            if p.info.get('create_time', changed) >= changed:
                current = True
                continue
            # It still runs the code from before the last change.
            try:
                p.terminate()
                p.wait(10)
            except psutil.Error:
                current = True
        if not current:
            self.launch('serve-notify.ps1')

    def retire_old_chats(self):
        """Old chats of subagents and old runs go, if the settings say after how many days. The program finds out by itself what is due."""
        if time.monotonic() < self.next_retention:
            return False
        self.next_retention = time.monotonic() + 3600
        subprocess.Popen([sys.executable, str(self.root/'chat-retention.py')], cwd=self.root, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return True

    def _dsh_proxy_procs(self):
        found = []
        for proc in psutil.process_iter(['name', 'cmdline']):
            try:
                name = proc.info.get('name') or ''
                cmdline = ' '.join(proc.info.get('cmdline') or [])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if 'node' in name.lower() and 'dsh-phone-proxy.mjs' in cmdline:
                found.append(proc)
        return found

    def _dsh_runner_procs(self):
        # DSH session subprocesses (tool runners, plugin workers) belong to the web
        # server and die with it. Matched by cmdline, never by tree position: after
        # 2026-12-17 a blind recursive children() kill also terminated a Magnitude
        # engine that a chat session had launched inside the DSH tree, so STOP DSH
        # took the model down with it. Only DSH-identified processes are killed.
        found = []
        for proc in psutil.process_iter(['name', 'cmdline']):
            try:
                name = (proc.info.get('name') or '').lower()
                cmdline = ' '.join(proc.info.get('cmdline') or []).lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if 'node' in name and 'dsh' in cmdline and ('runner.js' in cmdline or 'worker.js' in cmdline):
                found.append(proc)
        return found

    def stop_dsh(self):
        with self.chat_lock:
            # Stop the phone proxy first: its self-heal would relaunch the backend
            # mid-teardown if a phone request arrives while we are stopping.
            for proc in self._dsh_proxy_procs():
                try:
                    proc.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            candidates = []
            for conn in psutil.net_connections(kind='tcp'):
                if conn.status == psutil.CONN_LISTEN and conn.laddr.port == 3081 and conn.laddr.ip in ('127.0.0.1', '0.0.0.0', '::', '::1'):
                    try:
                        candidate = psutil.Process(conn.pid)
                        args = candidate.cmdline()
                        exe = candidate.exe()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                    # Only stop a node process running the dsh web server, never an
                    # unrelated listener on 3081.
                    if Path(exe).name.lower() != 'node.exe' or not any('dsh' in str(a) and 'bin.js' in str(a) for a in args) or 'web' not in args:
                        continue
                    if all(proc.pid != candidate.pid for proc in candidates):
                        candidates.append(candidate)
            if not candidates:
                return
            # DSH removes its temporary folders only when it may end by itself (stop-node.mjs). A killed DSH
            # leaves several behind every time. Whatever is still there after that is ended below.
            for proc in candidates:
                try:
                    subprocess.run([proc.exe(), str(self.root/'stop-node.mjs'), str(proc.pid), '8'],
                                   capture_output=True, creationflags=NO_WINDOW, timeout=20)
                except (OSError, subprocess.SubprocessError, psutil.Error):
                    pass
            # Kill DSH-owned processes only: the web server and its session runners.
            # Deliberately NOT a recursive tree walk -- anything else in the
            # descendant tree (a model engine or background service launched from a
            # chat session) is left alive; a DSH stop must not touch the models.
            victims = list(candidates)
            for proc in self._dsh_runner_procs():
                if all(proc.pid != victim.pid for victim in victims):
                    victims.append(proc)
            for proc in victims:
                try:
                    proc.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            psutil.wait_procs(victims, timeout=30)
            # Same grace as stop_chat: the kernel can hold the port briefly after the process dies.
            grace = time.monotonic() + STOP_PORT_GRACE_S
            while listening(3081) and time.monotonic() < grace:
                time.sleep(1)
            if listening(3081):
                holder = next((conn for conn in psutil.net_connections(kind='tcp')
                               if conn.status == psutil.CONN_LISTEN and conn.laddr.port == 3081 and conn.pid and psutil.pid_exists(conn.pid)), None)
                note = f' (holding PID {holder.pid})' if holder else ' (no live owning process; the kernel is still releasing it, retry in a minute)'
                raise RuntimeError('Port 3081 is still in use after stopping DSH.' + note)

    def start_scheduled(self, model, owner):
        if self.router(): raise RuntimeError('Model service started elsewhere; retry from the queue.')
        child = self.launch('serve-swap.ps1', '-Preload', PRELOAD_KEY[model], '-RegisterOwner', '-SchedulerOwner', owner)
        deadline = time.monotonic() + START_HEALTH_DEADLINE_S
        while True:
            if child.poll() is not None: raise RuntimeError('Scheduled model launcher exited. See phone-launch logs.')
            if listening(8000):
                self.router()
                if self.gate().get('scheduler_owner') != owner:
                    raise RuntimeError('A different model service started concurrently. It was left untouched.')
                try:
                    request(8000, '/upstream/' + MODELS[model] + '/health', timeout=None)
                    return
                except Exception:
                    pass  # Backend still loading (see Runtime.start).
            if time.monotonic() >= deadline:
                raise RuntimeError('Scheduled model still not healthy after %d minutes; the load likely failed. Check the swap logs.' % (START_HEALTH_DEADLINE_S // 60))
            time.sleep(3)

    def stop_scheduled(self, owner, serial):
        key = (self.root/'state'/'handoff-key.txt').read_text().strip()
        result = schedule_module.rpc(8000, '/handoff/scheduled-stop',
            {'owner':owner,'request_serial':serial}, {'X-Handoff-Key':key})
        if result.get('stopped'):
            deadline=time.monotonic()+30
            while listening(8000) or listening(8001):
                if time.monotonic()>deadline: raise RuntimeError('Model shutdown is still in progress.')
                time.sleep(.5)
        return result.get('stopped',False)

    def shutdown(self):
        # Forced, priority shutdown: /f closes apps (models, chats, schedules) without
        # asking and /t 0 acts immediately. No Fast Startup (/hybrid) and no idle or
        # active-work gate — the action must never be refused.
        result=subprocess.run([os.path.join(os.environ.get('SystemRoot',r'C:\Windows'),'System32','shutdown.exe'),'/s','/t','0','/f'],capture_output=True,creationflags=NO_WINDOW)
        if result.returncode:raise RuntimeError('Windows refused shutdown: '+result.stderr.decode(errors='replace').strip())

    def reboot(self):
        # Request Windows Automatic Restart Sign-On, which signs in then locks when enabled.
        # /f force-closes unresponsive applications so the restart never waits on a hung
        # chat, worker, or model process. No credential or registry changes are needed.
        result = subprocess.run([os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'shutdown.exe'),
                                 '/g', '/t', '0', '/f'], capture_output=True, creationflags=NO_WINDOW)
        if result.returncode:
            raise RuntimeError('Windows refused the restart: ' + result.stderr.decode(errors='replace').strip())

    def snapshot(self):
        result = {'router': listening(8000), 'chat': listening(4096), 'chat_controls': True, 'shutdown_controls': True, 'dsh': listening(3081), 'running': [], 'gate': None}
        result['opencode_activity'] = None
        if result['chat']:
            try:
                activity = request(4096, '/session/status', timeout=1)
                result['opencode_activity'] = {key:value.get('type') for key,value in activity.items() if isinstance(value,dict)}
            except (OSError, ValueError, RuntimeError):
                pass
        if result['router']:
            try:
                result['running'] = [{key:r.get(key) for key in ('model','state')} for r in request(8000, '/running').get('running', [])]
                result['gate'] = self.gate()
            except Exception:
                result['service_warning'] = 'Model service is starting or not responding.'
        memory = psutil.virtual_memory()
        result['ram'] = {'used_gb': round(memory.used / 2**30, 1), 'total_gb': round(memory.total / 2**30, 1)}
        result['cpu_percent'] = psutil.cpu_percent()
        try:
            output = subprocess.check_output(['nvidia-smi', '--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw', '--format=csv,noheader,nounits'],
                                             creationflags=NO_WINDOW, timeout=4, stderr=subprocess.DEVNULL, text=True)
            fields = output.splitlines()[0].split(',')
            used, total = [float(n.strip()) / 1024 for n in fields[:2]]
            result['vram'] = {'used_gb': round(used, 1), 'total_gb': round(total, 1)}
            result['gpu'] = dict(zip(('utilization','temperature','watts'), (float(n.strip()) if n.strip().replace('.','',1).isdigit() else None for n in fields[2:])))
        except (OSError, ValueError, subprocess.SubprocessError):
            result['vram'] = None
        return result


class Controller:
    def __init__(self, runtime, state_path):
        self.runtime, self.state_path = runtime, Path(state_path)
        self.lock = threading.RLock()
        self.jobs = {}
        self.current = None
        self.snapshot = {}
        self.metrics = None
        self.schedules = None
        self.laptop = None
        self.boot_id = str(uuid.uuid4())
        self.csrf = secrets.token_urlsafe(32)
        # Two workers: power actions run in parallel with any in-flight job (priority).
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        if self.state_path.exists():
            self.jobs = json.loads(self.state_path.read_text(encoding='utf-8'))
            for job in self.jobs.values():
                if job['state'] == 'running':
                    job.update(state='interrupted', message='Control page restarted; check live status before retrying.')
            self.save()

    def save(self):
        self.state_path.parent.mkdir(exist_ok=True, parents=True)
        temp = self.state_path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.jobs, indent=2), encoding='utf-8')
        temp.replace(self.state_path)

    def submit(self, body):
        # Default model is 'muse' (DSH agent default); qwen3.8-flash-next retired 2026-12-23.
        action, model, key = body.get('action'), body.get('model', 'muse'), body.get('request_id')
        if action not in ('start', 'stop', 'chat', 'chat_start', 'chat_stop', 'dsh_start', 'dsh_stop', 'reboot', 'shutdown') or model not in MODELS:
            raise Problem(400, 'Unknown action or model.')
        try:
            uuid.UUID(key)
        except (ValueError, TypeError, AttributeError):
            raise Problem(400, 'A valid request ID is required.')
        if action == 'reboot' and body.get('confirmation') != 'RESTART DESKTOP':
            raise Problem(400, 'Desktop restart must be confirmed.')
        if action == 'shutdown' and body.get('confirmation') != 'SHUT DOWN DESKTOP':
            raise Problem(400, 'Desktop shutdown must be confirmed.')
        if action == 'stop' and body.get('confirmation') != 'STOP MODELS':
            raise Problem(400, 'Stopping the model service must be confirmed.')
        if action == 'chat_stop' and body.get('confirmation') != 'STOP OPENCODE':
            raise Problem(400, 'Stopping OpenCode must be confirmed.')
        if action == 'dsh_stop' and body.get('confirmation') != 'STOP DSH':
            raise Problem(400, 'Stopping DSH must be confirmed.')
        with self.lock:
            if key in self.jobs:
                previous = self.jobs[key]
                if (previous['action'], previous['model']) != (action, model):
                    raise Problem(409, 'This request ID was already used for a different action.')
                return dict(previous)
            # Priority actions are never rejected by an in-flight job.
            # Delegate-relay exception (2026-12-06): a scheduled run holds the
            # 'schedule:' sentinel for its whole life, so the delegate_35b relay's
            # STOP+START deadlocked against it — the run cannot end until the tool
            # returns, and the tool cannot proceed until a START the sentinel
            # refuses. A START
            # carrying relay:true is part of the run itself, so it passes while the
            # sentinel — and only the sentinel — is set; every other action keeps
            # the guard. The card is localhost + CSRF-gated, so the marker breaks
            # the deadlock, it is not a security boundary.
            relay_restart = (action == 'start' and body.get('relay') is True
                             and isinstance(self.current, str) and self.current.startswith('schedule:'))
            if self.current and action not in PRIORITY and not relay_restart:
                # 2026-12-17: name the blocker -- a hung non-priority job used to
                # present as a bare "Another action is still running." with no way
                # to see what (if anything) was actually in flight.
                blocker = self.jobs.get(self.current) or {}
                waited = max(0, int(time.time() - blocker.get('started', time.time())))
                raise Problem(409, 'Another action is still running (%s %s, %d s in). Wait for it, or use a priority action such as Stop.' % (blocker.get('action', '?'), blocker.get('model', '?'), waited))
            job = {'id': key, 'action': action, 'model': model, 'state': 'running', 'started': time.time(), 'message': 'Working…'}
            if body.get('quiet') is True:
                # A script or an agent restarts something by itself: the phone hears only if it fails.
                job['quiet'] = True
            self.jobs[key] = job
            if self.current is None and action not in PRIORITY:
                self.current = key
            self.jobs = dict(list(self.jobs.items())[-100:])
            self.save()
            self.pool.submit(self.perform, key)
            return dict(job)

    def perform(self, key):
        job = self.jobs[key]
        marker = None
        try:
            action = job['action']
            if action == 'start': self.runtime.start(job['model'])
            elif action == 'stop': self.runtime.stop()
            elif action in ('chat', 'chat_start'): self.runtime.chat()
            elif action == 'chat_stop': self.runtime.stop_chat()
            elif action == 'dsh_start': marker = self.runtime.start_dsh()
            elif action == 'dsh_stop': self.runtime.stop_dsh()
            elif action == 'reboot':
                # Save before Windows can terminate this process; never replay on restart.
                with self.lock:
                    job.update(state='sent', message='Restart sent to Windows. Waiting for desktop…')
                    self.save()
                self.runtime.reboot()
            elif action == 'shutdown':
                with self.lock:
                    job.update(state='sent',message='Forced shutdown sent to Windows.')
                    self.save()
                self.runtime.shutdown()
            with self.lock:
                message = {'start': 'Model ready.', 'stop': 'Models stopped.', 'chat': 'Chat ready.', 'chat_start': 'OpenCode ready.', 'chat_stop': 'OpenCode stopped.', 'dsh_start': 'DSH ready.', 'dsh_stop': 'DSH stopped.', 'reboot': 'Restart sent to Windows.', 'shutdown': 'Forced shutdown sent to Windows.'}[action]
                if marker:
                    # No-op (e.g. DSH start while DSH was already up): record it
                    # so the notification poller skips the redundant success push.
                    job.update(state='done', message='DSH was already running. No action was taken.', no_op=True, finished=time.time())
                else:
                    job.update(state='done', message=message, finished=time.time(), **({'no_op': True} if job.get('quiet') else {}))
        except Exception as exc:
            with self.lock:
                job.update(state='error', message=str(exc), finished=time.time())
        finally:
            with self.lock:
                # Only release the lock this job owns; a concurrent power job must not be cleared.
                if self.current == key:
                    self.current = None
                self.save()

    def status(self, looking=False):
        # Do not serve a cached "running" for OpenCode after a stop: the monitor
        # samples every five seconds, which is long enough for a dead link to be
        # opened from the phone.
        chat = listening(4096)
        route = self.runtime.serve_route() if chat else False
        with self.lock:
            self.snapshot.update(chat=chat, chat_route=route)
            if not chat:
                self.snapshot['opencode_activity'] = None
            return {**self.snapshot, 'boot_id': self.boot_id, 'csrf': self.csrf, 'job': dict(next(reversed(self.jobs.values()))) if self.jobs else None,
                    'schedule_active': self.current if self.current and self.current.startswith('schedule:') else None,
                    'metrics': self.metrics.snapshot() if self.metrics else None,
                    'laptop': self.laptop.status(looking) if self.laptop else None}

    def monitor(self):
        while True:
            try:
                self.runtime.ensure_lock()
            except Exception:
                pass
            try:
                self.runtime.retire_old_chats()
            except Exception:
                pass
            try:
                value = self.runtime.snapshot()
                value['sampled_at'] = time.time()
                with self.lock: self.snapshot = value
            except Exception:
                pass
            time.sleep(5)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()
    def __init__(self, address, controller, hosts, root=ROOT, artifacts=None):
        self.controller, self.hosts, self.root = controller, set(hosts), Path(root)
        self.artifacts = artifacts or artifact_module.Artifacts()
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def send(self, status, data, content_type='application/json'):
        if not isinstance(data, bytes): data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try: self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError): pass

    def host_ok(self):
        return self.headers.get('Host', '').lower() in self.server.hosts

    def do_GET(self):
        if not self.host_ok(): return self.send(403, {'error': 'Unknown host.'})
        path = urlsplit(self.path).path
        if path.startswith('/api/artifacts/'):
            return self.artifact_get(path)
        if path in ('/api/workers','/api/workers/conversation'):
            params=parse_qs(urlsplit(self.path).query)
            try:
                workers=self.server.controller.workers
                return self.send(200,workers.listing(params.get('parent',[None])[0]) if path=='/api/workers' else workers.conversation(params.get('id',[''])[0],params.get('limit',['100'])[0],params.get('before',[None])[0]))
            except (ValueError,TypeError,KeyError) as exc:return self.send(400,{'error':str(exc)})
            except (OSError,RuntimeError) as exc:return self.send(503,{'error':'Worker view unavailable: '+str(exc)})
        if path == '/api/status':
            # laptop=1: the page is open and visible, so the laptop is worth reading. Health checks and
            # the notifier ask without it, and leave the laptop alone.
            return self.send(200, self.server.controller.status(looking='laptop=1' in urlsplit(self.path).query))
        if path == '/api/power-schedules':
            try:return self.send(200,{**power_module.pi_request(),'csrf':self.server.controller.csrf})
            except (OSError,RuntimeError,ValueError):return self.send(503,{'error':'Cannot reach the Pi power scheduler. Check its connection.'})
        if path == '/power-schedules.js':return self.send(200,(self.server.root/'phone-power-schedules.js').read_bytes(),'text/javascript; charset=utf-8')
        if path == '/api/schedules':
            return self.send(200, self.server.controller.schedules.snapshot())
        if path == '/settings.js':
            return self.send(200, ('const SETTINGS=' + json.dumps(for_page()) + ';').encode(), 'text/javascript; charset=utf-8')
        if path == '/api/schedules/conversation':
            params=parse_qs(urlsplit(self.path).query)
            try:return self.send(200,self.server.controller.schedules.conversation(params.get('id',[''])[0],params.get('limit',['100'])[0],params.get('before',[None])[0]))
            except (ValueError,TypeError,KeyError) as exc:return self.send(400,{'error':str(exc)})
            except (OSError,RuntimeError) as exc:return self.send(503,{'error':'Conversation unavailable: '+str(exc)})
        if path == '/schedules.js':
            return self.send(200, (self.server.root/'phone-schedules.js').read_bytes(), 'text/javascript; charset=utf-8')
        if path == '/notification-links.js':
            return self.send(200, (self.server.root/'phone-notification-links.js').read_bytes(), 'text/javascript; charset=utf-8')
        if path.startswith('/api/jobs/'):
            with self.server.controller.lock:
                ident, laptop = path.removeprefix('/api/jobs/'), self.server.controller.laptop
                job = self.server.controller.jobs.get(ident) or (laptop.jobs.get(ident) if laptop else None)
                return self.send(200 if job else 404, dict(job) if job else {'error': 'Action not received.'})
        if path.startswith('/vendor/pdfjs/'):
            relative = path.removeprefix('/vendor/pdfjs/')
            base = (self.server.root / 'vendor' / 'pdfjs').resolve()
            target = (base / relative).resolve()
            if not target.is_relative_to(base) or not target.is_file() or target.suffix not in ('.mjs', '.bcmap', '.pfb', '.ttf'):
                return self.send(404, {'error': 'Not found.'})
            return self.send(200, target.read_bytes(), 'text/javascript' if target.suffix == '.mjs' else 'application/octet-stream')
        files = {'/workers.js': ('phone-workers.js', 'text/javascript; charset=utf-8'), '/artifact-pdf.js': ('phone-artifact-pdf.js', 'text/javascript; charset=utf-8'), '/': ('phone-control.html', 'text/html; charset=utf-8'), '/app.js': ('phone-control.js', 'text/javascript; charset=utf-8'), '/metrics.js': ('phone-metrics.js', 'text/javascript; charset=utf-8'), '/artifacts.js': ('phone-artifacts.js', 'text/javascript; charset=utf-8'), '/app.css': ('phone-control.css', 'text/css; charset=utf-8'), '/icon.svg': ('phone-control.svg', 'image/svg+xml'), '/icon-laptop.svg': ('phone-control-laptop.svg', 'image/svg+xml'), '/icon-touch.png': ('phone-control-touch.png', 'image/png')}
        if path not in files: return self.send(404, {'error': 'Not found.'})
        name, mime = files[path]
        self.send(200, (self.server.root / name).read_bytes(), mime)

    def do_POST(self):
        if not self.host_ok(): return self.send(403, {'error': 'Unknown host.'})
        origin = urlsplit(self.headers.get('Origin', ''))
        if origin.scheme != 'http' or origin.netloc.lower() != self.headers.get('Host', '').lower():
            return self.send(403, {'error': 'Use this control page to send actions.'})
        if not secrets.compare_digest(self.headers.get('X-Control-Token', ''), self.server.controller.csrf):
            return self.send(403, {'error': 'Refresh the page before trying again.'})
        if self.path not in ('/api/action','/api/artifacts/select','/api/schedules','/api/workers','/api/power-schedules','/api/power-shutdown','/api/laptop-action'): return self.send(404, {'error': 'Not found.'})
        try:
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                raise Problem(415, 'JSON required.')
            size = int(self.headers.get('Content-Length', '-1'))
            if size < 0 or size > (1024*1024 if self.path in ('/api/schedules','/api/workers') else 4096): raise Problem(413, 'Request too large.')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict): raise Problem(400, 'Expected an object.')
            if self.path == '/api/power-schedules':
                try:return self.send(200,power_module.pi_request(body))
                except ValueError as exc:return self.send(400,{'error':str(exc)})
                except (OSError,RuntimeError):return self.send(503,{'error':'Cannot reach the Pi power scheduler.'})
            if self.path == '/api/power-shutdown':
                return self.send(200,self.server.controller.power_shutdown.run(body))
            if self.path == '/api/laptop-action':
                try:return self.send(202,self.server.controller.laptop.submit(body))
                except laptop_module.Problem as exc:return self.send(exc.status,{'error':exc.message})
            if self.path == '/api/workers':
                try:return self.send(200,self.server.controller.workers.action(body))
                except (ValueError,TypeError,KeyError) as exc:return self.send(400,{'error':str(exc)})
                except (OSError,RuntimeError) as exc:return self.send(503,{'error':str(exc)})
            if self.path == '/api/schedules':
                try: return self.send(200,self.server.controller.schedules.mutate(body))
                except (ValueError,TypeError,KeyError) as exc: return self.send(400,{'error':str(exc)})
                except (OSError,RuntimeError) as exc: return self.send(503,{'error':str(exc)})
            if self.path == '/api/artifacts/select':
                return self.send(200, self.server.artifacts.select(body))
            self.send(202, self.server.controller.submit(body))
        except Problem as exc: self.send(exc.status, {'error': exc.message})
        except artifact_module.ArtifactError as exc: self.send(exc.status, {'error':exc.message})
        except (FileNotFoundError,NotADirectoryError): self.send(404, {'error':'File or folder not found.'})
        except PermissionError: self.send(403, {'error':'Windows denied access to this file or folder.'})
        except OSError: self.send(400, {'error':'This file or folder could not be opened.'})
        except (ValueError, TypeError): self.send(400, {'error': 'Invalid request.'})

    def artifact_get(self, path, head=False):
        params=parse_qs(urlsplit(self.path).query)
        def arg(key,default=''):return params.get(key,[default])[0]
        try:
            if path=='/api/artifacts/list' and not head:
                return self.send(200,self.server.artifacts.listing(arg('root','downloads'),arg('path'),arg('q'),arg('offset','0')))
            if path=='/api/artifacts/preview' and not head:
                return self.send(200,self.server.artifacts.preview(arg('id')))
            if path=='/api/artifacts/file':return self.artifact_file(arg('id'),arg('download')=='1',head)
            return self.send(404,{'error':'Not found.'})
        except artifact_module.ArtifactError as exc:self.send(exc.status,{'error':exc.message})
        except (FileNotFoundError,NotADirectoryError):self.send(404,{'error':'File or folder not found. Refresh the folder and select it again.'})
        except PermissionError:self.send(403,{'error':'Windows denied access to this file or folder.'})
        except OSError:self.send(400,{'error':'This file or folder could not be opened.'})
        except (ValueError,TypeError):self.send(400,{'error':'Invalid file request.'})

    def do_HEAD(self):
        if not self.host_ok():return self.send(403,{'error':'Unknown host.'})
        return self.artifact_get(urlsplit(self.path).path,head=True)

    def artifact_file(self, token, download, head=False):
        stream,path,info=self.server.artifacts.open(token)
        with stream:
            try:start,end,partial=artifact_module.byte_range(self.headers.get('Range'),info.st_size)
            except artifact_module.ArtifactError:
                self.send_response(416);self.send_header('Content-Range',f'bytes */{info.st_size}');self.send_header('Content-Length','0');self.end_headers();return
            mime=artifact_module.content_type(path)
            html=path.suffix.lower() in ('.html','.htm') and not download
            disposition='attachment' if download or mime=='application/octet-stream' else 'inline'
            self.send_response(206 if partial else 200)
            self.send_header('Content-Type','application/octet-stream' if download else mime)
            self.send_header('Content-Length',str(max(0,end-start+1)))
            self.send_header('Content-Disposition',disposition+"; filename*=UTF-8''"+quote(path.name,safe=''))
            self.send_header('Accept-Ranges','bytes')
            if partial:self.send_header('Content-Range',f'bytes {start}-{end}/{info.st_size}')
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('X-Frame-Options','SAMEORIGIN')
            self.send_header('Content-Security-Policy',
                "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'" if html else
                "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            if head:return
            stream.seek(start);remaining=max(0,end-start+1)
            try:
                while remaining:
                    chunk=stream.read(min(256*1024,remaining))
                    if not chunk:break
                    self.wfile.write(chunk);remaining-=len(chunk)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=4098)
    args = parser.parse_args()
    port = args.port
    names = SETTINGS['desktop']
    hosts = [f'{host}:{port}'.lower() for host in ('127.0.0.1', 'localhost', names['name'], names['host'], names['address'])]
    controller = Controller(Runtime(), ROOT / 'state' / 'phone-control-jobs.json')
    spec = importlib.util.spec_from_file_location('phone_metrics', ROOT/'phone-metrics.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    controller.metrics = module.Metrics()
    controller.laptop = controller.metrics.laptop = laptop_module.Laptop(ROOT/'state'/'phone-laptop-jobs.json')
    controller.laptop.run()
    threading.Thread(target=controller.metrics.run, daemon=True).start()
    server = Server(('127.0.0.1', port), controller, hosts)
    controller.schedules = schedule_module.Schedules(ROOT/'state'/'schedules.sqlite3', schedule_module.OpenCodeRunner(controller),
                                                      single_process=True,
                                                      dsh_runner=dsh_runner_module.DshRunner(controller, dsh_rpc_module.DshRpc(),
                                                                                              schedule_module.DSH_MODELS, schedule_module.DSH_PROVIDER))
    controller.workers = worker_module.Workers(controller.schedules.runner,dsh_runner=controller.schedules.dsh_runner)
    controller.power_shutdown=power_module.Shutdown(controller,ROOT/'state'/'power-shutdown-receipts.json')
    threading.Thread(target=controller.schedules.loop, daemon=True).start()
    threading.Thread(target=controller.monitor, daemon=True).start()
    server.serve_forever()


if __name__ == '__main__': main()
