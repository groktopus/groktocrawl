"""Threaded acquisition twin for exercising the real gateway topology."""

import contextlib
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common.service_auth import SERVICE_AUTH_HEADER, service_authorized

slots = threading.BoundedSemaphore(16)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.respond({"status": "ok"})

    def do_POST(self):
        if not service_authorized("scraper", self.headers.get(SERVICE_AUTH_HEADER)):
            self.respond(
                {"detail": "Invalid or missing service credential"}, status=401
            )
            return
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with slots:
            time.sleep(min(float(self.headers.get("X-Test-Delay", "0.1")), 5.0))
            self.respond({"success": True, "backend": socket.gethostname()})

    def respond(self, body, *, status=200):
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError):
            self.wfile.write(encoded)

    def log_message(self, *_args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8001), Handler).serve_forever()
