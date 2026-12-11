import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import bcs_projection  # noqa: E402
import collect_bcs  # noqa: E402
from test_bcs_control_ingest import projection as fixture  # noqa: E402

SCHEMA = bcs_projection.load_schema(ROOT / "services/contracts/bcs/control-projection-v1.schema.json")
NODE = "mi-071156ed6317fad48"


class TransportTests(unittest.TestCase):
    def test_success_is_validated_and_marked_read_only(self):
        document = fixture()
        invocation = Mock(return_value=("Success", json.dumps(document), 0))
        result = collect_bcs.read_projection(invocation, SCHEMA, now=document["generated_at"] + 5)
        self.assertEqual(result["state"], "fresh")
        self.assertTrue(result["transport"]["read_only"])
        self.assertEqual(result["transport"]["node"], NODE)
        self.assertEqual(result["transport"]["option"], "bakata_bcs_control_projection")
        target, command, timeout = invocation.call_args.args
        self.assertEqual((target, timeout), (NODE, 60))
        self.assertIn("php /var/www/html/wp-content/plugins/bakata-core/bin/bcs-control-projection.php", command)
        self.assertIn("--filter label=bakata.release", command)
        self.assertNotIn("bakata.purpose", command)
        self.assertNotIn("wp option", command)
        self.assertNotIn("mysql", command)
        # Ambiguous matches must fail closed instead of guessing a container.
        self.assertIn('test -z "$wp" || exit 3', command)
        self.assertNotIn("{{", command.replace("{{range .Mounts}}{{.Destination}} {{end}}", ""))

    def test_failures_fail_closed(self):
        document = fixture()
        for answer in (("Failed", "", 1), ("Success", "", 0), ("Success", "not json", 0),
                       ("Success", "x" * (collect_bcs.MAX_OUTPUT + 1), 0)):
            with self.assertRaises(ValueError):
                collect_bcs.read_projection(Mock(return_value=answer), SCHEMA)

    def test_node_and_transport_are_validated(self):
        for node in ("", "i-abc", "mi-ZZZ", "mi-071156ed6317fad4", None):
            with self.assertRaises(ValueError):
                collect_bcs.read_projection(Mock(), SCHEMA, node=node)
        with self.assertRaises(ValueError):
            collect_bcs.read_projection(None, SCHEMA)


if __name__ == "__main__":
    unittest.main()

class ExportTransportTests(unittest.TestCase):
    def test_export_read_is_bounded_and_private(self):
        document = fixture()
        invocation = Mock(return_value=("Success", json.dumps(document), 0))
        result = collect_bcs.read_export(invocation, SCHEMA, now=document["generated_at"] + 5)
        self.assertEqual(result["transport"]["source"], "private-file-export")
        self.assertEqual(result["transport"]["path"], "/var/lib/bakata-bcs/control-projection.json")
        command = invocation.call_args.args[1]
        for forbidden in ("wp ", "/var/www", "docker exec -i"):
            self.assertNotIn(forbidden, command)
        for required in ("test ! -L", "stat -c %a", "head -c"):
            self.assertIn(required, command)
        for answer in (("Failed", "", 1), ("Success", "", 0), ("Success", "x" * (collect_bcs.MAX_OUTPUT + 1), 0)):
            with self.assertRaises(ValueError):
                collect_bcs.read_export(Mock(return_value=answer), SCHEMA)
