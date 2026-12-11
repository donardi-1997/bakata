"""Synthetic tests for the non-authorizing static commercial risk audit."""
import tempfile
from pathlib import Path
import unittest

import dropify_commercial_risk_audit as audit


class CommercialAuditTests(unittest.TestCase):
    def test_known_hazards_are_reported(self):
        text = b"""file_get_contents($image_url);
        $x = "importlist/importstore/1";
        update_post_meta($post_id, '_dropi_token', $store[0]->token);
        if ($productaction === 'SYNC') {}
        $a = ['post_status' => 'publish'];"""
        self.assertTrue(all(audit.classify({audit.MODEL: text}).values()))

    def test_absence_of_known_patterns_is_not_authorization(self):
        hazards = audit.classify({audit.MODEL: b"<?php // synthetic empty model"})
        self.assertFalse(any(hazards.values()))
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "candidate.zip"
            archive.write_bytes(b"not the pinned artifact")
            with self.assertRaises(ValueError):
                audit.audit(archive)

    def test_missing_model_fails_closed(self):
        with self.assertRaises(KeyError):
            audit.classify({})


if __name__ == "__main__":
    unittest.main()
