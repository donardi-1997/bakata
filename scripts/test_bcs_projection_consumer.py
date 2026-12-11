import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import bcs_projection  # noqa: E402
from test_bcs_control_ingest import projection as fixture  # noqa: E402

SCHEMA_PATH = ROOT / "services/contracts/bcs/control-projection-v1.schema.json"


class BcsProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = bcs_projection.load_schema(SCHEMA_PATH)

    def test_fresh_projection_is_reused_from_the_reference_reader(self):
        document = fixture()
        result = bcs_projection.projection(json.dumps(document), self.schema,
                                           now=document["generated_at"] + 10)
        self.assertEqual(result["state"], "fresh")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["source"], "bakata_bcs_control_projection")
        self.assertIn("BCS health=", result["summary"])
        self.assertEqual(result["document"], document)

    def test_stale_projection_is_labelled_not_hidden(self):
        document = fixture()
        result = bcs_projection.projection(json.dumps(document), self.schema,
                                           now=document["generated_at"] + 4000)
        self.assertEqual(result["state"], "stale")
        self.assertGreater(result["age_seconds"], result["max_age_seconds"])

    def test_future_and_invalid_time_are_rejected(self):
        document = fixture()
        with self.assertRaises(ValueError):
            bcs_projection.projection(json.dumps(document), self.schema,
                                      now=document["generated_at"] - 600)
        with self.assertRaises(ValueError):
            bcs_projection.projection(json.dumps(document), self.schema, now=-1)

    def test_pii_and_schema_violations_are_rejected(self):
        document = fixture()
        for broken in (dict(document, phone="3001234567"),
                       dict(document, schema="other"),
                       {k: v for k, v in document.items() if k != "health"}):
            with self.assertRaisesRegex(ValueError, "projection-invalid"):
                bcs_projection.projection(json.dumps(broken), self.schema,
                                          now=document["generated_at"])

    def test_size_and_encoding_are_bounded(self):
        with self.assertRaisesRegex(ValueError, "projection-size"):
            bcs_projection.projection(b"x" * (bcs_projection.MAX_BYTES + 1), self.schema)
        with self.assertRaisesRegex(ValueError, "projection-encoding"):
            bcs_projection.projection(b"\xff\xfe", self.schema)
        with self.assertRaisesRegex(ValueError, "projection-invalid"):
            bcs_projection.projection("{not json", self.schema)

    def test_schema_identity_is_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "schema.json"
            path.write_text(json.dumps({"$id": ""}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "schema-invalid"):
                bcs_projection.load_schema(path)
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "schema-invalid"):
                bcs_projection.load_schema(path)


if __name__ == "__main__":
    unittest.main()
