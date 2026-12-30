"""Every place that reads phone-settings.json gets what the file says, and nothing of one PC is left in the code."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

from under_test import APP

EXAMPLE = json.loads((APP / 'phone-settings.example.json').read_text(encoding='utf-8'))
DESKTOP, LAPTOP = EXAMPLE['desktop'], EXAMPLE['laptop']
POWERSHELL = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'


def module(file):
    spec = importlib.util.spec_from_file_location(file.replace('-', '_').removesuffix('.py'), APP / file)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def powershell(script):
    done = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class Python(unittest.TestCase):
    def test_laptop(self):
        m = module('phone-laptop.py')
        self.assertEqual((m.LAPTOP_MAC, m.LAPTOP_HOST, m.LAPTOP_LAN, m.LAPTOP_BROADCAST, m.LAPTOP_NAME, m.DESKTOP_LAN_INTERFACE),
                         (LAPTOP['mac'], LAPTOP['address'], LAPTOP['lan'], LAPTOP['broadcast'], LAPTOP['host'], DESKTOP['ethernet']))
        for command in (*m.MODEL.values(), *m.SERVICE.values(), m.POWER['sleep']):
            self.assertIn(LAPTOP['home'] + '\\llm-control\\phone-services.ps1 ', command)
        self.assertIn(LAPTOP['home'] + '\\bin\\', m.WATCH)
        with patch.object(m.Link, 'reach', return_value=LAPTOP['address']), patch.object(m.subprocess, 'Popen') as start:
            m.Link().open('whoami')
        command = start.call_args.args[0]
        self.assertEqual(command[-2:], [f"{LAPTOP['user']}@{LAPTOP['address']}", 'whoami'])
        self.assertEqual(command[command.index('-i') + 1], os.path.expanduser(LAPTOP['ssh_key']))

    def test_notifications_and_power(self):
        self.assertEqual(module('desktop-notifications.py').CLICK, f"http://{DESKTOP['name']}:4098/")
        self.assertEqual(module('phone-power.py').PI, EXAMPLE['power_scheduler'])
        self.assertEqual(module('phone-schedules.py').SETTINGS['time_zone'], EXAMPLE['time_zone'])

    def test_a_task_without_a_time_zone_uses_the_one_in_the_settings(self):
        m = module('phone-schedules.py')
        noon = {'type': 'daily', 'time': '12:00'}
        self.assertEqual(m.next_due(noon, 0), 12 * 3600)
        with patch.dict(m.SETTINGS, time_zone='Asia/Tokyo'): self.assertEqual(m.next_due(noon, 0), 3 * 3600)

    def test_a_missing_file_falls_back_to_the_example_and_says_so(self):
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, '-c', 'import phone_settings; print(phone_settings.SETTINGS["instance"])'], cwd=APP, capture_output=True, text=True,
                                  env={**os.environ, 'PHONE_SETTINGS': str(Path(folder) / 'phone-settings.json')})
        self.assertEqual(done.stdout.strip(), EXAMPLE['instance'])
        self.assertIn('is missing', done.stderr)


class OldChats(unittest.TestCase):
    def test_nothing_is_deleted_until_somebody_wants_it(self):
        self.assertEqual(EXAMPLE['keep_days'], 0, 'the example stands in while there are no settings')
        self.assertIsNone(module('chat-retention.py').keep_days())


class SharedChat(unittest.TestCase):
    """Its login is on unless a file says otherwise. Without the token we would silently hear nothing from it."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup); self.folder = Path(folder.name)
        self.m = module('phone_settings.py'); self.m.CHAT = self.folder

    def test_the_header(self):
        self.assertEqual(self.m.sign_in(4100), {}, 'no chat here')
        (self.folder / 'ui.token').write_text('made up\n', encoding='utf-8')
        self.assertEqual(self.m.sign_in(4100), {'X-UI-Token': 'made up'})
        self.assertNotIn('X-UI-Token', {**self.m.sign_in(4096), **self.m.sign_in(8000)}, 'no other service learns it')

    def test_everything_that_asks_the_chat_signs_in(self):
        for file, asks in (('desktop-notifications.py', 'urlopen(urllib.request.Request(CHAT_API'), ('laptop/sync-laptop.py', "urlopen(urllib.request.Request('http://127.0.0.1:4100/")):
            text = (APP / file).read_text(encoding='utf-8')
            self.assertGreater(text.count(asks), 0, file); self.assertEqual(text.count(asks), text.count('headers=sign_in(4100)'), file)
        m = module('phone-laptop.py')
        with patch.object(m, 'sign_in', lambda port: {'X-UI-Token': f'for {port}'}), patch.object(m.http.client, 'HTTPConnection') as connection:
            connection.return_value.getresponse.return_value = MagicMock(status=200, read=lambda: b'{"presence": {"laptop": {"working": true}}}')
            self.assertTrue(m.chat_agent_working())
        self.assertEqual(connection.return_value.request.call_args.kwargs['headers'], {'X-UI-Token': 'for 4100'})


class OpenCode(unittest.TestCase):
    """It can run commands. So it has a password unless the settings say otherwise, and everything of ours signs in."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup); self.folder = Path(folder.name)
        (self.folder / '.opencode-server-password').write_text('made up\n', encoding='utf-8')
        self.m = module('phone_settings.py'); self.m.HERE = self.folder

    def test_the_header(self):
        self.assertTrue(EXAMPLE['opencode_password'])
        self.assertEqual(self.m.sign_in(4096), {'Authorization': 'Basic b3BlbmNvZGU6bWFkZSB1cA=='})
        self.assertEqual(self.m.sign_in(8000), {}, 'no other service learns it')
        del self.m.SETTINGS['opencode_password']; self.assertTrue(self.m.sign_in(4096), 'an older settings file means yes')
        self.m.SETTINGS['opencode_password'] = False; self.assertEqual(self.m.sign_in(4096), {})

    def test_every_call_carries_it(self):
        for file, call in (('phone-control.py', lambda m: m.request(4096, '/x')), ('phone-schedules.py', lambda m: m.rpc(4096, '/x'))):
            with self.subTest(file):
                m = module(file)
                with patch.object(m, 'sign_in', self.m.sign_in), patch.object(m.http.client, 'HTTPConnection') as connection:
                    connection.return_value.getresponse.return_value = MagicMock(status=200, read=lambda: b'{}'); call(m)
                call_ = connection.return_value.request.call_args
                self.assertIn('Authorization', call_.kwargs.get('headers') or call_.args[3])
        text = (APP / 'desktop-notifications.py').read_text(encoding='utf-8')
        self.assertEqual(text.count("http://127.0.0.1:4096/"), text.count('headers=sign_in(4096)'))

    @unittest.skipUnless(POWERSHELL.exists(), 'needs Windows PowerShell')
    def test_the_launcher_sets_what_the_settings_say_and_never_starts_without_a_password_by_mistake(self):
        text = (APP / 'serve-opencode.ps1').read_text(encoding='utf-8')
        part = text[text.index('Remove-Item Env:OPENCODE_SERVER_PASSWORD'):text.index('# Wait for the model server')].replace('$PSScriptRoot', str(self.folder))
        def started(settings):
            return powershell(f"$ErrorActionPreference='Stop'; $env:OPENCODE_SERVER_PASSWORD='of the user'; $settings='{json.dumps(settings)}' | ConvertFrom-Json; {part}; \"[$env:OPENCODE_SERVER_PASSWORD]\"")
        self.assertEqual([started(s) for s in ({'opencode_password': True}, {}, {'opencode_password': False})], ['[made up]', '[made up]', '[]'])
        for wrong in ('', None):
            (self.folder / '.opencode-server-password').write_text(wrong, encoding='utf-8') if wrong is not None else (self.folder / '.opencode-server-password').unlink()
            with self.assertRaises(AssertionError): started({'opencode_password': True})

    @unittest.skipUnless(POWERSHELL.exists(), 'needs Windows PowerShell')
    def test_the_laptop_gets_the_password_or_is_told_that_there_is_none(self):
        """The real deployment, with stand-ins for SSH and for Windows' scheduled tasks."""
        (self.folder / 'laptop').mkdir()
        for name in ('deploy-laptop.ps1', 'phone-services.ps1'): (self.folder / 'laptop' / name).write_text((APP / 'laptop' / name).read_text(encoding='utf-8'), encoding='utf-8')

        def deployed(password):
            (self.folder / 'phone-settings.json').write_text(json.dumps({**EXAMPLE, 'opencode_password': password}), encoding='utf-8')
            out = powershell("function scp.exe { $global:LASTEXITCODE = 0; $args | Where-Object { $_ -like '*password' } | ForEach-Object { 'copied ' + (Split-Path -Leaf $_) }; if ($args[-1] -match '/restart/(.+)$') { Write-Host \"$(Split-Path -Leaf $args[-2]) is restart/$($Matches[1])\" } }; "
                             "function ssh.exe { $global:LASTEXITCODE = 0; if ($args[-1] -match 'EncodedCommand (\\S+)') { Write-Host ([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($Matches[1]))) } else { 'ran ' + ($args[-1] -split ' phone-services.ps1 |phone-services.ps1 ')[-1] } }; "
                             f"& '{self.folder / 'laptop/deploy-laptop.ps1'}'").splitlines()
            restarts = ["[void](New-Item -ItemType Directory -Force 'C:\\Users\\you\\llm-control\\restart')", 'restart.mjs is restart/restart.mjs', 'laptop-service.ps1 is restart/service.ps1']      # the laptop's own steps, never the desktop's
            self.assertEqual([line for line in out if line in restarts], restarts); out = [line for line in out if line not in restarts]
            tasks = powershell("function New-ScheduledTaskPrincipal { param($UserId, $LogonType, $RunLevel) $LogonType }; function New-ScheduledTaskSettingsSet { [pscustomobject]@{ IdleSettings = [pscustomobject]@{ StopOnIdleEnd = 1 } } }; "
                               "function New-ScheduledTaskAction { param($Execute, $Argument) $Argument }; function Register-ScheduledTask { param($TaskName, $Action, $Principal) Write-Host ($TaskName + ', ' + $Principal + ': ' + ($Action -split 'ps1 ')[-1]) }; "
                               f"& '{self.folder / 'laptop/phone-services.ps1'}' {out[-1].removeprefix('ran ')}").splitlines()
            return out, sorted(line for line in tasks if line.startswith('Phone'))
        self.assertEqual(deployed(True), (['copied .opencode-server-password', 'ran install'], ['PhoneDsh, S4U: host dsh', 'PhoneDshDesktop, Interactive: host dsh', 'PhoneOpenCode, S4U: host opencode']))
        self.assertEqual(deployed(False), (['ran install -NoPassword'], ['PhoneDsh, S4U: host dsh', 'PhoneDshDesktop, Interactive: host dsh', 'PhoneOpenCode, S4U: host opencode -NoPassword']))
        (self.folder / '.opencode-server-password').unlink()
        with self.assertRaises(AssertionError): deployed(True)

    @unittest.skipUnless(POWERSHELL.exists(), 'needs Windows PowerShell')
    def test_the_laptop_never_starts_it_without_a_password_by_mistake(self):
        script = self.folder / 'phone-services.ps1'; text = (APP / 'laptop/phone-services.ps1').read_text(encoding='utf-8'); script.write_text(text, encoding='utf-8')
        password = self.folder / '.opencode-server-password'
        helpers = text[text.index('function Get-Password'):text.index('function Start-Part')]
        hosting = text[text.index('Remove-Item Env:OPENCODE_SERVER_PASSWORD'):text.index("$main = Start-Part 'phone-opencode'")]

        def start(task):       # what the phone asks for
            return powershell(f"function Get-ScheduledTask {{ [pscustomobject]@{{ State = 'Ready'; Actions = @([pscustomobject]@{{ Arguments = '{task}' }}) }} }}; function Start-Sleep {{}}; "
                              "function Get-NetTCPConnection { if ($global:up) { 1 } }; function Start-ScheduledTask { $global:up = 1 }; " f"& '{script}' start opencode; exit $LASTEXITCODE")

        def host(switch):      # what the task runs
            return powershell(f"$ErrorActionPreference='Stop'; $env:OPENCODE_SERVER_PASSWORD='of the user'; $Root='{self.folder}'; $NoPassword={switch}; {helpers}; {hosting}; \"[$env:OPENCODE_SERVER_PASSWORD]\"")
        self.assertEqual((start('... host opencode'), start('... host opencode -NoPassword'), host('$false'), host('$true')), ('started', 'started', '[made up]', '[]'))
        for wrong in ('', ' \n', None):
            password.write_text(wrong, encoding='utf-8') if wrong is not None else password.unlink()
            for attempt in (lambda: start('... host opencode'), lambda: host('$false')):
                with self.assertRaisesRegex(AssertionError, 'no password on the laptop'): attempt()
            self.assertEqual((start('... host opencode -NoPassword'), host('$true')), ('started', '[]'))


class Page(unittest.TestCase):
    def test_the_page_answers_to_its_own_names_only_and_learns_only_its_links(self):
        m, started = module('phone-control.py'), {}

        class Server(m.Server):
            def __init__(self, address, controller, hosts): super().__init__(('127.0.0.1', 0), MagicMock(), hosts); started['server'] = self
            def serve_forever(self): pass
        with patch.object(m, 'Server', Server), patch.object(m, 'Controller'), patch.object(m.threading, 'Thread'), patch.object(m, 'schedule_module'), patch.object(m, 'worker_module'), \
             patch.object(m, 'power_module'), patch.object(m, 'laptop_module'), patch.object(m, 'dsh_runner_module'), patch.object(m, 'dsh_rpc_module'), patch.object(sys, 'argv', ['phone-control.py']):
            m.main()
        server = started['server']
        self.addCleanup(server.server_close)
        self.assertEqual(server.hosts, {f'{name}:4098' for name in ('127.0.0.1', 'localhost', DESKTOP['name'], DESKTOP['host'], DESKTOP['address'])})
        threading.Thread(target=m.ThreadingHTTPServer.serve_forever, args=(server,), daemon=True).start()
        self.addCleanup(server.shutdown)

        def get(path, host):
            return urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{server.server_port}{path}', headers={'Host': host}), timeout=5).read().decode()
        told = json.loads(get('/settings.js', DESKTOP['host'] + ':4098').removeprefix('const SETTINGS=').removesuffix(';'))
        self.assertEqual(told, {'desktop': 'https://' + DESKTOP['host'], 'laptop': 'https://' + LAPTOP['host'], 'timeZone': EXAMPLE['time_zone']})
        with self.assertRaises(urllib.error.HTTPError) as refused: get('/settings.js', 'evil.example:4098')
        self.assertEqual(refused.exception.code, 403)
        refused.exception.close()

    def test_the_settings_load_before_the_scripts_that_need_them(self):
        page = (APP / 'phone-control.html').read_text(encoding='utf-8')
        self.assertLess(page.index('src="/settings.js"'), page.index('src="/app.js'))


@unittest.skipUnless(POWERSHELL.exists(), 'needs Windows PowerShell')
class Launchers(unittest.TestCase):
    """Reads the launchers without running them."""
    SCRIPTS = sorted([*APP.glob('*.ps1'), *APP.glob('laptop/*.ps1')])

    def test_they_parse(self):
        for script in self.SCRIPTS:
            with self.subTest(script.name):
                self.assertEqual(powershell(f"$e=$null;[void][Management.Automation.Language.Parser]::ParseFile('{script}',[ref]$null,[ref]$e);$e.Count"), '0')

    def test_dsh_is_told_the_names_it_is_opened_under(self):
        text = (APP / 'serve-dsh-web.ps1').read_text(encoding='utf-8')
        arguments = re.search(r'-ArgumentList (.+?) `', text)[1]
        out = powershell(f"$settings = Get-Content '{APP / 'phone-settings.example.json'}' -Raw | ConvertFrom-Json; $DshBin = 'bin.js'; (@({arguments}) -join '|')")
        self.assertEqual(out, '|'.join(['"bin.js"', 'web', '--no-open', '--port', '3081', '--public-url', f"http://{DESKTOP['address']}:3081/", '--trusted-host', DESKTOP['address'],
                                        '--trusted-host', DESKTOP['name'], '--trusted-host', DESKTOP['host']]))

    def test_the_laptop_gets_its_files_under_its_own_name(self):
        text = (APP / 'laptop/deploy-laptop.ps1').read_text(encoding='utf-8')
        setup = text[text.index('$settings = '):text.index('$files = ')].replace('$PSScriptRoot\\..\\phone-settings.json', str(APP / 'phone-settings.example.json'))
        self.assertEqual(powershell(setup + "; $laptop; $there; $ssh[-1]").splitlines(),
                         [f"{LAPTOP['user']}@{LAPTOP['address']}", LAPTOP['home'] + '\\llm-control', os.path.expanduser(LAPTOP['ssh_key']).replace('/', '\\')])


class NothingLeftBehind(unittest.TestCase):
    def test_no_home_folder_in_the_code(self):
        for path in APP.rglob('*'):
            if not path.is_file() or {'vendor', '__pycache__'} & set(path.parts) or path.suffix == '.png' or path.name == 'phone-settings.json': continue
            for match in re.finditer(r'(?i)c:[\\/]+users[\\/]+(\w+)', path.read_text(encoding='utf-8-sig')):
                self.assertEqual(match[1], 'you', f'{path.name}: {match[0]}')


if __name__ == '__main__': unittest.main(verbosity=2)
