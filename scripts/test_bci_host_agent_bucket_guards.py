"""Offline tests: bucket Deny merge must fail closed with zero puts.

The signer procedure chains get-bucket-policy -> merge -> put ->
readback in an exclusive temp directory. These tests drive the
merge tool itself with the failure shapes the dictamen requires
(AccessDenied-style missing read, empty output, Sid content
conflict) and prove the chained put callback is never reached:
the tool exits non-zero and writes no merged file.
"""
import contextlib
import copy
import datetime as dt
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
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

    def test_merge_stdout_emits_merged_and_never_an_error_payload(self):
        # Descriptor-custody variant: success emits ONLY the merged
        # document on stdout (the caller writes it through an
        # already-opened descriptor); failure emits nothing on
        # stdout (the error goes to stderr) and returns 1.
        before = self._write("before.json", before_policy())
        approved = self._write("guards.json", approved_guards())
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            rc = guards.main(["merge-stdout", "--before", str(before),
                              "--guards", str(approved)])
        self.assertEqual(rc, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(json.loads(stdout.getvalue()),
                         guards.merge_guards(before_policy(),
                                             approved_guards()))
        bad = self._write("bad.json", "{}")
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            rc = guards.main(["merge-stdout", "--before", str(bad),
                              "--guards", str(approved)])
        self.assertEqual(rc, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("error", stderr.getvalue())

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

    def test_validate_guards_direct_rejects_bare_list_and_id(self):
        # MEDIUM: validate_guards is strict in direct calls exactly
        # as through the CLI loader -- only {"Version","Statement"}.
        doc = approved_guards()
        self.assertEqual(len(guards.validate_guards(doc)), 6)
        for label, bad in (
                ("bare-list", doc["Statement"]),
                ("with-id", dict(doc, Id="some-id")),
                ("without-version",
                 {"Statement": doc["Statement"]}),
                ("wrong-version",
                 dict(doc, Version="2008-10-17"))):
            with self.subTest(case=label):
                with self.assertRaises(guards.BucketGuardError):
                    guards.validate_guards(bad)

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

    def test_duplicate_statement_key_produces_zero_puts_and_preserves_before(self):
        # Two top-level `Statement` fields: a lenient parser keeps
        # only the last list and would drop the Deny (and make the
        # readback PASS over the truncated merged policy). The
        # strict parser must abort: zero puts, no merged file, and
        # the previous document byte-for-byte intact.
        deny = guard("DenyHostAgentDeletion")
        allow = {"Sid": "ExistingAllow", "Effect": "Allow",
                 "Principal": {"AWS": "arn:aws:iam::765761474007:role/Control"},
                 "Action": ["s3:GetObject"],
                 "Resource": ["arn:aws:s3:::" + BUCKET + "/other/*"]}
        raw = (
            '{"Version":"2012-10-17","Statement":['
            + json.dumps(deny) + "],"
            '"Statement":[' + json.dumps(allow) + "]}")
        before = self._write("before.json", raw)
        original = before.read_bytes()
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 1)
        self.assertFalse(exists)
        self.assertEqual(self.put_calls, [])
        self.assertEqual(before.read_bytes(), original)
        # The same rejection applies to a duplicated key nested
        # inside a statement (two Sid fields).
        nested = (
            '{"Version":"2012-10-17","Statement":[{"Sid":"X",'
            '"Sid":"DenyHostAgentDeletion","Effect":"Deny",'
            '"Principal":"*","Action":"s3:PutObject",'
            '"Resource":"arn:aws:s3:::' + BUCKET + "/" + PREFIX
            + 'claims/*"}]}')
        before2 = self._write("before2.json", nested)
        rc, exists = self._run_chain(before2, approved)
        self.assertEqual(rc, 1)
        self.assertFalse(exists)
        self.assertEqual(self.put_calls, [])

    def test_duplicate_key_in_readback_is_not_pass(self):
        merged = guards.merge_guards(before_policy(), approved_guards())
        good = json.dumps(merged)
        # Readback with a duplicated Statement key (last one wins
        # under a lenient parser and would PASS) must be rejected.
        dup = good[:-1] + ',"Statement":[]}'
        with self.assertRaises(ValueError):
            guards.strict_json_loads(dup)
        readback = self._write("readback.json", dup)
        merged_path = self._write("merged.json", merged)
        rc = guards.main(["verify", "--merged", str(merged_path),
                          "--readback", str(readback)])
        self.assertEqual(rc, 1)

    def test_not_principal_exactly_one_required(self):
        cases = []
        both = before_policy()
        both["Statement"][0] = dict(both["Statement"][0],
                                    NotPrincipal={"AWS": "*"})
        cases.append(both)
        neither = before_policy()
        row = dict(neither["Statement"][0])
        row.pop("Principal")
        neither["Statement"][0] = row
        cases.append(neither)
        bad_form = before_policy()
        bad_form["Statement"][0] = dict(bad_form["Statement"][0],
                                        Principal={"AWS": []})
        cases.append(bad_form)
        bad_form2 = before_policy()
        bad_form2["Statement"][0] = dict(bad_form2["Statement"][0],
                                         NotPrincipal=123)
        bad_form2["Statement"][0].pop("Principal")
        cases.append(bad_form2)
        for index, doc in enumerate(cases):
            with self.subTest(case=index):
                self.put_calls.clear()
                merged = self.root / "merged.json"
                if merged.exists():
                    merged.unlink()
                rc, exists = self._run_chain(
                    self._write("before.json", doc),
                    self._write("guards.json", approved_guards()))
                self.assertEqual(rc, 1)
                self.assertFalse(exists)
                self.assertEqual(self.put_calls, [])
        # A valid NotPrincipal-only previous statement merges fine.
        ok = before_policy()
        row = dict(ok["Statement"][0])
        row.pop("Principal")
        row["NotPrincipal"] = {"AWS": "arn:aws:iam::765761474007:role/Other"}
        ok["Statement"][0] = row
        rc, exists = self._run_chain(
            self._write("before.json", ok),
            self._write("guards.json", approved_guards()))
        self.assertEqual(rc, 0)
        self.assertTrue(exists)

    def test_policy_id_preserved_and_verified_in_readback(self):
        before_doc = before_policy()
        before_doc["Id"] = "bakata-bucket-policy-1"
        before = self._write("before.json", before_doc)
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 0)
        self.assertEqual(self.put_calls, [1])
        merged = json.loads((self.root / "merged.json").read_text())
        self.assertEqual(merged["Id"], "bakata-bucket-policy-1")
        # Readback must carry the same Id; a changed/missing Id is
        # not a PASS even when every statement matches.
        self.assertTrue(guards.verify_readback(merged, copy.deepcopy(merged)))
        changed = copy.deepcopy(merged)
        changed["Id"] = "different-id"
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged, changed)
        missing = copy.deepcopy(merged)
        missing.pop("Id")
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged, missing)
        # An invalid Id type aborts before any put.
        self.put_calls.clear()
        bad = before_policy()
        bad["Id"] = ["not-a-string"]
        rc, exists = self._run_chain(
            self._write("before.json", bad),
            self._write("guards.json", approved_guards()))
        self.assertEqual(rc, 1)
        self.assertEqual(self.put_calls, [])
        # No Id before -> no Id in merged, and a readback inventing
        # one is a mismatch.
        merged_no_id = guards.merge_guards(before_policy(),
                                           approved_guards())
        self.assertNotIn("Id", merged_no_id)
        invented = copy.deepcopy(merged_no_id)
        invented["Id"] = "invented"
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged_no_id, invented)

    def test_previous_statement_without_sid_preserved_and_verified(self):
        # ALTA-7: a valid Sid-less previous statement is preserved
        # intact (not rejected) and the readback comparison is the
        # complete canonical multiset, so dropping/altering the
        # Sid-less statement is a mismatch a Sid-set check would miss.
        before_doc = {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow",
             "Principal": {"AWS": "arn:aws:iam::765761474007:role/Control"},
             "Action": ["s3:GetObject"],
             "Resource": ["arn:aws:s3:::" + BUCKET + "/other/*"]},
        ]}
        before = self._write("before.json", before_doc)
        approved = self._write("guards.json", approved_guards())
        rc, exists = self._run_chain(before, approved)
        self.assertEqual(rc, 0)
        self.assertEqual(self.put_calls, [1])
        merged = json.loads((self.root / "merged.json").read_text())
        self.assertNotIn("Sid", merged["Statement"][0])
        self.assertEqual(merged["Statement"][0], before_doc["Statement"][0])
        self.assertEqual(len(merged["Statement"]), 7)
        self.assertTrue(guards.verify_readback(merged, copy.deepcopy(merged)))
        dropped = copy.deepcopy(merged)
        dropped["Statement"] = dropped["Statement"][1:]
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged, dropped)
        altered = copy.deepcopy(merged)
        altered["Statement"][0] = dict(
            altered["Statement"][0],
            Resource=["arn:aws:s3:::" + BUCKET + "/foreign/*"])
        with self.assertRaises(guards.BucketGuardError):
            guards.verify_readback(merged, altered)

    def test_approved_guards_reference_must_match_complete_document(self):
        # ALTA-7: the approved reference is Version+Statement ONLY;
        # an arbitrary Id (previously ignored) or extra/missing
        # top-level key aborts with zero puts.
        mutations = []
        with_id = approved_guards()
        with_id["Id"] = "arbitrary-id"
        mutations.append(with_id)
        with_extra = approved_guards()
        with_extra["Extra"] = True
        mutations.append(with_extra)
        without_version = approved_guards()
        without_version.pop("Version")
        mutations.append(without_version)
        for index, doc in enumerate(mutations):
            with self.subTest(mutation=index):
                self.put_calls.clear()
                merged = self.root / "merged.json"
                if merged.exists():
                    merged.unlink()
                rc, exists = self._run_chain(
                    self._write("before.json", before_policy()),
                    self._write("guards.json", doc))
                self.assertEqual(rc, 1)
                self.assertFalse(exists)
                self.assertEqual(self.put_calls, [])

    def test_compare_detects_drift_for_exclusive_window(self):
        # ALTA-6 helper: full-document identity for the pre-put
        # re-read; any drift (statement or Id) is not identical.
        before_doc = before_policy()
        before_doc["Id"] = "policy-1"
        self.assertTrue(guards.documents_identical(
            before_doc, copy.deepcopy(before_doc)))
        drifted = copy.deepcopy(before_doc)
        drifted["Statement"][0] = dict(drifted["Statement"][0], Effect="Deny")
        self.assertFalse(guards.documents_identical(before_doc, drifted))
        drifted_id = copy.deepcopy(before_doc)
        drifted_id["Id"] = "policy-2"
        self.assertFalse(guards.documents_identical(before_doc, drifted_id))
        before = self._write("before.json", before_doc)
        reread = self._write("reread.json", drifted)
        self.assertEqual(guards.main(
            ["compare", "--before", str(before),
             "--reread", str(reread)]), 1)
        same = self._write("same.json", before_doc)
        self.assertEqual(guards.main(
            ["compare", "--before", str(before),
             "--reread", str(same)]), 0)

    def test_signer_doc_chains_exclusive_temp_and_no_fallback(self):
        doc = (ROOT / "docs/host-agent-signer-accreditation.md").read_text(
            encoding="utf-8")
        section = doc.split("### 1.3")[1].split("**Evidencia §1.3**")[0]
        # ALTA-6: evidence is preserved in DENY_EVIDENCE_DIR -- no
        # temporary directory is trap-deleted away at exit.
        self.assertIn("DENY_EVIDENCE_DIR", section)
        self.assertNotIn("mktemp -d", section)
        self.assertNotIn("trap 'rm -rf", section)
        self.assertIn('WORK="$DENY_EVIDENCE_DIR"', section)
        self.assertNotIn("||\n    printf", section)
        self.assertNotIn("printf '{\"Version\"", section)
        # The put is chained after the merge tool, in the same
        # exclusive directory, with readback verification after it.
        merge_at = section.index("merge-stdout")
        put_at = section.index("put-bucket-policy")
        verify_at = section.index("verify_readback")
        self.assertLess(merge_at, put_at)
        self.assertLess(put_at, verify_at)
        self.assertIn("aws s3api put-bucket-policy", section)
        self.assertIn("merge_rc=0", section)
        self.assertIn("cero puts", section)
        self.assertIn('fetch_evidence "before.json"', section)
        self.assertIn("STOP", section)
        # Lost put ACK: DESCONOCIDO until readback, never an
        # unconditional "policy intact" claim.
        self.assertIn("DESCONOCIDO", section)
        self.assertIn("PUT_STATE=unknown", section)
        self.assertNotIn("la política queda intacta", section)
        self.assertIn("infra/iam/bakata-host-agent-bucket-guards.approved.json",
                      section)
        # Strict duplicate-key parser, exactly-one principal and
        # preserved Id are part of the §1.3 fail-closed contract.
        self.assertIn("claves JSON duplicadas", section + doc)
        self.assertIn("object_pairs_hook", section + doc)
        self.assertIn("exactamente uno de `Principal`/`NotPrincipal`",
                      section + doc)
        self.assertIn("se preserva en el merged", section + doc)
        # ALTA-6: exclusive-writer window (no CAS on PutBucketPolicy):
        # named owner + ticket, IaC writers frozen, snapshot+hash,
        # full-document re-read/compare JUST BEFORE the put, and the
        # window released only after the readback verdict.
        self.assertIn("escritor exclusivo", section)
        self.assertIn("DENY_WINDOW_OWNER", section)
        self.assertIn("DENY_WINDOW_TICKET", section)
        self.assertIn("IaC", section)
        self.assertIn("tiene CAS", section)
        self.assertIn("BEFORE_SHA256", section)
        compare_at = section.index("documents_identical")
        self.assertLess(compare_at, put_at)
        self.assertLess(put_at, verify_at)
        self.assertLess(verify_at,
                        section.index("ventana escritor-exclusivo liberada"))
        # Freeze attestation linked to policy+owner+ticket+freeze is
        # required BEFORE the first get and reconfirmed JUST BEFORE
        # the put; snapshots/reread/readback hashes are preserved.
        self.assertIn("DENY_FREEZE_ATTESTATION_FILE", section)
        self.assertIn("check_freeze_attestation", section)
        first_get_at = section.index('fetch_evidence "before.json"')
        self.assertLess(section.index("check_freeze_attestation ||"),
                        first_get_at)
        self.assertLess(compare_at, section.rindex(
            "check_freeze_attestation ||"))
        self.assertIn("before.json.sha256", section)
        self.assertIn("before-reread.json.sha256", section)
        self.assertIn("after.json.sha256", section)
        # ALTA-4: ONE attestation conserved (bytes+hash in the
        # expediente) governs the whole attempt: captured once
        # before the first get, reconfirmed pre-put AND at the
        # verdict after the readback verify. A distinct valid
        # attestation in a later check aborts (behavioral below).
        self.assertIn("capture_freeze_attestation", section)
        self.assertIn(
            "DENY_FREEZE_ATTESTATION_SHA256=$(capture_freeze_attestation)",
            section)
        self.assertIn("freeze-attestation.json", section)
        self.assertLess(section.index("capture_freeze_attestation) ||"),
                        first_get_at)
        check_calls = [m.start() for m in re.finditer(
            re.escape("check_freeze_attestation ||"), section)]
        self.assertGreaterEqual(len(check_calls), 3)
        self.assertLess(check_calls[0], first_get_at)
        self.assertLess(compare_at, check_calls[1])
        self.assertLess(check_calls[1], put_at)
        self.assertLess(verify_at, check_calls[-1])
        self.assertLess(check_calls[-1],
                        section.index("ventana escritor-exclusivo liberada"))
        # ALTA-4: the evidence directory is NEW and exclusive
        # (mkdirat without -p, private mode), never reused.
        self.assertIn("os.mkdir(base, 0o700, dir_fd=parent_fd)", section)
        self.assertNotIn("mkdir -m 0700 --", section)
        self.assertNotIn("mkdir -p --", section)
        # ALTA-4: every evidence destination (initial, merged,
        # reread, readback) is reserved before the first get and
        # re-cotejado just before the put.
        reserve_loop = ("for evidence_file in before.json merged.json "
                        "before-reread.json after.json")
        self.assertIn(reserve_loop, section)
        self.assertLess(section.index(reserve_loop), first_get_at)
        self.assertLess(compare_at, section.rindex(reserve_loop))
        self.assertLess(section.rindex(reserve_loop), put_at)
        # MEDIUM (Deny): the destination is resolved and anchored
        # inside ONE python process (no shell $(realpath ...) line
        # transport, no by-name mkdir/test/stat chain) and
        # validated OUTSIDE any Git worktree BEFORE the expediente
        # is created (mkdirat relative to the anchored parent);
        # evidence AND hash files are reserved exclusively
        # (O_EXCL); the freeze reconfirmation reads the CONSERVED
        # hash copy and is the LAST control before the put; an
        # unaccreditable readback hash is DESCONOCIDO without PASS.
        self.assertNotIn("$(realpath -m --", section)
        self.assertLess(section.index("_anchored_parent"),
                        section.index("os.mkdir(base, 0o700"))
        self.assertLess(section.index("os.mkdir(base, 0o700"),
                        first_get_at)
        self.assertIn("os.O_CREAT | os.O_EXCL", section)
        self.assertIn("before.json.sha256 before-reread.json.sha256 "
                      "after.json.sha256", section)
        self.assertIn('"freeze-attestation.json.sha256"', section)
        # ALTA-5: TRIPLE fixation -- the hash captured at window
        # open is passed into every reconfirmation and must equal
        # the conserved copy (argv 6) and the verified bytes; the
        # captured snapshot hash likewise pins its conserved copy.
        self.assertIn('"$DENY_FREEZE_ATTESTATION_SHA256"', section)
        self.assertIn("captured != expected", section)
        self.assertIn('[ "$BEFORE_SHA256" = "$CONSERVED_BEFORE_SHA256" ]',
                      section)
        self.assertIn("CONSERVED_BEFORE_SHA256", section)
        self.assertLess(section.rindex(reserve_loop), check_calls[1])
        self.assertLess(check_calls[1], put_at)
        self.assertIn("el readback no pudo leerse/hash/conservarse "
                      "por descriptor", section)
        self.assertIn("el readback no puede acreditarse", section)
        # ALTA-5/ALTA-1: the ANCHORED identities govern the whole
        # procedure (created-dir device+inode/uid and attestation
        # origin device+inode, captured in the single anchor
        # process and recotejado at the fd-3 bridge and at every
        # attestation reconfirmation); every reservation/write goes
        # through the no-symlink regular-file helpers; the PASS
        # reverifies the conserved readback/hash pair and the
        # pinned merged object from the expediente. No by-name stat
        # of the evidence path accredits the bridge any more.
        self.assertIn("DENY_CREATED_DEV", section)
        self.assertIn("DENY_CREATED_INO", section)
        self.assertIn("DENY_CREATED_UID", section)
        self.assertIn("DENY_ATTEST_DEV", section)
        self.assertIn("DENY_ATTEST_INO", section)
        self.assertIn("O_DIRECTORY", section)
        self.assertIn("_read_origin", section)
        self.assertNotIn("os.stat(sys.argv[1])", section)
        self.assertLess(section.index("os.mkdir(base, 0o700"),
                        section.index("DENY_CREATED_DEV"))
        self.assertIn("reserve_exclusive_file", section)
        self.assertIn("assert_regular_not_link", section)
        # ALTA-1/2 (custody by descriptor): the expedition is
        # anchored to fd 3 once, every evidence operation is a
        # dir_fd-relative O_NOFOLLOW open cotejado by the reserved
        # device+inode identity, the destination/attestation are
        # resolved+anchored inside ONE python process (zero shell
        # realpath calls, no line transport), the merged bytes are
        # captured into MERGED_CONTENT (sentinel-preserved, byte
        # for byte) before the last freeze check and handed to the
        # put from that variable, and the verdict reads
        # merged/readback/hash in one descriptor pass.
        self.assertIn('exec 3<"$DENY_EVIDENCE_DIR"', section)
        self.assertIn("dir_fd=3", section)
        self.assertIn("O_NOFOLLOW", section)
        self.assertIn("DENY_FD_INO", section)
        self.assertEqual(section.count("realpath -m --"), 0)
        self.assertIn(
            "MERGED_CONTENT=$(capture_merged_content && printf 'X')",
            section)
        self.assertIn("MERGED_CONTENT=${MERGED_CONTENT%X}", section)
        self.assertIn('--policy "$MERGED_CONTENT"', section)
        self.assertNotIn("--policy \"file://$WORK/merged.json\"", section)
        self.assertNotIn('sha256sum -- "$WORK/', section)
        self.assertLess(
            section.index(
                "MERGED_CONTENT=$(capture_merged_content && printf 'X')"),
            check_calls[1])
        self.assertLess(check_calls[1],
                        section.index('--policy "$MERGED_CONTENT"'))
        self.assertIn("verdict_preserved", section)
        self.assertLess(put_at, section.index("verdict_preserved"))
        self.assertIn("MERGED_SHA256", section)
        self.assertIn("CONSERVED_AFTER_SHA256", section)
        self.assertIn("AFTER_RECHECK_SHA256", section)
        self.assertIn("MERGED_PASS_SHA256", section)
        self.assertLess(section.index("CONSERVED_AFTER_SHA256"),
                        section.index('echo "PASS'))
        # ALTA-1 (dictamen fab88039): BOTH paths anchored+validated
        # BEFORE the expediente is created (the attestation origin
        # is anchored first in the anchor process, its content
        # validated there -- an invalid origin means the expediente
        # is never created); NO lexical normalization anywhere
        # (".." components rejected, the exact argv path walked by
        # descriptor is the single interpretation the fd-3 bridge
        # opens); creation custody is verified ON the anchored
        # descriptors; and the created identity's FIRST datum is
        # the fstat of the directory opened immediately after
        # mkdirat relative to the anchored parent (never a by-name
        # stat first), cotejado against the parent entry read via
        # getdents (scandir on a dup of the anchored parent).
        self.assertNotIn("os.path.normpath", section)
        self.assertIn('part in ("", ".", "..")', section)
        self.assertLess(section.index("_anchored_parent(sys.argv[2])"),
                        section.index("os.mkdir(base, 0o700"))
        self.assertLess(section.index("_anchored_parent(sys.argv[1])"),
                        section.index("os.mkdir(base, 0o700"))
        self.assertIn("_custody(current)", section)
        self.assertIn("_custody(parent_fd)", section)
        self.assertIn("os.scandir(scan_fd)", section)
        self.assertNotIn("os.stat(base", section)
        self.assertLess(section.index("os.mkdir(base, 0o700"),
                        section.index("created_fd = os.open(base"))
        self.assertLess(section.index("info = os.fstat(created_fd)"),
                        section.index(
                            "_entry_inode(parent_fd, base) != info.st_ino"))

    @unittest.skipUnless(os.name == "posix",
                         "Deny shell procedure needs POSIX bash/aws stub")
    def test_deny_block_freeze_attestation_and_preserved_evidence(self):
        # ALTA-6 behavioral: run the documented §1.3 block with a
        # stubbed aws. (1) Expired attestation aborts BEFORE the
        # first get (zero aws calls, zero puts). (2) A valid
        # attestation runs the full chain and PRESERVES snapshot +
        # reread + readback and their hashes in the evidence dir.
        # (3) An attestation expiring between reread and put aborts
        # with zero puts while the prior evidence remains.
        bash = shutil.which("bash")
        if not bash or not shutil.which("sha256sum"):
            self.skipTest("bash/sha256sum unavailable on this host")
        doc = (ROOT / "docs/host-agent-signer-accreditation.md").read_text(
            encoding="utf-8")
        anchor = doc.index("DENY_WINDOW_OWNER=")
        block_start = doc.rindex("```bash", 0, anchor)
        block_end = doc.index("```", anchor)
        script = doc[block_start + len("```bash\n"):block_end]
        base = Path(tempfile.mkdtemp())
        stub_bin = base / "bin"
        stub_bin.mkdir()
        stub = stub_bin / "aws"
        stub.write_text(
            "import datetime as dt, json, os, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "log = pathlib.Path(os.environ['STUB_LOG'])\n"
            "state = pathlib.Path(os.environ['STUB_STATE'])\n"
            "op = args[args.index('s3api') + 1]\n"
            "log.write_text(log.read_text() + op + '\\n')\n"
            "if op == 'get-bucket-policy':\n"
            "    gets_file = pathlib.Path(os.environ['STUB_GETS_FILE'])\n"
            "    gets = int(gets_file.read_text() or '0') + 1\n"
            "    gets_file.write_text(str(gets))\n"
            "    if gets >= 2 and os.environ.get('STUB_EXPIRE_ON_REREAD') == '1':\n"
            "        p = pathlib.Path(os.environ['DENY_FREEZE_ATTESTATION_FILE'])\n"
            "        row = json.loads(p.read_text())\n"
            "        row['window_end_utc'] = '2020-01-01T00:00:00Z'\n"
            "        p.write_text(json.dumps(row))\n"
            "    if gets >= 2 and os.environ.get('STUB_SWAP_ATTESTATION') == '1':\n"
            "        p = pathlib.Path(os.environ['DENY_FREEZE_ATTESTATION_FILE'])\n"
            "        row = json.loads(p.read_text())\n"
            "        row['window_end_utc'] = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')\n"
            "        p.write_text(json.dumps(row))\n"
            "    if gets >= 2 and os.environ.get('STUB_BREAK_AFTER') == '1':\n"
            "        after = pathlib.Path(os.environ['DENY_EVIDENCE_DIR']) / 'after.json'\n"
            "        if after.is_file():\n"
            "            after.unlink()\n"
            "        after.mkdir(exist_ok=True)\n"
            "    if gets >= 2 and os.environ.get('STUB_TAMPER_CONSERVED_BEFORE') == '1':\n"
            "        p = pathlib.Path(os.environ['DENY_EVIDENCE_DIR']) / 'before.json.sha256'\n"
            "        p.write_text('0' * 64 + '  before.json\\n')\n"
            "    if gets >= 3 and os.environ.get('STUB_BREAK_AFTER_HASH') == '1':\n"
            "        h = pathlib.Path(os.environ['DENY_EVIDENCE_DIR']) / 'after.json.sha256'\n"
            "        if h.is_file():\n"
            "            h.unlink()\n"
            "        h.mkdir(exist_ok=True)\n"
            "    if gets >= 2 and os.environ.get('STUB_SYMLINK_TARGET'):\n"
            "        t = pathlib.Path(os.environ['DENY_EVIDENCE_DIR']) / os.environ['STUB_SYMLINK_TARGET']\n"
            "        v = pathlib.Path(os.environ['STUB_VICTIM'])\n"
            "        if t.is_symlink() or t.exists():\n"
            "            t.unlink()\n"
            "        t.symlink_to(v)\n"
            "    if os.environ.get('STUB_SWAP_AT_GET') and gets == int(os.environ['STUB_SWAP_AT_GET']):\n"
            "        t = pathlib.Path(os.environ['DENY_EVIDENCE_DIR']) / os.environ['STUB_SWAP_TARGET']\n"
            "        v = pathlib.Path(os.environ['STUB_VICTIM'])\n"
            "        if t.is_symlink() or t.exists():\n"
            "            t.unlink()\n"
            "        if os.environ.get('STUB_SWAP_MODE') == 'replace':\n"
            "            t.write_text('substituted-content\\n')\n"
            "        else:\n"
            "            t.symlink_to(v)\n"
            "    sys.stdout.write(state.read_text())\n"
            "elif op == 'put-bucket-policy':\n"
            "    policy = args[args.index('--policy') + 1]\n"
            "    content = pathlib.Path(policy[7:]).read_bytes() if policy.startswith('file://') else policy.encode('utf-8', 'surrogateescape')\n"
            "    put_file = os.environ.get('STUB_PUT_FILE')\n"
            "    if put_file:\n"
            "        pathlib.Path(put_file).write_bytes(content)\n"
            "    state.write_bytes(content)\n"
            "else:\n"
            "    raise SystemExit(9)\n",
            encoding="utf-8")
        stub.write_text("#!" + sys.executable + "\n" + stub.read_text(
            encoding="utf-8"), encoding="utf-8")
        os.chmod(stub, 0o755)
        # python3 wrapper double (ALTA-1): inert unless
        # STUB_SWAP_AFTER_ANCHOR is set, in which case after the
        # FIRST python3 call (the anchor process, which creates
        # the expediente) it substitutes the just-created evidence
        # directory by a symlink to a victim directory -- the
        # expediente-sustituido-entre-mkdir-y-open double.
        (stub_bin / "python3").write_text(
            "#!/bin/sh\n"
            "if [ -n \"$STUB_SWAP_AFTER_ANCHOR\" ] && "
            "[ ! -f \"$STUB_ANCHOR_MARKER\" ]; then\n"
            "  \"$REAL_PYTHON3\" \"$@\"; rc=$?\n"
            "  : > \"$STUB_ANCHOR_MARKER\"\n"
            "  if [ \"$rc\" -eq 0 ]; then\n"
            "    mv \"$DENY_EVIDENCE_DIR\" "
            "\"$DENY_EVIDENCE_DIR.away\" && "
            "ln -s \"$STUB_VICTIM_DIR\" \"$DENY_EVIDENCE_DIR\"\n"
            "  fi\n"
            "  exit $rc\n"
            "fi\n"
            "exec \"$REAL_PYTHON3\" \"$@\"\n", encoding="utf-8")
        os.chmod(stub_bin / "python3", 0o755)
        before_doc = before_policy()
        before_doc["Id"] = "evidence-test"

        def run_case(label, *, expire_before, expire_on_reread,
                     swap_attestation=False, break_after=False,
                     evidence_preexists=False,
                     tamper_conserved_before=False,
                     break_after_hash=False, evidence_in_git=False,
                     symlink_target=None, swap_at_get=None,
                     swap_target=None, swap_mode="symlink",
                     evidence_parent_symlink=False,
                     swap_after_anchor=False,
                     attestation_symlink=False,
                     attestation_parent_symlink=False,
                     evidence_dotdot=False,
                     attestation_dotdot=False,
                     evidence_parent_mode=None):
            case = base / label
            case.mkdir()
            evidence = case / "evidence"
            if evidence_parent_symlink:
                real_parent = case / "real-parent"
                real_parent.mkdir()
                (case / "linked-parent").symlink_to(
                    real_parent, target_is_directory=True)
                evidence = case / "linked-parent" / "evidence"
            if evidence_in_git:
                repo = case / "repo"
                (repo / ".git").mkdir(parents=True)
                evidence = repo / "evidence"
            if evidence_dotdot:
                (case / "sub").mkdir()
                evidence = case / "sub" / ".." / "evidence"
            if evidence_parent_mode is not None:
                os.chmod(case, evidence_parent_mode)
            if evidence_preexists:
                evidence.mkdir()
            state = case / "policy.json"
            state.write_text(json.dumps(before_doc), encoding="utf-8")
            log = case / "aws.log"
            log.write_text("", encoding="utf-8")
            gets_file = case / "gets.txt"
            gets_file.write_text("0", encoding="utf-8")
            now = dt.datetime.now(dt.timezone.utc)
            end = now + dt.timedelta(hours=1)
            if expire_before:
                end = now - dt.timedelta(minutes=1)
            attestation = case / "freeze.json"
            attestation.write_text(json.dumps({
                "bucket": BUCKET, "owner": "window-owner",
                "ticket": "TICKET-1", "freeze_iac_confirmed": True,
                "window_start_utc": (now - dt.timedelta(hours=1)
                                     ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "window_end_utc": end.strftime("%Y-%m-%dT%H:%M:%SZ")}),
                encoding="utf-8")
            if attestation_symlink:
                attestation.rename(case / "freeze-real.json")
                attestation.symlink_to(case / "freeze-real.json")
            if attestation_parent_symlink:
                real_att = case / "real-att"
                real_att.mkdir()
                attestation.rename(real_att / "freeze.json")
                (case / "linked-att").symlink_to(
                    real_att, target_is_directory=True)
                attestation = case / "linked-att" / "freeze.json"
            if attestation_dotdot:
                (case / "sub2").mkdir(exist_ok=True)
                attestation = case / "sub2" / ".." / "freeze.json"
            if evidence_parent_mode is not None:
                att_dir = base / (label + "-att")
                att_dir.mkdir()
                moved = att_dir / "freeze.json"
                attestation.rename(moved)
                attestation = moved
            env = dict(os.environ)
            env["PATH"] = str(stub_bin) + os.pathsep + env.get("PATH", "")
            env["DENY_WINDOW_OWNER"] = "window-owner"
            env["DENY_WINDOW_TICKET"] = "TICKET-1"
            env["DENY_FREEZE_ATTESTATION_FILE"] = str(attestation)
            env["DENY_EVIDENCE_DIR"] = str(evidence)
            env["STUB_LOG"] = str(log)
            env["STUB_STATE"] = str(state)
            env["STUB_GETS_FILE"] = str(gets_file)
            env["STUB_EXPIRE_ON_REREAD"] = "1" if expire_on_reread else "0"
            env["STUB_SWAP_ATTESTATION"] = (
                "1" if swap_attestation else "0")
            env["STUB_BREAK_AFTER"] = "1" if break_after else "0"
            env["STUB_TAMPER_CONSERVED_BEFORE"] = (
                "1" if tamper_conserved_before else "0")
            env["STUB_BREAK_AFTER_HASH"] = (
                "1" if break_after_hash else "0")
            victim = case / "victim.txt"
            victim.write_text("victim-content\n", encoding="utf-8")
            env["STUB_VICTIM"] = str(victim)
            env["STUB_SYMLINK_TARGET"] = symlink_target or ""
            env["STUB_SWAP_AT_GET"] = (
                str(swap_at_get) if swap_at_get is not None else "")
            env["STUB_SWAP_TARGET"] = swap_target or ""
            env["STUB_SWAP_MODE"] = swap_mode
            env["STUB_PUT_FILE"] = str(case / "put-argument.txt")
            env["REAL_PYTHON3"] = sys.executable
            env["STUB_ANCHOR_MARKER"] = str(case / "anchor-done")
            env["STUB_SWAP_AFTER_ANCHOR"] = (
                "1" if swap_after_anchor else "")
            victim_dir = case / "victim-dir"
            victim_dir.mkdir()
            (victim_dir / "keep.txt").write_text("keep\n",
                                                  encoding="utf-8")
            env["STUB_VICTIM_DIR"] = str(victim_dir)
            result = subprocess.run(
                [bash, "-c", script], capture_output=True, text=True,
                env=env, cwd=str(ROOT), timeout=60)
            return result, evidence, log.read_text(encoding="utf-8")

        # (1) Expired before the first get: no aws call at all.
        result, evidence, calls = run_case(
            "expired-first", expire_before=True, expire_on_reread=False)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertNotIn("put-bucket-policy", calls)
        self.assertFalse((evidence / "before.json").exists())
        # (2) Valid: full chain, one put, evidence preserved.
        result, evidence, calls = run_case(
            "valid", expire_before=False, expire_on_reread=False)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(calls.count("put-bucket-policy"), 1)
        for name in ("before.json", "before.json.sha256",
                     "merged.json", "before-reread.json",
                     "before-reread.json.sha256", "after.json",
                     "after.json.sha256"):
            self.assertTrue((evidence / name).is_file(), name)
        for name in ("before.json", "before-reread.json"):
            digest = (evidence / (name + ".sha256")).read_text().split()[0]
            import hashlib
            self.assertEqual(
                digest,
                hashlib.sha256((evidence / name).read_bytes()).hexdigest())
        # ALTA-2: the put received the FIXED merged bytes captured in
        # the variable (the stub captured its --policy argument):
        # byte-for-byte the pinned merged bytes -- BYTES and
        # SHA-256 compared, never json.loads equality (which hides
        # the trailing-newline trim the sentinel capture prevents).
        # The single byte definition (merged.json incl. its one
        # trailing newline) is defined once in the procedure; the
        # semantic document cotejo against the readback stays a
        # separate control (asserted via json.loads below).
        expected_merged = guards.merge_guards(before_doc, approved_guards())
        put_bytes = (evidence.parent / "put-argument.txt").read_bytes()
        merged_bytes = (evidence / "merged.json").read_bytes()
        self.assertEqual(put_bytes, merged_bytes)
        self.assertEqual(hashlib.sha256(put_bytes).hexdigest(),
                         hashlib.sha256(merged_bytes).hexdigest())
        self.assertTrue(put_bytes.endswith(b"\n"))
        self.assertEqual(json.loads(put_bytes.decode("utf-8")),
                         expected_merged)
        self.assertEqual(json.loads(merged_bytes.decode("utf-8")),
                         expected_merged)
        # (3) Expires at the reread: reconfirmation aborts the put,
        # prior evidence (snapshot + reread) remains preserved.
        result, evidence, calls = run_case(
            "expires-mid", expire_before=False, expire_on_reread=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertNotIn("put-bucket-policy", calls)
        self.assertTrue((evidence / "before.json").is_file())
        self.assertTrue((evidence / "before-reread.json").is_file())
        # (4) ALTA-4: a DIFFERENT but still-valid attestation for
        # the same bucket/owner/ticket swapped in at the reread
        # aborts without put: only the ONE attestation conserved
        # at window open (bytes+hash) may authorize the put. The
        # conserved snapshot itself remains as evidence.
        result, evidence, calls = run_case(
            "swapped-mid", expire_before=False, expire_on_reread=False,
            swap_attestation=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertIn("get-bucket-policy", calls)
        self.assertNotIn("put-bucket-policy", calls)
        self.assertTrue((evidence / "freeze-attestation.json").is_file())
        self.assertTrue(
            (evidence / "freeze-attestation.json.sha256").is_file())
        # (5) ALTA-4: a pre-existing evidence directory is never
        # reused (mkdir without -p): abort before any aws call.
        result, evidence, calls = run_case(
            "evidence-preexists", expire_before=False,
            expire_on_reread=False, evidence_preexists=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertNotIn("put-bucket-policy", calls)
        # (6) ALTA-4: the reserved readback destination stops
        # being a regular writable file before the put: the
        # pre-put re-cotejo aborts with zero puts, before mutating.
        result, evidence, calls = run_case(
            "after-broken", expire_before=False, expire_on_reread=False,
            break_after=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertNotIn("put-bucket-policy", calls)
        self.assertIn("destino de evidencia", result.stdout)
        self.assertTrue((evidence / "after.json").is_dir())
        # (7) MEDIUM (Deny): the conserved before-hash copy is
        # tampered at the reread: reconfirmation against the copy
        # (not the in-memory hash) aborts with zero puts.
        result, evidence, calls = run_case(
            "conserved-tampered", expire_before=False,
            expire_on_reread=False, tamper_conserved_before=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertNotIn("put-bucket-policy", calls)
        self.assertIn("copia conservada", result.stdout)
        # (8) MEDIUM (Deny): an evidence destination resolving
        # inside a Git worktree aborts BEFORE creating the
        # expediente -- no directory, no aws call, no put.
        result, evidence, calls = run_case(
            "evidence-in-git", expire_before=False,
            expire_on_reread=False, evidence_in_git=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertFalse(evidence.exists())
        self.assertIn("worktree", result.stdout)
        # (9) MEDIUM (Deny): the readback hash destination breaks
        # after the put: the readback cannot be accredited, so the
        # verdict is DESCONOCIDO without PASS (put already done).
        result, evidence, calls = run_case(
            "after-hash-broken", expire_before=False,
            expire_on_reread=False, break_after_hash=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls.count("put-bucket-policy"), 1)
        self.assertIn("DESCONOCIDO", result.stdout)
        self.assertNotIn("PASS: Deny", result.stdout)
        self.assertNotIn("PASS verificado", result.stdout)
        # (10) ALTA-5: a reserved evidence destination replaced by a
        # SYMLINK at the reread is never followed: the ! -L recotejo
        # aborts with zero puts and the symlink target is untouched.
        for label, target in (
                ("after-symlinked", "after.json"),
                ("after-hash-symlinked", "after.json.sha256")):
            with self.subTest(symlink_target=target):
                result, evidence, calls = run_case(
                    label, expire_before=False, expire_on_reread=False,
                    symlink_target=target)
                self.assertNotEqual(result.returncode, 0,
                                    result.stdout + result.stderr)
                self.assertNotIn("put-bucket-policy", calls)
                self.assertIn("destino de evidencia", result.stdout)
                self.assertIn("sin enlaces", result.stdout)
                victim = evidence.parent / "victim.txt"
                self.assertEqual(victim.read_text(encoding="utf-8"),
                                 "victim-content\n")
                self.assertTrue((evidence / target).is_symlink())
        # (11) ALTA-1: substitution BETWEEN the opening and the next
        # use -- the stub replaces before.json by a symlink while
        # the first fetch descriptor is already open (the fetch
        # writes to that descriptor, never to the victim); every
        # later descriptor opening aborts with zero puts and the
        # victim stays untouched.
        result, evidence, calls = run_case(
            "before-swapped-open", expire_before=False,
            expire_on_reread=False, swap_at_get=1,
            swap_target="before.json", swap_mode="symlink")
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertNotIn("put-bucket-policy", calls)
        self.assertFalse((evidence.parent / "put-argument.txt").exists())
        self.assertEqual(
            (evidence.parent / "victim.txt").read_text(encoding="utf-8"),
            "victim-content\n")
        # (12) ALTA-1/2: merged.json substituted (symlink OR a
        # regular replacement with another identity) during the
        # reread get -- between the merge-time hash fixation and
        # the capture/put openings: abort with ZERO puts, the put
        # argument is never delivered, and a symlink victim is
        # never written.
        for mode in ("symlink", "replace"):
            with self.subTest(merged_swap=mode):
                result, evidence, calls = run_case(
                    "merged-swapped-" + mode, expire_before=False,
                    expire_on_reread=False, swap_at_get=2,
                    swap_target="merged.json", swap_mode=mode)
                self.assertNotEqual(result.returncode, 0,
                                    result.stdout + result.stderr)
                self.assertNotIn("put-bucket-policy", calls)
                self.assertFalse(
                    (evidence.parent / "put-argument.txt").exists())
                self.assertEqual(
                    (evidence.parent / "victim.txt").read_text(
                        encoding="utf-8"),
                    "victim-content\n")
        # (13) ALTA-2: the READBACK is substituted during its own
        # fetch (between the fixations and the verdict): the put
        # already received the fixed merged bytes (stub argument
        # cotejado), but the verdict is DESCONOCIDO with no PASS
        # and the symlink victim is never written.
        result, evidence, calls = run_case(
            "readback-swapped", expire_before=False,
            expire_on_reread=False, swap_at_get=3,
            swap_target="after.json", swap_mode="symlink")
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls.count("put-bucket-policy"), 1)
        self.assertIn("DESCONOCIDO", result.stdout)
        self.assertNotIn("PASS: Deny", result.stdout)
        self.assertNotIn("PASS verificado", result.stdout)
        self.assertEqual(
            (evidence.parent / "victim.txt").read_text(encoding="utf-8"),
            "victim-content\n")
        put_bytes = (evidence.parent / "put-argument.txt").read_bytes()
        self.assertEqual(put_bytes, (evidence / "merged.json").read_bytes())
        self.assertEqual(hashlib.sha256(put_bytes).hexdigest(),
                         hashlib.sha256(
                             (evidence / "merged.json").read_bytes()
                         ).hexdigest())
        self.assertEqual(json.loads(put_bytes.decode("utf-8")),
                         expected_merged)
        # (14) ALTA-1: the evidence PARENT is a symlink before the
        # anchor: the component-wise O_NOFOLLOW anchored walk aborts
        # before creating anything -- zero aws calls, zero puts, and
        # nothing created inside the real (linked-to) parent.
        result, evidence, calls = run_case(
            "parent-symlinked", expire_before=False,
            expire_on_reread=False, evidence_parent_symlink=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertNotIn("put-bucket-policy", calls)
        self.assertFalse((evidence.parent.resolve() / "evidence").exists())
        self.assertEqual(list(evidence.parent.resolve().iterdir()), [])
        self.assertFalse((evidence.parent.parent / "put-argument.txt"
                          ).exists())
        # (15) ALTA-1: the just-created expediente is substituted by
        # a symlink AFTER the anchor's mkdirat (python3 wrapper
        # double) and BEFORE the shell bridge open: fstat(3) does
        # not reproduce the captured created identity -- zero puts,
        # zero aws calls, and no write lands inside the victim dir.
        result, evidence, calls = run_case(
            "swapped-before-bridge", expire_before=False,
            expire_on_reread=False, swap_after_anchor=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertNotIn("put-bucket-policy", calls)
        self.assertTrue(evidence.is_symlink())
        self.assertIn("identidad capturada", result.stdout)
        victim_dir = evidence.parent / "victim-dir"
        self.assertEqual([p.name for p in victim_dir.iterdir()],
                         ["keep.txt"])
        self.assertFalse((evidence.parent / "put-argument.txt").exists())
        # (16) ALTA-1 (ronda 10): the attestation ORIGIN is invalid
        # (symlink to an otherwise valid file, or under a symlinked
        # parent): BOTH routes are anchored+validated BEFORE any
        # creation -- the expediente is NOT created, zero aws
        # calls, zero puts, nothing written anywhere.
        for label, kwargs in (
                ("attestation-symlinked", {"attestation_symlink": True}),
                ("attestation-parent-symlink",
                 {"attestation_parent_symlink": True})):
            with self.subTest(invalid_origin=label):
                result, evidence, calls = run_case(
                    label, expire_before=False, expire_on_reread=False,
                    **kwargs)
                self.assertNotEqual(result.returncode, 0,
                                    result.stdout + result.stderr)
                self.assertEqual(calls, "")
                self.assertNotIn("put-bucket-policy", calls)
                self.assertFalse(evidence.exists())
                self.assertFalse((evidence.parent / "put-argument.txt"
                                  ).exists())
        # (17) ALTA-1 (ronda 10): ".." components are REJECTED in
        # both routes (no lexical normalization: a component the
        # old normpath would have eliminated never escapes the
        # O_NOFOLLOW walk) -- expediente NOT created (for the
        # evidence route), zero aws calls.
        result, evidence, calls = run_case(
            "evidence-dotdot", expire_before=False,
            expire_on_reread=False, evidence_dotdot=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertFalse(evidence.exists())
        result, evidence, calls = run_case(
            "attestation-dotdot", expire_before=False,
            expire_on_reread=False, attestation_dotdot=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertFalse(evidence.exists())
        # (18) ALTA-1 (ronda 10): an evidence parent WITHOUT local
        # custody (world-writable, non-sticky, created as 0777) is
        # rejected ON ITS ANCHORED DESCRIPTOR before creation:
        # expediente NOT created, zero aws calls.
        result, evidence, calls = run_case(
            "evidence-parent-custody", expire_before=False,
            expire_on_reread=False, evidence_parent_mode=0o777)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertNotIn("put-bucket-policy", calls)
        self.assertFalse(evidence.exists())
        # (19) ALTA-1 (ronda 10, ventana mkdirat->primera identidad
        # en la frontera de proceso): the python3 wrapper substitutes
        # the just-created expediente by a SYMLINK right after the
        # anchor process returns -- i.e. in the window between the
        # mkdirat/accreditation inside the anchor and any later
        # by-name use. The fd-3 bridge reception fstat coteja
        # against the identity captured from the OPENED directory:
        # zero aws calls, zero puts, victim dir untouched, no write
        # through the link. (The in-process mkdirat->openat instant
        # itself is narrowed to adjacent syscalls relative to the
        # custody-checked anchored parent; see the documented
        # residual window in the procedure prose.)
        result, evidence, calls = run_case(
            "swapped-in-creation-window", expire_before=False,
            expire_on_reread=False, swap_after_anchor=True)
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)
        self.assertEqual(calls, "")
        self.assertNotIn("put-bucket-policy", calls)
        self.assertTrue(evidence.is_symlink())
        self.assertIn("identidad capturada", result.stdout)
        victim_dir = evidence.parent / "victim-dir"
        self.assertEqual([p.name for p in victim_dir.iterdir()],
                         ["keep.txt"])
        self.assertEqual(
            (evidence.parent / "victim.txt").read_text(encoding="utf-8"),
            "victim-content\n")


if __name__ == "__main__":
    unittest.main()
