import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

from intelligence.commercial_center import encode, export
from intelligence.commercial_center_delivery import publish, signed_headers
from test_commercial_center import fixture


SECRET = "synthetic-test-key-" + "x" * 32
TIMESTAMP = 1_800_000_000


class Response:
    def __init__(self, status=200):
        self.status = status
        self.read_limit = None

    def read(self, limit):
        self.read_limit = limit
        return b'{"accepted":true}'


class Connection:
    instances = []

    def __init__(self, host, port, timeout):
        self.args = host, port, timeout
        self.request_args = None
        self.response = Response()
        self.closed = False
        self.instances.append(self)

    def request(self, method, path, body, headers):
        self.request_args = method, path, body, headers

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class CommercialCenterDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.body = encode(export(fixture())).encode("ascii")
        Connection.instances.clear()

    def test_signature_matches_php_wire_contract(self):
        headers = signed_headers(self.body, SECRET, TIMESTAMP)
        digest = hashlib.sha256(self.body).hexdigest()
        message = f"bakata-commercial-center-v1\n{TIMESTAMP}\n{digest}".encode("ascii")
        expected = hmac.new(SECRET.encode(), message, hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-Bakata-Timestamp"], str(TIMESTAMP))
        self.assertEqual(headers["X-Bakata-Signature"], "v1=" + expected)
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_canonical_shape_and_safety_gates_required(self):
        data = json.loads(self.body)
        data["spend_authorized"] = True
        with self.assertRaises(ValueError):
            signed_headers(encode(data).encode("ascii"), SECRET, TIMESTAMP)
        self.assertEqual(
            signed_headers(self.body + b"\n", SECRET, TIMESTAMP)["X-Bakata-Timestamp"],
            str(TIMESTAMP),
        )  # commercial_center's CLI emits one newline; PHP strips it before canonical validation.
        with self.assertRaises(ValueError):
            signed_headers(self.body + b"\n\n", SECRET, TIMESTAMP)
        duplicate = self.body.replace(b'"schema":', b'"schema":"ignored","schema":', 1)
        with self.assertRaises(ValueError):
            signed_headers(duplicate, SECRET, TIMESTAMP)
        with self.assertRaises(ValueError):
            signed_headers(b"[]", SECRET, TIMESTAMP)
        with self.assertRaises(ValueError):
            signed_headers(self.body, "short", TIMESTAMP)
        with self.assertRaises(ValueError):
            signed_headers(self.body, SECRET, 100)

    @patch("intelligence.commercial_center_delivery.http.client.HTTPSConnection", Connection)
    def test_publish_uses_bounded_https_and_closes_connection(self):
        publish(self.body, "https://store.example.test/wp-json/bakata/v1/commercial-center",
                SECRET, timestamp=TIMESTAMP)
        conn = Connection.instances[-1]
        self.assertEqual(conn.args, ("store.example.test", 443, 5))
        method, path, body, headers = conn.request_args
        self.assertEqual((method, path, body), ("POST", "/wp-json/bakata/v1/commercial-center", self.body))
        self.assertEqual(headers, signed_headers(self.body, SECRET, TIMESTAMP))
        self.assertEqual(conn.response.read_limit, 4097)
        self.assertTrue(conn.closed)

    @patch("intelligence.commercial_center_delivery.http.client.HTTPSConnection", Connection)
    def test_publish_rejects_redirect_and_closes(self):
        Connection.instances.clear()
        conn = Connection("store.example.test", 443, 5)
        conn.response = Response(status=302)
        # Inject a deterministic fake connection while retaining the same TLS request contract.
        with patch("intelligence.commercial_center_delivery.http.client.HTTPSConnection", return_value=conn):
            with self.assertRaisesRegex(RuntimeError, "HTTP 302"):
                publish(self.body, "https://store.example.test/endpoint", SECRET, timestamp=TIMESTAMP)
        self.assertTrue(conn.closed)

    def test_plain_http_and_ambiguous_endpoints_rejected_before_connect(self):
        for url in ("http://store.example.test/endpoint",
                    "https://user:pass@store.example.test/endpoint",
                    "https://store.example.test/endpoint?token=x",
                    "https://store.example.test/endpoint#fragment"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                publish(self.body, url, SECRET, timestamp=TIMESTAMP)


if __name__ == "__main__":
    unittest.main()
