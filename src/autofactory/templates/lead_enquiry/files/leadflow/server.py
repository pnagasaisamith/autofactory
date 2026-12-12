"""Minimal HTTP API (standard library). POST /v1/enquiries, GET /healthz.

Configuration (environment): LEADFLOW_HOST (default 127.0.0.1), LEADFLOW_PORT (8080), LEADFLOW_API_KEY (optional;
when set, requests must send it in X-API-Key), BUSINESS_NAME.
"""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .logsafe import log_event
from .models import ValidationError
from .service import EnquiryService

MAX_BODY = 16 * 1024
DRAIN_LIMIT = 1024 * 1024  # never read more than this, even if the client claims a larger body


class RateLimiter:
    def __init__(self, limit: int = 60, per_seconds: float = 60.0):
        self.limit, self.per, self._hits, self._lock = limit, per_seconds, deque(), threading.Lock()

    def allow(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._hits and now - self._hits[0] > self.per:
                self._hits.popleft()
            if len(self._hits) >= self.limit:
                return False
            self._hits.append(now)
            return True


def make_server(host: str, port: int, service: EnquiryService, api_key: str | None = None, rate_limit: int = 60) -> ThreadingHTTPServer:
    limiter = RateLimiter(rate_limit)

    class Handler(BaseHTTPRequestHandler):
        server_version = "leadflow"
        disable_nagle_algorithm = True  # avoid Nagle/delayed-ACK stalls on small responses
        wbufsize = 64 * 1024  # headers and body leave in one write

        def log_message(self, format, *args):  # noqa: A002 - silence default access log (it would include paths)
            pass

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if self.path == "/healthz":
                self._send(200, {"ok": True})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._send(400, {"error": "bad Content-Length"})
            # Always consume the (bounded) body before answering, whatever the answer is. Replying with unread
            # data pending can make the connection reset on some platforms, so the client never sees the error.
            body = self.rfile.read(min(max(length, 0), DRAIN_LIMIT))
            if self.path != "/v1/enquiries":
                return self._send(404, {"error": "not found"})
            if api_key and not hmac.compare_digest(self.headers.get("X-API-Key", "").encode(), api_key.encode()):
                return self._send(401, {"error": "missing or invalid API key"})
            if not limiter.allow():
                return self._send(429, {"error": "rate limit exceeded"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "Content-Type must be application/json"})
            if length > MAX_BODY:
                return self._send(413, {"error": "request body too large"})
            try:
                payload = json.loads(body or b"null")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self._send(400, {"error": "body is not valid JSON"})
            try:
                self._send(200, service.handle(payload))
            except ValidationError as e:
                self._send(422, {"errors": e.errors})
            except Exception:  # noqa: BLE001 - never leak internals or payload content
                log_event("enquiry_error")
                self._send(500, {"error": "internal error"})

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    host = os.environ.get("LEADFLOW_HOST", "127.0.0.1")
    port = int(os.environ.get("LEADFLOW_PORT", "8080"))
    server = make_server(host, port, EnquiryService(), os.environ.get("LEADFLOW_API_KEY") or None)
    print(f"leadflow listening on http://{host}:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
