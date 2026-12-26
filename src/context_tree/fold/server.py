"""Local page for CTM-Fold (127.0.0.1 only): the conversation, the tree of work, a node's page; server-sent change events."""
import json
import queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATIC = Path(__file__).resolve().parent / 'static'


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            p = self.path.split('?')[0]
            if p in ('/', '/index.html'):
                body = (STATIC / 'index.html').read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers(); self.wfile.write(body)
            elif p == '/api/conversation': self._json({'entries': app.call(app.conversation)})
            elif p == '/api/tree': self._json(app.call(app.tree))
            elif p == '/api/knowledge': self._json(app.call(app.knowledge))
            elif p.startswith('/api/knowledge/'): self._json(app.call(lambda: app.knowledge_page(p.split('/')[-1])))
            elif p.startswith('/api/node/'): self._json(app.call(lambda: app.node(p.split('/')[-1])))
            elif p.startswith('/api/session/'): self._json(app.call(lambda: app.session(p.split('/')[-1])))
            elif p.startswith('/api/children/'): self._json(app.call(lambda: app.children(p.split('/')[-1])))
            elif p.startswith('/api/entry/'): self._json(app.call(lambda: app.entry_text(p.split('/')[-1])))
            elif p == '/api/status': self._json(app.status())
            elif p == '/api/events': self._events()
            else: self._json({'error': 'not found'}, 404)

        def do_POST(self):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(n).decode('utf-8') or '{}') if n else {}
                if self.path == '/api/message':
                    text = (body.get('text') or '').strip()
                    if not text: return self._json({'error': 'empty'}, 400)
                    self._json(app.message(text, body.get('selection') or None))
                elif self.path == '/api/op':
                    name = body.pop('op', '')
                    self._json(app.op(name, **body))
                else:
                    self._json({'error': 'not found'}, 404)
            except Exception as e:
                self._json({'error': str(e)}, 500)

        def _events(self):
            q = queue.Queue(maxsize=1000); app.subscribers.append(q)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            try:
                while True:
                    try: data = 'data: ' + json.dumps(q.get(timeout=15), ensure_ascii=False) + '\n\n'
                    except queue.Empty: data = ': ping\n\n'
                    self.wfile.write(data.encode('utf-8')); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                if q in app.subscribers: app.subscribers.remove(q)

    return Handler


def serve(app, host='127.0.0.1', port=8766):
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd
