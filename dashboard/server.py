"""Loopback-only dashboard; stdlib server keeps benchmark exploration dependency-free."""
import argparse
import json
import re
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from dashboard.benchmark import ROOT
from dashboard.jobs import JobManager


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, status, body, mime='application/json'):
        payload = json.dumps(body).encode() if mime == 'application/json' else body
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def trusted(self):
        allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        if self.headers.get('Host') not in allowed:
            return False
        origin = self.headers.get('Origin')
        return not origin or origin in {'http://' + h for h in allowed}

    def do_GET(self):
        if not self.trusted():
            return self.reply(403, {'error': 'Local requests only.'})
        url = urlparse(self.path)
        manager = self.server.manager
        try:
            if url.path == '/api/benchmark':
                return self.reply(200, manager.benchmark.catalog())
            if url.path == '/api/task':
                return self.reply(200, manager.benchmark.task(parse_qs(url.query)['id'][0]))
            if url.path == '/api/config':
                return self.reply(200, manager.preflight())
            if url.path == '/api/jobs':
                return self.reply(200, manager.list())
            if url.path.startswith('/api/jobs/'):
                return self.reply(200, manager.detail(url.path.split('/')[-1]))
            assets = {'/': ('index.html', 'text/html'), '/jobs': ('index.html', 'text/html'),
                      '/benchmarks': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'),
                      '/style.css': ('style.css', 'text/css')}
            if url.path == '/jobs/past' or re.fullmatch(r'/jobs/[0-9a-f]{12}', url.path):
                return self.reply(200, (ROOT / 'dashboard/static/index.html').read_bytes(), 'text/html')
            if url.path in assets:
                name, mime = assets[url.path]
                return self.reply(200, (ROOT / 'dashboard/static' / name).read_bytes(), mime)
            self.reply(404, {'error': 'Not found'})
        except (KeyError, FileNotFoundError):
            self.reply(404, {'error': 'Not found'})

    def do_POST(self):
        if not self.trusted() or self.headers.get('Content-Type') != 'application/json':
            return self.reply(403, {'error': 'Same-origin JSON requests required.'})
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 16384:
                return self.reply(400, {'error': 'Invalid request size'})
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError('Expected a JSON object')
            if self.path == '/api/jobs':
                return self.reply(201, self.server.manager.launch(body))
            parts = self.path.strip('/').split('/')
            if len(parts) == 4 and parts[:2] == ['api', 'jobs'] and parts[3] == 'cancel':
                return self.reply(200, self.server.manager.cancel(parts[2]))
            self.reply(404, {'error': 'Not found'})
        except (ValueError, TypeError) as exc:
            self.reply(400, {'error': str(exc)})
        except (KeyError, FileNotFoundError):
            self.reply(404, {'error': 'Not found'})
        except Exception:
            self.reply(500, {'error': 'The operation failed. Check local setup and retry.'})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.manager = JobManager()
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    print(f'Tau Lab dashboard: http://127.0.0.1:{args.port}', flush=True)
    try:
        server.serve_forever()
    finally:
        server.manager.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
