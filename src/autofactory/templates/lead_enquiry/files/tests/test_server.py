import json
import threading
import unittest
import urllib.error
import urllib.request

from leadflow.server import make_server
from leadflow.service import EnquiryService

GOOD = {"name": "Asha Test", "contact": "asha.test@example.com", "message": "Can I book a check-up?"}


def start(api_key=None, rate_limit=60):
    server = make_server("127.0.0.1", 0, EnquiryService("Test Clinic"), api_key, rate_limit)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def call(url, path, body=None, headers=None, raw=None, method=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url + path, data=data, headers=h, method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # generous: loaded CI machines can stall loopback sockets
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class ServerTests(unittest.TestCase):
    def serve(self, **kw):
        server, url = start(**kw)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return url

    def test_healthz(self):
        self.assertEqual(call(self.serve(), "/healthz"), (200, {"ok": True}))

    def test_valid_enquiry(self):
        status, body = call(self.serve(), "/v1/enquiries", GOOD)
        self.assertEqual(status, 200)
        self.assertEqual(body["classification"]["category"], "appointment")
        self.assertIs(body["sent"], False)

    def test_invalid_enquiry_returns_422_with_field_errors(self):
        status, body = call(self.serve(), "/v1/enquiries", {"name": "x"})
        self.assertEqual(status, 422)
        self.assertEqual({e["field"] for e in body["errors"]}, {"contact", "message"})

    def test_bad_json(self):
        self.assertEqual(call(self.serve(), "/v1/enquiries", raw=b"{not json")[0], 400)

    def test_wrong_content_type(self):
        self.assertEqual(call(self.serve(), "/v1/enquiries", GOOD, headers={"Content-Type": "text/plain"})[0], 415)

    def test_body_too_large(self):
        self.assertEqual(call(self.serve(), "/v1/enquiries", raw=b'{"message": "' + b"x" * 20000 + b'"}')[0], 413)

    def test_unknown_path(self):
        self.assertEqual(call(self.serve(), "/nope")[0], 404)
        self.assertEqual(call(self.serve(), "/nope", GOOD)[0], 404)

    def test_api_key_required_when_configured(self):
        k = "unit-test-value-only"
        url = self.serve(api_key=k)
        self.assertEqual(call(url, "/v1/enquiries", GOOD)[0], 401)
        self.assertEqual(call(url, "/v1/enquiries", GOOD, headers={"X-API-Key": "wrong"})[0], 401)
        self.assertEqual(call(url, "/v1/enquiries", GOOD, headers={"X-API-Key": k})[0], 200)

    def test_rate_limit(self):
        url = self.serve(rate_limit=3)
        codes = [call(url, "/v1/enquiries", {**GOOD, "message_id": f"m{i}"})[0] for i in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])

    def test_duplicate_submission_is_flagged(self):
        url = self.serve()
        call(url, "/v1/enquiries", {**GOOD, "message_id": "dup-1"})
        status, body = call(url, "/v1/enquiries", {**GOOD, "message_id": "dup-1"})
        self.assertEqual((status, body["duplicate"]), (200, True))


if __name__ == "__main__":
    unittest.main()
