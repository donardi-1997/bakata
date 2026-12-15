import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import release_ledger as ledger  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
CID = "c" * 64


def entry(state="requested", **overrides):
    row = {"schema": ledger.SCHEMA, "correlation_id": CID, "sha": SHA,
           "target": "production", "state": state, "verified": False,
           "created": "2026-12-09T17:00:00+00:00"}
    row.update(overrides)
    return row


COMMAND = "12345678-1234-1234-1234-123456789abc"


def closeout_row(**overrides):
    row = entry("succeeded", verified=True,
                created="2026-12-11T16:00:00+00:00", generation=1,
                command_id=COMMAND, receipt_version="receipt-v1",
                receipt_sha256="e" * 64, admission_sha256="f" * 64,
                closed_at="2026-12-11T16:00:00+00:00",
                outcome="succeeded-verified")
    row.update(overrides)
    return row


class LedgerTests(unittest.TestCase):
    def test_append_roundtrip_and_idempotency(self):
        text = ledger.append("", entry())
        self.assertEqual(ledger.parse(text)[0]["state"], "requested")
        self.assertEqual(ledger.append(text, entry()), text)
        text = ledger.append(text, entry("validated"))
        text = ledger.append(text, entry("dispatched", run_id=7, run_attempt=1))
        self.assertEqual(ledger.state(ledger.parse(text), CID), "dispatched")

    def test_state_machine_is_closed(self):
        text = ledger.append("", entry())
        with self.assertRaisesRegex(ValueError, "invalid-transition"):
            ledger.append(text, entry("succeeded", verified=True))
        with self.assertRaisesRegex(ValueError, "invalid-transition"):
            ledger.append(text, entry("running"))
        with self.assertRaisesRegex(ValueError, "request-must-start"):
            ledger.append("", entry("validated"))

    def test_request_identity_cannot_change(self):
        text = ledger.append("", entry())
        with self.assertRaisesRegex(ValueError, "conflicting-request"):
            ledger.append(text, entry("validated", sha=OTHER))
        with self.assertRaisesRegex(ValueError, "conflicting-request"):
            ledger.append(text, entry("validated", target="qa"))

    def test_verified_only_on_success(self):
        with self.assertRaises(ValueError):
            ledger.validate(entry("verifying", verified=True))
        self.assertTrue(ledger.validate(entry("succeeded", verified=True))["verified"])

    def test_free_text_and_secrets_are_rejected(self):
        for note in ("token ghp_secret", "UPPER", "x" * 41):
            with self.assertRaises(ValueError):
                ledger.validate(entry(note=note))
        self.assertEqual(ledger.validate(entry(note="backup-verified"))["note"], "backup-verified")
        with self.assertRaises(ValueError):
            ledger.validate(dict(entry(), token="secret"))  # dropped, not stored

    def test_parse_bounds_and_tampering(self):
        with self.assertRaises(ValueError):
            ledger.parse("{not json}")
        with self.assertRaises(ValueError):
            ledger.parse(" " * (ledger.MAX_LINE + 1))
        with self.assertRaises(ValueError):
            ledger.parse("\n".join([ledger.serialize(entry())] * (ledger.MAX_ENTRIES + 1)))
        self.assertEqual(len(ledger.parse(ledger.serialize(entry()))), 1)

    def test_rollback_and_summary(self):
        rows = [entry("requested"),
                entry("validated"),
                entry("dispatched"),
                entry("running"),
                entry("verifying"),
                entry("succeeded", verified=True)]
        self.assertEqual(ledger.rollback_target(rows, "production", "d" * 40), SHA)
        self.assertIsNone(ledger.rollback_target(rows, "production", SHA))
        self.assertIsNone(ledger.rollback_target(rows, "qa", SHA))
        result = ledger.summary(rows)
        self.assertEqual(result["targets"]["production"]["state"], "succeeded")
        self.assertIsNone(result["targets"]["qa"])
        self.assertEqual(result["counts"]["succeeded"], 1)



class CloseoutLedgerTests(unittest.TestCase):
    def test_closeout_entry_builder_and_append_roundtrip(self):
        built = ledger.closeout_entry(
            sha=SHA, correlation_id=CID, generation=2, command_id=COMMAND,
            receipt_version="receipt-v9", receipt_sha256="e" * 64,
            admission_sha256="f" * 64, closed_at="2026-12-11T16:00:00+00:00")
        self.assertEqual(built, closeout_row(generation=2, receipt_version="receipt-v9"))
        text = ledger.append_closeout("", built)
        rows = ledger.parse(text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "succeeded")
        self.assertTrue(rows[0]["verified"])
        self.assertEqual(rows[0]["outcome"], "succeeded-verified")
        self.assertEqual(ledger.state(rows, CID), "succeeded")
        self.assertEqual(ledger.rollback_target(rows, "production", OTHER), SHA)
        # An identical rerun is a no-op, never a second row.
        self.assertEqual(ledger.append_closeout(text, built), text)

    def test_closeout_evidence_is_all_or_nothing_and_verified_only(self):
        for key in ledger.CLOSEOUT_EVIDENCE:
            with self.subTest(missing=key):
                row = closeout_row()
                del row[key]
                with self.assertRaises(ValueError):
                    ledger.validate(row)
                with self.assertRaises(ValueError):
                    ledger.append_closeout("", row)
        # A legacy row with no evidence at all reaches the explicit check.
        with self.assertRaisesRegex(ValueError, "closeout-evidence-required"):
            ledger.append_closeout("", entry("succeeded", verified=True))
        for changes in ({"verified": False}, {"state": "verifying"},
                        {"state": "failed", "verified": False}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    ledger.validate(closeout_row(**changes))

    def test_closeout_evidence_values_are_closed(self):
        for changes in ({"generation": 0}, {"generation": True},
                        {"command_id": "not-a-command"},
                        {"receipt_version": "null"}, {"receipt_version": ""},
                        {"receipt_version": "has space"},
                        {"receipt_sha256": "E" * 64},
                        {"admission_sha256": "short"},
                        {"outcome": "dispatched"},
                        {"closed_at": "2026-12-11T16:00:00Z"},
                        {"closed_at": "2026-12-11 16:00:00+00:00"},
                        {"raw_receipt": "must-not-be-stored"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    ledger.validate(closeout_row(**changes))

    def test_closeout_append_conflicts_fail_closed(self):
        text = ledger.append_closeout("", closeout_row())
        # Same dedupe key, different evidence: conflict, not a duplicate.
        with self.assertRaisesRegex(ValueError, "conflicting-closeout"):
            ledger.append_closeout(text, closeout_row(
                closed_at="2026-12-11T16:05:00+00:00",
                created="2026-12-11T16:05:00+00:00"))
        # Same correlation, different admission: conflict.
        with self.assertRaisesRegex(ValueError, "conflicting-closeout"):
            ledger.append_closeout(text, closeout_row(admission_sha256="9" * 64))
        # Same correlation, different release identity: conflict.
        with self.assertRaisesRegex(ValueError, "conflicting-request"):
            ledger.append_closeout(text, closeout_row(sha=OTHER))
        # Same admission under a different correlation: conflict.
        with self.assertRaisesRegex(ValueError, "conflicting-closeout"):
            ledger.append_closeout(text, closeout_row(correlation_id="d" * 64))

    def test_legacy_rows_without_evidence_still_parse(self):
        rows = ledger.parse(ledger.serialize(entry()))
        self.assertNotIn("admission_sha256", rows[0])
        text = ledger.append_closeout(ledger.serialize(entry()) + "\n", closeout_row())
        self.assertEqual(len(ledger.parse(text)), 2)


class ProductionReceiptTests(unittest.TestCase):
    def evidence(self):
        import hashlib
        binding = {"sha": SHA, "target": "production", "ci_run": 5,
                   "ci_attempt": 2, "artifact_id": 9}
        cid = hashlib.sha256(json.dumps(binding, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()
        binding.update(correlation_id=cid, github_digest="sha256:" + "d"*64,
                       runtime_digest="e"*64, run_id=71, run_attempt=1,
                       command_id="12345678-1234-1234-1234-123456789abc",
                       managed_node=ledger.PROD_NODE, document=ledger.PROD_DOCUMENT,
                       document_version="1")
        receipt = dict(binding, schema=ledger.PROD_RECEIPT_SCHEMA, state="succeeded",
                       observed_at="2026-12-11T13:25:00Z",
                       backup_receipt_sha256="1"*64, restore_receipt_sha256="2"*64,
                       previous_runtime_digest="3"*64, observed_runtime_digest="e"*64,
                       checks=dict.fromkeys(ledger.PROD_CHECKS, "pass"),
                       commercial_recovery_verified=False)
        return receipt, binding

    def match(self, receipt, binding):
        return ledger.match_production_receipt(receipt, binding,
                    started_at="2026-12-11T13:20:00Z", now="2026-12-11T13:30:00Z")

    def test_exact_receipt_is_not_authority(self):
        receipt, binding = self.evidence()
        result = self.match(receipt, binding)
        self.assertTrue(result["contract_matched"])
        self.assertFalse(result["deployment_verified"])
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(len(result["receipt_sha256"]), 64)

    def test_reject_mismatched_and_incomplete_evidence(self):
        for key, value in (("sha", OTHER), ("correlation_id", CID), ("ci_run", True),
                           ("run_id", 72), ("run_attempt", 2), ("artifact_id", 8),
                           ("command_id", "wrong"), ("github_digest", "sha256:"+"f"*64),
                           ("managed_node", "mi-other"), ("document_version", "$LATEST"),
                           ("observed_runtime_digest", "f"*64),
                           ("backup_receipt_sha256", None),
                           ("restore_receipt_sha256", None),
                           ("commercial_recovery_verified", True),
                           ("state", "rolled-back"),
                           ("observed_at", "2026-12-11T13:19:59Z"),
                           ("observed_at", "2026-12-11T13:30:01Z"),
                           ("observed_at", "2026-12-11T13:25:00")):
            with self.subTest(key=key, value=value):
                receipt, binding = self.evidence()
                receipt[key] = value
                with self.assertRaises(ValueError):
                    self.match(receipt, binding)
        receipt, binding = self.evidence()
        del receipt["checks"]["woocommerce"]
        with self.assertRaises(ValueError):
            self.match(receipt, binding)
        receipt, binding = self.evidence()
        receipt["checks"]["mariadb"] = "fail"
        with self.assertRaises(ValueError):
            self.match(receipt, binding)
        receipt, binding = self.evidence()
        receipt["raw_log"] = "not admitted"
        with self.assertRaises(ValueError):
            self.match(receipt, binding)

    def test_agreeing_but_wrong_target_or_correlation_is_rejected(self):
        for key, value in (("target", "qa"), ("managed_node", "mi-other"),
                           ("document", "AWS-RunShellScript"),
                           ("document_version", "$LATEST"), ("correlation_id", CID)):
            receipt, binding = self.evidence()
            receipt[key] = binding[key] = value
            with self.assertRaises(ValueError):
                self.match(receipt, binding)

    def test_legacy_cli_success_and_green_ci_are_not_receipts(self):
        _, binding = self.evidence()
        for row in ({"schema": "bakata-prod-release-cli-v1", "state": "succeeded",
                     "verified": True, "sha": SHA},
                    {"conclusion": "success", "head_sha": SHA}):
            with self.assertRaises(ValueError):
                self.match(row, binding)



class ReceiptTransportTests(unittest.TestCase):
    def setUp(self):
        import base64
        import hashlib
        import io
        from unittest.mock import Mock
        import release_receipt_transport as transport
        self.transport = transport
        self.receipt, self.expected = ProductionReceiptTests().evidence()
        self.time = dict(started_at="2026-12-11T13:20:00Z", now="2026-12-11T13:30:00Z")
        self.raw = json.dumps(self.receipt, sort_keys=True, separators=(",", ":")).encode()
        self.checksum = base64.b64encode(hashlib.sha256(self.raw).digest()).decode()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.version = "opaque-version-1"
        self.client = Mock()
        self.client.put_object.return_value = {
            "VersionId": self.version, "ChecksumSHA256": self.checksum,
            "ServerSideEncryption": "AES256"}
        self.client.get_object.return_value = {
            "VersionId": self.version, "ChecksumSHA256": self.checksum,
            "ServerSideEncryption": "AES256", "ContentType": "application/json",
            "ContentLength": len(self.raw), "Body": io.BytesIO(self.raw)}

    def publish(self):
        return self.transport.publish(self.client, self.receipt, self.expected, **self.time)

    def read(self):
        return self.transport.read(self.client, self.expected, version_id=self.version,
                                   receipt_sha256=self.digest, **self.time)

    def test_conditional_write_and_versioned_read(self):
        tx = self.transport
        publication = self.publish()
        self.assertFalse(publication["deployment_verified"])
        self.assertEqual(publication["receipt_sha256"], self.digest)
        args = self.client.put_object.call_args.kwargs
        self.assertEqual(args, dict(Bucket=tx.BUCKET, Key=tx.receipt_key(self.expected["correlation_id"]),
            Body=self.raw, ExpectedBucketOwner=tx.ACCOUNT, ContentType="application/json",
            ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
            ChecksumSHA256=self.checksum, IfNoneMatch="*"))
        result = self.read()
        self.assertEqual(result["state"], "verifying")
        self.assertFalse(result["deployment_verified"])
        self.client.get_object.assert_called_once_with(
            Bucket=tx.BUCKET, Key=args["Key"], VersionId=self.version,
            ExpectedBucketOwner=tx.ACCOUNT, ChecksumMode="ENABLED")
        self.assertTrue(self.client.get_object.return_value["Body"].closed)

    def test_invalid_receipt_never_writes(self):
        self.receipt["observed_runtime_digest"] = "f"*64
        with self.assertRaises(ValueError):
            self.publish()
        self.client.put_object.assert_not_called()

    def test_lost_response_and_missing_version_never_retry(self):
        self.client.put_object.side_effect = TimeoutError("untrusted diagnostic")
        with self.assertRaisesRegex(ValueError, "^receipt-publication-reconciliation-required$"):
            self.publish()
        self.client.put_object.assert_called_once()
        self.client.get_object.assert_not_called()
        self.client.put_object.reset_mock(side_effect=True)
        self.client.put_object.return_value["VersionId"] = "null"
        with self.assertRaisesRegex(ValueError, "reconciliation-required"):
            self.publish()
        self.client.put_object.assert_called_once()

    def test_reject_drift_and_close_body(self):
        import io
        for key, value in (("VersionId", "other"), ("ChecksumSHA256", "wrong"),
                           ("ContentLength", 9000), ("ContentType", "text/plain"),
                           ("ServerSideEncryption", None), ("DeleteMarker", True),
                           ("Body", None)):
            with self.subTest(key=key):
                self.setUp()
                if key == "Body":
                    value = io.BytesIO(b"x"*len(self.raw))
                self.client.get_object.return_value[key] = value
                body = self.client.get_object.return_value["Body"]
                with self.assertRaises(ValueError):
                    self.read()
                self.assertTrue(body.closed)
        self.setUp()
        self.digest = "f"*64
        with self.assertRaises(ValueError):
            self.read()

    def test_exact_object_policies(self):
        tx = self.transport
        policies = tx.proposed_session_policies(self.expected["correlation_id"], self.version)
        publisher = policies["publisher"]["Statement"][0]
        reader = policies["reader"]["Statement"][0]
        self.assertEqual(publisher["Action"], "s3:PutObject")
        self.assertEqual(reader["Action"], "s3:GetObjectVersion")
        self.assertEqual(publisher["Resource"], reader["Resource"])
        self.assertNotIn("*", publisher["Resource"])
        self.assertEqual(publisher["Condition"]["StringEquals"]["s3:if-none-match"], "*")
        self.assertEqual(reader["Condition"]["StringEquals"]["s3:VersionId"], self.version)
        for invalid in ("", "../other", "a"*63, "A"*64):
            with self.assertRaises(ValueError):
                tx.receipt_key(invalid)
        with self.assertRaises(ValueError):
            tx.proposed_session_policies(self.expected["correlation_id"], "null")



class DispatchLatchTests(unittest.TestCase):
    def setUp(self):
        import datetime as dt
        import io
        import hashlib
        from unittest.mock import Mock
        import release_request_api as requests
        import release_dispatch_latch as latch
        self.latch=latch
        self.requests=requests
        self.now=dt.datetime(2026,12,11,16,0,tzinfo=dt.timezone.utc)
        self.client=Mock()
        self.store=latch.DispatchLatch(self.client)
        self.obj=None
        self.objects={}
        self.version=0
        self.lose=False
        self.lose_history=False
        self.fail_ledger_put=False
        class Missing(Exception):
            response={"Error":{"Code":"NoSuchKey"}}
        class Conflict(Exception):
            response={"Error":{"Code":"PreconditionFailed"}}
        def get(**kw):
            obj=self.obj if kw["Key"]==latch.KEY else self.objects.get(kw["Key"])
            if obj is None or ("VersionId" in kw and kw["VersionId"]!=obj["VersionId"]):
                raise Missing()
            return dict(obj,Body=io.BytesIO(obj["raw"]))
        def put(**kw):
            key=kw["Key"]
            if key==ledger.STORAGE_KEY and self.fail_ledger_put:
                raise TimeoutError("lost ledger response")
            old=self.obj if key==latch.KEY else self.objects.get(key)
            if old is None:
                if kw.get("IfNoneMatch")!="*":
                    raise Conflict()
            elif key!=latch.KEY or kw.get("IfMatch")!=old["ETag"]:
                raise Conflict()
            self.version+=1
            raw=kw["Body"]
            obj={"raw":raw,"ETag":'"'+hashlib.md5(raw).hexdigest()+'"',
                 "VersionId":str(self.version),"ContentLength":len(raw),
                 "ContentType":"application/json","ServerSideEncryption":"AES256",
                 "ChecksumSHA256":kw["ChecksumSHA256"]}
            if key==latch.KEY:
                self.obj=obj
            else:
                self.objects[key]=obj
            if (key==latch.KEY and self.lose) or (key.startswith(latch.HISTORY_PREFIX) and self.lose_history):
                raise TimeoutError("lost response")
            return {k:obj[k] for k in ("ETag","VersionId","ChecksumSHA256","ServerSideEncryption")}
        self.client.get_object.side_effect=get
        self.client.put_object.side_effect=put
        self.client.list_object_versions.side_effect=lambda **kw: {
            "Prefix":kw["Prefix"],"IsTruncated":False,
            "Versions":[] if kw["Prefix"]!=latch.KEY or self.obj is None else [{"Key":latch.KEY,"VersionId":self.obj["VersionId"]}]}

    def reservation(self, sha=SHA):
        return self.requests.reservation(
            {"sha":sha,"target":"production","ci_run":5,"ci_attempt":1,
             "publisher_run":7,"publisher_attempt":1,"artifact_id":9,
             "github_digest":"sha256:"+"b"*64},
            "12345678-1234-1234-1234-123456789abc", self.now)

    def pins(self, sha=SHA):
        import hashlib
        row=self.reservation(sha)
        cid=row["correlation_id"]
        key=self.requests.PREFIX+cid+".json"
        if key not in self.objects:
            raw=self.requests._canonical(row)
            self.objects[key]={"raw":raw,"VersionId":"intake-v1","ContentLength":len(raw),
                               "ContentType":"application/json","ServerSideEncryption":"AES256",
                               "ChecksumSHA256":self.requests._checksum(raw)}
        return cid,{"version_id":"intake-v1","request_sha256":hashlib.sha256(self.objects[key]["raw"]).hexdigest()}

    def reserve(self, sha=SHA, run=101):
        cid,pins=self.pins(sha)
        return self.store.reserve(cid,**pins,run_id=run,run_attempt=1,now=self.now)

    def receipt_for(self, cid, command):
        import hashlib
        import release_ledger as ledger
        import release_receipt as builder
        import release_receipt_transport as transport
        runtime = "c" * 64
        expected = {"sha": SHA, "correlation_id": cid, "target": "production",
                    "ci_run": 5, "ci_attempt": 1, "artifact_id": 9,
                    "github_digest": "sha256:" + "b" * 64, "runtime_digest": runtime,
                    "run_id": 101, "run_attempt": 1, "command_id": command,
                    "managed_node": "mi-00a0a0f9c8820db5c",
                    "document": "Bakata-Prod-Deploy", "document_version": "1"}
        receipt = builder.build(
            sha=SHA, correlation_id=cid, ci_run=5, ci_attempt=1, artifact_id=9,
            github_digest=expected["github_digest"], runtime_digest=runtime,
            previous_runtime_digest="d" * 64, run_id=101, run_attempt=1,
            command_id=command, managed_node=expected["managed_node"],
            document=expected["document"], document_version="1",
            observed_at=self.now.isoformat(), observed_runtime_digest=runtime,
            backup_receipt_sha256="e" * 64, restore_receipt_sha256="f" * 64,
            checks={key: "pass" for key in ledger.PROD_CHECKS})
        raw = self.requests._canonical(receipt)
        self.objects[transport.PREFIX + cid + ".json"] = {
            "raw": raw, "VersionId": "receipt-v1", "ContentLength": len(raw),
            "ContentType": "application/json", "ServerSideEncryption": "AES256",
            "ChecksumSHA256": self.requests._checksum(raw)}
        return expected, "receipt-v1", hashlib.sha256(raw).hexdigest()

    def test_exact_absence_listing_and_403(self):
        class Denied(Exception):
            response={"Error":{"Code":"AccessDenied"}}
        self.client.get_object.side_effect=Denied()
        self.assertIsNone(self.store.inspect())
        self.client.list_object_versions.assert_called_once_with(
            Bucket=self.requests.BUCKET,Prefix=self.latch.KEY,MaxKeys=1,
            ExpectedBucketOwner=self.requests.ACCOUNT)
        self.client.put_object.assert_not_called()

    def test_tombstones_truncation_and_uncertainty_block_absence(self):
        for changes in ({"Versions":[{"Key":self.latch.KEY}]},
                        {"DeleteMarkers":[{"Key":self.latch.KEY}]},
                        {"IsTruncated":True},{"Prefix":""},{"NextKeyMarker":"x"},
                        {"CommonPrefixes":[{"Prefix":"x"}]},{"Versions":None}):
            with self.subTest(changes=changes):
                self.client.list_object_versions.side_effect=None
                self.client.list_object_versions.return_value=dict(
                    {"Prefix":self.latch.KEY,"IsTruncated":False},**changes)
                with self.assertRaisesRegex(self.latch.Blocked,"absence-unverified"):
                    self.store.inspect()
        self.client.list_object_versions.side_effect=TimeoutError()
        with self.assertRaisesRegex(self.latch.Blocked,"absence-unverified"):
            self.store.inspect()
        self.client.put_object.assert_not_called()

    def test_dispatcher_proposed_policy_isolated(self):
        proposed=json.loads((ROOT/"infra/iam/bakata-prod-dispatcher.proposed.json").read_text())
        self.assertIsNone(proposed["trust_policy"])
        self.assertFalse(proposed["activation"])
        self.assertFalse(proposed["execution_authority"])
        statements=proposed["inline_policy"]["Statement"]
        arn="arn:aws:s3:::"+self.requests.BUCKET
        latch=arn+"/"+self.latch.KEY
        history=arn+"/"+self.latch.HISTORY_PREFIX+"*.json"
        closeout=arn+"/"+self.latch.CLOSEOUT_PREFIX+"*.json"
        requests=arn+"/"+self.requests.PREFIX+"*.json"
        owner={"s3:ResourceAccount":self.requests.ACCOUNT}
        def allow(sid, action, resource, condition):
            return {"Sid":sid,"Effect":"Allow","Action":action,
                    "Resource":resource,"Condition":condition}
        self.assertEqual(statements,[
            allow("ReadPinnedIntake","s3:GetObjectVersion",requests,{"StringEquals":owner}),
            allow("ReadCurrentLatch","s3:GetObject",latch,{"StringEquals":owner}),
            allow("ProveLatchAbsence","s3:ListBucketVersions",arn,
                  {"StringEquals":dict(owner,**{"s3:prefix":self.latch.KEY}),"NumericLessThanEquals":{"s3:max-keys":"1"}}),
            allow("CreateDispatchHistory","s3:PutObject",history,
                  {"StringEquals":dict(owner,**{"s3:if-none-match":"*","s3:x-amz-server-side-encryption":"AES256"})}),
            allow("ReadDispatchCloseout","s3:GetObject",closeout,{"StringEquals":owner}),
            allow("CreateLatch","s3:PutObject",latch,
                  {"StringEquals":dict(owner,**{"s3:if-none-match":"*","s3:x-amz-server-side-encryption":"AES256"}),"Null":{"s3:if-match":"true"}}),
            allow("CompareAndSwapLatch","s3:PutObject",latch,
                  {"StringEquals":dict(owner,**{"s3:x-amz-server-side-encryption":"AES256"}),"Null":{"s3:if-match":"false","s3:if-none-match":"true"},"StringNotEquals":{"s3:if-match":"*"}}),
        ])

    def test_closeout_proposed_policy_isolated(self):
        proposed=json.loads((ROOT/"infra/iam/bakata-prod-closeout.proposed.json").read_text())
        self.assertIsNone(proposed["trust_policy"])
        self.assertFalse(proposed["activation"])
        self.assertFalse(proposed["execution_authority"])
        statements=proposed["inline_policy"]["Statement"]
        self.assertEqual([s["Sid"] for s in statements],
                         ["ReadCurrentLatch","ReadDispatchCloseout","ReadPinnedReceipt","ProveCloseoutAbsence","CreateCloseout","ReadLedger","WriteLedger"])
        self.assertEqual(statements[2]["Action"],"s3:GetObjectVersion")
        self.assertIn("/receipts/*.json",statements[2]["Resource"])
        self.assertEqual(statements[3]["Sid"],"ProveCloseoutAbsence")
        self.assertEqual(statements[3]["Effect"],"Allow")
        self.assertEqual(statements[3]["Action"],"s3:ListBucketVersions")
        self.assertTrue(statements[3]["Resource"].endswith("bakata-control-storage-packagebucket-e2v3ayi3y7c3"))
        self.assertNotIn("/*",statements[3]["Resource"])
        self.assertEqual(statements[3]["Condition"]["StringEquals"]["s3:ResourceAccount"],"765761474007")
        self.assertEqual(statements[3]["Condition"]["StringLike"]["s3:prefix"],
                         "observability/releases/production/dispatch-closeout/*")
        self.assertEqual(statements[3]["Condition"]["NumericLessThanEquals"]["s3:max-keys"],"1")
        self.assertEqual(statements[4]["Action"],"s3:PutObject")
        self.assertIn("dispatch-closeout/*.json",statements[4]["Resource"])
        self.assertEqual(statements[4]["Condition"]["StringEquals"]["s3:if-none-match"],"*")
        ledger="arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/ledger.jsonl"
        self.assertEqual(statements[5]["Sid"],"ReadLedger")
        self.assertEqual(statements[5]["Effect"],"Allow")
        self.assertEqual(statements[5]["Action"],"s3:GetObject")
        self.assertEqual(statements[5]["Resource"],ledger)
        self.assertEqual(statements[5]["Condition"],
                         {"StringEquals":{"s3:ResourceAccount":"765761474007"}})
        self.assertEqual(statements[6]["Sid"],"WriteLedger")
        self.assertEqual(statements[6]["Effect"],"Allow")
        self.assertEqual(statements[6]["Action"],"s3:PutObject")
        self.assertEqual(statements[6]["Resource"],ledger)
        self.assertEqual(statements[6]["Condition"],
                         {"StringEquals":{"s3:ResourceAccount":"765761474007",
                                          "s3:x-amz-server-side-encryption":"AES256"}})

    def test_read_closeout_proves_absence_on_access_denied(self):
        class Denied(Exception):
            response={"Error":{"Code":"AccessDenied"}}
        self.client.get_object.side_effect=Denied()
        self.client.list_object_versions.side_effect=lambda **kw: {
            "Prefix":kw["Prefix"],"IsTruncated":False,"Versions":[],
            "DeleteMarkers":[],"CommonPrefixes":[]}
        self.assertIsNone(self.store.read_closeout(CID))
        self.client.list_object_versions.assert_called_once_with(
            Bucket=self.requests.BUCKET,
            Prefix=self.latch.CLOSEOUT_PREFIX+CID+".json",MaxKeys=1,
            ExpectedBucketOwner=self.requests.ACCOUNT)
        key=self.latch.CLOSEOUT_PREFIX+CID+".json"
        self.client.list_object_versions.side_effect=lambda **kw: {
            "Prefix":kw["Prefix"],"IsTruncated":False,
            "Versions":[{"Key":key,"VersionId":"v1"}],
            "DeleteMarkers":[],"CommonPrefixes":[]}
        with self.assertRaisesRegex(self.latch.Blocked,"closeout-unverified"):
            self.store.read_closeout(CID)
        self.client.list_object_versions.side_effect=Denied()
        with self.assertRaisesRegex(self.latch.Blocked,"closeout-unverified"):
            self.store.read_closeout(CID)

    def test_target_exclusive_and_no_expiry(self):
        import datetime as dt
        first=self.reserve()
        self.assertFalse(first["row"]["execution_authorized"])
        self.now+=dt.timedelta(days=30)
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            self.reserve(OTHER,102)
        self.assertEqual(self.client.put_object.call_count,2)
        self.assertEqual(self.store.inspect(),first)

    def test_stale_claim_and_intent_block_cancel_and_retry(self):
        first=self.reserve()
        intent=self.store.advance(first,"send-intent",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"stale-claim"):
            self.store.advance(first,"cancelled-before-send",now=self.now)
        with self.assertRaises(self.latch.Blocked):
            self.store.advance(intent,"cancelled-before-send",now=self.now)
        recorded=self.store.advance(intent,"command-recorded",now=self.now,
                        command_id="12345678-1234-1234-1234-123456789abc")
        hold=self.store.advance(recorded,"reconciliation-required",now=self.now)
        self.assertEqual(hold["row"]["command_id"],recorded["row"]["command_id"])
        with self.assertRaises(self.latch.Blocked):
            self.reserve(OTHER,102)

    def test_pre_intent_cancel_can_allow_distinct_request(self):
        first=self.reserve()
        self.store.advance(first,"cancelled-before-send",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            self.reserve(SHA,102)
        next_claim=self.reserve(OTHER,102)
        self.assertEqual(next_claim["row"]["generation"],2)
        self.assertNotEqual(first["row"]["nonce"],next_claim["row"]["nonce"])

    def test_historical_correlation_never_reacquires_after_two_cancellations(self):
        first=self.reserve()
        self.store.advance(first,"cancelled-before-send",now=self.now)
        second=self.reserve(OTHER,102)
        self.store.advance(second,"cancelled-before-send",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            self.reserve(SHA,103)
        self.assertEqual(self.store.inspect()["row"]["generation"],2)

    def test_lost_admission_response_blocks_replay_without_target_claim(self):
        self.lose_history=True
        with self.assertRaisesRegex(self.latch.Blocked,"admission-reconciliation-required"):
            self.reserve()
        self.assertIsNone(self.store.inspect())
        self.lose_history=False
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            self.reserve(SHA,102)
        self.assertIsNone(self.store.inspect())
        self.assertEqual(self.reserve(OTHER,103)["row"]["generation"],1)

    def test_invalid_intake_version_or_digest_never_writes(self):
        cid,pins=self.pins()
        for changes in ({"version_id":"wrong"},{"request_sha256":"f"*64}):
            with self.assertRaisesRegex(self.latch.Blocked,"reservation-pin-unverified"):
                self.store.reserve(cid,**dict(pins,**changes),run_id=101,run_attempt=1,now=self.now)
        self.client.put_object.assert_not_called()

    def test_lost_write_response_and_corrupt_state_are_fail_closed(self):
        self.lose=True
        with self.assertRaisesRegex(self.latch.Blocked,"reconciliation-required"):
            self.reserve()
        self.lose=False
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            self.reserve(OTHER,102)
        self.assertEqual(self.client.put_object.call_count,2)
        self.obj["ChecksumSHA256"]="wrong"
        with self.assertRaisesRegex(self.latch.Blocked,"read-unverified"):
            self.reserve(OTHER,102)
        self.assertEqual(self.client.put_object.call_count,2)

    def test_competing_conditional_write_never_grants_claim(self):
        first=self.reserve()
        # Simulate a stale read by a competing worker, then the storage CAS.
        from unittest.mock import patch
        with patch.object(self.store,"inspect",return_value=None):
            with self.assertRaisesRegex(self.latch.Blocked,"reconciliation-required"):
                self.reserve(OTHER,102)
        self.assertEqual(self.store.inspect(),first)
        # The CAS loser consumed its correlation; no future generation
        # can use that request even after the current holder cancels.
        self.store.advance(first,"cancelled-before-send",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            self.reserve(OTHER,103)

    def test_verified_closeout_unlocks_the_next_generation(self):
        import datetime as dt
        first=self.reserve()
        with self.assertRaisesRegex(self.latch.Blocked,"invalid-closeout-phase"):
            self.store.closeout(first,expected={},receipt_version="receipt-v1",
                                receipt_sha256="a"*64,started_at=self.now,now=self.now)
        claim=self.store.advance(first,"send-intent",now=self.now)
        command="12345678-1234-1234-1234-123456789abc"
        claim=self.store.advance(claim,"command-recorded",now=self.now,command_id=command)
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            self.reserve(OTHER,102)
        expected,version,raw_sha=self.receipt_for(first["row"]["correlation_id"],command)
        closed=self.store.closeout(claim,expected=expected,receipt_version=version,
                                   receipt_sha256=raw_sha,
                                   started_at=self.now-dt.timedelta(minutes=1),now=self.now)
        self.assertEqual((closed["command_id"],closed["generation"]),(command,1))
        self.assertEqual(closed["receipt_sha256"],raw_sha)
        self.assertEqual(closed["admission_sha256"],raw_sha)
        second=self.reserve(OTHER,103)
        self.assertEqual(second["row"]["generation"],2)

    def test_closeout_blocks_an_unpinned_receipt(self):
        import datetime as dt
        first=self.reserve()
        claim=self.store.advance(first,"send-intent",now=self.now)
        command="12345678-1234-1234-1234-123456789abc"
        claim=self.store.advance(claim,"command-recorded",now=self.now,command_id=command)
        expected,version,raw_sha=self.receipt_for(first["row"]["correlation_id"],command)
        for version_arg,sha_arg in (("receipt-v2",raw_sha),(version,"a"*64)):
            with self.subTest(version=version_arg,sha=sha_arg):
                with self.assertRaisesRegex(self.latch.Blocked,"receipt-unverified"):
                    self.store.closeout(claim,expected=expected,
                                        receipt_version=version_arg,receipt_sha256=sha_arg,
                                        started_at=self.now-dt.timedelta(minutes=1),now=self.now)

    def test_receipt_publisher_proposed_policy_isolated(self):
        proposed=json.loads((ROOT/"infra/iam/bakata-control-receipt-publisher.proposed.json").read_text())
        self.assertIsNone(proposed["trust_policy"])
        self.assertFalse(proposed["activation"])
        self.assertFalse(proposed["execution_authority"])
        self.assertEqual(proposed["required_trust"]["principal_role"],
                         "arn:aws:iam::765761474007:role/BakataProdSSMRole")
        self.assertEqual(proposed["required_trust"]["condition"]["StringEquals"]["aws:userid"],
                         "AROA3ESXQZXLTSJCD7ULG:mi-00a0a0f9c8820db5c")
        statement=proposed["required_host_assume_policy"]["Statement"][0]
        self.assertEqual(statement["Action"],"sts:AssumeRole")
        self.assertEqual(statement["Resource"],proposed["role_arn"])
        statements=proposed["inline_policy"]["Statement"]
        self.assertEqual([s["Sid"] for s in statements],["PublishReceipt"])
        self.assertEqual(statements[0]["Action"],"s3:PutObject")
        self.assertIn("/receipts/*.json",statements[0]["Resource"])
        self.assertEqual(statements[0]["Condition"]["StringEquals"]["s3:if-none-match"],"*")
        self.assertEqual(statements[0]["Condition"]["StringEquals"]["s3:x-amz-server-side-encryption"],"AES256")

    def test_closeout_cli_admits_and_unlocks(self):
        import bakata_ops_closeout as closer
        import bakata_ops_dispatch as dispatch_cli
        first=self.reserve()
        claim=self.store.advance(first,"send-intent",now=self.now)
        command="12345678-1234-1234-1234-123456789abc"
        claim=self.store.advance(claim,"command-recorded",now=self.now,command_id=command)
        expected,version,raw_sha=self.receipt_for(first["row"]["correlation_id"],command)
        pins={"sha":SHA,"target":"production","ci_run":5,"ci_attempt":1,
              "publisher_run":7,"publisher_attempt":1,"artifact_id":9,
              "github_digest":"sha256:"+"b"*64}
        receipt={"schema":dispatch_cli.SCHEMA,"state":"dispatched",
                 "deployment_verified":False,"sha":SHA,
                 "correlation_id":first["row"]["correlation_id"],
                 "command_id":command,"document_version":"1",
                 "created":self.now.isoformat()}
        with self.assertRaises(self.latch.Blocked):
            closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                           receipt_version=version,receipt_sha256=raw_sha,
                           runtime_digest="d"*64,started_at=None,now=self.now)
        summary=closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                               receipt_version=version,receipt_sha256=raw_sha,
                               runtime_digest=expected["runtime_digest"],
                               started_at=None,now=self.now)
        self.assertEqual(summary["state"],"closed")
        self.assertEqual(summary["generation"],1)
        self.assertFalse(summary["deployment_verified"])
        self.assertFalse(summary["execution_authorized"])
        self.assertEqual(self.reserve(OTHER,103)["row"]["generation"],2)

    def _closeout_setup(self):
        import bakata_ops_dispatch as dispatch_cli
        first=self.reserve()
        claim=self.store.advance(first,"send-intent",now=self.now)
        command="12345678-1234-1234-1234-123456789abc"
        claim=self.store.advance(claim,"command-recorded",now=self.now,command_id=command)
        expected,version,raw_sha=self.receipt_for(first["row"]["correlation_id"],command)
        pins={"sha":SHA,"target":"production","ci_run":5,"ci_attempt":1,
              "publisher_run":7,"publisher_attempt":1,"artifact_id":9,
              "github_digest":"sha256:"+"b"*64}
        receipt={"schema":dispatch_cli.SCHEMA,"state":"dispatched",
                 "deployment_verified":False,"sha":SHA,
                 "correlation_id":first["row"]["correlation_id"],
                 "command_id":command,"document_version":"1",
                 "created":self.now.isoformat()}
        return first,pins,receipt,expected,version,raw_sha

    def test_admitted_closeout_appends_verified_ledger_entry_once(self):
        import bakata_ops_closeout as closer
        first,pins,receipt,expected,version,raw_sha=self._closeout_setup()
        summary=closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                               receipt_version=version,receipt_sha256=raw_sha,
                               runtime_digest=expected["runtime_digest"],
                               started_at=None,now=self.now)
        self.assertEqual(summary["ledger_state"],"appended")
        stored=self.objects[ledger.STORAGE_KEY]
        self.assertEqual(stored["ContentType"],"application/json")
        rows=ledger.parse(stored["raw"].decode())
        self.assertEqual(len(rows),1)
        row=rows[0]
        self.assertEqual(row["correlation_id"],first["row"]["correlation_id"])
        self.assertEqual(row["sha"],SHA)
        self.assertEqual(row["generation"],1)
        self.assertEqual(row["command_id"],"12345678-1234-1234-1234-123456789abc")
        self.assertEqual(row["receipt_version"],version)
        self.assertEqual(row["receipt_sha256"],raw_sha)
        self.assertEqual(row["admission_sha256"],summary["admission_sha256"])
        self.assertEqual(row["closed_at"],summary["closed_at"])
        self.assertEqual(row["outcome"],"succeeded-verified")
        self.assertEqual(row["state"],"succeeded")
        self.assertTrue(row["verified"])
        # No receipt body or check detail leaks into the ledger row.
        encoded=stored["raw"].decode()
        for leaked in ("wordpress","Bakata-Prod-Deploy","checks","pass"):
            self.assertNotIn(leaked,encoded)
        # Rerunning the operator closeout dedupes instead of duplicating.
        again=closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                             receipt_version=version,receipt_sha256=raw_sha,
                             runtime_digest=expected["runtime_digest"],
                             started_at=None,now=self.now)
        self.assertEqual(again["ledger_state"],"deduplicated")
        self.assertEqual(len(ledger.parse(self.objects[ledger.STORAGE_KEY]["raw"].decode())),1)

    def test_blocked_closeout_never_writes_ledger(self):
        import bakata_ops_closeout as closer
        first,pins,receipt,expected,version,raw_sha=self._closeout_setup()
        with self.assertRaises(self.latch.Blocked):
            closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                           receipt_version=version,receipt_sha256=raw_sha,
                           runtime_digest="d"*64,started_at=None,now=self.now)
        self.assertNotIn(ledger.STORAGE_KEY,self.objects)

    def test_ambiguous_ledger_write_blocks_without_partial_entry(self):
        import bakata_ops_closeout as closer
        first,pins,receipt,expected,version,raw_sha=self._closeout_setup()
        self.fail_ledger_put=True
        with self.assertRaisesRegex(closer.Blocked,"ledger-reconciliation-required"):
            closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                           receipt_version=version,receipt_sha256=raw_sha,
                           runtime_digest=expected["runtime_digest"],
                           started_at=None,now=self.now)
        # No partial ledger entry; the latch closeout itself was admitted.
        self.assertNotIn(ledger.STORAGE_KEY,self.objects)
        self.assertIsNotNone(self.store.read_closeout(first["row"]["correlation_id"]))
        self.fail_ledger_put=False
        summary=closer.execute(store=self.store,pins=pins,dispatch_receipt=receipt,
                               receipt_version=version,receipt_sha256=raw_sha,
                               runtime_digest=expected["runtime_digest"],
                               started_at=None,now=self.now)
        self.assertEqual(summary["ledger_state"],"appended")
        self.assertEqual(len(ledger.parse(self.objects[ledger.STORAGE_KEY]["raw"].decode())),1)

    def test_closeout_cli_receipt_pins_from_ssm_output(self):
        import tempfile
        import bakata_ops_closeout as closer
        line=json.dumps({"schema":"bakata-control-receipt-publication-v1",
                         "state":"verifying","deployment_verified":False,
                         "version_id":"receipt-v9","receipt_sha256":"a"*64,
                         "correlation_id":"c"*64})
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"invocation.json"
            path.write_text("noise line\n"+line+"\n",encoding="utf-8")
            self.assertEqual(closer.receipt_pins(ssm_output=path),
                             ("receipt-v9","a"*64,"c"*64))
            self.assertEqual(closer.receipt_pins(version="receipt-v9",ssm_output=path),
                             ("receipt-v9","a"*64,"c"*64))
            # Split SSM JSON: executor receipt on stdout, publisher summary on stderr.
            ssm_json={"StandardOutputContent":json.dumps(
                          {"schema":"bakata-prod-release-cli-v1","state":"succeeded"})+"\n",
                      "StandardErrorContent":line+"\n"}
            path.write_text(json.dumps(ssm_json),encoding="utf-8")
            self.assertEqual(closer.receipt_pins(ssm_output=path),
                             ("receipt-v9","a"*64,"c"*64))
            with self.assertRaisesRegex(closer.Blocked,"receipt-pin-mismatch"):
                closer.receipt_pins(version="other",ssm_output=path)
        with self.assertRaisesRegex(closer.Blocked,"receipt-pins-required"):
            closer.receipt_pins()

    def test_tampered_closeout_does_not_unlock(self):
        import datetime as dt
        first=self.reserve()
        claim=self.store.advance(first,"send-intent",now=self.now)
        command="12345678-1234-1234-1234-123456789abc"
        claim=self.store.advance(claim,"command-recorded",now=self.now,command_id=command)
        expected,version,raw_sha=self.receipt_for(first["row"]["correlation_id"],command)
        self.store.closeout(claim,expected=expected,receipt_version=version,
                            receipt_sha256=raw_sha,
                            started_at=self.now-dt.timedelta(minutes=1),now=self.now)
        key=self.latch.CLOSEOUT_PREFIX+first["row"]["correlation_id"]+".json"
        self.objects[key]["raw"]=b"{}"
        with self.assertRaises(self.latch.Blocked):
            self.reserve(OTHER,103)

    def test_dispatch_once_sends_exactly_once_and_records(self):
        import release_dispatch as dispatch
        claim=self.reserve()
        command="12345678-1234-1234-1234-123456789abc"
        sent=[]
        result=dispatch.dispatch_once(self.store,claim,
            send=lambda row:(sent.append(row["correlation_id"]) or command),now=self.now)
        self.assertEqual(sent,[claim["row"]["correlation_id"]])
        self.assertEqual(result["state"],"dispatched")
        self.assertTrue(result["dispatched"])
        self.assertFalse(result["deployment_verified"])
        self.assertEqual(result["command_id"],command)
        self.assertEqual(self.store.inspect()["row"]["phase"],"command-recorded")

    def test_dispatch_ambiguous_send_is_never_retried(self):
        import release_dispatch as dispatch
        claim=self.reserve()
        calls=[]
        def failing(row):
            calls.append(row["correlation_id"])
            raise TimeoutError("lost response")
        result=dispatch.dispatch_once(self.store,claim,send=failing,now=self.now)
        self.assertEqual(len(calls),1)
        self.assertEqual(result["state"],"reconciliation-required")
        self.assertFalse(result["dispatched"])
        self.assertFalse(result["deployment_verified"])
        self.assertEqual(self.store.inspect()["row"]["phase"],"reconciliation-required")
        with self.assertRaisesRegex(self.latch.Blocked,"claim-not-reserved"):
            dispatch.dispatch_once(self.store,self.store.inspect(),send=failing,now=self.now)
        self.assertEqual(len(calls),1)

    def test_dispatch_invalid_command_id_latches(self):
        import release_dispatch as dispatch
        claim=self.reserve()
        result=dispatch.dispatch_once(self.store,claim,send=lambda row:"not-a-command",now=self.now)
        self.assertEqual(result["state"],"reconciliation-required")
        self.assertEqual(result["reason"],"command-id-invalid")
        self.assertEqual(self.store.inspect()["row"]["phase"],"reconciliation-required")


class LedgerWriterTests(unittest.TestCase):
    """Fake-S3 tests for the single conditional ledger writer in closeout."""

    def setUp(self):
        import base64
        import hashlib
        import io
        from unittest.mock import Mock
        import bakata_ops_closeout as closer
        self.closer = closer
        self.Mock = Mock
        self.io = io
        self.hashlib = hashlib
        self.base64 = base64
        self.entry = closeout_row()
        self.other = closeout_row(correlation_id="d" * 64, sha=OTHER,
                                  admission_sha256="9" * 64, receipt_sha256="8" * 64)

    def _etag(self, raw):
        return '"' + self.hashlib.md5(raw).hexdigest() + '"'

    def _checksum(self, raw):
        return self.base64.b64encode(self.hashlib.sha256(raw).digest()).decode()

    def _missing(self):
        class Missing(Exception):
            response = {"Error": {"Code": "NoSuchKey"}}
        return Missing()

    def _existing_client(self, text):
        raw = text.encode()
        client = self.Mock()
        client.get_object.return_value = {
            "Body": self.io.BytesIO(raw), "ContentLength": len(raw),
            "ContentType": "application/json", "ServerSideEncryption": "AES256",
            "ChecksumSHA256": self._checksum(raw), "ETag": self._etag(raw),
            "VersionId": "ledger-v1"}
        def put(**kw):
            return {"VersionId": "ledger-v2", "ETag": self._etag(kw["Body"]),
                    "ChecksumSHA256": self._checksum(kw["Body"]),
                    "ServerSideEncryption": "AES256"}
        client.put_object.side_effect = put
        return client

    def test_create_when_absent_is_conditional_and_parses(self):
        client = self.Mock()
        client.get_object.side_effect = self._missing()
        def put(**kw):
            return {"VersionId": "ledger-v1", "ETag": self._etag(kw["Body"]),
                    "ChecksumSHA256": kw["ChecksumSHA256"],
                    "ServerSideEncryption": "AES256"}
        client.put_object.side_effect = put
        result = self.closer.append_ledger(client, self.entry)
        self.assertEqual(result["state"], "appended")
        self.assertEqual(result["version_id"], "ledger-v1")
        args = client.put_object.call_args.kwargs
        self.assertEqual(args["Key"], ledger.STORAGE_KEY)
        self.assertEqual(args["IfNoneMatch"], "*")
        self.assertNotIn("IfMatch", args)
        self.assertEqual(args["ChecksumSHA256"], self._checksum(args["Body"]))
        rows = ledger.parse(args["Body"].decode())
        self.assertEqual(rows, [ledger.validate(self.entry)])

    def test_dedupe_rerun_never_puts(self):
        text = ledger.append_closeout("", self.entry)
        client = self._existing_client(text)
        result = self.closer.append_ledger(client, self.entry)
        self.assertEqual(result["state"], "deduplicated")
        self.assertEqual(result["version_id"], "ledger-v1")
        client.put_object.assert_not_called()

    def test_existing_object_appends_with_etag_cas(self):
        text = ledger.append_closeout("", self.other)
        client = self._existing_client(text)
        result = self.closer.append_ledger(client, self.entry)
        self.assertEqual(result["state"], "appended")
        args = client.put_object.call_args.kwargs
        self.assertEqual(args["IfMatch"], self._etag(text.encode()))
        self.assertNotIn("IfNoneMatch", args)
        rows = ledger.parse(args["Body"].decode())
        self.assertEqual([row["correlation_id"] for row in rows],
                         ["d" * 64, CID])

    def test_cas_conflict_and_ambiguous_put_block_without_retry(self):
        text = ledger.append_closeout("", self.other)
        for failure in (TimeoutError("lost response"),):
            client = self._existing_client(text)
            client.put_object.side_effect = failure
            with self.assertRaisesRegex(self.closer.Blocked,
                                        "ledger-reconciliation-required"):
                self.closer.append_ledger(client, self.entry)
            client.put_object.assert_called_once()
        class Conflict(Exception):
            response = {"Error": {"Code": "PreconditionFailed"}}
        client = self._existing_client(text)
        client.put_object.side_effect = Conflict()
        with self.assertRaisesRegex(self.closer.Blocked,
                                    "ledger-reconciliation-required"):
            self.closer.append_ledger(client, self.entry)
        client.put_object.assert_called_once()

    def test_unverified_existing_object_blocks_without_write(self):
        text = ledger.append_closeout("", self.other)
        for mutate in (
                lambda c: c.get_object.return_value.update(ChecksumSHA256="wrong"),
                lambda c: c.get_object.return_value.update(ContentType="text/plain"),
                lambda c: c.get_object.return_value.update(ETag="unquoted"),
                lambda c: c.get_object.return_value.update(VersionId="null")):
            client = self._existing_client(text)
            mutate(client)
            with self.assertRaisesRegex(self.closer.Blocked, "ledger-unverified"):
                self.closer.append_ledger(client, self.entry)
            client.put_object.assert_not_called()
        # Tampered ledger text (valid checksum, invalid rows) also blocks.
        client = self._existing_client("{not json}\n")
        with self.assertRaisesRegex(self.closer.Blocked, "ledger-unverified"):
            self.closer.append_ledger(client, self.entry)
        client.put_object.assert_not_called()
        # A generic read failure is not absence.
        client = self.Mock()
        client.get_object.side_effect = RuntimeError("boom")
        with self.assertRaisesRegex(self.closer.Blocked, "ledger-unverified"):
            self.closer.append_ledger(client, self.entry)
        client.put_object.assert_not_called()

    def test_conflicting_existing_ledger_blocks_without_write(self):
        text = ledger.append_closeout("", self.entry)
        client = self._existing_client(text)
        with self.assertRaisesRegex(self.closer.Blocked, "ledger-conflict"):
            self.closer.append_ledger(
                client, closeout_row(closed_at="2026-12-11T16:05:00+00:00",
                                     created="2026-12-11T16:05:00+00:00"))
        client.put_object.assert_not_called()

    def test_unverified_entry_never_touches_s3(self):
        client = self.Mock()
        with self.assertRaisesRegex(self.closer.Blocked, "ledger-invalid-entry"):
            self.closer.append_ledger(client, closeout_row(verified=False))
        with self.assertRaisesRegex(self.closer.Blocked, "ledger-evidence-required"):
            self.closer.append_ledger(client, entry("validated"))
        client.get_object.assert_not_called()
        client.put_object.assert_not_called()


class DispatchScriptTests(unittest.TestCase):
    def setUp(self):
        import datetime as dt
        from unittest.mock import Mock
        import bakata_ops_dispatch as dispatch
        import release_request_api as requests
        self.dispatch=dispatch
        self.requests=requests
        self.Mock=Mock
        self.now=dt.datetime(2026,12,15,12,0,tzinfo=dt.timezone.utc)
        self.owner="12345678-1234-1234-1234-123456789abc"
        self.command="12345678-1234-1234-1234-123456789abc"
        self.plan={"candidate_sha":SHA,"target":"production","component":"store",
                   "decision":"NO-GO","deployment_authorized":False,"deployment_performed":False,
                   "ci":{"run_id":5,"run_attempt":1,"source_commit":SHA},
                   "preparation_binding":{"schema":"bakata-bco-preparation-binding-v1",
                       "source_commit":SHA,"target":"production","target_ref_sha256":"x",
                       "ci_run_id":5,"ci_run_attempt":1,"publisher_run_id":7,
                       "publisher_run_attempt":1,"github_artifact_id":9,
                       "github_artifact_sha256":"b"*64,"receipt_sha256":"c"*64,
                       "binding_sha256":"d"*64,"deployment_authorized":False},
                   "selected_artifact_pin":{"github_artifact_id":9,
                                            "github_artifact_sha256":"sha256:"+"b"*64},
                   "artifact_receipt":{"deployment_authorized":False,"deployment_performed":False}}

    def intake(self):
        client=self.Mock()
        def put(**kw):
            return {"VersionId":"v1","ChecksumSHA256":kw["ChecksumSHA256"],
                    "ServerSideEncryption":"AES256"}
        client.put_object.side_effect=put
        return client

    def test_pins_and_reservation_share_the_correlation(self):
        import release_center
        row,raw,digest=self.dispatch.reservation(self.plan,self.owner,self.now)
        self.assertEqual(row["correlation_id"],
                         release_center.correlation_id(SHA,"production",5,1,9))
        self.assertEqual(row["sha"],SHA)
        self.assertEqual(digest,__import__("hashlib").sha256(raw).hexdigest())
        self.assertEqual(row["deployment_authorized"],False)

    def test_intake_publication_is_conditional_and_verified(self):
        row,raw,_=self.dispatch.reservation(self.plan,self.owner,self.now)
        self.assertEqual(self.dispatch.publish_intake(self.intake(),row,raw),"v1")
        broken=self.Mock()
        broken.put_object.side_effect=RuntimeError("PreconditionFailed")
        with self.assertRaisesRegex(self.dispatch.Blocked,"reconciliation-required"):
            self.dispatch.publish_intake(broken,row,raw)
        class Denied(Exception):
            response={"Error":{"Code":"AccessDenied"}}
        denied=self.Mock()
        denied.put_object.side_effect=Denied("secret-detail-must-not-leak")
        with self.assertRaisesRegex(self.dispatch.Blocked,
                r"intake-write-reconciliation-required:AccessDenied$"):
            self.dispatch.publish_intake(denied,row,raw)
        unverified=self.Mock()
        unverified.put_object.return_value={"ChecksumSHA256":"wrong","ServerSideEncryption":"AES256"}
        with self.assertRaisesRegex(self.dispatch.Blocked,"unverified"):
            self.dispatch.publish_intake(unverified,row,raw)

    def test_execute_reserves_latches_and_sends_once(self):
        class Durable:
            def __init__(self): self.phases=[]
            def reserve(self,cid,**kw):
                self.phases.append(("reserve",cid,kw["version_id"],kw["request_sha256"]))
                return {"row":{"phase":"reserved","correlation_id":cid},"etag":"e1","version_id":"l1"}
            def advance(self,claim,phase,**kw):
                self.phases.append((phase,kw.get("command_id")))
                return {"row":{"phase":phase},"etag":"e2","version_id":"l2"}
        import release_center
        request={"correlation_id":release_center.correlation_id(SHA,"production",5,1,9)}
        payload={"DocumentName":"Bakata-Prod-Deploy","DocumentVersion":"1",
                 "InstanceIds":["mi-00a0a0f9c8820db5c"],"Parameters":{"Sha":[SHA]}}
        durable=Durable()
        send=self.Mock(return_value=self.command)
        with patch.object(self.dispatch,"prepare_request",return_value=(request,payload)):
            receipt=self.dispatch.execute(
                self.plan,authorization="AUTORIZO DESPLEGAR EN PRODUCCION",
                owner_sub=self.owner,run_id=101,run_attempt=1,intake=self.intake(),
                durable=durable,send=send,now=self.now)
        self.assertEqual(receipt["state"],"dispatched")
        self.assertEqual(receipt["command_id"],self.command)
        self.assertFalse(receipt["deployment_verified"])
        self.assertEqual(receipt["intake_version"],"v1")
        send.assert_called_once_with(payload)
        self.assertEqual([row[0] for row in durable.phases],
                         ["reserve","send-intent","command-recorded"])

    def test_execute_does_not_retry_an_ambiguous_send(self):
        class Durable:
            def reserve(self,cid,**kw):
                return {"row":{"phase":"reserved","correlation_id":cid},"etag":"e1","version_id":"l1"}
            def advance(self,claim,phase,**kw):
                return {"row":{"phase":phase},"etag":"e2","version_id":"l2"}
        import release_center
        request={"correlation_id":release_center.correlation_id(SHA,"production",5,1,9)}
        send=self.Mock(side_effect=TimeoutError("lost"))
        with patch.object(self.dispatch,"prepare_request",return_value=(request,{})):
            receipt=self.dispatch.execute(
                self.plan,authorization="AUTORIZO DESPLEGAR EN PRODUCCION",
                owner_sub=self.owner,run_id=101,run_attempt=1,intake=self.intake(),
                durable=Durable(),send=send,now=self.now)
        self.assertEqual(receipt["state"],"reconciliation-required")
        self.assertFalse(receipt["dispatched"])
        send.assert_called_once()


class ReceiptBuilderTests(unittest.TestCase):
    def setUp(self):
        import datetime as dt
        import release_center
        import release_receipt as receipt
        self.receipt = receipt
        self.ledger = ledger
        self.center = release_center
        self.now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)

    def fields(self, **changes):
        values = dict(
            sha=SHA, correlation_id=self.center.correlation_id(SHA, "production", 5, 1, 9),
            ci_run=5, ci_attempt=1, artifact_id=9,
            github_digest="sha256:" + "b" * 64, runtime_digest="c" * 64,
            previous_runtime_digest="d" * 64, run_id=101, run_attempt=1,
            command_id="12345678-1234-1234-1234-123456789abc",
            managed_node="mi-00a0a0f9c8820db5c", document="Bakata-Prod-Deploy",
            document_version="1", observed_at=self.now, observed_runtime_digest="c" * 64,
            backup_receipt_sha256="e" * 64, restore_receipt_sha256="f" * 64,
            checks={key: "pass" for key in self.ledger.PROD_CHECKS})
        values.update(changes)
        return values

    def test_valid_receipt_matches_but_never_verifies_deployment(self):
        receipt = self.receipt.build(**self.fields())
        self.assertEqual(set(receipt), self.ledger.PROD_FIELDS)
        self.assertEqual(set(self.receipt.expected(receipt)), self.ledger.PROD_BINDING)
        matched = self.ledger.match_production_receipt(
            receipt, self.receipt.expected(receipt),
            started_at=self.now.isoformat(), now=self.now.isoformat())
        self.assertTrue(matched["contract_matched"])
        self.assertFalse(matched["deployment_verified"])
        self.assertEqual(matched["state"], "verifying")

    def test_incomplete_or_optimistic_evidence_is_rejected(self):
        missing = {key: "pass" for key in self.ledger.PROD_CHECKS}
        missing.pop("mariadb")
        failed = {key: "pass" for key in self.ledger.PROD_CHECKS}
        failed["proxy"] = "unknown"
        for change in ({"restore_receipt_sha256": "0" * 64},
                       {"backup_receipt_sha256": "0" * 64},
                       {"checks": failed}, {"checks": missing},
                       {"observed_runtime_digest": "a" * 64},
                       {"github_digest": "sha256:short"},
                       {"document_version": "3"},
                       {"command_id": "not-a-command"}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    self.receipt.build(**self.fields(**change))


class HostReceiptPublisherTests(unittest.TestCase):
    def setUp(self):
        import datetime as dt
        import publish_release_receipt as publisher
        self.publisher = publisher
        self.now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)

    def env(self, **changes):
        values = {"SSM_Sha": SHA, "SSM_CorrelationId": "c" * 64, "SSM_CiRun": "5",
                  "SSM_CiAttempt": "1", "SSM_ArtifactId": "9",
                  "SSM_GithubDigest": "sha256:" + "b" * 64, "SSM_RunId": "101",
                  "SSM_RunAttempt": "1",
                  "SSM_COMMAND_ID": "12345678-1234-1234-1234-123456789abc"}
        values.update(changes)
        return values

    def facts(self, **changes):
        values = {"runtime_verified": True, "wordpress_running": True,
                  "mariadb_ready": True,
                  "plugins": {"woocommerce/woocommerce.php", "bakata-core/bakata-core.php"},
                  "proxy_status": 200, "wordpress_status": 200,
                  "security_verified": True,
                  "runtime_digest": "c" * 64, "previous_runtime_digest": "d" * 64,
                  "observed_runtime_digest": "c" * 64,
                  "observed_at": self.now.isoformat(),
                  "backup_receipt_sha256": "e" * 64,
                  "restore_receipt_sha256": "f" * 64}
        values.update(changes)
        return values

    def test_context_requires_every_document_value(self):
        values = self.publisher.context(self.env())
        self.assertEqual((values["sha"], values["ci_run"], values["document_version"]),
                         (SHA, 5, "2"))
        for key in self.publisher.CONTEXT:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.publisher.context(self.env(**{key: ""}))

    def test_every_check_is_explicit(self):
        checks = self.publisher.evaluate(
            runtime_verified=True, wordpress_running=True, mariadb_ready=True,
            plugins={"woocommerce/woocommerce.php", "bakata-core/bakata-core.php"},
            proxy_status=200, wordpress_status=200, security_verified=True)
        self.assertEqual(set(checks.values()), {"pass"})
        # wp-login.php legitimately redirects; same {200,301,302} subset as
        # the runtime adapter's in-container probe.
        for status in (301, 302):
            self.assertEqual(self.publisher.evaluate(
                runtime_verified=True, wordpress_running=True, mariadb_ready=True,
                plugins={"woocommerce/woocommerce.php", "bakata-core/bakata-core.php"},
                proxy_status=200, wordpress_status=status,
                security_verified=True)["wordpress"], "pass")
        for status in (303, 307, 308, 404, None):
            self.assertEqual(self.publisher.evaluate(
                runtime_verified=True, wordpress_running=True, mariadb_ready=True,
                plugins={"woocommerce/woocommerce.php", "bakata-core/bakata-core.php"},
                proxy_status=200, wordpress_status=status,
                security_verified=True)["wordpress"], "blocked")
        self.assertEqual(self.publisher.evaluate(
            runtime_verified=True, wordpress_running=False, mariadb_ready=True,
            plugins={"woocommerce/woocommerce.php", "bakata-core/bakata-core.php"},
            proxy_status=200, wordpress_status=302,
            security_verified=True)["wordpress"], "blocked")
        for change, name in (({"proxy_status": 502}, "proxy"),
                             ({"wordpress_status": 502}, "wordpress"),
                             ({"mariadb_ready": False}, "mariadb"),
                             ({"runtime_verified": False}, "runtime_inventory"),
                             ({"security_verified": False}, "security"),
                             ({"plugins": set()}, "woocommerce"),
                             ({"plugins": set()}, "bakata_core")):
            self.assertEqual(self.publisher.evaluate(
                **dict({"runtime_verified": True, "wordpress_running": True,
                        "mariadb_ready": True,
                        "plugins": {"woocommerce/woocommerce.php", "bakata-core/bakata-core.php"},
                        "proxy_status": 200, "wordpress_status": 200,
                        "security_verified": True}, **change))[name],
                "blocked")

    def test_build_refuses_any_blocked_check(self):
        context = self.publisher.context(self.env())
        receipt = self.publisher.build(context, self.facts())
        self.assertEqual(receipt["document_version"], "2")
        self.assertEqual(receipt["state"], "succeeded")
        with self.assertRaisesRegex(ValueError, "checks-not-passed"):
            self.publisher.build(context, self.facts(proxy_status=502))
        with self.assertRaises(ValueError):
            self.publisher.build(context, self.facts(restore_receipt_sha256="0" * 64))


if __name__ == "__main__":
    unittest.main()
