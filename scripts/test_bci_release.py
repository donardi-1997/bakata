from copy import deepcopy
from datetime import datetime, timezone, timedelta
import unittest

from bci_release import validate, REPO

NOW = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)
CANDIDATE = "a" * 40
PREVIOUS = "b" * 40


def fixture():
    kinds = ("ci", "qa", "backup", "approval")
    envs = ("ci", "qa", "production", "production")
    return {"repository": REPO, "candidate_sha": CANDIDATE,
            "current_production_sha": PREVIOUS, "target": "production",
            "evidence": {kind: {"id": "fixture:" + kind, "sha": PREVIOUS if kind == "backup" else CANDIDATE,
                "status": "success", "at": (NOW - timedelta(minutes=40 - i*10)).isoformat(),
                "environment": envs[i], "digest": "sha256:" + str(i+1)*64}
                for i, kind in enumerate(kinds)}}


class ReleaseTest(unittest.TestCase):
    def test_consistent_is_still_no_go(self):
        result = validate(fixture(), NOW)
        self.assertEqual(result["decision"], "NO-GO")
        self.assertEqual(result["rollback_reference"], PREVIOUS)

    def test_missing_evidence(self):
        for kind in fixture()["evidence"]:
            row = fixture()
            del row["evidence"][kind]
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                validate(row, NOW)

    def test_failed_or_skipped(self):
        for status in ("failure", "skipped", "cancelled", "pending"):
            row = fixture()
            row["evidence"]["qa"]["status"] = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                validate(row, NOW)

    def test_sha_and_environment(self):
        for kind, key, value in (("qa", "sha", PREVIOUS), ("backup", "sha", CANDIDATE),
                                 ("qa", "environment", "production"), ("approval", "environment", "qa")):
            row = fixture()
            row["evidence"][kind][key] = value
            with self.subTest(kind=kind, key=key), self.assertRaises(ValueError):
                validate(row, NOW)

    def test_freshness_and_order(self):
        for stamp in ((NOW + timedelta(seconds=1)).isoformat(), (NOW - timedelta(days=2)).isoformat(),
                      (NOW - timedelta(minutes=50)).isoformat(), "2026-12-02T20:50:00"):
            row = fixture()
            row["evidence"]["approval"]["at"] = stamp
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                validate(row, NOW)

    def test_invalid_digest_and_duplicate(self):
        for field, value in (("digest", "sha256:bad"), ("id", "fixture:ci")):
            row = fixture()
            row["evidence"]["qa"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(row, NOW)

    def test_repository_target_and_noop(self):
        for field, value in (("repository", "other/repo"), ("target", "qa"),
                             ("candidate_sha", PREVIOUS), ("candidate_sha", "main")):
            row = fixture()
            row[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(row, NOW)


if __name__ == "__main__":
    unittest.main()
