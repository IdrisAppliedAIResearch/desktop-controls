"""The scheduler's command line tool, against a page with made-up answers."""
import http.server
import importlib.util
import io
import json
import sys
import threading
import unittest
from unittest.mock import patch

from under_test import APP

spec = importlib.util.spec_from_file_location('scheduled_tasks', APP / 'scheduled-tasks.py')
tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
seen = []


class Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass

    def answer(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def do_GET(self): self.answer({'csrf': 'made-up'} if self.path == '/api/status' else {'tasks': []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        seen.append((self.path, body, self.headers['X-Control-Token'], self.headers['Origin']))
        self.answer({'error': 'no such task'}, 404) if body.get('id') == 'gone' else self.answer({'saved': body['action']})


class ScheduledTasks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Page)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        tool.BASE = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls): cls.server.shutdown(); cls.server.server_close()

    def run_with(self, *words, stdin=''):
        seen.clear()
        with patch.object(sys, 'argv', ['scheduled-tasks.py', *words]), patch.object(sys, 'stdin', io.StringIO(stdin)), patch.object(sys, 'stdout', io.StringIO()) as out: tool.main()
        return json.loads(out.getvalue())

    def test_list_only_reads(self):
        self.assertEqual(self.run_with('list'), {'tasks': []}); self.assertEqual(seen, [])

    def test_create_keeps_the_given_request_id_and_adds_a_missing_one(self):
        self.assertEqual(self.run_with('create', '--file', '-', stdin='{"title":"a","request_id":"1"}'), {'saved': 'create'})
        self.assertEqual(seen, [('/api/schedules', {'title': 'a', 'request_id': '1', 'action': 'create'}, 'made-up', tool.BASE)])
        self.run_with('create', '--file', '-', stdin='{"title":"a"}'); self.assertTrue(seen[0][1]['request_id'])

    def test_actions_on_one_task(self):
        self.run_with('run-now', '7', '--request-id', '2'); self.assertEqual(seen[0][1], {'action': 'run_now', 'id': '7', 'request_id': '2'})
        with self.assertRaisesRegex(RuntimeError, 'no such task'): self.run_with('pause', 'gone')


if __name__ == '__main__': unittest.main()
