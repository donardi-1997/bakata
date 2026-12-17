"""Synthetic GitHub transport tests; never contact GitHub."""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bbr
import bbr_github


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
        self.repo = {"id": 123, "private": True, "full_name": "example/bus"}
        self.issue = {
            "number": 1, "state": "open", "user": {"id": 456, "type": "User"},
            "repository_url": "https://api.github.com/repos/example/bus",
            "created_at": "2026-12-17T11:01:00Z",
            "updated_at": "2026-12-17T11:01:00Z",
            "body": json.dumps(dict(
                schema=bbr.SCHEMA, id="12345678-1234-4234-8234-123456789abc",
                correlation_id="12345678-1234-4234-8234-123456789abd",
                sender="A0", recipient="A2", type="request",
                subject="Synthetic", content="Offline fixture",
                created_at="2026-12-17T11:00:00Z",
                expires_at="2026-12-17T13:00:00Z"))
        }

    def get(self, endpoint):
        return {"repos/example/bus": self.repo,
                "repos/example/bus/issues/1": self.issue}[endpoint]

    def read(self, historical=False):
        return bbr_github.read_request(
            "example/bus", 1, repository_id=123, author_id=456,
            now=self.now, get=self.get, historical=historical)

    def test_valid(self):
        self.assertEqual(self.read()["message"]["recipient"], "A2")

    def test_repository_mismatch(self):
        for key, value in (("id", 999), ("private", False),
                           ("full_name", "example/other")):
            with self.subTest(key=key):
                original = self.repo[key]
                self.repo[key] = value
                try:
                    with self.assertRaises(ValueError):
                        self.read()
                finally:
                    self.repo[key] = original

    def test_issue_mismatch(self):
        for key, value in (("number", 2), ("state", "closed"),
                           ("user", {"id": 999, "type": "User"}),
                           ("user", {"id": 456, "type": "Bot"}),
                           ("updated_at", "2026-12-17T11:02:00Z"),
                           ("repository_url", "https://api.github.com/repos/example/other")):
            with self.subTest(key=key, value=value):
                original = self.issue[key]
                self.issue[key] = value
                try:
                    with self.assertRaises(ValueError):
                        self.read()
                finally:
                    self.issue[key] = original

    def test_boolean_identity_arguments_rejected_before_transport(self):
        def forbidden(endpoint):
            self.fail("transport called with invalid identity")
        for field in ("issue_number", "repository_id", "author_id"):
            args = dict(issue_number=1, repository_id=123, author_id=456)
            args[field] = True
            with self.subTest(field=field), self.assertRaises(ValueError):
                bbr_github.read_request("example/bus", now=self.now,
                                        get=forbidden, **args)

    def test_boolean_remote_identity_fields_rejected(self):
        for field in ("repository_id", "issue_number", "author_id"):
            with self.subTest(field=field):
                self.repo["id"] = True if field == "repository_id" else 1
                self.issue["number"] = True if field == "issue_number" else 1
                self.issue["user"]["id"] = True if field == "author_id" else 1
                with self.assertRaises(ValueError):
                    bbr_github.read_request("example/bus", 1, repository_id=1,
                                            author_id=1, now=self.now, get=self.get)

    def test_pull_request(self):
        self.issue["pull_request"] = {}
        with self.assertRaises(ValueError):
            self.read()

    def test_expired_vs_historical(self):
        self.now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
        with self.assertRaises(ValueError):
            self.read()
        self.assertEqual(self.read(historical=True)["issue_number"], 1)


if __name__ == "__main__":
    unittest.main()
