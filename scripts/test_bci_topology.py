import base64
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from bci_topology import (
    EIGHT, MANIFEST, SIX, V1, V2, WORKFLOW, inspect_source, resolve_source,
)
from bci_gate import EXPECTED, SERIAL_EXPECTED

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


def workflow(lanes):
    lines = ["name: Foundation checks", "jobs:"]
    for lane in lanes:
        lines += ["  " + lane + ":", "    runs-on: ubuntu-24.04", "    steps:", "      - run: echo test"]
    lines += ["  checks:", "    needs: [" + ", ".join(lanes) + "]",
              "    if: \x24{{ always() }}", "    runs-on: ubuntu-24.04", "    steps:", "      - run: echo gate"]
    for index, lane in enumerate(lanes):
        predecessor = "checks" if index == 0 else "serial_" + lanes[index - 1]
        lines += ["  serial_" + lane + ":", "    needs: [" + predecessor + "]",
                  "    runs-on: ubuntu-24.04", "    steps:", "      - run: echo test"]
    lines += ["  serial_control_gate:", "    needs: [" + ", ".join("serial_" + x for x in lanes) + "]",
              "    runs-on: ubuntu-24.04", "    steps:", "      - run: echo gate"]
    return ("\n".join(lines) + "\n").encode()


def manifest(raw, marker=None):
    row = {"version": 1, "ci_workflow_sha256": hashlib.sha256(raw).hexdigest()}
    if marker is not None:
        row["ci_topology"] = marker
    return json.dumps(row).encode()


def blob(path, raw):
    return {"type": "file", "path": path, "size": len(raw), "encoding": "base64",
            "sha": hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest(),
            "content": base64.encodebytes(raw).decode()}


def fixture_source(endpoint, source, lanes=SIX, marker=None):
    """Synthetic exact-ref Contents API response; never reads live GitHub."""
    raw = workflow(lanes)
    if endpoint == f"contents/{WORKFLOW}?ref={source}":
        return blob(WORKFLOW, raw)
    if endpoint == f"contents/{MANIFEST}?ref={source}":
        return blob(MANIFEST, manifest(raw, marker))
    raise AssertionError(f"unexpected source endpoint: {endpoint}")


class SourceTopologyTests(unittest.TestCase):
    def test_current_security_candidate_is_not_admitted_for_release(self):
        raw = (ROOT / WORKFLOW).read_bytes()
        source_manifest = (ROOT / MANIFEST).read_bytes()
        self.assertEqual(json.loads(source_manifest)["ci_topology"], "foundation-eight-security-candidate-v1")
        self.assertEqual(hashlib.sha256(raw).hexdigest(), json.loads(source_manifest)["ci_workflow_sha256"])
        # Release provenance currently admits only reviewed V1/V2. Do not
        # collapse reusable matrix jobs into an invented passing job.
        with self.assertRaisesRegex(ValueError, "ci-topology-unsupported"):
            inspect_source(SHA, raw, source_manifest)
        self.assertEqual(EXPECTED, set(EIGHT) | {"security_validation"})
        self.assertEqual(SERIAL_EXPECTED, {"serial_" + name for name in EIGHT})

    def test_v1_and_v2_inventories_are_explicit(self):
        for lanes, marker in ((SIX, None), (SIX, V1), (EIGHT, V2)):
            with self.subTest(marker=marker):
                raw = workflow(lanes)
                result = inspect_source(SHA, raw, manifest(raw, marker))
                self.assertEqual(result.version, marker or V1)
                self.assertEqual(result.source_commit, SHA)
                self.assertEqual(result.required_jobs, set(lanes) | {"checks"})
                self.assertEqual(result.workflow_sha256, hashlib.sha256(raw).hexdigest())
        for lanes, marker in ((EIGHT, None), (EIGHT, V1), (SIX, V2), (SIX, "unknown")):
            with self.subTest(lanes=lanes, marker=marker), self.assertRaises(ValueError):
                raw = workflow(lanes)
                inspect_source(SHA, raw, manifest(raw, marker))

    def test_digest_and_manifest_shape_fail_closed(self):
        raw = workflow(SIX)
        for bad in (b"{}", b"[]", b'{"version":true}', b'{"version":1,"version":1}',
                    manifest(raw + b"\n"), b"\xff"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                inspect_source(SHA, raw, bad)
        with self.assertRaisesRegex(ValueError, "ci-source-sha-invalid"):
            inspect_source("main", raw, manifest(raw))

    def test_rejects_missing_duplicate_or_conditional_jobs_and_bad_gates(self):
        raw = workflow(EIGHT)
        mutations = (
            raw.replace(b"  intelligence_runtime:\n", b"  absent:\n", 1),
            raw.replace(b"  checks:\n", b"  offline_contracts:\n    runs-on: ubuntu-24.04\n  checks:\n", 1),
            raw.replace(b"    needs: [offline_contracts, backup_restore", b"    needs: [offline_contracts, offline_contracts", 1),
            raw.replace(b"    needs: [checks]", b"    needs: [store_runtime]", 1),
            raw.replace(b"    if: \x24{{ always() }}", b"    if: false", 1),
            raw.replace(b"  intelligence_runtime:\n", b"  intelligence_runtime:\n    if: false\n", 1),
            raw.replace(b"  intelligence_runtime:\n", b"  intelligence_runtime:\n    continue-on-error: true\n", 1),
        )
        for changed in mutations:
            self.assertNotEqual(changed, raw)
            with self.assertRaises(ValueError):
                inspect_source(SHA, changed, manifest(changed, V2))

    def test_exact_ref_reads_and_blob_integrity(self):
        raw = workflow(EIGHT)
        good = [blob(WORKFLOW, raw), blob(MANIFEST, manifest(raw, V2))]
        api = Mock(side_effect=good)
        result = resolve_source(api, SHA)
        self.assertEqual(result.version, V2)
        self.assertEqual([call.args[0] for call in api.call_args_list],
                         [f"contents/{WORKFLOW}?ref={SHA}", f"contents/{MANIFEST}?ref={SHA}"])
        for changed in (dict(good[0], sha="b" * 40), dict(good[0], size=1),
                        dict(good[0], path=MANIFEST), dict(good[0], encoding="none"),
                        dict(good[0], content="!!!"), dict(good[0], type="symlink")):
            api = Mock(side_effect=[changed, good[1]])
            with self.assertRaises(ValueError):
                resolve_source(api, SHA)
            self.assertEqual(api.call_count, 1)
        api = Mock()
        with self.assertRaises(ValueError):
            resolve_source(api, "main")
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
