"""Small file server for tests/godot/test_setup_page.gd: serves a folder with
Range support (resumed downloads), and /slow/<file> at about 1 MB/s. Every
request is appended to requests.log in that folder.

Usage: python download_stub.py <port> <folder>
"""
import http.server
import os
import sys
import time

ROOT = sys.argv[2]


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server API name)
        slow = self.path.startswith("/slow/")
        path = os.path.join(ROOT, os.path.basename(self.path))
        span = self.headers.get("Range", "")
        with open(os.path.join(ROOT, "requests.log"), "a") as log:
            log.write(f"{self.path} {span}\n")
        if not os.path.isfile(path):
            self.send_error(404)
            return
        with open(path, "rb") as fh:
            data = fh.read()
        start = int(span[6:].split("-")[0]) if span else 0
        self.send_response(206 if span else 200)
        if span:
            self.send_header("Content-Range",
                             f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        try:
            for i in range(start, len(data), 100_000):
                self.wfile.write(data[i:i + 100_000])
                if slow:
                    time.sleep(0.1)
        except OSError:
            pass  # the client stopped the download

    def log_message(self, *args):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])),
                                _Handler).serve_forever()
