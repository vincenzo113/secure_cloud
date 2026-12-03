"""Local development server: serves the static frontend and forwards the API paths to the backend.

It mirrors what the reverse proxy does in the cluster (same origin for page and API, so no CORS is needed).
Development only, standard library only:

    python frontend/dev_server.py --backend http://127.0.0.1:8000 --port 5173
"""

import argparse
import http.client
import http.server
import urllib.parse
from functools import partial
from pathlib import Path

PROXIED = ("/api/", "/healthz", "/readyz", "/version")
HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
              "proxy-authorization", "proxy-authenticate", "host", "content-length"}


class Handler(http.server.SimpleHTTPRequestHandler):
    backend: urllib.parse.SplitResult

    def _proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["X-Forwarded-For"] = self.client_address[0]
        conn = http.client.HTTPConnection(self.backend.hostname, self.backend.port or 80, timeout=30)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            res = conn.getresponse()
            data = res.read()
        except OSError:
            self.send_error(502, "Backend not reachable")
            return
        finally:
            conn.close()
        self.send_response(res.status, res.reason)
        for k, v in res.getheaders():
            if k.lower() not in HOP_BY_HOP:
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _dispatch(self):
        if self.path.startswith(PROXIED):
            self._proxy()
        elif self.command in ("GET", "HEAD"):
            super().do_GET() if self.command == "GET" else super().do_HEAD()
        else:
            self.send_error(405)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = _dispatch

    def end_headers(self):
        if not self.path.startswith(PROXIED):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
        super().end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5173)
    args = parser.parse_args()
    Handler.backend = urllib.parse.urlsplit(args.backend)
    handler = partial(Handler, directory=str(Path(__file__).resolve().parent))
    with http.server.ThreadingHTTPServer((args.host, args.port), handler) as server:
        print(f"Frontend on http://{args.host}:{args.port}  ->  API {args.backend}")
        server.serve_forever()


if __name__ == "__main__":
    main()
