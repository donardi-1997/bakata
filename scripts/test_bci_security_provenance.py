import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from bci_security_provenance import (
    MARKER, PREFIX, REPOSITORY, SECURITY_WORKFLOW, inspect_candidate_source,
    inspect_completed_attempt, resolve_candidate_source,
)
from bci_topology import MANIFEST, WORKFLOW, inspect_source
from security_supply_chain import inventory
from test_bci_topology import blob

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


class SecurityProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.ci = (ROOT / WORKFLOW).read_bytes()
        self.security = (ROOT / SECURITY_WORKFLOW).read_bytes()
        self.manifest = (ROOT / MANIFEST).read_bytes()
        self.contract = inspect_candidate_source(SHA, self.ci, self.security, self.manifest)
        self.run = {"id": 123, "run_attempt": 2, "head_sha": SHA,
                    "path": WORKFLOW, "event": "workflow_dispatch", "status": "completed",
                    "conclusion": "success", "repository": {"full_name": REPOSITORY},
                    "head_repository": {"full_name": REPOSITORY}}
        names = sorted(self.contract.required_jobs | self.contract.optional_jobs)
        self.payload = {"total_count": len(names), "jobs": [
            {"id": index, "name": name, "run_id": 123, "run_attempt": 2,
             "head_sha": SHA, "status": "completed",
             "conclusion": "skipped" if name in self.contract.optional_jobs else "success"}
            for index, name in enumerate(names, 1)
        ]}

    def test_exact_current_inventory_and_legacy_release_denial(self):
        self.assertEqual(list(self.contract.inventory),
                         [row["image"] for row in inventory(ROOT)["include"]])
        self.assertEqual(len(self.contract.required_jobs), 28 + len(self.contract.inventory))
        self.assertEqual(len(self.contract.optional_jobs), 9)
        with self.assertRaisesRegex(ValueError, "ci-topology-unsupported"):
            inspect_source(SHA, self.ci, self.manifest)

    def test_complete_candidate_does_not_authorize_release_or_publication(self):
        result = inspect_completed_attempt(self.contract, self.run, self.payload)
        self.assertFalse(result["release_authorized"])
        self.assertFalse(result["publication_authorized"])
        self.assertEqual(result["run_attempt"], 2)

    def test_exact_source_reads_and_wrong_digest(self):
        api = Mock(side_effect=[blob(WORKFLOW, self.ci), blob(SECURITY_WORKFLOW, self.security),
                                blob(MANIFEST, self.manifest)])
        self.assertEqual(resolve_candidate_source(api, SHA), self.contract)
        self.assertEqual([call.args[0] for call in api.call_args_list],
                         [f"contents/{path}?ref={SHA}" for path in (WORKFLOW, SECURITY_WORKFLOW, MANIFEST)])
        with self.assertRaises(ValueError):
            inspect_candidate_source(SHA, self.ci, self.security + b"\n", self.manifest)
        with self.assertRaises(ValueError):
            inspect_candidate_source("main", self.ci, self.security, self.manifest)

    def test_missing_extra_duplicate_and_wrong_attempt_are_rejected(self):
        mutations = []
        for field, value in (("run_attempt", 1), ("head_sha", "b" * 40), ("status", "queued"),
                             ("run_id", 124), ("id", True), ("name", "security_validation")):
            p = copy.deepcopy(self.payload)
            p["jobs"][0][field] = value
            mutations.append(p)
        p = copy.deepcopy(self.payload)
        p["jobs"].pop()
        p["total_count"] -= 1
        mutations.append(p)
        p = copy.deepcopy(self.payload)
        p["jobs"].append(copy.deepcopy(p["jobs"][0]))
        p["total_count"] += 1
        mutations.append(p)
        p = copy.deepcopy(self.payload)
        p["total_count"] += 1
        mutations.append(p)
        for p in mutations:
            with self.subTest(payload=p), self.assertRaises(ValueError):
                inspect_completed_attempt(self.contract, self.run, p)

    def test_each_required_job_must_pass(self):
        for index, job in enumerate(self.payload["jobs"]):
            if job["name"] not in self.contract.required_jobs:
                continue
            for result in ("failure", "cancelled", "skipped", "neutral", None):
                p = copy.deepcopy(self.payload)
                p["jobs"][index]["conclusion"] = result
                with self.subTest(job=job["name"], result=result), self.assertRaises(ValueError):
                    inspect_completed_attempt(self.contract, self.run, p)

    def test_matrix_names_are_exact_not_prefix_matches(self):
        p = copy.deepcopy(self.payload)
        job = next(j for j in p["jobs"] if j["name"].startswith(PREFIX + "images (image-01, "))
        self.assertTrue(job["name"].endswith("..."))
        job["name"] = job["name"].replace("sha256:", "sha256:0", 1)
        with self.assertRaises(ValueError):
            inspect_completed_attempt(self.contract, self.run, p)

    def test_wrong_run_or_mixed_serial_results(self):
        for field, value in (("conclusion", "failure"), ("event", "schedule"), ("run_attempt", 1),
                             ("head_sha", "b" * 40), ("repository", {"full_name": "other/repo"})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                inspect_completed_attempt(self.contract, dict(self.run, **{field: value}), self.payload)
        p = copy.deepcopy(self.payload)
        next(j for j in p["jobs"] if j["name"] in self.contract.optional_jobs)["conclusion"] = "success"
        with self.assertRaises(ValueError):
            inspect_completed_attempt(self.contract, self.run, p)

    def test_inventory_is_explicit_sorted_unique_and_pinned(self):
        for pins in ([], ["ubuntu:latest"], list(reversed(self.contract.inventory)),
                     [self.contract.inventory[0]] * 2):
            row = json.loads(self.manifest)
            row["security_inventory"] = pins
            with self.assertRaises(ValueError):
                inspect_candidate_source(SHA, self.ci, self.security, json.dumps(row).encode())

    def test_rehashed_workflow_cannot_remove_security_dependency(self):
        ci = self.ci.replace(b", security_validation]", b"]", 1)
        self.assertNotEqual(ci, self.ci)
        row = json.loads(self.manifest)
        row["ci_workflow_sha256"] = hashlib.sha256(ci).hexdigest()
        with self.assertRaises(ValueError):
            inspect_candidate_source(SHA, ci, self.security, json.dumps(row).encode())


if __name__ == "__main__":
    unittest.main()
