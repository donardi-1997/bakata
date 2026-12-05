import unittest
from unittest.mock import patch
from pathlib import Path

from bpr_qa_preflight import (
    APP_ROOT, QA_CANDIDATE, classify_status, inspect_layout, decision, run,
)
from bpr_qa_artifact import PREFIXES


def layout():
    wp = [{"Destination": APP_ROOT, "Type": "volume", "Name": "fixture-wp",
           "RW": True}]
    for p in (*PREFIXES, "wp-content/mu-plugins/"):
        source = ("infra/bqi-lightsail/mu-plugins"
                  if p.endswith("mu-plugins/") else p.rstrip("/"))
        wp.append({"Destination": APP_ROOT + "/" + p.rstrip("/"),
                   "Source": str(QA_CANDIDATE / source), "Type": "bind", "RW": False})
    db = [{"Destination": "/var/lib/mysql", "Type": "volume",
           "Name": "fixture-db", "RW": True}]
    return wp, db


class BprQaPreflightTests(unittest.TestCase):
    def test_dirty_status_and_rename_source_classified_without_names(self):
        report = classify_status(
            b" M infra/bqi-lightsail/compose.yaml\0"
            b"?? wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php\0"
            b"R  docs/new.md\0wp-content/themes/bakata/old.css\0"
            b"?? scripts/cache.pyc\0")
        self.assertEqual(report["dirty_entries"], 4)
        self.assertEqual(report["categories"], {"first_party": 2, "qa_overlay": 1,
                                                "other": 1})
        self.assertNotIn("PreferenceRecovery", str(report))

    def test_invalid_status_is_rejected(self):
        for raw in (b"?? a", b"R  a\0", b"?? ../escape\0", b"ZZ a\0"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                classify_status(raw)

    def test_actual_missing_dashboard_and_dirty_block(self):
        wp, db = layout()
        wp.pop(3)
        report = decision(classify_status(b"?? wp-content/plugins/bakata-core/new.php\0"),
                          inspect_layout(wp, db),
                          {"status": 401, "basic_auth_challenge": True}, {})
        self.assertIn("candidate-local-changes-require-versioned-preservation",
                      report["blockers"])
        self.assertIn("first-party-or-mu-bind-layout-incomplete", report["blockers"])

    def test_wrong_mount_source_rw_and_shared_volume_block(self):
        wp, db = layout()
        wp[1]["Source"] = "/wrong"
        wp[2]["RW"] = True
        db[0]["Name"] = wp[0]["Name"]
        report = inspect_layout(wp, db)
        self.assertFalse(report["readonly_binds"][PREFIXES[0].rstrip("/")])
        self.assertFalse(report["readonly_binds"][PREFIXES[1].rstrip("/")])
        self.assertFalse(report["independent_named_volumes"])

    def test_clean_layout_still_never_authorizes(self):
        wp, db = layout()
        report = decision(classify_status(b""), inspect_layout(wp, db),
                          {"status": 401, "basic_auth_challenge": True}, {})
        self.assertEqual(report["blockers"], ["active-backup-and-rollback-not-attested",
                                              "qa-install-adapter-not-enabled"])
        self.assertFalse(report["deployment_authorized"])
        self.assertFalse(report["deployment_performed"])

    def test_wrong_host_rejected_before_artifact(self):
        with patch("bpr_qa_preflight._assert_qa_host", side_effect=RuntimeError("host")), \
                patch("bpr_qa_preflight.inspect") as inspect:
            with self.assertRaises(RuntimeError):
                run(Path("fixture.zip"), "a" * 64, "b" * 40)
            inspect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
