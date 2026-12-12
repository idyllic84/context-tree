"""python -m context_tree.fold --root <directory> [--port 8766] [--open]"""
import argparse
import webbrowser

from .app import FoldApp
from .server import serve


def main():
    ap = argparse.ArgumentParser(prog='python -m context_tree.fold')
    ap.add_argument('--root', required=True, help='directory for the record, sessions and logs (private; keep it outside Git)')
    ap.add_argument('--port', type=int, default=8766)
    ap.add_argument('--open', action='store_true', help='open the page in the browser')
    a = ap.parse_args()
    app = FoldApp(a.root)
    httpd = serve(app, port=a.port)
    url = f'http://127.0.0.1:{a.port}/'
    print(f'CTM-Fold on {url} (root {a.root})', flush=True)
    if a.open: webbrowser.open(url)
    try: httpd.serve_forever()
    except KeyboardInterrupt: pass
    finally: app.shutdown()


if __name__ == '__main__':
    main()
