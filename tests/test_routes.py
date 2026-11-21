"""Exercise page routes without starting a server or touching real jobs."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from dashboard.server import Handler


class RouteTests(unittest.TestCase):
    def get(self, path):
        handler = Handler.__new__(Handler)
        handler.path = path
        handler.headers = {'Host': '127.0.0.1:8765'}
        handler.server = SimpleNamespace(server_port=8765, manager=Mock())
        handler.reply = Mock()
        handler.do_GET()
        return handler.reply.call_args.args

    def test_launch_history_and_monitor_are_reloadable_pages(self):
        for path in ('/jobs', '/jobs/past', '/jobs/abcdef123456'):
            with self.subTest(path=path):
                status, body, mime = self.get(path)
                self.assertEqual(status, 200)
                self.assertEqual(mime, 'text/html')
                self.assertIn(b'/app.js', body)

    def test_invalid_monitor_route_is_not_a_file_path(self):
        self.assertEqual(self.get('/jobs/../../.env')[0], 404)
        self.assertEqual(self.get('/jobs/not-an-id')[0], 404)


if __name__ == '__main__':
    unittest.main()
