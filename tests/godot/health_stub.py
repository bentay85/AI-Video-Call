"""Tiny configurable-status HTTP server for the supervisor headless tests
(B-11): stands in for llama-server's /health endpoint. The status code is
re-read on every request from the file given as argv[2], so the test can
flip the service "healthy"/"unhealthy" live by rewriting that file.

Usage: python health_stub.py <port> <status-file>
Never used by the real app; only tests/godot/test_supervisor.gd spawns it.
"""
import http.server
import sys


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server API name)
        with open(sys.argv[2], encoding="ascii") as fh:
            code = int(fh.read().strip())
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):  # keep the test output clean
        pass


if __name__ == "__main__":
    port = int(sys.argv[1])
    http.server.HTTPServer(("127.0.0.1", port), _Handler).serve_forever()
