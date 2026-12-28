"""Tests for chat-retention.py, on made-up databases."""
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import zstandard
from under_test import APP

spec = importlib.util.spec_from_file_location('chat_retention', APP / 'chat-retention.py')
retention = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retention)

NOW = time.time()
OLD, NEW = NOW - 40 * 86_400, NOW - 5 * 86_400
SCHEMA = '''
CREATE TABLE session(id text PRIMARY KEY, parent_id text, title text, time_updated integer NOT NULL);
CREATE TABLE message(id text PRIMARY KEY, session_id text NOT NULL REFERENCES session(id) ON DELETE CASCADE, data text NOT NULL);
CREATE TABLE part(id text PRIMARY KEY, message_id text NOT NULL REFERENCES message(id) ON DELETE CASCADE, session_id text NOT NULL, data text NOT NULL);
CREATE TABLE event_sequence(aggregate_id text PRIMARY KEY, seq integer NOT NULL);
CREATE TABLE event(id text PRIMARY KEY, aggregate_id text NOT NULL REFERENCES event_sequence(aggregate_id) ON DELETE CASCADE, seq integer, type text, data text NOT NULL);
'''


class Retention(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='chat-retention-')
        self.addCleanup(self.folder.cleanup)
        self.home = Path(self.folder.name)
        self.root = self.home / 'llm-control'
        self.opencode = self.home / '.local/share/opencode/opencode.db'
        self.opencode.parent.mkdir(parents=True)
        (self.root / 'state').mkdir(parents=True)
        with sqlite3.connect(self.opencode) as db:
            db.executescript(SCHEMA)
            for ident, parent, changed in (('main-old', None, OLD), ('main-new', None, NEW), ('sub-old', 'main-new', OLD), ('sub-new', 'main-old', NEW),
                                           ('boss-old', 'main-new', OLD), ('helper-new', 'boss-old', NEW), ('helper-old', 'boss-old', OLD)):
                db.execute('INSERT INTO session VALUES(?,?,?,?)', (ident, parent, ident, int(changed * 1000)))
                db.execute('INSERT INTO message VALUES(?,?,?)', (f'm-{ident}', ident, '{}'))
                db.execute('INSERT INTO part VALUES(?,?,?,?)', (f'p-{ident}', f'm-{ident}', ident, '{}'))
                db.execute('INSERT INTO event_sequence VALUES(?,1)', (ident,))
            for n, (ident, when) in enumerate((('main-old', OLD), ('main-new', OLD), ('sub-old', OLD), ('main-new', NEW), ('sub-new', NEW))):
                db.execute('INSERT INTO event VALUES(?,?,?,?,?)', (f'e{n}', ident, n, 'message.part.updated.1', json.dumps({'time': int(when * 1000)})))
            db.execute('INSERT INTO event VALUES(?,?,?,?,?)', ('no-time', 'main-new', 9, 'message.removed.1', '{}'))
            # Old ones can lie far behind new ones.
            db.execute("INSERT INTO event(rowid,id,aggregate_id,seq,type,data) VALUES(900000,'far','main-new',10,'message.part.updated.1',?)", (json.dumps({'info': {'time': {'created': int(OLD * 1000)}}}),))
        db.close()
        self.runs = self.root / 'state/schedules.sqlite3'
        with sqlite3.connect(self.runs) as db:
            db.execute('CREATE TABLE runs(id TEXT PRIMARY KEY, task_id TEXT, due REAL, state TEXT, data TEXT)')
            db.executemany('INSERT INTO runs VALUES(?,?,?,?,?)', [('a1', 'a', OLD, 'succeeded', '{}'), ('a2', 'a', NEW, 'succeeded', '{}'), ('a0', 'a', OLD - 9, 'failed', '{}'),
                                                                  ('b1', 'b', OLD, 'succeeded', '{}'), ('b0', 'b', OLD - 9, 'cancelled', '{}')])
        db.close()

    def ids(self, table, database=None, key='id'):
        db = sqlite3.connect(database or self.opencode)
        try:
            return sorted(row[0] for row in db.execute(f'SELECT {key} FROM {table}'))
        finally:
            db.close()

    def run_it(self, *options, **settings):
        file = self.home / 'phone-settings.json'
        file.write_text(json.dumps({**json.loads((APP / 'phone-settings.example.json').read_text(encoding='utf-8')), 'keep_days': 30, **settings}), encoding='utf-8')
        done = subprocess.run([sys.executable, '-B', str(APP / 'chat-retention.py'), '--home', str(self.home), '--root', str(self.root), *options], capture_output=True, text=True, encoding='utf-8',
                              env={**os.environ, 'PHONE_SETTINGS': str(file)})
        return done.returncode, done.stdout + done.stderr

    KEPT = ['boss-old', 'helper-new', 'main-new', 'main-old', 'sub-new']

    def test_only_old_subagents_go_with_all_that_is_theirs(self):
        self.assertEqual(self.run_it()[0], 0)
        self.assertEqual(self.ids('session'), self.KEPT)             # boss-old has a newer helper
        self.assertEqual(self.ids('message'), [f'm-{ident}' for ident in self.KEPT])
        self.assertEqual(self.ids('part'), [f'p-{ident}' for ident in self.KEPT])
        self.assertEqual(self.ids('event_sequence', key='aggregate_id'), self.KEPT)
        self.assertEqual(self.ids('event'), ['e3', 'e4', 'no-time'])

    def test_every_task_keeps_its_latest_run(self):
        self.run_it()
        self.assertEqual(self.ids('runs', self.runs), ['a2', 'b1'])

    def test_looking_changes_nothing(self):
        before = self.opencode.read_bytes()
        code, said = self.run_it('--look')
        self.assertEqual(code, 0)
        self.assertIn("2 OpenCode subagents' chats would go", said)
        self.assertIn('3 runs of scheduled tasks would go', said)
        self.assertIn("4 entries of OpenCode's event log would go", said)
        self.assertEqual(self.opencode.read_bytes(), before)
        self.assertEqual(len(self.ids('runs', self.runs)), 5)
        self.assertFalse((self.root / 'state/chat-retention.json').exists())

    def test_once_a_day_and_not_while_a_task_runs(self):
        with sqlite3.connect(self.runs) as db:
            db.execute("INSERT INTO runs VALUES('now','a',?,'running','{}')", (NOW,))
        db.close()
        self.run_it()
        self.assertEqual(len(self.ids('session')), 7)
        with sqlite3.connect(self.runs) as db:
            db.execute("UPDATE runs SET state='succeeded' WHERE id='now'")
        db.close()
        self.run_it()
        self.assertEqual(self.ids('session'), self.KEPT)
        with sqlite3.connect(self.opencode) as db:
            db.execute('INSERT INTO session VALUES(?,?,?,?)', ('sub-late', 'main-new', '', int(OLD * 1000)))
        db.close()
        self.run_it()
        self.assertIn('sub-late', self.ids('session'))                 # it had its turn today
        self.run_it('--now')
        self.assertEqual(self.ids('session'), self.KEPT)

    def test_it_works_while_opencode_holds_its_database(self):
        holder = sqlite3.connect(self.opencode)
        holder.execute('PRAGMA journal_mode=WAL')
        reading = holder.execute('SELECT * FROM session')
        reading.fetchone()
        try:
            self.assertEqual(self.run_it()[0], 0)
            self.assertEqual(self.ids('session'), self.KEPT)
        finally:
            holder.close()

    def test_without_a_number_of_days_nothing_goes(self):
        before = self.opencode.read_bytes()
        for days in (None, 0, -5, 0.5, True, '30', [30]):
            for option in ((), ('--now',), ('--look',)):
                code, said = self.run_it(*option, keep_days=days)
                self.assertEqual((code, 'nothing is deleted' in said), (0, bool(option)), days)
        self.assertEqual(self.opencode.read_bytes(), before)
        self.assertEqual(len(self.ids('runs', self.runs)), 5)

    def test_dsh_deletes_its_old_subagents_itself(self):
        sessions = self.home / '.dsh/sessions/--work--'
        for ident, parent, when in (('main', None, OLD), ('old', 'main', OLD), ('new', 'main', NEW), ('boss', 'main', OLD), ('helper', 'boss', NEW)):
            folder = sessions / ident
            folder.mkdir(parents=True)
            head = {'type': 'session', 'id': ident, 'delegationDepth': 1 if parent else 0, **({'parentSession': parent} if parent else {})}
            file = folder / 'session.v4.jsonl.zstd'
            file.write_bytes(zstandard.ZstdCompressor().compress((json.dumps(head) + '\n' + '{"type":"x"}\n' * 5_000).encode()))
            os.utime(file, (when, when))
        asked = []
        self.assertEqual(retention.dsh_chats(self.home / '.dsh/sessions', NOW - 30 * 86_400, True, lambda ident: asked.append(ident) or True), 1)
        self.assertEqual(asked, ['old'])
        self.assertEqual(retention.dsh_chats(self.home / '.dsh/sessions', NOW - 30 * 86_400, False, None), 1)

    def test_a_broken_part_does_not_stop_the_others(self):
        with sqlite3.connect(self.opencode) as db:
            db.execute('DROP TABLE event')
        db.close()
        code, said = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn('no such table: event', said)
        self.assertEqual(self.ids('runs', self.runs), ['a2', 'b1'])
        self.assertNotIn("entries of OpenCode's event log", json.loads((self.root / 'state/chat-retention.json').read_text()))      # tried again next time


if __name__ == '__main__':
    unittest.main()
