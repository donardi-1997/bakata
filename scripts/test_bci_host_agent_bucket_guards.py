"""Offline tests: bucket Deny merge must fail closed with zero puts.

The signer procedure chains get-bucket-policy -> merge -> put ->
readback in an exclusive temp directory. These tests drive the
merge tool itself with the failure shapes the dictamen requires
(AccessDenied-style missing read, empty output, Sid content
conflict) and prove the chained put callback is never reached:
the tool exits non-zero and writes no merged file.
"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_bucket_guards as guards  # noqa: E402

BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PREFIX = "observability/host-agent/bakata-prod-4gb/"


def guard(sid, **overrides):
    base = None
    for row in approved_guards()["Statement"]:
        if row["Sid"] == sid:
            base = copy.deepcopy(row)
            break
    if base is None:
        base = {
            "Sid": sid,
            "Effect": "Deny",
            "Principal": "*",
            "Action": "s3:PutObject",
            "Resource": "arn:aws:s3:::" + BUCKET + "/" + PREFIX + "claims/*",
        }
    base.update(overrides)
    return base


def approved_guards():
    # The independently included repo reference, not a test-local shape.
    return json.loads(
        (ROOT / "infra/iam/bakata-host-agent-bucket-guards.approved.json"
         ).read_text(encoding="utf-8"))


def before_policy():
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "ExistingAllow", "Effect": "Allow",
         "Principal": {"AWS": "arn:aws:iam::765761474007:role/Control"},
         "Action": ["s3:GetObject"],
         "Resource": ["arn:aws:s3:::" + BUCKET + "/other/*"]},
    ]}


class BucketGuardMergeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.put_calls = []

    def _run_chain(self, before_path, guards_path):
        """Model the doc chain: merge && put. Returns (rc, merged_exists)."""
        merged = self.root / "merged.json"

        def fake_put():
            self.put_calls.append(1)

        rc = guards.main(["merge", "--before", str(before_path),
                          "--guards", str(guards_path),
                          "--merged", str(merged)])
        if rc == 0:
            fake_put()
        return rc, merged.exists()

    def _write(self, name, doc):
        path = self.root / name
        if isinstance(doc, str):
            path.write_text(doc, encoding="utf-8")
        else:
            path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_happy_merge_preserves_previous_and_adds_six(self):
        before = self._write("before.json", before_policy())
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 0)
        self.assertTrue(exists)
        self.assertEqual(self.put_calls, [1])
        merged = json.loads((self.root / "merged.json").read_text())
        statements = merged["Statement"]
        self.assertEqual(statements[0]["Sid"], "ExistingAllow")
        self.assertEqual({row["Sid"] for row in statements[1:]},
                         set(guards.REQUIRED_SIDS))
        for row in statements[1:]:
            self.assertEqual(row["Effect"], "Deny")

    def test_access_denied_missing_before_produces_zero_puts(self):
        # get-bucket-policy failed (AccessDenied): no before file at
        # all. The chain must abort with zero puts -- never a
        # substituted Statement:[] starting point.
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(self.root / "no-before.json", approved)
        self.assertEqual(rc, 1)
        self.assertFalse(exists)
        self.assertEqual(self.put_calls, [])

    def test_empty_before_output_produces_zero_puts(self):
        before = self._write("before.json", "")
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 1)
        self.assertFalse(exists)
        self.assertEqual(self.put_calls, [])

    def test_malformed_before_produces_zero_puts(self):
        before = self._write("before.json", "{not-json")
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 1)
        self.assertFalse(exists)
        self.assertEqual(self.put_calls, [])

    def test_sid_content_conflict_produces_zero_puts(self):
        before_doc = before_policy()
        conflicting = guard("DenyHostAgentDeletion",
                            Action=["s3:DeleteObjectVersion"])
        before_doc["Statement"].append(conflicting)
        before = self._write("before.json", before_doc)
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 1)
        self.assertFalse(exists)
        self.assertEqual(self.put_calls, [])

    def test_guards_validated_by_content_not_sid_only(self):
        # Same six Sids but one statement flipped to Allow, one
        # missing Resource, one extra Sid: all abort with zero puts.
        mutations = []
        flipped = approved_guards()
        flipped["Statement"][0] = guard(flipped["Statement"][0]["Sid"],
                                        Effect="Allow")
        mutations.append(flipped)
        missing_resource = approved_guards()
        broken = dict(missing_resource["Statement"][1])
        broken.pop("Resource")
        missing_resource["Statement"][1] = broken
        mutations.append(missing_resource)
        extra = approved_guards()
        extra["Statement"].append(guard("DenySomethingElse"))
        mutations.append(extra)
        short = approved_guards()
        short["Statement"] = short["Statement"][:-1]
        mutations.append(short)
        for index, doc in enumerate(mutations):
            with self.subTest(mutation=index):
                self.put_calls.clear()
                before = self._write("before.json", before_policy())
                approved = self._write("guards.json", doc)
                rc, exists = self._run_chain(before, approved)
                self.assertEqual(rc, 1)
                self.assertFalse(exists)
                self.assertEqual(self.put_calls, [])

    def test_repo_reference_matches_embedded_canonical(self):
        doc = approved_guards()
        rows = {row["Sid"]: row for row in doc["Statement"]}
        for sid in guards.REQUIRED_SIDS:
            self.assertEqual(rows[sid], guards.APPROVED_GUARDS_BY_SID[sid])
        self.assertEqual([row["Sid"] for row in guards.validate_guards(doc)],
                         list(guards.REQUIRED_SIDS))

    def test_weakened_guards_produce_zero_puts(self):
        mutations = []
        changed_action = approved_guards()
        changed_action["Statement"][0] = guard(
            "DenyForeignHostAgentWriter", Action=["s3:DeleteObject"])
        mutations.append(("guards", changed_action))
        foreign_resource = approved_guards()
        foreign_resource["Statement"][1] = guard(
            "DenyNonConditionalHostAgentWrite",
            Resource=["arn:aws:s3:::" + BUCKET + "/other-host/claims/*",
                      "arn:aws:s3:::" + BUCKET + "/other-host/receipts/*"])
        mutations.append(("guards", foreign_resource))
        dropped_condition = approved_guards()
        row = dict(dropped_condition["Statement"][2])
        row.pop("Condition")
        dropped_condition["Statement"][2] = row
        mutations.append(("guards", dropped_condition))
        weakened_condition = approved_guards()
        weakened_condition["Statement"][2] = guard(
            "DenyUnencryptedHostAgentWrite",
            Condition={"StringEquals": {
                "s3:x-amz-server-side-encryption": "AES256"}})
        mutations.append(("guards", weakened_condition))
        empty_action = approved_guards()
        empty_action["Statement"][3] = guard("DenyHostAgentDeletion", Action={})
        mutations.append(("guards", empty_action))
        false_resource = approved_guards()
        false_resource["Statement"][4] = guard(
            "DenyHostAgentSlotOverwrite", Resource=False)
        mutations.append(("guards", false_resource))
        # The same malformed shapes in the *previous* policy are also
        # never preserved-trusted: strict previous validation aborts.
        bad_previous_action = before_policy()
        bad_previous_action["Statement"][0] = dict(
            bad_previous_action["Statement"][0], Action={})
        mutations.append(("before", bad_previous_action))
        bad_previous_resource = before_policy()
        bad_previous_resource["Statement"][0] = dict(
            bad_previous_resource["Statement"][0], Resource=False)
        mutations.append(("before", bad_previous_resource))
        for label, doc in mutations:
            with self.subTest(mutation=label,
                              sid=doc["Statement"][0].get("Sid")
                              if doc.get("Statement") else None):
                self.put_calls.clear()
                merged = self.root / "merged.json"
                if merged.exists():
                    merged.unlink()
                before_doc = doc if label == "before" else before_policy()
                guards_doc = doc if label == "guards" else approved_guards()
                rc, exists = self._run_chain(
                    self._write("before.json", before_doc),
                    self._write("guards.json", guards_doc))
                self.assertEqual(rc, 1)
                self.assertFalse(exists)
                self.assertEqual(self.put_calls, [])

    def test_access_denied_stdout_empty_statement_and_broken_json_zero_puts(self):
        cases = [
            # get-bucket-policy failed but stdout was captured anyway.
            "An error occurred (AccessDenied) when calling the "
            "GetBucketPolicy operation: Access Denied\n",
            "",
            "{not-json",
            json.dumps({"Version": "2012-10-17", "Statement": []}),
            json.dumps({"Version": "2012-10-17", "Statement": [
                {"Sid": "X", "Effect": "Allow", "Action": {},
                 "Resource": ["arn:aws:s3:::b/*"]}]}),
            json.dumps({"Version": "2012-10-17", "Statement": [
                {"Sid": "X", "Effect": "Allow", "Action": ["s3:GetObject"],
                 "Resource": False}]}),
        ]
        for index, raw in enumerate(cases):
            with self.subTest(case=index):
                self.put_calls.clear()
                merged = self.root / "merged.json"
                if merged.exists():
                    merged.unlink()
                rc, exists = self._run_chain(
                    self._write("before.json", raw),
                    self._write("guards.json", approved_guards()))
                self.assertEqual(rc, 1)
                self.assertFalse(exists)
                self.assertEqual(self.put_calls, [])

    def test_lost_put_ack_is_unknown_until_readback(self):
        merged = guards.merge_guards(before_policy(), approved_guards())
        stored = copy.deepcopy(merged)  # put materialized, ACK lost

        def fake_put_lost_ack():
            raise TimeoutError("ack-lost")

        with self.assertRaises(TimeoutError):
            fake_put_lost_ack()
        # No PASS may be claimed from the lost ACK alone: only a
        # readback matching the merged document verifies it, and the
        # still-old policy readback does not.
        self.assertTrue(guards.verify_readback(merged, stored))
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged, before_policy())

    def test_already_present_identical_guards_merge_idempotently(self):
        before_doc = before_policy()
        before_doc["Statement"] += [guard(sid)
                                      for sid in guards.REQUIRED_SIDS]
        before = self._write("before.json", before_doc)
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 0)
        merged = json.loads((self.root / "merged.json").read_text())
        self.assertEqual(len(merged["Statement"]), 7)

    def test_verify_readback_rejects_mismatch(self):
        merged = guards.merge_guards(before_policy(), approved_guards())
        readback = copy.deepcopy(merged)
        readback["Statement"] = readback["Statement"][:-1]
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged, readback)
        # Statement order alone is not a mismatch.
        reordered = copy.deepcopy(merged)
        reordered["Statement"] = list(reversed(reordered["Statement"]))
        self.assertTrue(guards.verify_readback(merged, reordered))

    def test_signer_doc_chains_exclusive_temp_and_no_fallback(self):
        doc = (ROOT / "docs/host-agent-signer-accreditation.md").read_text(
            encoding="utf-8")
        section = doc.split("### 1.3")[1].split("**Evidencia §1.3**")[0]
        self.assertIn("mktemp -d", section)
        self.assertNotIn("||\n    printf", section)
        self.assertNotIn("printf '{\"Version\"", section)
        # The put is chained after the merge tool, in the same
        # exclusive directory, with readback verification after it.
        merge_at = section.index("host_agent_bucket_guards.py merge")
        put_at = section.index("put-bucket-policy")
        verify_at = section.index("host_agent_bucket_guards.py verify")
        self.assertLess(merge_at, put_at)
        self.assertLess(put_at, verify_at)
        self.assertIn("aws s3api put-bucket-policy", section)
        self.assertIn("merge_rc=0", section)
        self.assertIn("cero puts", section)
        self.assertIn('[ -s "$WORK/before.json" ]', section)
        self.assertIn("STOP", section)
        # Lost put ACK: DESCONOCIDO until readback, never an
        # unconditional "policy intact" claim.
        self.assertIn("DESCONOCIDO", section)
        self.assertIn("PUT_STATE=unknown", section)
        self.assertNotIn("la política queda intacta", section)
        self.assertIn("infra/iam/bakata-host-agent-bucket-guards.approved.json",
                      section)


if __name__ == "__main__":
    unittest.main()
