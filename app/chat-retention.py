"""Keeps what is worth keeping, and lets the rest go after some time, if the settings say so.

Kept for good: the main chats of OpenCode and DSH, and the latest run of every scheduled task.
Gone after keep_days (phone-settings.json) without a change: the chats of subagents, the runs of scheduled tasks, and
OpenCode's internal event log. A subagent's chat stays as long as one that it started itself is newer.
Without keep_days nothing is deleted.
The token statistics have a ledger of their own (logs/token-usage-ledger.sqlite3), so they stay complete.

    python chat-retention.py           does what is due, each part once a day. Desktop Controls calls it every hour
    python chat-retention.py --look    only says what would go
    python chat-retention.py --now     does everything now

OpenCode and the scheduler may be running meanwhile: every step is short, and the chats that are in use are not old.
DSH deletes its chats itself, so its part waits until DSH runs. The file of OpenCode's database does not get smaller by
this, it reuses the space. SQLite's VACUUM shrinks it, with OpenCode stopped.
"""
import argparse
import importlib.util
import json
import os
import sqlite3
import socket
import sys
import time
from pathlib import Path

from phone_settings import SETTINGS

DAY = 86_400
ROOT = Path(__file__).resolve().parent
FINISHED = ('succeeded', 'failed', 'cancelled', 'interrupted')
# When something in OpenCode's event log happened, in milliseconds. It is written in four ways there, and some entries do
# not say it at all: those stay. So does everything whose time makes no sense.
WHEN = (
    "CASE "
    "WHEN json_type(data,'$.time')='integer' THEN CAST(json_extract(data,'$.time') AS INTEGER) "
    "WHEN json_type(data,'$.time')='object' THEN COALESCE("
    "CAST(json_extract(data,'$.time.updated') AS INTEGER), CAST(json_extract(data,'$.time.created') AS INTEGER)) "
    "WHEN json_type(data,'$.info.time')='integer' THEN CAST(json_extract(data,'$.info.time') AS INTEGER) "
    "WHEN json_type(data,'$.info.time')='object' THEN COALESCE("
    "CAST(json_extract(data,'$.info.time.updated') AS INTEGER), CAST(json_extract(data,'$.info.time.created') AS INTEGER)) "
    "ELSE NULL END"
)
OLD_EVENT = "({c} IS NOT NULL AND {c} >= 1700000000000 AND {c} < 2000000000000 AND {c} < ?)".format(c=WHEN)


def keep_days():
    """From the settings. Anything but a number of at least 1 means that nothing is deleted."""
    days = SETTINGS.get('keep_days')
    return days if isinstance(days, (int, float)) and not isinstance(days, bool) and days >= 1 else None


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def outdated(rows, cutoff):
    """The subagents' chats among (id, parent, changed) that are older than the cutoff and have nothing newer below them."""
    parents = {ident: parent for ident, parent, _changed in rows}
    needed = set()
    for ident, _parent, changed in rows:
        while changed >= cutoff and ident is not None and ident not in needed:
            needed.add(ident)
            ident = parents.get(ident)
    return [ident for ident, parent, _changed in rows if parent and ident not in needed]


def opencode_chats(database, cutoff, do):
    """Subagents' chats of OpenCode, with their messages, parts and events."""
    with connect(database, do) as db:
        old = outdated(db.execute('SELECT id, parent_id, time_updated FROM session').fetchall(), cutoff * 1000)
        for ident in old if do else ():
            with db:
                db.execute('DELETE FROM session WHERE id=?', (ident,))                  # messages, parts and the rest follow
                db.execute('DELETE FROM event_sequence WHERE aggregate_id=?', (ident,))    # and its events
        return len(old)


def opencode_events(database, cutoff, do, step=4_000):
    """OpenCode's log of every change, which it needs only to replay a chat on another device. The chats stay readable."""
    with connect(database, do) as db:
        first, last = db.execute('SELECT MIN(rowid), MAX(rowid) FROM event').fetchone()
        gone = 0
        # All of them, in short steps: they are not stored in the order of time.
        for first in range(first, last + 1, step) if first is not None else ():
            span = (int(cutoff * 1000), first, first + step - 1)
            if do:
                with db:
                    found = db.execute(f'DELETE FROM event WHERE {OLD_EVENT} AND rowid BETWEEN ? AND ?', span).rowcount
            else:
                found = db.execute(f'SELECT COUNT(*) FROM event WHERE {OLD_EVENT} AND rowid BETWEEN ? AND ?', span).fetchone()[0]
            gone += found
        return gone


def scheduled_runs(database, cutoff, do):
    with connect(database, do) as db:
        marks = ','.join('?' * len(FINISHED))
        where = f'FROM runs WHERE due<? AND state IN ({marks}) AND id NOT IN (SELECT id FROM runs AS r WHERE due=(SELECT MAX(due) FROM runs WHERE task_id=r.task_id))'
        old = db.execute(f'SELECT COUNT(*) {where}', (cutoff, *FINISHED)).fetchone()[0]
        if do and old:
            with db:
                db.execute(f'DELETE {where}', (cutoff, *FINISHED))
        return old


def dsh_chats(sessions, cutoff, do, delete):
    """Subagents' chats of DSH. It keeps them open and listed, so it has to delete them itself."""
    import zstandard
    rows = []
    for file in Path(sessions).glob('*/*/session.v4.jsonl.zstd'):
        try:
            with open(file, 'rb') as packed:
                head = json.loads(zstandard.ZstdDecompressor().stream_reader(packed).read(20_000).split(b'\n', 1)[0])
            rows.append((head['id'], head.get('parentSession') if head.get('delegationDepth') else None, file.stat().st_mtime))
        except (OSError, ValueError, KeyError, zstandard.ZstdError):
            continue
    old = outdated(rows, cutoff)
    return sum(1 for ident in old if delete(ident)) if do else len(old)


class connect:
    """A connection that is closed at the end. Without `do` it cannot write."""

    def __init__(self, path, do):
        self.db = sqlite3.connect(f'{Path(path).resolve().as_uri()}{"" if do else "?mode=ro"}', uri=True, timeout=15)
        self.db.execute('PRAGMA foreign_keys=ON')

    def __enter__(self):
        return self.db

    def __exit__(self, *_error):
        self.db.close()


def listening(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(('127.0.0.1', port)) == 0


def dsh_delete():
    rpc = load('dsh_rpc', 'phone-dsh-rpc.py').DshRpc()
    rpc.connect()

    def delete(ident):
        try:
            rpc.rpc('session/delete', {'request': {'sessionId': ident}})      # not if it is at work
            return True
        except Exception as error:                                           # one that cannot go now goes tomorrow
            return 'not-found' in str(error)
    return delete


def busy(database):
    """Whether a scheduled task runs or waits. It has the computer for itself."""
    with connect(database, False) as db:
        return db.execute(f"SELECT COUNT(*) FROM runs WHERE state NOT IN ({','.join('?' * len(FINISHED))})", FINISHED).fetchone()[0] > 0


def main():
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument('--look', action='store_true')
    options.add_argument('--now', action='store_true')
    options.add_argument('--home', type=Path, default=Path.home(), help='for tests')
    options.add_argument('--root', type=Path, default=ROOT, help='for tests')
    chosen = options.parse_args()
    days = keep_days()
    if days is None:
        if chosen.look or chosen.now:
            print('keep_days is not set in phone-settings.json, so nothing is deleted.')
        return
    now, do = time.time(), not chosen.look
    cutoff, stamp = now - days * DAY, chosen.root / 'state/chat-retention.json'
    opencode, runs, dsh = chosen.home / '.local/share/opencode/opencode.db', chosen.root / 'state/schedules.sqlite3', chosen.home / '.dsh/sessions'
    try:
        done = json.loads(stamp.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        done = {}
    parts = {
        'runs of scheduled tasks': (runs.exists(), lambda: scheduled_runs(runs, cutoff, do)),
        "OpenCode subagents' chats": (opencode.exists(), lambda: opencode_chats(opencode, cutoff, do)),
        'entries of OpenCode\'s event log': (opencode.exists(), lambda: opencode_events(opencode, cutoff, do)),
        "DSH subagents' chats": (dsh.exists() and (not do or listening(3081)), lambda: dsh_chats(dsh, cutoff, do, dsh_delete() if do else None)),
    }
    if not chosen.look and not chosen.now and runs.exists() and busy(runs):
        return
    failed = False
    for name, (there, work) in parts.items():
        if not there or (do and not chosen.now and now - done.get(name, 0) < DAY - 3_600):
            continue
        try:
            count = work()
        except Exception as error:
            failed = True
            say(chosen.root, f'{name}: {type(error).__name__}: {error}', do)
            continue
        if do:
            done[name] = now
        if count or chosen.look or chosen.now:
            say(chosen.root, f'{count} {name} {"deleted" if do else "would go"}', do)
    if do:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        fresh = stamp.with_suffix('.tmp')
        fresh.write_text(json.dumps(done, indent=2), encoding='utf-8')
        fresh.replace(stamp)
    sys.exit(1 if failed else 0)


def say(root, text, keep):
    line = f'{time.strftime("%Y-%m-%d %H:%M:%S")} {text}'
    print(line, flush=True)
    if keep:
        log = root / 'logs/chat-retention.log'
        log.parent.mkdir(parents=True, exist_ok=True)
        lines = log.read_text(encoding='utf-8').splitlines()[-400:] if log.exists() else []
        log.write_text('\n'.join([*lines, line]) + '\n', encoding='utf-8')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)      # below normal
    main()
