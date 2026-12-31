#!/usr/bin/env python3
"""Makes DeepSeek Harness and OpenCode on the laptop the same as on this desktop: programs, pages, plugins, presets,
permissions, instructions and voice input.

    python sync-laptop.py            say what differs, change nothing
    python sync-laptop.py apply      copy it, then start again what was running there

Run it after changing either of them here. What belongs to one machine stays out: chats, sign-ins, AGENTS.md, the
models (the laptop's are in phone-dsh.patch.yml, phone-opencode.json and its own opencode.json), the laptop's own
OpenCode commands, and whatever controls this desktop's engine or its end of the chat (LEFT_OUT).
The laptop's own end of the chat runs in the same DSH. agent-channel\\deploy_bridge.py puts it there.
"""
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from phone_settings import SETTINGS, sign_in

HOME = Path.home()                                      # the same path on both machines
THERE = SETTINGS['laptop']
LAPTOP = f"{THERE['user']}@{THERE['address']}"
SSH = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=15', '-i', str(Path(THERE['ssh_key']).expanduser())]

PROGRAM = 'AppData/Roaming/npm/node_modules/@deepseek-ai/dsh'
PAGE = PROGRAM + '/node_modules/@deepseek-ai/dsh-web-frontend/dist'
PROFILE = '.dsh/profiles/web'
OPENCODE = 'AppData/Roaming/npm/node_modules/opencode-ai'
SETTINGS = '.config/opencode'
# Folders that must match completely.
WHOLE = [PROGRAM, '.dsh/speech-to-text', OPENCODE, f'{SETTINGS}/node_modules',
         'llm-control/research/node_modules', 'llm-control/browser-tools/lib', 'llm-control/browser-tools/node_modules']
SINGLE = [
    *(f'llm-control/research/{name}' for name in ('core.mjs', 'browser-worker.mjs', 'guidance.txt', 'settings.json', 'package.json', 'package-lock.json')),
    *(f'llm-control/browser-tools/{name}' for name in ('engine-host.mjs', 'package.json', 'package-lock.json')), 'llm-control/browser-policy.json',
    *(f'{SETTINGS}/{name}' for name in ('package.json', 'package-lock.json', 'command/compact.md', 'post-task-cleanup.md', 'terminal-execution-rules.md', 'visual-qa.md',
                                        'plugins/browser-tools.js', 'plugins/open-code-review.ts', 'plugins/removal-approvals.js', 'plugins/research-tools.js', 'plugins/restart-service.js')),
    'llm-control/plugins/compact-command.mjs',
]
SKILLS = SETTINGS['dsh']['laptop_skills']                 # the others are about this desktop
LEFT_OUT = {
    'agent-default-model', 'subagent-model-selection-settings',                  # this desktop's models
    'teammate-ceiling', 'parent-model', 'image-pricing', 'delegate-muse',        # its engine
    'conversation-bridge',                                                       # its end of the shared chat
    'subagent-cache-budget.md', 'qwen27b-compaction-reasoning-filter.mjs',       # OpenCode: its engine, its models
}
# The laptop's end of the shared chat, installed by agent-channel\deploy_bridge.py.
CHAT = '@deepseek-ai/dsh-conversation-bridge'
# Packages of our own come from the harness's source here. The laptop has no source and keeps them in the home folder.
OWN = (f'{HOME.as_posix()}/deepseek-harness/tmp/', THERE['home'].replace('\\', '/') + '/')
# The same browser tools, with a browser that also starts while nobody is signed in to the laptop.
BROWSER = 'file:///C:/agent-tools/plugin/browser.mjs'


class Js(str):
    """A !!js expression in a DSH profile."""


class Loader(yaml.SafeLoader):
    pass


class Dumper(yaml.SafeDumper):
    pass


Loader.add_constructor('tag:yaml.org,2002:js', lambda loader, node: Js(node.value))
Dumper.add_representer(Js, lambda dumper, data: dumper.represent_scalar('tag:yaml.org,2002:js', str(data)))


def without(entries):
    """A profile's entries, minus those that belong to this desktop."""
    kept = []
    for entry in entries:
        if entry.get('id') in LEFT_OUT:
            continue
        entry = dict(entry)
        for part in ('insert', 'config'):
            if isinstance(entry.get(part), list):
                entry[part] = without(entry[part])
        if isinstance(entry.get('config'), dict):
            entry['config'] = dict(entry['config'])
            entry['config'].pop('modelPolicies', None)  # name this desktop's models
            if isinstance(entry['config'].get('plugins'), list):
                entry['config']['plugins'] = without(entry['config']['plugins'])
        if entry.get('id') == 'browser-tools':
            entry['name'] = BROWSER
            entry['config'] = {**entry.get('config', {}), 'label': 'laptop'}
        if entry.get('insert') != []:
            kept.append(entry)
    return kept


def wanted():
    """Everything the laptop should have: path below the home folder -> file on this desktop, or its contents."""
    files = {}
    for folder in WHOLE:
        files.update({path.relative_to(HOME).as_posix(): path for path in (HOME / folder).rglob('*') if path.is_file()})
    files.update({name: HOME / name for name in SINGLE})
    for home in ('.dsh/skills', f'{SETTINGS}/skills'):
        for skill in SKILLS:
            files.update({path.relative_to(HOME).as_posix(): path for path in (HOME / home / skill).rglob('*') if path.is_file()})
    files[f'{SETTINGS}/opencode.json'] = opencode_settings()

    # The page keeps its own name and picture, so that a phone's home screen can tell the two apart.
    page = (HOME / PAGE / 'index.html').read_text(encoding='utf-8')
    start, end = page.index('<title>'), page.index('</title>')
    files[f'{PAGE}/index.html'] = (page[:start] + '<title>Laptop DSH' + page[end:]).replace(
        '</head>', '<meta name="apple-mobile-web-app-title" content="Laptop DSH" /></head>', 1).encode()
    if (HERE / 'dsh-home-icon.png').exists():
        files[f'{PAGE}/apple-touch-icon.png'] = HERE / 'dsh-home-icon.png'

    entries = without(yaml.load((HOME / PROFILE / 'cordis.patch.yml').read_text(encoding='utf-8'), Loader))
    files[f'{PROFILE}/cordis.patch.yml'] = (
        "# Made by sync-laptop.py on the desktop from the desktop's own profile, which explains each entry.\n"
        '# Change it there and run the script again.\n'
        + yaml.dump(entries, Dumper=Dumper, sort_keys=False, allow_unicode=True, width=1000)).encode()
    profile = json.loads((HOME / PROFILE / 'package.json').read_text(encoding='utf-8'))
    chat = {CHAT: 'file:' + THERE['home'].replace('\\', '/') + '/bridge-install'} if CHAT in profile['dependencies'] else {}
    loaded = {item['name'] for entry in entries for item in entry.get('insert', [])} - {CHAT}
    profile['dependencies'] = {**{name: at.replace(*OWN) for name, at in profile['dependencies'].items() if name in loaded}, **chat}
    files[f'{PROFILE}/package.json'] = (json.dumps(profile, indent=2) + '\n').encode()
    return files


def opencode_settings():
    """OpenCode's settings without the models. The laptop puts its own next to them (MOVE)."""
    lines = (HOME / SETTINGS / 'opencode.json').read_text(encoding='utf-8').splitlines()
    settings = json.loads('\n'.join(line for line in lines if not line.lstrip().startswith('//')))
    for name in ('provider', 'model'):
        settings.pop(name, None)
    for name in ('instructions', 'plugin'):
        settings[name] = [item for item in settings.get(name, []) if item.rsplit('/', 1)[-1] not in LEFT_OUT]
    return json.dumps(settings, separators=(',', ':'), ensure_ascii=False).encode()


def plugins(entries):
    """The user's own plugins that a profile loads. They live inside the program."""
    return {item['name'] for entry in entries for item in entry.get('insert', []) if item['name'].startswith(SETTINGS['dsh']['plugin_scope'])}


def fingerprint(source):
    return hashlib.md5(source if isinstance(source, bytes) else source.read_bytes()).hexdigest()


LIST = r"""
const fs = require('fs'), path = require('path'), { createHash } = require('crypto');
const home = require('os').homedir(), out = {};
const add = file => { try { out[path.relative(home, file).replaceAll('\\', '/')] = createHash('md5').update(fs.readFileSync(file)).digest('hex'); } catch { } };
const walk = folder => { let items = []; try { items = fs.readdirSync(folder, { withFileTypes: true }); } catch { }
  for (const item of items) { const at = path.join(folder, item.name); if (item.isDirectory()) walk(at); else add(at); } };
input.whole.forEach(folder => walk(path.join(home, folder))); input.files.forEach(file => add(path.join(home, file)));
// OpenCode's settings are compared without the models, which are the laptop's own.
try { const { provider, model, ...shared } = JSON.parse(fs.readFileSync(path.join(home, input.settings), 'utf8'));
  out[input.settings] = createHash('md5').update(JSON.stringify(shared)).digest('hex'); } catch { }
process.stdout.write(JSON.stringify(out));
"""

INSTALL = r"""
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
$home_ = $env:USERPROFILE; $new = "$home_\llm-control\dsh-update"; $reason = $null
function Test-Port([int]$port) { [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) }
$page = Test-Port 3092; $code = Test-Port 4096; $chat = Test-Path "$home_\llm-control\started-by-chat"
foreach ($port in 8080, 8081) {
    try { if ((Invoke-RestMethod "http://127.0.0.1:$port/slots" -TimeoutSec 3).is_processing -contains $true) { $reason = 'The laptop is working on something.' } } catch { }
}
if (-not $reason) {
    if ($page) { & "$home_\llm-control\phone-services.ps1" stop dsh | Out-Null }
    if ($code) { & "$home_\llm-control\phone-services.ps1" stop opencode | Out-Null }
    try {
        if (Get-CimInstance Win32_Process -Filter "Name='node.exe' or Name='opencode.exe'" | Where-Object { $_.Name -eq 'opencode.exe' -or $_.CommandLine -match '@deepseek-ai\\dsh\\' }) { $reason = 'DSH or OpenCode is open on the laptop.' }
        else {
            node "$new\move.js"
            if ($LASTEXITCODE) { throw 'some files could not be put in place' }
            foreach ($name in Get-Content "$new\plugins.txt") {
                $link = "$home_\.dsh\profiles\web\node_modules\$name"
                if (Test-Path $link) { continue }
                New-Item -ItemType Directory -Force (Split-Path $link) | Out-Null
                New-Item -ItemType Junction -Path $link -Target "$env:APPDATA\npm\node_modules\@deepseek-ai\dsh\node_modules\$name" | Out-Null
            }
        }
    } catch { $failed = "$_" }
    if ($page) { & "$home_\llm-control\phone-services.ps1" start dsh -ForChat:$chat | Out-Null }
    if ($code) { & "$home_\llm-control\phone-services.ps1" start opencode | Out-Null }
}
Remove-Item $new -Recurse -Force -ErrorAction SilentlyContinue
if ($reason) { [Console]::Error.WriteLine("$reason Try again when it is done. Nothing was changed."); exit 1 }
if ($failed) { [Console]::Error.WriteLine("$failed. Run the script again."); exit 1 }
"files in place; started again: " + (@($(if ($page) { 'DSH' }), $(if ($code) { 'OpenCode' })) -ne $null -join ', ')
"""

MOVE = r"""
const fs = require('fs'), path = require('path'); const home = require('os').homedir(), from = __dirname + '/files';
const walk = folder => fs.readdirSync(folder, { withFileTypes: true }).flatMap(item => item.isDirectory() ? walk(path.join(folder, item.name)) : [path.join(folder, item.name)]);
const settings = path.join(from, '.config/opencode/opencode.json');
if (fs.existsSync(settings)) { let own = {}; try { own = JSON.parse(fs.readFileSync(path.join(home, '.config/opencode/opencode.json'), 'utf8')); } catch { }
  const { provider, model } = own; fs.writeFileSync(settings, JSON.stringify({ ...JSON.parse(fs.readFileSync(settings, 'utf8')), model, provider }, null, 2) + '\n'); }
for (const file of fs.existsSync(from) ? walk(from) : []) { const to = path.join(home, path.relative(from, file)); fs.mkdirSync(path.dirname(to), { recursive: true }); fs.renameSync(file, to); }
for (const file of JSON.parse(fs.readFileSync(__dirname + '/remove.json', 'utf8'))) fs.rmSync(path.join(home, file), { force: true });
"""


def ssh(command, data=None):
    done = subprocess.run(['ssh', *SSH, LAPTOP, command], input=data, capture_output=True)
    if done.returncode:
        errors = [line for line in done.stderr.decode(errors='replace').splitlines() if line.strip() and not line.startswith('**')]
        raise SystemExit('The laptop: ' + ' '.join(errors[-3:] or [f'error {done.returncode}']))
    return done.stdout


def compare(files):
    request = json.dumps({'settings': f'{SETTINGS}/opencode.json', 'whole': WHOLE, 'files': [name for name in files if not name.startswith(tuple(f'{w}/' for w in WHOLE))]})
    there = json.loads(ssh('node -', f'const input = {request};{LIST}'.encode()))
    send = [name for name, source in files.items() if there.get(name) != fingerprint(source)]
    remove = [name for name in there if name not in files]
    return send, remove


def apply(files, send, remove, names):
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode='w:gz', compresslevel=4) as tar:
        def add(name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name in send:
            source = files[name]
            add('files/' + name, source if isinstance(source, bytes) else source.read_bytes())
        add('remove.json', json.dumps(remove).encode())
        add('plugins.txt', '\n'.join(sorted(names)).encode())
        add('move.js', MOVE.encode())
        add('install.ps1', INSTALL.encode())
    print(f'sending {len(packed.getvalue()) / 1048576:.0f} MB', flush=True)
    folder = THERE['home'] + r'\llm-control\dsh-update'
    ssh(f'if not exist {folder} mkdir {folder}')
    ssh(f'tar -xzf - -C {folder}', packed.getvalue())
    print(ssh(f'powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File {folder}\\install.ps1').decode(errors='replace').strip())


def chat_works():
    """The laptop's chat agent is in the middle of a task, possibly between two answers of its model."""
    try:
        with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:4100/api/state', headers=sign_in(4100)), timeout=3) as response:
            return bool(json.load(response)['presence']['laptop']['working'])
    except (OSError, ValueError, KeyError):
        return False


def main():
    files = wanted()
    names = plugins(yaml.load(files[f'{PROFILE}/cordis.patch.yml'], Loader))
    send, remove = compare(files)
    print(f'{len(files)} files belong on the laptop: {len(send)} are missing or different there, {len(remove)} are left over', flush=True)
    for name in (send + remove)[:12] if len(send) + len(remove) <= 40 else []:
        print('  ', name)
    if sys.argv[1:] != ['apply'] or not (send or remove):
        return
    if chat_works():
        raise SystemExit('The laptop is working on a chat. Try again when it is done. Nothing was changed.')
    apply(files, send, remove, names)
    send, remove = compare(files)
    print('The laptop now has the same DSH and OpenCode as this desktop.' if not (send or remove) else f'STILL DIFFERENT: {(send + remove)[:5]}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
