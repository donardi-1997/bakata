"""Versioned descriptive report contract: bounds, filtering, fragments."""
import copy
from datetime import datetime, timezone
import hashlib
import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bbr_report  # noqa: E402
import bbr_report_v1 as reports  # noqa: E402

NOW = datetime(2026, 12, 17, 23, 0, tzinfo=timezone.utc)
REQUEST = "a4d8e721-8c73-4a91-bd62-7f19c035e842"


def document(**changes):
    data = {
        "schema": reports.SCHEMA,
        "version": "v1",
        "request_id": REQUEST,
        "agent": "A4",
        "generated_at": "2026-12-17T22:30:00Z",
        "status": "partial",
        "summary": "Avance del bloque de informes",
        "sections": {
            "progress": ["Contrato v1 implementado"],
            "decisions": ["Fragmentar por lineas"],
            "blockers": [],
            "next_steps": ["Scheduler continuo"],
            "questions_to_a0": [],
            "evidence": [{"ref": "commit-1f951595", "sha256": "a" * 64}],
        },
        "markdown": "# Informe\n\nDetalle tecnico sin datos sensibles.\n",
        "commercial_authorized": False,
    }
    data.update(changes)
    return data


class ReportV1Tests(unittest.TestCase):
    def test_valid_report_normalizes_and_digests(self):
        result = reports.report(document(), now=NOW)
        self.assertEqual(result["schema"], reports.SCHEMA)
        self.assertEqual(result["version"], "v1")
        self.assertEqual(result["fragments"], [
            {"index": 0, "sha256": hashlib.sha256(result["markdown"].encode("utf-8")).hexdigest(),
             "bytes": len(result["markdown"].encode("utf-8"))}])
        self.assertEqual(len(result["report_sha256"]), 64)
        self.assertIs(result["commercial_authorized"], False)

    def test_digest_is_deterministic(self):
        self.assertEqual(reports.report(document(), now=NOW)["report_sha256"],
                         reports.report(document(), now=NOW)["report_sha256"])

    def test_long_markdown_is_fragmented_and_reassembles(self):
        lines = ["linea %04d con contenido tecnico revisado\n" % index for index in range(700)]
        markdown = "".join(lines)
        self.assertGreater(len(markdown.encode("utf-8")), reports.MAX_FRAGMENT_BYTES)
        result = reports.report(document(markdown=markdown), now=NOW)
        self.assertGreater(len(result["fragments"]), 1)
        self.assertEqual([fragment["index"] for fragment in result["fragments"]],
                         list(range(len(result["fragments"]))))
        self.assertTrue(all(fragment["bytes"] <= reports.MAX_FRAGMENT_BYTES
                            for fragment in result["fragments"]))
        rebuilt = "".join(lines[index] for index in range(700))
        self.assertEqual(result["markdown"], rebuilt)

    def test_oversize_markdown_is_rejected(self):
        with self.assertRaises(ValueError):
            reports.report(document(markdown="x" * (reports.MAX_REPORT_BYTES + 1)), now=NOW)

    def test_secret_url_path_and_pii_filters_reject(self):
        for text in ("AKIAABCDEFGHIJKLMNOP", "-----BEGIN RSA PRIVATE KEY-----",
                     "token ghp_abcdefghijklmnopqrstuvwx",
                     "ver https://example.invalid/x", "ruta C:\\Users\\op\\file",
                     "ruta /home/operator/file", "contacto juan@example.com",
                     "tel 300 123 4567"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                reports.report(document(summary=text), now=NOW)
            with self.subTest(text=text, place="markdown"), self.assertRaises(ValueError):
                reports.report(document(markdown=text + "\n"), now=NOW)

    def test_control_characters_rejected(self):
        for text in ("bad\x01text", "bad\ntext", "bad\ttext"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                reports.report(document(summary=text), now=NOW)

    def test_request_id_and_agent_are_strict(self):
        for bad in ("not-a-uuid", REQUEST.upper(), "", None, 7):
            with self.assertRaises(ValueError):
                reports.report(document(request_id=bad), now=NOW)
        for bad in ("A0", "X9", "", None, ["A4"]):
            with self.assertRaises(ValueError):
                reports.report(document(agent=bad), now=NOW)

    def test_future_generation_is_rejected(self):
        with self.assertRaises(ValueError):
            reports.report(document(generated_at="2026-12-17T23:30:00Z"), now=NOW)

    def test_version_status_and_flags_are_strict(self):
        with self.assertRaises(ValueError):
            reports.report(document(version="v2"), now=NOW)
        with self.assertRaises(ValueError):
            reports.report(document(status="done"), now=NOW)
        for bad in (True, 0, "false", None):
            with self.assertRaises(ValueError):
                reports.report(document(commercial_authorized=bad), now=NOW)

    def test_sections_are_exact_and_bounded(self):
        with self.assertRaises(ValueError):
            reports.report(document(sections={"progress": []}), now=NOW)
        sections = document()["sections"]
        sections["progress"] = ["item"] * (reports.MAX_ITEMS + 1)
        with self.assertRaises(ValueError):
            reports.report(document(sections=sections), now=NOW)
        sections = document()["sections"]
        sections["evidence"] = [{"ref": "bad ref"}]
        with self.assertRaises(ValueError):
            reports.report(document(sections=sections), now=NOW)

    def test_unknown_or_missing_fields_rejected(self):
        with self.assertRaises(ValueError):
            reports.report(document(extra=1), now=NOW)
        missing = document()
        del missing["markdown"]
        with self.assertRaises(ValueError):
            reports.report(missing, now=NOW)

    def test_narrative_round_trips_through_the_real_export_parser(self):
        result = reports.report(document(), now=NOW)
        parsed = bbr_report.parse_report(json.dumps(result))
        self.assertEqual(parsed["report_sha256"], result["report_sha256"])
        self.assertEqual(parsed["markdown"], result["markdown"])

    def test_export_parser_rejects_tampered_narrative(self):
        result = reports.report(document(), now=NOW)
        tampered = dict(result, markdown=result["markdown"] + "linea inyectada\n")
        with self.assertRaises(ValueError):
            bbr_report.parse_report(json.dumps(tampered))
        oversized = dict(result, markdown="x" * (bbr_report.MAX_NARRATIVE_BYTES + 1))
        with self.assertRaises(ValueError):
            bbr_report.parse_report(json.dumps(oversized))

    def test_compact_v1_report_still_parses(self):
        compact = {"schema": "bakata-bbr-report-v1", "status": "completed",
                   "commit": "a" * 40, "pass": 1, "skip": 0, "fail": 0, "blocker": "none"}
        self.assertEqual(bbr_report.parse_report(json.dumps(compact)), compact)

    def test_input_is_not_mutated(self):
        data = document()
        frozen = copy.deepcopy(data)
        reports.report(data, now=NOW)
        self.assertEqual(data, frozen)


if __name__ == "__main__":
    unittest.main()
