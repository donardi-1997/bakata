"""Offline policy contracts for the Gen15 recovery IAM adapter.

These tests are static: no AWS client is created, no session is assumed and no
policy is applied. They pin the exact rendered policies, the action limits and
the unchanged bucket Deny set.
"""
import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import release_recovery_iam as iam  # noqa: E402

CID = "a" * 64
OTHER = "b" * 64
OPERATION = "c" * 64
ACCOUNT = "765761474007"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
BASE = "arn:aws:s3:::" + BUCKET
LATCH = BASE + "/observability/releases/production/dispatch-latch.json"
CLOSEOUT = BASE + "/observability/releases/production/dispatch-closeout/" + CID + ".json"
RECEIPT = BASE + "/observability/releases/production/receipts/" + CID + ".json"
DOSSIER = BASE + "/observability/releases/production/dispatch-closeout/recovery/" + CID + "/"
SLOT = BASE + "/observability/host-agent/bakata-prod-4gb/slot.json"


def binding():
    return json.loads((ROOT / "infra/ops-control/prod-deploy-adapter-binding.json").read_text())


def storage():
    return json.loads((ROOT / "infra/ops-control/storage-template.json").read_text())


def collectors():
    return json.loads((ROOT / "infra/ops-control/collectors-template.json").read_text())


def proposal(name):
    return iam.proposal(name)


def statements(policy):
    return policy["Statement"]


def actions(policy):
    found = set()
    for row in statements(policy):
        action = row["Action"]
        found.update([action] if isinstance(action, str) else action)
    return found


def rendered():
    return {
        ("adapter", "adapter"): iam.session_policy("adapter", "adapter", correlation_id=CID),
        ("verifier", "verifier"): iam.session_policy("verifier", "verifier", correlation_id=CID),
        ("succession", "succession"): iam.session_policy(
            "succession", "succession", predecessor_cid=CID, successor_cid=OTHER),
        ("host-agent", "poller"): iam.session_policy("host-agent", "poller"),
        ("host-agent", "execution"): iam.session_policy(
            "host-agent", "execution", operation_id=OPERATION),
    }


def failure_closeout():
    return {"schema": "bakata-control-dispatch-closeout-failed-no-effect-v1",
            "outcome": "failed-verified-no-effect",
            "correlation_id": CID, "generation": 15,
            "command_id": "12345678-1234-1234-1234-123456789abc",
            "latch_version_id": "v15", "latch_etag": '"' + "d" * 32 + '"',
            "latch_sha256": "e" * 64,
            "manifest_key":
                "observability/releases/production/dispatch-closeout/recovery/"
                + CID + "/manifest.json",
            "manifest_version_id": "m1", "manifest_sha256": "f" * 64,
            "decision_sha256": "c" * 64, "evidence_sha256": "d" * 64,
            "ssm_status": "failed", "ssm_response_code": 2,
            "verifier_id": "11111111-1111-4111-8111-111111111111",
            "verifier_attestation": "a" * 64,
            "owner_id": "22222222-2222-4222-8222-222222222222",
            "owner_attestation": "b" * 64, "exclusion_epoch": 1,
            "interval_start": "2026-12-16T10:00:00+00:00",
            "interval_end": "2026-12-16T11:00:00+00:00",
            "failure_reason": "install-not-reached",
            "closed_at": "2026-12-16T11:05:00+00:00",
            "execution_authorized": False}


class ProposalJsonTests(unittest.TestCase):
    def test_proposals_are_offline_and_never_authorize(self):
        for name in iam.PROPOSALS:
            with self.subTest(name=name):
                document = proposal(name)
                self.assertEqual(document["mode"], "offline-candidate")
                self.assertIs(document["activation"], False)
                self.assertIs(document["execution_authority"], False)
                self.assertIsNone(document["trust_policy"])

    def test_no_new_iam_resource_is_referenced(self):
        existing = set(binding()["cloud_inventory"]["roles"])
        template = collectors()["Resources"]["HostWriter"]["Properties"]["RoleName"]
        existing.add(template)
        referenced = set()
        for name in iam.PROPOSALS:
            text = json.dumps(proposal(name))
            referenced.update(re.findall(r"role/([A-Za-z0-9_-]+)", text))
        self.assertTrue(referenced)
        # Gen16 hardening: the separate verifier role is proposed (not yet
        # created); every other referenced role must already exist.
        self.assertLessEqual(referenced - existing,
                             {"BakataControlGen15VerifierObserver"})
        self.assertEqual(proposal("verifier")["role_status"],
                         "proposed-not-created")
        for name in iam.PROPOSALS:
            for row in _all_statements(proposal(name)):
                for action in _row_actions(row):
                    self.assertFalse(action.startswith("iam:"), (name, action))

    def test_identity_additions_are_conditional_and_case_scoped(self):
        for name in iam.PROPOSALS:
            document = proposal(name)
            for row in document["identity_policy_additions"]["Statement"]:
                with self.subTest(name=name, sid=row["Sid"]):
                    for action in _row_actions(row):
                        self.assertEqual(iam._denied(action), False)
                    condition = row["Condition"]["StringEquals"]
                    self.assertEqual(condition["s3:ResourceAccount"], ACCOUNT)
                    if "s3:PutObject" in _row_actions(row):
                        self.assertEqual(condition["s3:if-none-match"], "*")
                        self.assertEqual(
                            condition["s3:x-amz-server-side-encryption"], "AES256")

    def test_shared_identity_statement_is_identical_in_both_closeout_proposals(self):
        adapter = {row["Sid"]: row for row in proposal(
            "adapter")["identity_policy_additions"]["Statement"]}
        verifier = {row["Sid"]: row for row in proposal(
            "verifier")["identity_policy_additions"]["Statement"]}
        shared = set(adapter) & set(verifier)
        self.assertEqual(shared, {"ReadRecoveryDossierVersion"})
        self.assertEqual(adapter["ReadRecoveryDossierVersion"],
                         verifier["ReadRecoveryDossierVersion"])


def _all_statements(document):
    rows = list(document.get("identity_policy_additions", {}).get("Statement", []))
    for contract in document.get("session_contracts", {}).values():
        rows.extend(contract["inline_policy_template"]["Statement"])
    return rows


def _row_actions(row):
    action = row["Action"]
    return [action] if isinstance(action, str) else action


class ExactSessionPolicyTests(unittest.TestCase):
    def test_adapter_session_is_exact(self):
        policy = iam.session_policy("adapter", "adapter", correlation_id=CID)
        self.assertEqual([row["Sid"] for row in statements(policy)], [
            "ReadPinnedPredecessorLatch", "ReadPinnedPredecessorLatchVersion",
            "ReadCaseCloseoutSlot",
            "ProveCaseCloseoutAbsence", "ProveCaseDossierAbsence",
            "ReadCaseDossierVersion",
            "ReadCaseDossierCurrent", "CreateCaseDossierRecord",
            "CreateCaseCloseoutRecord"])
        rows = {row["Sid"]: row for row in statements(policy)}
        self.assertEqual(rows["ReadPinnedPredecessorLatch"]["Resource"], LATCH)
        self.assertEqual(rows["ReadCaseCloseoutSlot"]["Resource"], CLOSEOUT)
        self.assertEqual(rows["ReadCaseDossierVersion"]["Resource"], DOSSIER + "*")
        self.assertEqual(rows["ReadCaseDossierCurrent"]["Resource"], DOSSIER + "*")
        self.assertEqual(rows["CreateCaseDossierRecord"]["Resource"], DOSSIER + "*")
        self.assertEqual(rows["CreateCaseCloseoutRecord"]["Resource"], CLOSEOUT)
        absence = rows["ProveCaseCloseoutAbsence"]
        self.assertEqual(absence["Action"], "s3:ListBucketVersions")
        self.assertEqual(absence["Resource"], BASE)
        self.assertEqual(absence["Condition"]["StringEquals"]["s3:prefix"],
                         "observability/releases/production/dispatch-closeout/" + CID + ".json")
        self.assertEqual(absence["Condition"]["NumericEquals"],
                         {"s3:max-keys": "1"})
        self.assertEqual(absence["Condition"]["Null"], {
            "s3:delimiter": "true", "s3:key-marker": "true",
            "s3:version-id-marker": "true", "s3:start-after": "true"})
        self.assertNotIn("NumericLessThanEquals", absence["Condition"])
        dossier_absence = rows["ProveCaseDossierAbsence"]
        self.assertEqual(dossier_absence["Action"], "s3:ListBucketVersions")
        self.assertEqual(dossier_absence["Resource"], BASE)
        self.assertEqual(dossier_absence["Condition"]["StringEquals"],
                         {"s3:ResourceAccount": ACCOUNT})
        self.assertEqual(dossier_absence["Condition"]["StringLike"], {
            "s3:prefix": "observability/releases/production/"
                         "dispatch-closeout/recovery/" + CID + "/*"})
        self.assertEqual(dossier_absence["Condition"]["NumericEquals"],
                         {"s3:max-keys": "1"})
        for row in statements(policy):
            if "s3:PutObject" in _row_actions(row):
                self.assertEqual(
                    row["Condition"]["StringEquals"]["s3:if-none-match"], "*")
                self.assertEqual(
                    row["Condition"]["StringEquals"][
                        "s3:x-amz-server-side-encryption"], "AES256")

    def test_dossier_absence_listing_cannot_be_widened(self):
        # D1: only the exact case dossier StringLike prefix with
        # max-keys<=1 validates; widenings fail closed.
        policy = iam.session_policy("adapter", "adapter", correlation_id=CID)
        prefix = ("observability/releases/production/dispatch-closeout/"
                  "recovery/")
        def dossier_row(changed):
            row = next(item for item in changed["Statement"]
                       if item["Sid"] == "ProveCaseDossierAbsence")
            return row
        mutations = []
        widened = copy.deepcopy(policy)
        dossier_row(widened)["Condition"]["StringLike"]["s3:prefix"] = (
            prefix + "*")
        mutations.append(widened)
        widened = copy.deepcopy(policy)
        dossier_row(widened)["Condition"]["StringLike"]["s3:prefix"] = (
            "observability/releases/production/dispatch-closeout/*")
        mutations.append(widened)
        as_equals = copy.deepcopy(policy)
        row = dossier_row(as_equals)
        row["Condition"]["StringEquals"]["s3:prefix"] = (
            row["Condition"]["StringLike"].pop("s3:prefix"))
        del row["Condition"]["StringLike"]
        mutations.append(as_equals)
        no_limit = copy.deepcopy(policy)
        del dossier_row(no_limit)["Condition"]["NumericEquals"]
        mutations.append(no_limit)
        bigger_limit = copy.deepcopy(policy)
        dossier_row(bigger_limit)["Condition"][
            "NumericEquals"]["s3:max-keys"] = "2"
        mutations.append(bigger_limit)
        other_case = copy.deepcopy(policy)
        dossier_row(other_case)["Condition"]["StringLike"]["s3:prefix"] = (
            prefix + OTHER + "/*")
        mutations.append(other_case)
        for changed in mutations:
            with self.assertRaises(iam.InvalidPolicy):
                iam.validate(changed, name="adapter", contract="adapter",
                             correlation_id=CID)

    def test_verifier_session_is_read_only_and_exact(self):
        policy = iam.session_policy("verifier", "verifier", correlation_id=CID)
        self.assertEqual([row["Sid"] for row in statements(policy)], [
            "ReadPinnedPredecessorLatch", "ReadPinnedPredecessorLatchVersion",
            "ListExactReceiptVersions",
            "ListExactCloseoutVersions", "ReadExactReceiptVersion",
            "ReadExactCloseoutVersion", "ReadCaseDossierVersion"])
        self.assertEqual(actions(policy) & {
            "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"}, set())
        rows = [row for row in statements(policy)
                if row["Action"] == "s3:ListBucketVersions"]
        self.assertEqual([row["Condition"]["StringEquals"]["s3:prefix"] for row in rows], [
            "observability/releases/production/receipts/" + CID + ".json",
            "observability/releases/production/dispatch-closeout/" + CID + ".json"])
        for row in rows:
            self.assertEqual(row["Resource"], BASE)
            self.assertEqual(row["Condition"]["NumericEquals"],
                             {"s3:max-keys": "1"})
            self.assertEqual(row["Condition"]["Null"]["s3:delimiter"], "true")
        for row in statements(policy):
            if row["Action"] == "s3:GetObjectVersion" and row["Resource"] in (
                    RECEIPT, CLOSEOUT):
                self.assertEqual(row["Condition"]["Null"], {"s3:VersionId": "false"})

    def test_poller_reads_only_the_exact_slot(self):
        policy = iam.session_policy("host-agent", "poller")
        self.assertEqual(statements(policy), [{
            "Sid": "ReadExactSlot", "Effect": "Allow", "Action": "s3:GetObject",
            "Resource": SLOT,
            "Condition": {"StringEquals": {"s3:ResourceAccount": ACCOUNT}}}])
        self.assertEqual(actions(policy), {"s3:GetObject"})

    def test_execution_is_on_demand_and_operation_scoped(self):
        policy = iam.session_policy("host-agent", "execution",
                                    operation_id=OPERATION)
        rows = {row["Sid"]: row for row in statements(policy)}
        self.assertEqual(set(rows), {"ReadExactSlot", "ReadPinnedApproval",
                                     "ReadPinnedArtifact", "ReadOwnClaim",
                                     "CreateClaim", "CreateReceipt"})
        history = "observability/host-agent/bakata-prod-4gb/"
        self.assertEqual(rows["ReadOwnClaim"]["Resource"],
                         BASE + "/" + history + "claims/" + OPERATION + ".json")
        self.assertEqual(rows["CreateClaim"]["Resource"],
                         BASE + "/" + history + "claims/" + OPERATION + ".json")
        self.assertEqual(rows["CreateReceipt"]["Resource"],
                         BASE + "/" + history + "receipts/" + OPERATION + ".json")
        self.assertNotIn("s3:ListBucketVersions", actions(policy))
        for sid in ("CreateClaim", "CreateReceipt"):
            self.assertEqual(
                rows[sid]["Condition"]["StringEquals"]["s3:if-none-match"], "*")
            self.assertEqual(
                rows[sid]["Condition"]["StringEquals"][
                    "s3:x-amz-server-side-encryption"], "AES256")

    def test_succession_session_is_exact_and_keeps_the_latch_cas(self):
        policy = iam.session_policy("succession", "succession",
                                    predecessor_cid=CID, successor_cid=OTHER)
        rows = {row["Sid"]: row for row in statements(policy)}
        self.assertEqual(set(rows), {
            "ReadPredecessorLatch", "ReadPredecessorCloseout",
            "ReadSuccessorIntake", "CreateSuccessorHistory",
            "CompareAndSwapPredecessorLatch"})
        self.assertEqual(rows["ReadPredecessorLatch"]["Resource"], LATCH)
        self.assertEqual(
            rows["ReadPredecessorCloseout"]["Resource"],
            BASE + "/observability/releases/production/dispatch-closeout/" + CID + ".json")
        self.assertEqual(
            rows["ReadSuccessorIntake"]["Resource"],
            BASE + "/observability/releases/production/requests/" + OTHER + ".json")
        self.assertEqual(
            rows["CreateSuccessorHistory"]["Resource"],
            BASE + "/observability/releases/production/dispatch-history/" + OTHER + ".json")
        cas = rows["CompareAndSwapPredecessorLatch"]
        self.assertEqual(cas["Resource"], LATCH)
        self.assertEqual(cas["Condition"]["Null"],
                         {"s3:if-match": "false", "s3:if-none-match": "true"})
        self.assertEqual(cas["Condition"]["StringNotEquals"],
                         {"s3:if-match": "*"})
        self.assertNotIn("observability/releases/ledger.jsonl", json.dumps(policy))

    def test_parameter_validation_is_closed(self):
        for value in ("", "A" * 64, "a" * 63, "a" * 65, "a" * 64 + "/",
                      "../" + "a" * 61, None, 7):
            with self.subTest(value=value):
                with self.assertRaises(iam.InvalidPolicy):
                    iam.session_policy("adapter", "adapter", correlation_id=value)
                with self.assertRaises(iam.InvalidPolicy):
                    iam.session_policy("verifier", "verifier", correlation_id=value)
                with self.assertRaises(iam.InvalidPolicy):
                    iam.session_policy("succession", "succession",
                                       predecessor_cid=value, successor_cid=OTHER)
                with self.assertRaises(iam.InvalidPolicy):
                    iam.session_policy("succession", "succession",
                                       predecessor_cid=CID, successor_cid=value)
        with self.assertRaises(iam.InvalidPolicy):
            iam.session_policy("succession", "succession",
                               predecessor_cid=CID, successor_cid=CID)
        with self.assertRaises(iam.InvalidPolicy):
            iam.session_policy("host-agent", "execution", operation_id="not-an-operation")


class ChangedCaseTests(unittest.TestCase):
    def _mutate_every(self, policy, old, new):
        text = json.dumps(policy)
        self.assertIn(old, text)
        return json.loads(text.replace(old, new))

    def test_changing_the_case_on_any_resource_fails(self):
        contracts = {
            ("adapter", "adapter"): {"correlation_id": CID},
            ("verifier", "verifier"): {"correlation_id": CID},
        }
        for (name, contract), params in contracts.items():
            with self.subTest(name=name):
                policy = iam.session_policy(name, contract, **params)
                changed = self._mutate_every(policy, CID, OTHER)
                with self.assertRaisesRegex(iam.InvalidPolicy, "case-mismatch"):
                    iam.validate(changed, name=name, contract=contract, **params)

    def test_changing_either_succession_case_fails(self):
        policy = iam.session_policy("succession", "succession",
                                    predecessor_cid=CID, successor_cid=OTHER)
        for old, new in ((CID, "d" * 64), (OTHER, "e" * 64)):
            with self.subTest(old=old):
                changed = self._mutate_every(policy, old, new)
                with self.assertRaisesRegex(iam.InvalidPolicy, "case-mismatch"):
                    iam.validate(changed, name="succession", contract="succession",
                                 predecessor_cid=CID, successor_cid=OTHER)

    def test_changing_the_operation_on_a_claim_or_receipt_fails(self):
        policy = iam.session_policy("host-agent", "execution",
                                    operation_id=OPERATION)
        changed = self._mutate_every(policy, OPERATION, "d" * 64)
        with self.assertRaises(iam.InvalidPolicy):
            iam.validate(changed, name="host-agent", contract="execution",
                         operation_id=OPERATION)

    def test_changing_the_host_prefix_fails(self):
        policy = iam.session_policy("host-agent", "poller")
        changed = copy.deepcopy(policy)
        changed["Statement"][0]["Resource"] = changed["Statement"][0][
            "Resource"].replace("bakata-prod-4gb", "bakata-dev-2gb")
        with self.assertRaisesRegex(iam.InvalidPolicy, "unauthorized-key"):
            iam.validate(changed, name="host-agent", contract="poller")

    def test_suffix_prefix_and_wildcard_are_rejected(self):
        policy = iam.session_policy("adapter", "adapter", correlation_id=CID)
        absence = next(row for row in statements(policy)
                       if row["Action"] == "s3:ListBucketVersions")
        for prefix in (CID + ".json.bak", CID + "/*",
                       "observability/releases/production/dispatch-closeout/*"):
            with self.subTest(prefix=prefix):
                changed = copy.deepcopy(policy)
                row = next(item for item in changed["Statement"]
                           if item["Action"] == "s3:ListBucketVersions")
                row["Condition"]["StringEquals"]["s3:prefix"] = (
                    "observability/releases/production/dispatch-closeout/" + prefix)
                with self.assertRaises(iam.InvalidPolicy):
                    iam.validate(changed, name="adapter", contract="adapter",
                                 correlation_id=CID)
        self.assertEqual(absence["Condition"]["StringEquals"]["s3:prefix"],
                         "observability/releases/production/dispatch-closeout/"
                         + CID + ".json")

    def test_prefix_condition_key_cannot_be_stringlike(self):
        policy = iam.session_policy("verifier", "verifier", correlation_id=CID)
        changed = copy.deepcopy(policy)
        row = next(item for item in changed["Statement"]
                   if item["Action"] == "s3:ListBucketVersions")
        row["Condition"]["StringLike"] = {
            "s3:prefix": row["Condition"]["StringEquals"].pop("s3:prefix")}
        with self.assertRaises(iam.InvalidPolicy):
            iam.validate(changed, name="verifier", contract="verifier",
                         correlation_id=CID)


class ActionLimitTests(unittest.TestCase):
    def test_no_ssm_iam_or_delete_action_is_ever_rendered(self):
        for (name, contract), policy in rendered().items():
            with self.subTest(name=name, contract=contract):
                for action in actions(policy):
                    self.assertFalse(action.startswith(("ssm:", "iam:", "sts:")),
                                     action)
                    self.assertFalse(action.startswith("s3:Delete"), action)
                    self.assertNotEqual(action, "s3:ListBucket")

    def test_removing_a_write_condition_fails_validation(self):
        for (name, contract), policy in rendered().items():
            for index, row in enumerate(statements(policy)):
                if "s3:PutObject" not in _row_actions(row):
                    continue
                with self.subTest(name=name, contract=contract, sid=row["Sid"]):
                    changed = copy.deepcopy(policy)
                    condition = changed["Statement"][index]["Condition"]
                    if "s3:if-none-match" in condition.get("StringEquals", {}):
                        del condition["StringEquals"]["s3:if-none-match"]
                    else:
                        # The succession CAS is the only latch write; removing
                        # its If-Match guard must fail closed too.
                        del condition["Null"]
                    params = {}
                    if name in ("adapter", "verifier"):
                        params["correlation_id"] = CID
                    if name == "succession":
                        params.update(predecessor_cid=CID, successor_cid=OTHER)
                    if contract == "execution":
                        params["operation_id"] = OPERATION
                    with self.assertRaises(iam.InvalidPolicy):
                        iam.validate(changed, name=name, contract=contract, **params)

    def test_removing_encryption_fails_validation(self):
        policy = iam.session_policy("adapter", "adapter", correlation_id=CID)
        changed = copy.deepcopy(policy)
        row = next(item for item in changed["Statement"]
                   if item["Action"] == "s3:PutObject")
        del row["Condition"]["StringEquals"]["s3:x-amz-server-side-encryption"]
        with self.assertRaises(iam.InvalidPolicy):
            iam.validate(changed, name="adapter", contract="adapter",
                         correlation_id=CID)

    def test_adapter_has_no_ledger_and_no_latch_write(self):
        policy = iam.session_policy("adapter", "adapter", correlation_id=CID)
        written = {resource for row in statements(policy)
                   if "s3:PutObject" in _row_actions(row)
                   for resource in ([row["Resource"]] if isinstance(
                       row["Resource"], str) else row["Resource"])}
        self.assertNotIn(LATCH, written)
        self.assertNotIn(BASE + "/observability/releases/ledger.jsonl", written)
        self.assertNotIn(BASE + "/observability/releases/ledger.jsonl",
                         json.dumps(policy))
        self.assertFalse(any("/dispatch-history/" in value
                             for row in statements(policy)
                             for value in ([row["Resource"]] if isinstance(
                                 row["Resource"], str) else row["Resource"])))

    def test_verifier_never_writes(self):
        policy = iam.session_policy("verifier", "verifier", correlation_id=CID)
        self.assertNotIn("s3:PutObject", actions(policy))
        for row in statements(policy):
            self.assertNotEqual(row["Effect"], "Deny")


class StorageDenyContractTests(unittest.TestCase):
    """The bucket Deny set this adapter depends on is unchanged and exact."""

    ROLE = "arn:aws:iam::765761474007:role/BakataControlProductionCloseout"
    PINNED = ("DenyForeignDispatchWriter", "DenyNonConditionalDispatchHistoryWrite",
              "DenyUnconditionalDispatchLatchWrite", "DenyInvalidDispatchLatchCreate",
              "DenyWildcardDispatchLatchMatch", "DenyDualDispatchLatchConditions",
              "DenyUnencryptedDispatchWrite", "DenyDispatchDeletion",
              "DenyForeignCloseoutWriter", "DenyNonConditionalCloseoutWrite",
              "DenyUnencryptedCloseoutWrite", "DenyCloseoutDeletion",
              "DenyForeignReceiptWriter", "DenyNonConditionalReceiptWrite",
              "DenyUnencryptedReceiptWrite", "DenyReceiptDeletion",
              "DenyForeignLedgerWriter", "DenyUnencryptedLedgerWrite",
              "DenyLedgerDeletion")

    def rows(self):
        document = storage()
        return document["Resources"]["PackagePolicy"]["Properties"][
            "PolicyDocument"]["Statement"]

    def by_sid(self):
        return {row["Sid"]: row for row in self.rows() if row.get("Sid")}

    def test_pinned_denies_are_present_and_never_allow(self):
        rows = self.by_sid()
        for sid in self.PINNED:
            with self.subTest(sid=sid):
                self.assertIn(sid, rows)
                self.assertEqual(rows[sid]["Effect"], "Deny")
        for row in self.rows():
            resource = json.dumps(row.get("Resource"))
            if any(part in resource for part in (
                    "dispatch-latch", "dispatch-history", "dispatch-closeout",
                    "receipts/", "ledger.jsonl")):
                self.assertEqual(row["Effect"], "Deny", row.get("Sid"))

    def test_closeout_writer_deny_matches_the_adapter_role(self):
        row = self.by_sid()["DenyForeignCloseoutWriter"]
        self.assertEqual(row["Condition"]["ArnNotEquals"]["aws:PrincipalArn"],
                         self.ROLE)
        self.assertEqual(proposal("adapter")["role_arn"], self.ROLE)
        self.assertNotEqual(proposal("verifier")["role_arn"], self.ROLE)
        self.assertEqual(
            proposal("verifier")["separation"]["writer_role"], self.ROLE)

    def test_non_conditional_and_unencrypted_closeout_writes_stay_denied(self):
        rows = self.by_sid()
        self.assertEqual(
            rows["DenyNonConditionalCloseoutWrite"]["Condition"],
            {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}})
        self.assertEqual(
            rows["DenyUnencryptedCloseoutWrite"]["Condition"],
            {"StringNotEqualsIfExists": {
                "s3:x-amz-server-side-encryption": "AES256"}})
        self.assertEqual(
            rows["DenyCloseoutDeletion"]["Action"],
            ["s3:DeleteObject", "s3:DeleteObjectVersion"])
        self.assertIn("dispatch-closeout/*",
                      rows["DenyForeignCloseoutWriter"]["Resource"])
        # The recovery dossier lives under the same protected prefix.
        self.assertTrue(iam.dossier_prefix(CID).startswith(
            "observability/releases/production/dispatch-closeout/"))

    def test_versioning_is_enabled_and_dispatch_has_no_lifecycle_removal(self):
        properties = storage()["Resources"]["PackageBucket"]["Properties"]
        self.assertEqual(properties["VersioningConfiguration"], {"Status": "Enabled"})
        rules = properties.get("LifecycleConfiguration", {}).get("Fn::If", [None, None])[1]
        if isinstance(rules, dict):
            for rule in rules.get("Rules", []):
                self.assertNotIn("Expiration", rule)
                self.assertNotIn("ExpiredObjectDeleteMarker", rule)
                self.assertNotIn("dispatch", rule.get("Prefix", ""))

    def test_host_agent_prefix_guards_exist_and_are_exact(self):
        # The consolidated host-pull design applied the guards the offline
        # proposal once listed as pending: pin every one of them exactly.
        arn = BASE + "/observability/host-agent/bakata-prod-4gb"
        executor = "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"
        dispatcher = "arn:aws:iam::765761474007:role/BakataControlProductionDispatcher"
        approval = "arn:aws:iam::765761474007:role/BakataControlHostPullApproval"
        claims = arn + "/claims/*"
        receipts = arn + "/receipts/*"
        slot = arn + "/slot.json"
        artifacts = arn + "/artifacts/*"
        approvals = arn + "/approvals/*"

        def deny(sid, action, resource, condition=None):
            row = {"Sid": sid, "Effect": "Deny", "Principal": "*",
                   "Action": action, "Resource": resource}
            if condition is not None:
                row["Condition"] = condition
            return row

        expected = [
            deny("DenyForeignHostAgentWriter", "s3:PutObject",
                 [claims, receipts],
                 {"ArnNotEquals": {"aws:PrincipalArn": executor}}),
            deny("DenyNonConditionalHostAgentWrite", "s3:PutObject",
                 [claims, receipts],
                 {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            deny("DenyUnencryptedHostAgentWrite", "s3:PutObject",
                 [claims, receipts],
                 {"StringNotEqualsIfExists": {
                     "s3:x-amz-server-side-encryption": "AES256"}}),
            deny("DenyHostAgentDeletion",
                 ["s3:DeleteObject", "s3:DeleteObjectVersion"], arn + "/*"),
            deny("DenyHostAgentSlotOverwrite", "s3:PutObject", slot,
                 {"ArnNotEquals": {"aws:PrincipalArn": dispatcher}}),
            deny("DenyForeignHostAgentArtifactWriter", "s3:PutObject",
                 artifacts,
                 {"ArnNotEquals": {"aws:PrincipalArn": dispatcher}}),
            deny("DenyHostPullProjectionWithoutWriterPurpose", "s3:PutObject",
                 [slot, artifacts],
                 {"StringNotEqualsIfExists": {
                     "aws:PrincipalTag/bakata:purpose": "release-pull-slot-writer"}}),
            deny("DenyUnconditionalHostPullSlotWrite", "s3:PutObject", slot,
                 {"Null": {"s3:if-match": "true", "s3:if-none-match": "true"}}),
            deny("DenyWildcardHostPullSlotMatch", "s3:PutObject", slot,
                 {"StringEquals": {"s3:if-match": "*"}}),
            deny("DenyInvalidHostPullSlotCreate", "s3:PutObject", slot,
                 {"Null": {"s3:if-none-match": "false"},
                  "StringNotEquals": {"s3:if-none-match": "*"}}),
            deny("DenyDualHostPullSlotConditions", "s3:PutObject", slot,
                 {"Null": {"s3:if-match": "false", "s3:if-none-match": "false"}}),
            deny("DenyForeignHostPullApprovalWriter", "s3:PutObject", approvals,
                 {"ArnNotEquals": {"aws:PrincipalArn": approval}}),
            deny("DenyNonConditionalHostPullInputWrite", "s3:PutObject",
                 [approvals, artifacts],
                 {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            deny("DenyUnencryptedHostPullProjectionWrite", "s3:PutObject",
                 [approvals, artifacts, slot],
                 {"StringNotEqualsIfExists": {
                     "s3:x-amz-server-side-encryption": "AES256"}}),
        ]
        rows = [row for row in self.rows()
                if "observability/host-agent/bakata-prod-4gb/" in json.dumps(
                    row.get("Resource"))]
        self.assertEqual(rows, expected)


class HostAgentSeparationTests(unittest.TestCase):
    def test_poller_cannot_execute(self):
        poller = actions(iam.session_policy("host-agent", "poller"))
        execution = actions(iam.session_policy("host-agent", "execution",
                                               operation_id=OPERATION))
        self.assertEqual(poller, {"s3:GetObject"})
        self.assertIn("s3:PutObject", execution)
        self.assertNotEqual(poller, execution)

    def test_no_other_host_or_bucket_is_reachable(self):
        for contract, params in (("poller", {}), ("execution", {"operation_id": OPERATION})):
            policy = iam.session_policy("host-agent", contract, **params)
            for row in statements(policy):
                resources = [row["Resource"]] if isinstance(
                    row["Resource"], str) else row["Resource"]
                for resource in resources:
                    if resource == BASE:
                        self.assertEqual(row["Action"], "s3:ListBucketVersions")
                        continue
                    self.assertTrue(resource.startswith(
                        BASE + "/observability/host-agent/bakata-prod-4gb/"), resource)
                    self.assertNotIn("backup", resource)
                    self.assertNotIn("dispatch", resource)
                    self.assertNotIn("receipts/", resource.replace(
                        "host-agent/bakata-prod-4gb/receipts/", ""))


class IdentitySeparationTests(unittest.TestCase):
    def setUp(self):
        self.adapter = iam.session_policy("adapter", "adapter", correlation_id=CID)
        self.verifier = iam.session_policy("verifier", "verifier",
                                           correlation_id=CID)

    def test_writer_and_verifier_sessions_are_distinct(self):
        self.assertIn("s3:PutObject", actions(self.adapter))
        self.assertNotIn("s3:PutObject", actions(self.verifier))
        self.assertNotEqual(proposal("adapter")["session_contracts"]["adapter"]
                            ["session_name_pattern"],
                            proposal("verifier")["session_contracts"]["verifier"]
                            ["session_name_pattern"])
        self.assertIn(CLOSEOUT, json.dumps(self.adapter))
        self.assertIn(RECEIPT, json.dumps(self.verifier))
        self.assertNotIn(RECEIPT, json.dumps(self.adapter))

    def test_succession_is_not_inside_the_adapter_session(self):
        boundary = proposal("adapter")["succession_boundary"]
        self.assertIs(boundary["inside_adapter_session"], False)
        self.assertEqual(boundary["performed_by"],
                         "arn:aws:iam::765761474007:role/BakataControlProductionDispatcher")
        dispatcher = json.loads((ROOT / "infra/iam/bakata-prod-dispatcher.proposed.json")
                                .read_text())
        cas = next(row for row in dispatcher["inline_policy"]["Statement"]
                   if row["Sid"] == "CompareAndSwapLatch")
        self.assertEqual(cas["Condition"]["Null"],
                         {"s3:if-match": "false", "s3:if-none-match": "true"})
        self.assertEqual(cas["Condition"]["StringNotEquals"],
                         {"s3:if-match": "*"})

    def test_verifier_and_owner_identities_must_differ(self):
        # The closeout schema itself rejects equal verifier/owner subjects.
        import release_dispatch_latch as latch
        row = failure_closeout()
        row["owner_id"] = row["verifier_id"]
        with self.assertRaises(latch.Blocked):
            latch._validate_failure_closeout(row)
        row = failure_closeout()
        self.assertEqual(latch._validate_failure_closeout(row)["outcome"],
                         "failed-verified-no-effect")


class FollowObserverPolicyTests(unittest.TestCase):
    """M11: the follow lane needs a scope AWS actually supports."""

    def observer(self):
        return json.loads(
            (ROOT / "infra/iam/bakata-prod-observer.proposed.json").read_text())

    def test_get_command_invocation_uses_the_only_supported_scope(self):
        document = self.observer()
        rows = [row for row in document["inline_policy"]["Statement"]
                if row["Action"] == "ssm:GetCommandInvocation"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Resource"], "*")
        self.assertEqual(rows[0]["Condition"],
                         {"StringEquals": {"aws:RequestedRegion": "us-east-1"}})
        self.assertNotIn("ssm:resourceTag", json.dumps(document["inline_policy"]))

    def test_observer_still_cannot_send_the_production_deploy_document(self):
        # F4: the default follow proposal grants no SendCommand at all.
        follow = self.observer()
        self.assertEqual(follow["name"], "BakataReleaseProductionObserverFollow")
        self.assertIs(follow["granted_by_default"], True)
        self.assertEqual([row for row in follow["inline_policy"]["Statement"]
                          if row["Action"] == "ssm:SendCommand"], [])
        self.assertNotIn("BakataReleaseProductionDeploy",
                         follow["required_trust"]["principal_role"])
        self.assertNotIn("BakataReleaseProductionExecution",
                         follow["required_trust"]["principal_role"])
        # The send capability lives only in its own proposal, with the
        # account-pinned document ARN and no default grant.
        staging = json.loads((ROOT / "infra/iam/bakata-prod-staging-observe."
                              "proposed.json").read_text())
        self.assertEqual(staging["name"],
                         "BakataReleaseProductionStagingObserve")
        self.assertIs(staging["granted_by_default"], False)
        rows = [row for row in staging["inline_policy"]["Statement"]
                if row["Action"] == "ssm:SendCommand"]
        resources = []
        for row in rows:
            resources.extend([row["Resource"]] if isinstance(
                row["Resource"], str) else row["Resource"])
        self.assertEqual(sorted(resources), [
            "arn:aws:ssm:us-east-1:765761474007:document/Bakata-Prod-Staging-Observe",
            "arn:aws:ssm:us-east-1:765761474007:managed-instance/mi-00a0a0f9c8820db5c"])
        self.assertFalse(any("Bakata-Prod-Deploy" in item
                             or "AWS-RunShellScript" in item for item in resources))
        self.assertEqual([row for row in staging["inline_policy"]["Statement"]
                          if row["Action"] == "ssm:GetCommandInvocation"], [])

    def test_sender_and_reader_identities_stay_separate(self):
        execution = json.loads(
            (ROOT / "infra/iam/bakata-prod-execution.proposed.json").read_text())
        actions = set()
        for row in execution["inline_policy"]["Statement"]:
            actions.update([row["Action"]] if isinstance(row["Action"], str)
                           else row["Action"])
        self.assertEqual(actions, {"ssm:SendCommand"})
        self.assertNotIn("ssm:GetCommandInvocation", actions)

    def test_risk_is_declared_not_hidden(self):
        scope = self.observer()["get_command_invocation_scope"]
        self.assertEqual(scope["resource_level_scoping"], "not-supported")
        self.assertEqual(scope["service_condition_keys"], "not-supported")
        self.assertIn("any command invocation", scope["risk"])
        self.assertIn("owner", scope["risk"].lower())
        self.assertIn("stdout/stderr", scope["risk"])


class SignatureContractTests(unittest.TestCase):
    """A4: 64-hex values are opaque attestations, not verified signatures."""

    def contract(self):
        return proposal("adapter")["signature_contract"]

    def test_current_state_is_declared_opaque(self):
        contract = self.contract()
        self.assertEqual(contract["current_state"], "opaque-attestation")
        self.assertIs(contract["verified_cryptographically"], False)
        self.assertEqual(contract["fields"],
                         ["verifier_attestation", "owner_attestation"])
        self.assertIn("64", contract["current_validation"])
        self.assertIn("not proof", contract["gap"])

    def test_hex_only_validation_is_a_real_gap(self):
        import release_dispatch_latch as latch
        row = failure_closeout()
        for value in ("0" * 64, "a" * 64, "f" * 64):
            with self.subTest(value=value):
                self.assertEqual(
                    latch._validate_failure_closeout(
                        dict(row, verifier_attestation=value))["verifier_attestation"],
                    value)
        for value in ("g" * 64, "a" * 63, "A" * 64, "a" * 65):
            with self.subTest(value=value):
                with self.assertRaises(latch.Blocked):
                    latch._validate_failure_closeout(
                        dict(row, verifier_attestation=value))

    def test_future_contract_pins_keys_outside_the_signed_data(self):
        future = self.contract()["proposed_future_verification"]
        self.assertIs(future["not_created_here"], True)
        self.assertIs(future["applied"], False)
        self.assertEqual(future["message_type"], "DIGEST")
        self.assertEqual(future["signing_algorithm"], "ECDSA_SHA_384")
        self.assertIn("removed", future["message"])
        self.assertNotEqual(future["verifier_key_arn_template"],
                            future["owner_key_arn_template"])
        self.assertIn("verifier_id != owner_id", future["identity_requirements"])
        self.assertIn("never read from the closeout",
                      json.dumps(future["key_custody"]))
        for row in future["iam_permissions"]:
            with self.subTest(sid=row["Sid"]):
                self.assertEqual(row["Effect"], "Allow")
                self.assertIn(row["Action"], ("kms:Sign", "kms:Verify"))
                resources = [row["Resource"]] if isinstance(
                    row["Resource"], str) else row["Resource"]
                for resource in resources:
                    self.assertTrue(resource.startswith(
                        "arn:aws:kms:us-east-1:765761474007:key/"))
                    self.assertNotIn("*", resource)
                self.assertEqual(row["Condition"]["StringEquals"]["kms:MessageType"],
                                 "DIGEST")
                self.assertEqual(
                    row["Condition"]["StringEquals"]["kms:SigningAlgorithm"],
                    "ECDSA_SHA_384")

    def test_no_kms_permission_leaks_into_a_current_session(self):
        for (name, contract), policy in rendered().items():
            with self.subTest(name=name, contract=contract):
                self.assertNotIn("kms:", json.dumps(policy))
        for name in iam.PROPOSALS:
            for row in proposal(name).get(
                    "identity_policy_additions", {}).get("Statement", []):
                self.assertNotIn("kms:", json.dumps(row))


if __name__ == "__main__":
    unittest.main()
