"""Exposure service, stage 1: HTTP server (stdlib) over the journaled state."""
import gc
import json
import os
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from handlers import App, Html  # noqa: E402
from journal import Journal  # noqa: E402
from state import State, restore  # noqa: E402
from validate import Invalid  # noqa: E402

MAX_BODY = 512 * 1024 * 1024
REASONS = {200: "OK", 201: "Created", 204: "No Content", 401: "Unauthorized", 403: "Forbidden",
           404: "Not Found", 405: "Method Not Allowed", 409: "Conflict",
           422: "Unprocessable Entity", 500: "Internal Server Error"}


class Server(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    request_queue_size = 512
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    app = None

    def log_message(self, *args):
        pass

    def _read_body(self):
        te = self.headers.get("Transfer-Encoding", "")
        if "chunked" in te.lower():
            chunks = []
            while True:
                line = self.rfile.readline(1024).strip()
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    while self.rfile.readline(1024).strip():
                        pass
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline(4)
            return b"".join(chunks)
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > MAX_BODY:
            raise ValueError("bad length")
        return self.rfile.read(n) if n else b""

    def _serve(self):
        try:
            raw = self._read_body()
        except Exception:
            self.close_connection = True
            return self._send(422, {"error": {"code": "validation_failed",
                                              "message": "bad request body"}})
        path, _, query = self.path.partition("?")
        status, payload = self.app.handle(self.command, path, query, self.headers, raw)
        self._send(status, payload)

    def _send(self, status, payload):
        body = payload if isinstance(payload, bytes) else b"" if payload is None else \
            json.dumps(payload, separators=(",", ":")).encode()
        head = "HTTP/1.1 %d %s\r\n" % (status, REASONS.get(status, "Status"))
        if status != 204:
            head += ("Content-Type: text/html; charset=utf-8\r\n" if isinstance(payload, Html)
                     else "Content-Type: application/json\r\n")
        head += "Content-Length: %d\r\n" % len(body)
        if self.close_connection:
            head += "Connection: close\r\n"
        self.wfile.write(head.encode() + b"\r\n" + body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _serve


def main():
    gc.set_threshold(100000, 50, 1000)   # the state holds millions of live objects
    sys.setswitchinterval(0.0005)   # many short requests: hand the GIL over quickly
    port = int(os.environ.get("PORT", "8080"))
    data = os.environ.get("DATA_DIR", "/data")
    os.makedirs(data, exist_ok=True)
    journal = Journal(os.path.join(data, "exposure.db"))
    reset, entries, floor = journal.load()
    if reset is None:
        st = State(None)
    else:
        st = restore({"format": "exposure-3", "reset": reset, "journal": entries,
                      "history_floor": floor})
    journal.start()
    Handler.app = App(journal, st)
    srv = Server(("0.0.0.0", port), Handler)
    print("listening on", port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
