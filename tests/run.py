"""Runs every test of this project: python tests/run.py [part of a file name]

Each file runs on its own, with the example settings. Nothing real is started, stopped or sent.
"""
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
wanted = sys.argv[1] if len(sys.argv) > 1 else ''
files = sorted(path for path in HERE.iterdir() if path.name.startswith('test-') or path.name.endswith('.test.mjs'))
env = {**os.environ, 'PHONE_SETTINGS': str(HERE.parent / 'app' / 'phone-settings.example.json'), 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8'}
sys.stdout.reconfigure(encoding='utf-8', errors='replace')      # a failed test may show any character
failed = []
for path in files:
    if wanted not in path.name: continue
    command = [sys.executable, str(path)] if path.suffix == '.py' else ['node', '--test', str(path)] if path.suffix == '.mjs' else ['node', str(path)]
    done = subprocess.run(command, cwd=HERE.parent, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8', errors='replace', timeout=300)
    count = next((line.split()[1] for line in done.stdout.splitlines() if line.startswith('Ran ')), '')
    print(f"{'ok  ' if done.returncode == 0 else 'FAIL'}  {path.name}{f'  ({count} tests)' if count else ''}", flush=True)
    if done.returncode:
        failed.append(path.name)
        print(done.stdout[-4000:])
print(f'{len(failed)} of the files failed: {", ".join(failed)}' if failed else 'All tests passed.')
sys.exit(bool(failed))
