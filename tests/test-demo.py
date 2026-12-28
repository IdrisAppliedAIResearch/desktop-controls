"""The demo shows every tab, and does nothing."""
import importlib.util
import json
import threading
import unittest
import urllib.error
import urllib.request

from under_test import APP

spec = importlib.util.spec_from_file_location('demo', APP.parent / 'demo' / 'demo.py')


class Demo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        from unittest.mock import patch
        cls.demo = importlib.util.module_from_spec(spec)
        with patch.object(sys, 'argv', ['demo.py', '0']): spec.loader.exec_module(cls.demo)
        cls.host = f'127.0.0.1:{cls.demo.server.server_port}'
        cls.demo.server.hosts.add(cls.host)
        threading.Thread(target=cls.demo.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.demo.server.shutdown()
        cls.demo.server.server_close()

    def ask(self, path, body=None):
        headers = {'Origin': f'http://{self.host}', 'X-Control-Token': 'demo', 'Content-Type': 'application/json'}
        request = urllib.request.Request(f'http://{self.host}{path}', json.dumps(body).encode() if body else None, headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as reply: return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as refused:
            with refused: return refused.code, json.loads(refused.read())

    def test_every_tab_gets_its_data(self):
        for path in ('/api/status?laptop=1', '/api/schedules', '/api/workers', '/api/power-schedules', '/api/artifacts/list'):
            with self.subTest(path): self.assertEqual(self.ask(path)[0], 200)
        task = self.ask('/api/schedules')[1]['tasks'][0]['id']
        self.assertEqual(len(self.ask(f'/api/schedules/conversation?id={task}')[1]['messages']), 2)

    def test_every_action_is_refused(self):
        for path, body in (('/api/action', {'action': 'shutdown'}), ('/api/laptop-action', {'action': 'shutdown'}), ('/api/schedules', {'action': 'run_now'}), ('/api/workers', {'action': 'permission'}),
                           ('/api/artifacts/select', {'absolute': str(APP / 'phone-control.py')})):
            with self.subTest(path):
                status, reply = self.ask(path, body)
                self.assertGreaterEqual(status, 400)
                self.assertIn('demo', reply['error'])
        self.assertEqual(self.ask('/api/power-shutdown', {'x': 1})[1]['state'], 'failed')


if __name__ == '__main__': unittest.main(verbosity=2)
