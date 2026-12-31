import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import release_ledger as ledger  # noqa: E402
from test_bakata_ops_preflight import admission_preflight  # noqa: E402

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


def recovery_evidence(*, correlation_id=CID, command_id=COMMAND, generation=1,
                      phase="command-recorded", sha=SHA, node=None, **changes):
    """Closed clean evidence row; one fact is changed per negative test."""
    import release_recovery as recovery
    import release_ledger as release_ledger
    node = node or release_ledger.PROD_NODE
    row = {
        "schema": recovery.EVIDENCE_SCHEMA,
        "latch": {"generation": generation, "phase": phase,
                  "correlation_id": correlation_id, "command_id": command_id,
                  "etag_pinned": True, "generation_current": True,
                  "clock_regressed": False},
        "ssm": {"readable": True, "status": "failed", "response_code": 2,
                "command_id": command_id, "instance_id": node,
                "document": "Bakata-Prod-Deploy", "document_version": "2",
                "plugin": "installProdRelease", "sha": sha},
        "host": {"state": "observed", "baseline_candidates": ["e" * 64],
                 "baseline_admission_version_id": "history-v1",
                 "baseline_admission_sha256": "e" * 64,
                 "baseline_sha": sha, "baseline_node": node,
                 "staging_count": 0, "staging_verified": False,
                 "current_target": "/srv/bakata/releases/prev",
                 "baseline_current_target": "/srv/bakata/releases/prev",
                 "policy_sha256": "f" * 64, "baseline_policy_sha256": "f" * 64,
                 "journal_state": "succeeded",
                 "journal_target": "/srv/bakata/releases/prev",
                 "baseline_journal_state": "succeeded",
                 "baseline_journal_target": "/srv/bakata/releases/prev",
                 "receipt_present": False, "closeout_present": False},
        "ledger": "none", "receipt_absence_proven": True,
        "closeout_absence_proven": True, "authorization": "approved"}
    row.update(changes)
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
        self.versions={}
        self.puts=[]
        self.version=0
        self.lose=False
        self.lose_history=False
        self.fail_ledger_put=False
        # Crash injection for the interruption matrix (M8). ``crash`` is
        # ``(operation, n-th call, "before"|"after")``. ``Crash`` derives from
        # BaseException on purpose: a real process death is not an Exception a
        # production handler may translate into a retry. "after" fires once the
        # durable write is stored but before its response is returned, i.e. a
        # dead process that left an unacknowledged effect.
        self.crash=None
        self.counts={"get":0,"put":0}
        class Crash(BaseException):
            """Simulated process death; production code must not catch it."""
        self.Crash=Crash
        def crash_point(op):
            self.counts[op]+=1
            if self.crash is not None and self.crash[:2]==(op,self.counts[op]):
                return self.crash[2]
            return None
        class Missing(Exception):
            response={"Error":{"Code":"NoSuchKey"}}
        class Conflict(Exception):
            response={"Error":{"Code":"PreconditionFailed"}}
        def get(**kw):
            # A read has no durable effect, so only "before" is meaningful.
            if crash_point("get")=="before":
                raise Crash()
            if "VersionId" in kw:
                rows=[v for v in self.versions.get(kw["Key"],[])
                      if v["VersionId"]==kw["VersionId"]]
                if not rows:
                    current=self.obj if kw["Key"]==latch.KEY else self.objects.get(kw["Key"])
                    if current is not None and current["VersionId"]==kw["VersionId"]:
                        rows=[current]
                if not rows:
                    raise Missing()
                return dict(rows[-1],Body=io.BytesIO(rows[-1]["raw"]))
            obj=self.obj if kw["Key"]==latch.KEY else self.objects.get(kw["Key"])
            if obj is None or ("VersionId" in kw and kw["VersionId"]!=obj["VersionId"]) or obj.get("DeleteMarker") is True:
                raise Missing()
            return dict(obj,Body=io.BytesIO(obj["raw"]))
        def put(**kw):
            key=kw["Key"]
            point=crash_point("put")
            if point=="before":
                raise Crash()
            self.puts.append(dict(kw))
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
            self.versions.setdefault(key,[]).append(obj)
            if key==latch.KEY:
                self.obj=obj
            else:
                self.objects[key]=obj
            if (key==latch.KEY and self.lose) or (key.startswith(latch.HISTORY_PREFIX) and self.lose_history):
                raise TimeoutError("lost response")
            if point=="after":
                raise Crash()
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

    def reserve(self, sha=SHA, run=101, **changes):
        cid,pins=self.pins(sha)
        return self.store.reserve(cid,**pins,run_id=run,run_attempt=1,
                                  now=self.now,**changes)

    def receipt_for(self, cid, command, *, sha=SHA, run_id=101):
        import hashlib
        import release_ledger as ledger
        import release_receipt as builder
        import release_receipt_transport as transport
        runtime = "c" * 64
        expected = {"sha": sha, "correlation_id": cid, "target": "production",
                    "ci_run": 5, "ci_attempt": 1, "artifact_id": 9,
                    "github_digest": "sha256:" + "b" * 64, "runtime_digest": runtime,
                    "run_id": run_id, "run_attempt": 1, "command_id": command,
                    "managed_node": "mi-00a0a0f9c8820db5c",
                    "document": "Bakata-Prod-Deploy", "document_version": "1"}
        receipt = builder.build(
            sha=sha, correlation_id=cid, ci_run=5, ci_attempt=1, artifact_id=9,
            github_digest=expected["github_digest"], runtime_digest=runtime,
            previous_runtime_digest="d" * 64, run_id=run_id, run_attempt=1,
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

    def test_dispatcher_provisioning_has_no_assumable_trust(self):
        proposed=json.loads((ROOT/"infra/iam/bakata-prod-dispatcher.proposed.json").read_text())
        template=json.loads((ROOT/"infra/iam/bakata-prod-dispatcher-template.json").read_text())
        self.assertEqual(set(template["Resources"]),{"DispatcherRole"})
        self.assertNotIn("Parameters",template)
        role=template["Resources"]["DispatcherRole"]
        self.assertEqual(role["Type"],"AWS::IAM::Role")
        props=role["Properties"]
        self.assertEqual(set(props),{"RoleName","Path","MaxSessionDuration",
                                     "AssumeRolePolicyDocument","Policies","Tags"})
        self.assertEqual(props["RoleName"],"BakataControlProductionDispatcher")
        self.assertEqual(props["Path"],"/")
        self.assertEqual(props["MaxSessionDuration"],3600)
        self.assertEqual(props["Policies"],[{"PolicyName":"DispatcherCustodyOnly",
                                             "PolicyDocument":proposed["inline_policy"]}])
        self.assertEqual(props["AssumeRolePolicyDocument"],{
            "Version":"2012-10-17","Statement":[{
                "Sid":"DenyAccountAssumptionUntilSeparateActivation",
                "Effect":"Deny","Principal":{"AWS":"arn:aws:iam::"+self.requests.ACCOUNT+":root"},
                "Action":"sts:AssumeRole"}]})
        self.assertIn({"Key":"Activation","Value":"blocked"},props["Tags"])
        self.assertFalse(proposed["activation"])
        self.assertIsNone(proposed["trust_policy"])

    def test_dispatcher_proposed_policy_isolated(self):
        proposed=json.loads((ROOT/"infra/iam/bakata-prod-dispatcher.proposed.json").read_text())
        self.assertEqual(proposed["trust_policy"],{
            "Version":"2012-10-17",
            "Statement":[
                {"Sid":"LegacyDispatcherWithoutPullTags","Effect":"Allow",
                 "Principal":{"AWS":"arn:aws:iam::765761474007:role/BakataReleaseProductionDeploy"},
                 "Action":"sts:AssumeRole",
                 "Condition":{"Null":{"aws:TagKeys":"true","aws:PrincipalTag/bakata:purpose":"true"}}},
                {"Sid":"OnlyPullBrokerIssuesTaggedDispatcherSessions","Effect":"Allow",
                 "Principal":{"AWS":"arn:aws:iam::765761474007:role/BakataControlPullSessionBroker"},
                 "Action":["sts:AssumeRole","sts:TagSession"],
                 "Condition":{"ForAllValues:StringEquals":{"aws:TagKeys":["bakata:purpose"]},
                              "StringEquals":{"aws:RequestTag/bakata:purpose":["release-pull-slot-writer","release-pull-succession","release-pull-grant-reader","release-pull-intent","release-pull-intent-recovery"]},
                              "Null":{"sts:TransitiveTagKeys":"true"}}},
            ]})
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
                  {"StringEquals":dict(owner,**{"s3:prefix":self.latch.KEY}),"NumericEquals":{"s3:max-keys":"1"},"Null":{"s3:delimiter":"true","s3:key-marker":"true","s3:version-id-marker":"true","s3:start-after":"true"}}),
            allow("CreateDispatchHistory","s3:PutObject",history,
                  {"StringEquals":dict(owner,**{"s3:if-none-match":"*","s3:x-amz-server-side-encryption":"AES256"})}),
            allow("ReadDispatchCloseout","s3:GetObject",closeout,{"StringEquals":owner}),
            allow("ReadPinnedDispatchHistory","s3:GetObjectVersion",arn+"/"+self.latch.HISTORY_PREFIX+"*", {"StringEquals":owner}),
            allow("ReadRecoveryDossierVersion","s3:GetObjectVersion",arn+"/"+self.latch.RECOVERY_PREFIX+"*", {"StringEquals":owner}),
            allow("ProveCloseoutAbsence","s3:ListBucketVersions",arn,
                  {"StringEquals":owner,"StringLike":{"s3:prefix":self.latch.CLOSEOUT_PREFIX+"*.json"},"NumericEquals":{"s3:max-keys":"1"},"Null":{"s3:delimiter":"true","s3:key-marker":"true","s3:version-id-marker":"true","s3:start-after":"true"}}),
            allow("CreateLatch","s3:PutObject",latch,
                  {"StringEquals":dict(owner,**{"s3:if-none-match":"*","s3:x-amz-server-side-encryption":"AES256"}),"Null":{"s3:if-match":"true"}}),
            allow("CompareAndSwapLatch","s3:PutObject",latch,
                  {"StringEquals":dict(owner,**{"s3:x-amz-server-side-encryption":"AES256"}),"Null":{"s3:if-match":"false","s3:if-none-match":"true"},"StringNotEquals":{"s3:if-match":"*"}}),
        ])

    def test_closeout_proposed_policy_isolated(self):
        proposed=json.loads((ROOT/"infra/iam/bakata-prod-closeout.proposed.json").read_text())
        self.assertEqual(proposed["trust_policy"],{
            "Version":"2012-10-17",
            "Statement":[
                {"Sid":"OnlyPullBrokerIssuesTaggedCloseoutSessions","Effect":"Allow",
                 "Principal":{"AWS":"arn:aws:iam::765761474007:role/BakataControlPullSessionBroker"},
                 "Action":["sts:AssumeRole","sts:TagSession"],
                 "Condition":{"ForAllValues:StringEquals":{"aws:TagKeys":["bakata:purpose"]},
                              "StringEquals":{"aws:RequestTag/bakata:purpose":"release-pull-closeout"},
                              "Null":{"sts:TransitiveTagKeys":"true"}}},
            ]})
        trust_text=json.dumps(proposed["trust_policy"])
        for forbidden in ("Federated","Service","ssm","rolesanywhere","sso","CodexAdmin",":root","BakataReleaseProductionDeploy"):
            self.assertNotIn(forbidden,trust_text)
        self.assertFalse(proposed["activation"])
        self.assertFalse(proposed["execution_authority"])
        statements=proposed["inline_policy"]["Statement"]
        arn="arn:aws:s3:::"+self.requests.BUCKET
        latch=arn+"/"+self.latch.KEY
        closeout=arn+"/"+self.latch.CLOSEOUT_PREFIX+"*.json"
        requests=arn+"/"+self.requests.PREFIX+"*.json"
        receipts=arn+"/observability/releases/production/receipts/*.json"
        host=arn+"/observability/host-agent/bakata-prod-4gb/"
        ledger=arn+"/observability/releases/ledger.jsonl"
        owner={"s3:ResourceAccount":self.requests.ACCOUNT}
        def allow(sid, action, resource, condition):
            return {"Sid":sid,"Effect":"Allow","Action":action,
                    "Resource":resource,"Condition":condition}
        self.assertEqual(statements,[
            allow("ReadCurrentLatch","s3:GetObject",latch,{"StringEquals":owner}),
            allow("ReadDispatchCloseout","s3:GetObject",closeout,{"StringEquals":owner}),
            allow("ReadPinnedReceipt","s3:GetObjectVersion",receipts,{"StringEquals":owner}),
            allow("ProveCloseoutAbsence","s3:ListBucketVersions",arn,
                  {"StringEquals":owner,"StringLike":{"s3:prefix":self.latch.CLOSEOUT_PREFIX+"*"},"NumericEquals":{"s3:max-keys":"1"},"Null":{"s3:delimiter":"true","s3:key-marker":"true","s3:version-id-marker":"true","s3:start-after":"true"}}),
            allow("CreateCloseout","s3:PutObject",closeout,
                  {"StringEquals":dict(owner,**{"s3:if-none-match":"*","s3:x-amz-server-side-encryption":"AES256"})}),
            allow("ReadLedger","s3:GetObject",ledger,{"StringEquals":owner}),
            allow("CreateLedger","s3:PutObject",ledger,
                  {"StringEquals":dict(owner,**{"s3:x-amz-server-side-encryption":"AES256","s3:if-none-match":"*"}),"Null":{"s3:if-match":"true"}}),
            allow("WriteLedger","s3:PutObject",ledger,
                  {"StringEquals":dict(owner,**{"s3:x-amz-server-side-encryption":"AES256"}),"Null":{"s3:if-match":"false","s3:if-none-match":"true"},"StringNotEquals":{"s3:if-match":"*"}}),
            allow("ReadPullLatchVersions","s3:GetObjectVersion",latch,{"StringEquals":owner}),
            allow("ReadAdmittedReservationVersions","s3:GetObjectVersion",requests,{"StringEquals":owner}),
            allow("ReadPullHostObjectsByVersion","s3:GetObjectVersion",
                  [host+"slot.json",host+"approvals/*.json",host+"claims/*.json",host+"receipts/*.json"],
                  {"StringEquals":owner}),
            allow("ProveHostReceiptAbsence","s3:ListBucketVersions",arn,
                  {"StringEquals":owner,"StringLike":{"s3:prefix":"observability/host-agent/bakata-prod-4gb/receipts/*"},"NumericEquals":{"s3:max-keys":"2"},"Null":{"s3:delimiter":"true"}}),
        ])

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

    # --- recovery: failed-verified-no-effect and append-only dossier ---

    VERIFIER = "11111111-1111-4111-8111-111111111111"
    OWNER = "22222222-2222-4222-8222-222222222222"
    OTHER_VERIFIER = "33333333-3333-4333-8333-333333333333"
    RECOVERY_COMMAND = "12345678-1234-1234-1234-123456789abc"

    def failed_claim(self, sha=SHA, run=101):
        first = self.reserve(sha, run, preflight=admission_preflight(sha, self.now))
        claim = self.store.advance(first, "send-intent", now=self.now)
        return self.store.advance(claim, "command-recorded", now=self.now,
                                  command_id=self.RECOVERY_COMMAND), self.RECOVERY_COMMAND

    def dossier(self):
        import release_recovery as recovery
        return recovery, recovery.RecoveryDossier(self.client)

    def recovery_manifest(self, cid, *, epoch=1):
        recovery, dossier = self.dossier()
        blob = dossier.put_evidence(cid, b'{"stderr":"receipt-unavailable"}')
        entries = [{"key": blob["key"], "version_id": blob["version_id"],
                    "sha256": blob["sha256"], "size": blob["size"],
                    "source": "ssm-invocation", "identity": cid,
                    "captured_at": self.now.isoformat(), "challenge": "c" * 64,
                    "evaluation": "pass"}]
        row = recovery.build_manifest(cid, epoch=epoch, entries=entries, now=self.now)
        written = dossier.put_manifest(row)
        return recovery, dossier, {
            "manifest_key": recovery.manifest_key(cid),
            "manifest_version_id": written["version_id"],
            "manifest_sha256": written["sha256"]}

    def _failure_closeout_args(self, claim, **changes):
        import datetime as dt
        import hashlib
        import release_recovery as recovery
        recovery, dossier, pins = self.recovery_manifest(
            claim["row"]["correlation_id"])
        evidence = recovery_evidence(
            correlation_id=claim["row"]["correlation_id"],
            command_id=claim["row"]["command_id"],
            generation=claim["row"]["generation"],
            phase=claim["row"]["phase"])
        # Pin the real admission history (D3/D5): sole candidate, version
        # and digest of the stored history object for this correlation.
        history = self.objects[self.latch.HISTORY_PREFIX
                               + claim["row"]["correlation_id"] + ".json"]
        admission_sha256 = hashlib.sha256(history["raw"]).hexdigest()
        evidence["host"].update(
            baseline_candidates=[admission_sha256],
            baseline_admission_version_id=history["VersionId"],
            baseline_admission_sha256=admission_sha256)
        decision = recovery.evaluate(evidence)
        values = dict(
            manifest_key=pins["manifest_key"],
            manifest_version_id=pins["manifest_version_id"],
            manifest_sha256=pins["manifest_sha256"],
            decision=decision, evidence=evidence,
            verifier_id=self.VERIFIER, verifier_attestation="a" * 64,
            owner_id=self.OWNER, owner_attestation="b" * 64,
            exclusion_epoch=1, interval_start=self.now - dt.timedelta(hours=2),
            interval_end=self.now, failure_reason="install-not-reached",
            now=self.now)
        values.update(changes)
        return recovery, dossier, values

    def failure_closeout_args(self, claim, **changes):
        # Head/M8 name and (recovery, dossier, values) shape.
        return self._failure_closeout_args(claim, **changes)

    def recovery_closeout_args(self, claim, **changes):
        # Coordinator name and (recovery, values) shape.
        recovery, _dossier, values = self._failure_closeout_args(claim, **changes)
        return recovery, values

    def failed_closeout(self, claim, **changes):
        recovery, values = self.recovery_closeout_args(claim, **changes)
        return recovery, self.store.closeout_failed_no_effect(claim, **values)

    def committed_recovery(self, claim):
        """Prepare a real coordinator decision before the successor CAS tests."""
        import datetime as dt
        import hashlib
        import release_recovery_coordinator as coordinator
        recovery, dossier = self.dossier()
        from test_bakata_ops_recovery_coordinator import (
            SESSION_CONTROL_ARN, SESSION_HOST_ARN, _FakeSigner, _fake_verify,
            fence_row, signed_authorization)
        owner_signer = _FakeSigner("owner", self.OWNER, "owner-test-1",
                                   "ledger-owner-seed")
        obs_control = _FakeSigner(
            "observer", "55555555-5555-4555-8555-555555555555",
            "observer-control-1", "ledger-obs-control-seed")
        obs_host = _FakeSigner(
            "observer", "66666666-6666-4666-8666-666666666666",
            "observer-host-1", "ledger-obs-host-seed")
        pinned = {
            "owner": {"owner-test-1": owner_signer.pinned_entry()},
            "observer": {
                "observer-control-1": obs_control.pinned_entry(),
                "observer-host-1": obs_host.pinned_entry()}}
        coord = coordinator.RecoveryCoordinator(
            store=self.store, dossier=dossier,
            approval_verifier=_fake_verify, pinned_keys=pinned)
        old = claim["row"]
        cid = old["correlation_id"]
        stamp = self.now.isoformat()
        coi = {"requester_id": self.OWNER,
               "custodian_ids": ["77777777-7777-4777-8777-777777777777"],
               "implementer_ids": ["88888888-8888-4888-8888-888888888888"],
               "reviewer_ids": ["99999999-9999-4999-8999-999999999999"]}
        pin = coord.claim(claim, exclusion_epoch=1, reason="owner-requested", now=self.now,
                          authorization=signed_authorization(
                              owner_signer, claim, epoch=1, now=self.now, coi=coi))
        coord.fence(pin, command={"command_id": old["command_id"], "status": "failed"},
                    control=fence_row(dossier, cid, "control", 1, obs_control,
                                      SESSION_CONTROL_ARN, now=self.now),
                    host=fence_row(dossier, cid, "host", 1, obs_host,
                                   SESSION_HOST_ARN, now=self.now),
                    now=self.now)
        history = self.objects[self.latch.HISTORY_PREFIX + cid + ".json"]
        baseline = self.requests._json(history["raw"])["preflight"]["evidence"]
        evidence = recovery_evidence(correlation_id=cid, phase=old["phase"],
                                     command_id=old["command_id"],
                                     generation=old["generation"], sha=baseline["sha"])
        current = baseline["current"]["target"]
        policy = baseline["migration_policy"]["sha256"]
        journal = baseline["journal"]
        admission_sha256 = hashlib.sha256(history["raw"]).hexdigest()
        evidence["host"].update(
            baseline_candidates=[admission_sha256],
            baseline_admission_version_id=history["VersionId"],
            baseline_admission_sha256=admission_sha256,
            current_target=current, baseline_current_target=current,
            policy_sha256=policy, baseline_policy_sha256=policy,
            journal_state=journal["state"], baseline_journal_state=journal["state"],
            journal_target=journal["target"], baseline_journal_target=journal["target"])
        entries = []
        for source in sorted(coordinator.REQUIRED_SOURCES):
            blob = dossier.put_evidence(cid, source.encode())
            entries.append(dict(blob, source=source, identity=cid, captured_at=stamp,
                                challenge=cid, evaluation="pass"))
        verified = coord.verify(
            pin, evidence=evidence, entries=entries, now=self.now,
            expected_ssm={"document": ledger.PROD_DOCUMENT, "document_version": "2",
                          "plugin": "installProdRelease"},
            verifier={"id": self.VERIFIER, "attestation": "a" * 64, "epoch": 1})
        binding = dict(correlation_id=cid, generation=old["generation"], latch_etag=claim["etag"],
                       epoch=1, manifest_sha256=verified["manifest_sha256"],
                       execution_authorized=False)
        host_digest = next(entry["sha256"] for entry in entries
                           if entry["source"] == "host-observation")
        coord.release(
            pin, now=self.now, interval_start=self.now - dt.timedelta(hours=2),
            interval_end=self.now, failure_reason="install-not-reached",
            evidence=evidence, decision=recovery.evaluate(evidence),
            approval=dict(binding, schema=coordinator.APPROVAL_SCHEMA,
                          purpose="release-closeout", owner_id=self.OWNER,
                          owner_attestation="b" * 64, approved_at=stamp),
            revalidation=dict(binding, schema=coordinator.REVALIDATION_SCHEMA,
                              receipt_absence_proven=True, closeout_absence_proven=True,
                              host_identity_sha256=host_digest, host_state_sha256=host_digest,
                              captured_at=stamp))
        return {"recovery_pin": pin, "recovery_dossier": dossier}

    def reserve_successor(self, recovery_pins, sha=OTHER, run=102):
        return self.reserve(sha, run, preflight=admission_preflight(sha, self.now),
                            **recovery_pins)

    def test_failed_closeout_is_terminal_and_never_a_success(self):
        claim, command = self.failed_claim()
        recovery, closed = self.failed_closeout(claim)
        raw = {key: value for key, value in closed.items() if key != "version_id"}
        self.assertEqual(closed["outcome"], "failed-verified-no-effect")
        self.assertEqual(closed["generation"], 1)
        self.assertEqual(closed["command_id"], command)
        self.assertFalse(closed["execution_authorized"])
        self.assertEqual(closed["latch_etag"], claim["etag"])
        self.assertEqual(closed["latch_version_id"], claim["version_id"])
        # Validate the stored row itself, without the read-only version_id
        # (``raw`` above); the new reader accepts exactly this closed row.
        self.assertEqual(set(raw), self.latch.FAILURE_CLOSEOUT_FIELDS)
        self.assertEqual(self.latch._validate_failure_closeout(raw), raw)
        for status, code in (("timedout", 2), ("cancelled", 2), ("failed", 0)):
            with self.subTest(status=status, code=code):
                with self.assertRaisesRegex(self.latch.Blocked, "closeout-invalid"):
                    self.latch._validate_failure_closeout(dict(raw, ssm_status=status,
                                                              ssm_response_code=code))
        # The readers discriminate by schema and outcome, not by field guessing.
        # Take an exact success-shaped row, prove it is valid, then swap each
        # discriminator: the old reader must reject both variants.
        success = {"schema": self.latch.CLOSEOUT_SCHEMA,
                   "correlation_id": raw["correlation_id"],
                   "generation": raw["generation"],
                   "command_id": raw["command_id"],
                   "receipt_version": "receipt-v1", "receipt_sha256": "e" * 64,
                   "admission_sha256": "f" * 64,
                   "outcome": "succeeded-verified", "closed_at": raw["closed_at"],
                   "execution_authorized": False}
        self.latch._validate_closeout(success)
        for change in ({"schema": self.latch.FAILURE_CLOSEOUT_SCHEMA},
                       {"outcome": self.latch.FAILURE_OUTCOME}):
            with self.subTest(change=change):
                with self.assertRaisesRegex(self.latch.Blocked, "closeout-invalid"):
                    self.latch._validate_closeout(dict(success, **change))
        # And the new reader never accepts a success-shaped row.
        with self.assertRaisesRegex(self.latch.Blocked, "closeout-invalid"):
            self.latch._validate_failure_closeout(success)
        # The old success reader also rejects the failure row itself, by
        # schema (and outcome), not by an incidental extra field.
        for changed in (raw, dict(raw, schema=self.latch.CLOSEOUT_SCHEMA)):
            with self.assertRaisesRegex(self.latch.Blocked, "closeout-invalid"):
                self.latch._validate_closeout(changed)
        # It can never become a success ledger row.
        with self.assertRaises(ValueError):
            ledger.closeout_entry(
                sha=SHA, correlation_id=closed["correlation_id"],
                generation=closed["generation"], command_id=closed["command_id"],
                receipt_version=closed["manifest_version_id"],
                receipt_sha256=closed["manifest_sha256"],
                admission_sha256=closed["latch_sha256"],
                closed_at=closed["closed_at"], outcome=closed["outcome"])
        self.assertNotIn(ledger.STORAGE_KEY, self.objects)

    def test_failed_closeout_slot_is_create_only_and_exclusive(self):
        import datetime as dt
        claim, _ = self.failed_claim()
        recovery, values = self.recovery_closeout_args(claim)
        first = self.store.closeout_failed_no_effect(claim, **values)
        puts = len(self.puts)
        again = self.store.closeout_failed_no_effect(claim, **values)
        self.assertEqual(again["version_id"], first["version_id"])
        self.assertEqual(len(self.puts), puts)
        with self.assertRaisesRegex(self.latch.Blocked, "closeout-conflict"):
            self.store.closeout_failed_no_effect(
                claim, **dict(values, verifier_id=self.OTHER_VERIFIER))
        # A success closeout can never share the slot.
        expected, version, raw_sha = self.receipt_for(
            claim["row"]["correlation_id"], self.RECOVERY_COMMAND)
        with self.assertRaisesRegex(self.latch.Blocked, "closeout-conflict"):
            self.store.closeout(claim, expected=expected, receipt_version=version,
                                receipt_sha256=raw_sha,
                                started_at=self.now - dt.timedelta(minutes=1),
                                now=self.now)

    def test_failure_closeout_cannot_use_a_success_slot(self):
        import datetime as dt
        # A v2 (preflight-bearing) admission: the failure path must reach
        # the slot-conflict check, not stop earlier at the baseline anchor.
        claim, command = self.failed_claim()
        expected, version, raw_sha = self.receipt_for(
            claim["row"]["correlation_id"], command)
        self.store.closeout(claim, expected=expected, receipt_version=version,
                            receipt_sha256=raw_sha,
                            started_at=self.now - dt.timedelta(minutes=1),
                            now=self.now)
        recovery, values = self.recovery_closeout_args(claim)
        with self.assertRaisesRegex(self.latch.Blocked, "closeout-conflict"):
            self.store.closeout_failed_no_effect(claim, **values)

    def test_failure_closeout_rejects_wrong_phase(self):
        first = self.reserve()
        recovery, values = self.recovery_closeout_args(first)
        with self.assertRaisesRegex(self.latch.Blocked, "invalid-closeout-phase"):
            self.store.closeout_failed_no_effect(first, **values)

    def test_failure_closeout_rejects_a_stale_claim(self):
        claim, _ = self.failed_claim()
        recovery, values = self.recovery_closeout_args(claim)
        stale = claim
        self.store.advance(claim, "reconciliation-required", now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked, "stale-claim"):
            self.store.closeout_failed_no_effect(stale, **values)

    def test_failure_closeout_validates_identities_interval_and_manifest(self):
        import datetime as dt
        claim, _ = self.failed_claim()
        recovery, base = self.recovery_closeout_args(claim)
        cases = {
            "same-identity": {"owner_id": self.VERIFIER},
            "bad-attestation": {"verifier_attestation": "not-an-attestation"},
            "zero-epoch": {"exclusion_epoch": 0},
            "reversed-interval": {"interval_start": self.now,
                                  "interval_end": self.now - dt.timedelta(hours=1)},
            "before-command": {"interval_start": self.now - dt.timedelta(hours=2),
                               "interval_end": self.now - dt.timedelta(hours=1)},
            "future-interval": {"interval_end": self.now + dt.timedelta(minutes=1)},
            "manifest-epoch": {"exclusion_epoch": 2},
            "ssm-success-evidence": {
                "evidence": dict(base["evidence"], ssm=dict(
                    base["evidence"]["ssm"], status="success", response_code=0))},
            "free-text-reason": {"failure_reason": "Failed because of things"},
            "manifest-digest": {"manifest_sha256": "f" * 64},
            "foreign-manifest": {"manifest_key": recovery.manifest_key("d" * 64)},
            "tampered-decision": {"decision": dict(base["decision"],
                                                  detail="pending")},
            "tampered-evidence": {"evidence": dict(base["evidence"],
                                                  authorization="missing")},
        }
        puts = len(self.puts)
        for name, change in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(self.latch.Blocked):
                    self.store.closeout_failed_no_effect(claim, **dict(base, **change))
        self.assertEqual(len(self.puts), puts)

    def test_read_slot_access_denied_absence_uses_bounded_listing(self):
        # D1: without ListBucket an absent key answers AccessDenied, not
        # NoSuchKey. Absence is proven only by the exact bounded listing;
        # truncation, tombstones, common prefixes or >1 version block.
        recovery, dossier = self.dossier()
        key = recovery.event_key(CID, 1)
        class Denied(Exception):
            response = {"Error": {"Code": "AccessDenied"}}
        original_get = self.client.get_object.side_effect
        def denied_current(**kw):
            if "VersionId" not in kw:
                raise Denied()
            return original_get(**kw)
        self.client.get_object.side_effect = denied_current
        self.client.list_object_versions.side_effect = lambda **kw: {
            "Prefix": kw["Prefix"], "IsTruncated": False, "Versions": [],
            "DeleteMarkers": [], "CommonPrefixes": []}
        self.assertIsNone(dossier.read_slot(key))
        self.client.list_object_versions.assert_called_once_with(
            Bucket=self.requests.BUCKET, Prefix=key, MaxKeys=1,
            ExpectedBucketOwner=self.requests.ACCOUNT)
        for changes in ({"IsTruncated": True}, {"Prefix": "x"},
                        {"DeleteMarkers": [{"Key": key}]},
                        {"CommonPrefixes": [{"Prefix": key}]},
                        {"Versions": [{"Key": key, "VersionId": "v1"},
                                      {"Key": key, "VersionId": "v2"}]}):
            with self.subTest(changes=changes):
                base = {"Prefix": key, "IsTruncated": False, "Versions": [],
                        "DeleteMarkers": [], "CommonPrefixes": []}
                base.update(changes)
                self.client.list_object_versions.side_effect = (
                    lambda _base=base, **kw: dict(_base))
                with self.assertRaisesRegex(recovery.Blocked,
                                            "recovery-slot-unverified"):
                    dossier.read_slot(key)
        # A single listed version is read back pinned by VersionId and
        # verified by checksum/size.
        blob = dossier.put_evidence(CID, b"denied-current-read")
        self.client.list_object_versions.side_effect = lambda **kw: {
            "Prefix": kw["Prefix"], "IsTruncated": False,
            "Versions": [{"Key": blob["key"], "VersionId": blob["version_id"],
                          "Size": blob["size"]}],
            "DeleteMarkers": [], "CommonPrefixes": []}
        slot = dossier.read_slot(blob["key"])
        self.assertEqual(slot["version_id"], blob["version_id"])
        self.assertEqual(slot["sha256"], blob["sha256"])

    def test_failure_closeout_rejects_noncanonical_manifest_key(self):
        # D4: any other key under the dossier prefix is not the manifest.
        claim, _ = self.failed_claim()
        recovery, values = self.recovery_closeout_args(claim)
        puts = len(self.puts)
        bad_key = recovery.evidence_key(claim["row"]["correlation_id"], "a" * 64)
        with self.assertRaisesRegex(self.latch.Blocked, "closeout-invalid"):
            self.store.closeout_failed_no_effect(
                claim, **dict(values, manifest_key=bad_key))
        self.assertEqual(len(self.puts), puts)
        self.assertIsNone(self.store.read_closeout(claim["row"]["correlation_id"]))

    def test_failure_closeout_interval_must_not_start_after_baseline_capture(self):
        # D5: the proven interval is anchored to the pinned admission's
        # observed_at, not merely to the latch row's updated_at.
        import datetime as dt
        t0 = self.now
        observed = t0 - dt.timedelta(minutes=5)
        cid, pins = self.pins(SHA)
        first = self.store.reserve(
            cid, **pins, run_id=101, run_attempt=1, now=t0,
            preflight=admission_preflight(SHA, observed))
        claim = self.store.advance(first, "send-intent",
                                   now=t0 + dt.timedelta(minutes=5))
        later = t0 + dt.timedelta(minutes=10)
        claim = self.store.advance(claim, "command-recorded", now=later,
                                   command_id=self.RECOVERY_COMMAND)
        _recovery, values = self.recovery_closeout_args(claim)
        with self.assertRaisesRegex(self.latch.Blocked, "closeout-invalid"):
            self.store.closeout_failed_no_effect(
                claim, **dict(values, interval_start=t0,
                              interval_end=later, now=later))
        self.assertIsNone(self.store.read_closeout(claim["row"]["correlation_id"]))
        closed = self.store.closeout_failed_no_effect(
            claim, **dict(values, interval_start=observed,
                          interval_end=later, now=later))
        self.assertEqual(closed["outcome"], "failed-verified-no-effect")

    def test_preflight_freshness_and_precedence_at_admission(self):
        # D6: stale (>600 s before now) and future (after the row being
        # admitted) captures never reach the history or latch writes.
        import datetime as dt
        puts = len(self.puts)
        stale = admission_preflight(SHA, self.now - dt.timedelta(seconds=601))
        with self.assertRaisesRegex(self.latch.Blocked, "preflight-invalid"):
            self.reserve(SHA, 101, preflight=stale)
        future = admission_preflight(OTHER, self.now + dt.timedelta(seconds=60))
        with self.assertRaisesRegex(self.latch.Blocked, "preflight-invalid"):
            self.reserve(OTHER, 102, preflight=future)
        self.assertEqual(len(self.puts), puts)
        self.assertIsNone(self.store.inspect())

    def test_failed_predecessor_succession_is_exact_and_distinct(self):
        claim, _ = self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        with self.assertRaisesRegex(self.latch.Blocked, "request-already-seen"):
            self.reserve_successor(recovery_pins, SHA, 102)
        with self.assertRaisesRegex(self.latch.Blocked, "request-already-seen"):
            self.reserve_successor(recovery_pins, OTHER, 101)
        successor = self.reserve_successor(recovery_pins)
        self.assertEqual(successor["row"]["generation"], 2)
        self.assertEqual(successor["row"]["phase"], "reserved")
        self.assertIsNone(successor["row"]["command_id"])
        self.assertNotEqual(successor["row"]["correlation_id"],
                            claim["row"]["correlation_id"])
        self.assertNotEqual(successor["row"]["nonce"], claim["row"]["nonce"])

    def test_failed_predecessor_with_changed_latch_or_phase_blocks(self):
        claim, _ = self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        key = self.latch.CLOSEOUT_PREFIX + claim["row"]["correlation_id"] + ".json"
        original = self.objects[key]
        raw = self.requests._canonical(dict(self.requests._json(original["raw"]),
                                            latch_sha256="f" * 64))
        self.objects[key] = dict(original, raw=raw, ContentLength=len(raw),
                                 ChecksumSHA256=self.requests._checksum(raw))
        with self.assertRaisesRegex(self.latch.Blocked, "target-held"):
            self.reserve_successor(recovery_pins)
        self.objects[key] = original
        self.store.advance(claim, "reconciliation-required", now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked, "target-held"):
            self.reserve_successor(recovery_pins)

    def test_reconciled_generation_is_still_recoverable(self):
        claim, _ = self.failed_claim()
        reconciled = self.store.advance(claim, "reconciliation-required",
                                        now=self.now)
        recovery_pins = self.committed_recovery(reconciled)
        closed = self.store.read_closeout(reconciled["row"]["correlation_id"])
        self.assertEqual(closed["generation"], 1)
        self.assertEqual(closed["outcome"], "failed-verified-no-effect")
        successor = self.reserve_successor(recovery_pins)
        self.assertEqual(successor["row"]["generation"], 2)
        self.assertEqual(successor["row"]["phase"], "reserved")

    def test_two_recoverers_never_both_win(self):
        claim, _ = self.failed_claim()
        with patch.object(self.store, "closeout_failed_no_effect",
                          wraps=self.store.closeout_failed_no_effect) as writer:
            recovery_pins = self.committed_recovery(claim)
        values = writer.call_args.kwargs
        key = self.latch.CLOSEOUT_PREFIX + claim["row"]["correlation_id"] + ".json"
        first = self.store.read_closeout(claim["row"]["correlation_id"])
        # The second recoverer read the slot as empty before the winner wrote
        # it: its create-only put is the real loser of the storage CAS.
        with patch.object(self.store, "read_closeout", return_value=None):
            with self.assertRaisesRegex(self.latch.Blocked,
                                        "closeout-reconciliation-required"):
                self.store.closeout_failed_no_effect(claim, **values)
        self.assertEqual(len(self.versions[key]), 1)
        # Restart with a fresh read dedupes to the stored row, never a second one.
        second = self.store.closeout_failed_no_effect(claim, **values)
        self.assertEqual(first["version_id"], second["version_id"])
        self.assertEqual(len(self.versions[key]), 1)
        # The successor CAS has one winner; a stale loser consumes its request.
        winner = self.reserve_successor(recovery_pins)
        with patch.object(self.store, "inspect", return_value=claim):
            with self.assertRaisesRegex(self.latch.Blocked,
                                        "reconciliation-required"):
                self.reserve_successor(recovery_pins, "9" * 40, 103)
        self.assertEqual(self.store.inspect(), winner)

    def test_failed_generation_is_preserved_and_never_deleted(self):
        claim, _ = self.failed_claim()
        old_raw = self.requests._canonical(claim["row"])
        old_version = claim["version_id"]
        history_key = self.latch.HISTORY_PREFIX + claim["row"]["correlation_id"] + ".json"
        old_history = self.objects[history_key]["raw"]
        recovery_pins = self.committed_recovery(claim)
        successor = self.reserve_successor(recovery_pins)
        versions = self.versions[self.latch.KEY]
        self.assertIn(old_version, [row["VersionId"] for row in versions])
        old = self.client.get_object(Bucket=self.requests.BUCKET,
                                     Key=self.latch.KEY, VersionId=old_version)
        self.assertEqual(old["Body"].read(), old_raw)
        self.assertEqual(self.objects[history_key]["raw"], old_history)
        self.assertEqual(self.store.inspect(), successor)
        self.client.delete_object.assert_not_called()
        self.client.delete_object_tagging.assert_not_called()
        self.client.delete_objects.assert_not_called()
        self.client.put_bucket_policy.assert_not_called()
        self.client.put_bucket_lifecycle_configuration.assert_not_called()

    def test_recovered_generation_deploys_and_projects_one_ledger_row(self):
        import bakata_ops_closeout as closer
        claim, _ = self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        failed = self.store.read_closeout(claim["row"]["correlation_id"])
        second = self.reserve_successor(recovery_pins)
        second = self.store.advance(second, "send-intent", now=self.now)
        new_command = "7b2c4d5e-2222-4222-8222-222222222216"
        second = self.store.advance(second, "command-recorded", now=self.now,
                                    command_id=new_command)
        expected, version, raw_sha = self.receipt_for(
            second["row"]["correlation_id"], new_command, sha=OTHER, run_id=102)
        pins = {"sha": OTHER, "target": "production", "ci_run": 5, "ci_attempt": 1,
                "publisher_run": 7, "publisher_attempt": 1, "artifact_id": 9,
                "github_digest": "sha256:" + "b" * 64}
        import bakata_ops_dispatch as dispatch_cli
        receipt = {"schema": dispatch_cli.SCHEMA, "state": "dispatched",
                   "deployment_verified": False, "sha": OTHER,
                   "correlation_id": second["row"]["correlation_id"],
                   "command_id": new_command, "document_version": "1",
                   "created": self.now.isoformat()}
        closer.execute(store=self.store, pins=pins, dispatch_receipt=receipt,
                       receipt_version=version, receipt_sha256=raw_sha,
                       runtime_digest=expected["runtime_digest"],
                       started_at=None, now=self.now)
        rows = ledger.parse(self.objects[ledger.STORAGE_KEY]["raw"].decode())
        self.assertEqual([(row["correlation_id"], row["generation"], row["outcome"])
                          for row in rows],
                         [(second["row"]["correlation_id"], 2, "succeeded-verified")])
        self.assertNotIn(claim["row"]["correlation_id"],
                         [row["correlation_id"] for row in rows])
        # The failed closeout is still there, unchanged, and no success
        # closeout was projected for the failed generation.
        stored = self.store.read_closeout(claim["row"]["correlation_id"])
        self.assertEqual(stored["outcome"], "failed-verified-no-effect")
        self.assertEqual(stored["version_id"], failed["version_id"])

    def observation(self, **changes):
        from test_bakata_ops_preflight import observation
        return observation(**changes)

    def checked(self, evidence):
        import hashlib
        raw = self.requests._canonical(evidence)
        return {"schema": self.latch.PREFLIGHT_SCHEMA, "observation": evidence,
                "preflight_sha256": hashlib.sha256(raw).hexdigest()}

    def test_history_v2_carries_preflight_and_v1_still_reads(self):
        import hashlib
        first = self.reserve()
        key = self.latch.HISTORY_PREFIX + first["row"]["correlation_id"] + ".json"
        stored = self.objects[key]
        v1 = self.store.read_history(first["row"]["correlation_id"],
                                     version_id=stored["VersionId"],
                                     sha256=hashlib.sha256(stored["raw"]).hexdigest())
        self.assertEqual(v1["schema"], self.latch.HISTORY_SCHEMA)
        self.store.advance(first, "cancelled-before-send", now=self.now)
        # A hand-written minimal observation the runner parser rejects is not
        # admitted as a v2 baseline.
        minimal = {"schema": self.latch.PREFLIGHT_SCHEMA, "state": "observed",
                   "sha": OTHER}
        with self.assertRaisesRegex(self.latch.Blocked, "preflight-invalid"):
            self.reserve(OTHER, 102, preflight=self.checked(minimal))
        checked = self.checked(self.observation(
            sha=OTHER, observed_at=self.now.isoformat()))
        second = self.reserve(OTHER, 102, preflight=checked)
        key = self.latch.HISTORY_PREFIX + second["row"]["correlation_id"] + ".json"
        stored = self.objects[key]
        v2 = self.store.read_history(second["row"]["correlation_id"],
                                     version_id=stored["VersionId"],
                                     sha256=hashlib.sha256(stored["raw"]).hexdigest())
        self.assertEqual(v2["schema"], self.latch.HISTORY_SCHEMA_V2)
        self.assertEqual(v2["preflight"], checked)
        # A reader that only knows v1 rejects v2 by schema.
        with self.assertRaisesRegex(self.latch.Blocked, "history-invalid"):
            self.latch._validate_history(
                {key: value for key, value in v2.items() if key != "preflight"})

    def test_invalid_preflight_never_writes_history_or_latch(self):
        evidence = self.observation()
        checked = self.checked(evidence)
        for changes in ({"preflight_sha256": "f" * 64},
                        {"observation": dict(evidence, sha=OTHER)},
                        {"observation": dict(evidence, state="blocked")},
                        {"extra": "x"}):
            with self.subTest(changes=changes):
                puts = len(self.puts)
                with self.assertRaisesRegex(self.latch.Blocked, "preflight-invalid"):
                    self.reserve(SHA, 101, preflight=dict(checked, **changes))
                self.assertEqual(len(self.puts), puts)
                self.assertIsNone(self.store.inspect())

    def test_recovery_dossier_writes_are_create_only_and_chained(self):
        recovery, dossier = self.dossier()
        self.failed_claim()
        latch_claim = self.store.inspect()
        record = recovery.build_claim(latch_claim, exclusion_epoch=1,
                                      reason="owner-requested", now=self.now)
        first = dossier.create_claim(record)
        self.assertEqual(dossier.create_claim(record)["version_id"], first["version_id"])
        with self.assertRaisesRegex(recovery.Blocked, "recovery-claim-conflict"):
            dossier.create_claim(recovery.build_claim(
                latch_claim, exclusion_epoch=2, reason="owner-requested",
                now=self.now))
        previous = {"ordinal": 0, "version_id": first["version_id"],
                    "sha256": first["sha256"], "state": None}
        event1 = recovery.build_event(
            claim=record, previous=previous, state="recovery-claimed",
            reason="owner-requested", detail=None, evidence=[], now=self.now)
        written1 = dossier.append_event(record, event1, claim_version_id=first["version_id"])
        self.assertEqual(dossier.append_event(record, event1, claim_version_id=first["version_id"])["version_id"],
                         written1["version_id"])
        competing = recovery.build_event(
            claim=record, previous=previous, state="recovery-blocked",
            reason="owner-requested", detail=None, evidence=[], now=self.now)
        with self.assertRaisesRegex(recovery.Blocked, "recovery-event-conflict"):
            dossier.append_event(record, competing, claim_version_id=first["version_id"])
        second = recovery.build_event(
            claim=record,
            previous={"ordinal": 1, "version_id": written1["version_id"],
                      "sha256": written1["sha256"], "state": "recovery-claimed"},
            state="recovery-fenced", reason="exclusion-proven", detail=None,
            evidence=[], now=self.now)
        dossier.append_event(record, second, claim_version_id=first["version_id"])
        _, _, pins = self.recovery_manifest(record["correlation_id"], epoch=1)
        manifest = self.requests._json(self.objects[pins["manifest_key"]]["raw"])
        self.assertEqual(dossier.verify_manifest(manifest)["entries"], 1)
        tampered = dict(manifest, entries=[
            dict(manifest["entries"][0],
                 size=manifest["entries"][0]["size"] + 1)])
        with self.assertRaisesRegex(recovery.Blocked, "recovery-manifest-mismatch"):
            dossier.verify_manifest(tampered)
        # A lost write response blocks without a retry.
        with patch.object(self.client, "put_object", side_effect=TimeoutError()):
            with self.assertRaisesRegex(recovery.Blocked,
                                        "recovery-write-reconciliation-required"):
                dossier.put_manifest(manifest)

    def test_recovery_pinned_reads_are_limited_to_the_dossier(self):
        recovery, dossier = self.dossier()
        cid = "a" * 64
        for key in (self.latch.KEY, cid,
                    recovery.prefix(cid) + "other.json",
                    recovery.prefix(cid) + "events/00000000.json",
                    recovery.prefix(cid) + "evidence/../claim.json"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    dossier.read_pinned(key, version_id="v1", sha256="a" * 64)

    def test_first_event_must_pin_the_written_claim(self):
        recovery, dossier = self.dossier()
        self.failed_claim()
        record = recovery.build_claim(self.store.inspect(), exclusion_epoch=1,
                                      reason="owner-requested", now=self.now)
        first = dossier.create_claim(record)
        for previous in (
                {"ordinal": 0, "version_id": "999999",
                 "sha256": first["sha256"], "state": None},
                {"ordinal": 0, "version_id": first["version_id"],
                 "sha256": "f" * 64, "state": None}):
            event = recovery.build_event(
                claim=record, previous=previous, state="recovery-claimed",
                reason="owner-requested", detail=None, evidence=[], now=self.now)
            with self.assertRaisesRegex(recovery.Blocked,
                                        "recovery-event-chain-unverified"):
                dossier.append_event(record, event,
                                     claim_version_id=first["version_id"])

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

    # --- M8: interruption, concurrency and preservation matrix ---------------
    # Declared rerun outcome for every crash point (the plan's M8 rule: the
    # implementation states it in advance and the test enforces exactly it):
    #   P1  read before claim               -> completes, no durable effect
    #   P2a claim put before the write      -> completes, one claim
    #   P2b claim put after the write       -> completes, same claim bytes
    #   P3a event put before the write      -> completes, one event
    #   P3b event put after the write       -> completes, same event bytes
    #   P4a closeout put before the write   -> completes, one closeout
    #   P4b closeout put after the write    -> completes, same closeout
    #   P5a successor history before write -> completes, one generation
    #   P5b successor history after write  -> blocks, request burned
    #   P5c successor latch CAS after write -> blocks, one generation
    #   P3c coordinator attestation event  -> same event, no grant (CrashSeamTests)
    # A read has no durable effect, so only its "before" side is meaningful.

    def _next_put_crash(self, when):
        self.crash=("put",self.counts["put"]+1,when)

    def test_p1_crash_before_first_recovery_read_has_no_durable_effect(self):
        claim,_=self.failed_claim()
        recovery,dossier,values=self.failure_closeout_args(claim)
        key=self.latch.CLOSEOUT_PREFIX+claim["row"]["correlation_id"]+".json"
        latch_versions=len(self.versions[self.latch.KEY])
        self.crash=("get",self.counts["get"]+1,"before")
        with self.assertRaises(self.Crash):
            self.store.closeout_failed_no_effect(claim,**values)
        self.assertNotIn(key,self.objects)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        self.client.send_command.assert_not_called()
        # Restart: identical inputs reach the same decision and one closeout.
        restarted=self.latch.DispatchLatch(self.client)
        self.crash=None
        closed=restarted.closeout_failed_no_effect(claim,**values)
        self.assertEqual(closed["outcome"],"failed-verified-no-effect")
        self.assertEqual(len(self.versions[key]),1)

    def test_p2_crash_before_claim_write_retries_once(self):
        self.failed_claim()
        recovery,dossier=self.dossier()
        record=recovery.build_claim(self.store.inspect(),exclusion_epoch=1,
                                    reason="owner-requested",now=self.now)
        key=recovery.claim_key(record["correlation_id"])
        self._next_put_crash("before")
        with self.assertRaises(self.Crash):
            dossier.create_claim(record)
        self.assertNotIn(key,self.objects)
        written=dossier.create_claim(record)
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(written["version_id"],self.versions[key][0]["VersionId"])

    def test_p2_crash_after_claim_write_resumes_idempotently(self):
        self.failed_claim()
        recovery,dossier=self.dossier()
        record=recovery.build_claim(self.store.inspect(),exclusion_epoch=1,
                                    reason="owner-requested",now=self.now)
        key=recovery.claim_key(record["correlation_id"])
        latch_versions=len(self.versions[self.latch.KEY])
        self._next_put_crash("after")
        with self.assertRaises(self.Crash):
            dossier.create_claim(record)
        self.assertEqual(len(self.versions[key]),1)
        restarted=recovery.RecoveryDossier(self.client)
        again=restarted.create_claim(record)
        self.assertEqual(again["version_id"],self.versions[key][0]["VersionId"])
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        self.client.send_command.assert_not_called()

    def test_p3_crash_before_event_write_retries_once(self):
        self.failed_claim()
        recovery,dossier=self.dossier()
        record=recovery.build_claim(self.store.inspect(),exclusion_epoch=1,
                                    reason="owner-requested",now=self.now)
        written=dossier.create_claim(record)
        event=recovery.build_event(claim=record,
                                   previous={"ordinal":0,"version_id":written["version_id"],
                                             "sha256":written["sha256"],"state":None},
                                   state="recovery-claimed",reason="owner-requested",
                                   detail=None,evidence=[],now=self.now)
        key=recovery.event_key(record["correlation_id"],1)
        self._next_put_crash("before")
        with self.assertRaises(self.Crash):
            dossier.append_event(record,event,claim_version_id=written["version_id"])
        self.assertNotIn(key,self.objects)
        dossier.append_event(record,event,claim_version_id=written["version_id"])
        self.assertEqual(len(self.versions[key]),1)

    def test_p3_crash_after_event_write_resumes_idempotently(self):
        claim,_=self.failed_claim()
        recovery,dossier=self.dossier()
        record=recovery.build_claim(self.store.inspect(),exclusion_epoch=1,
                                    reason="owner-requested",now=self.now)
        written=dossier.create_claim(record)
        previous={"ordinal":0,"version_id":written["version_id"],
                  "sha256":written["sha256"],"state":None}
        event=recovery.build_event(claim=record,previous=previous,
                                   state="recovery-claimed",reason="owner-requested",
                                   detail=None,evidence=[],now=self.now)
        key=recovery.event_key(record["correlation_id"],1)
        latch_versions=len(self.versions[self.latch.KEY])
        self._next_put_crash("after")
        with self.assertRaises(self.Crash):
            dossier.append_event(record,event,claim_version_id=written["version_id"])
        self.assertEqual(len(self.versions[key]),1)
        restarted=recovery.RecoveryDossier(self.client)
        again=restarted.append_event(record,event,claim_version_id=written["version_id"])
        self.assertEqual(again["version_id"],self.versions[key][0]["VersionId"])
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        competing=recovery.build_event(claim=record,previous=previous,
                                       state="recovery-blocked",reason="owner-requested",
                                       detail=None,evidence=[],now=self.now)
        with self.assertRaisesRegex(recovery.Blocked,"recovery-event-conflict"):
            restarted.append_event(record,competing,claim_version_id=written["version_id"])
        self.assertEqual(len(self.versions[key]),1)

    def test_p4_crash_before_closeout_write_retries_once(self):
        claim,_=self.failed_claim()
        recovery,_,values=self.failure_closeout_args(claim)
        key=self.latch.CLOSEOUT_PREFIX+claim["row"]["correlation_id"]+".json"
        self._next_put_crash("before")
        with self.assertRaises(self.Crash):
            self.store.closeout_failed_no_effect(claim,**values)
        self.assertNotIn(key,self.objects)
        closed=self.store.closeout_failed_no_effect(claim,**values)
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(closed["version_id"],self.versions[key][0]["VersionId"])

    def test_p4_crash_after_closeout_write_resumes_idempotently(self):
        claim,_=self.failed_claim()
        recovery,_,values=self.failure_closeout_args(claim)
        key=self.latch.CLOSEOUT_PREFIX+claim["row"]["correlation_id"]+".json"
        latch_versions=len(self.versions[self.latch.KEY])
        self._next_put_crash("after")
        with self.assertRaises(self.Crash):
            self.store.closeout_failed_no_effect(claim,**values)
        self.assertEqual(len(self.versions[key]),1)
        restarted=self.latch.DispatchLatch(self.client)
        again=restarted.closeout_failed_no_effect(claim,**values)
        self.assertEqual(again["version_id"],self.versions[key][0]["VersionId"])
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        with self.assertRaisesRegex(self.latch.Blocked,"closeout-conflict"):
            restarted.closeout_failed_no_effect(
                claim,**dict(values,owner_attestation="c"*64))
        self.assertEqual(len(self.versions[key]),1)

    def test_p5_crash_before_successor_history_write_retries_once(self):
        claim,_=self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        latch_versions=len(self.versions[self.latch.KEY])
        self._next_put_crash("before")
        with self.assertRaises(self.Crash):
            self.reserve_successor(recovery_pins)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        successor = self.reserve_successor(recovery_pins)
        self.assertEqual(successor["row"]["generation"],2)

    def test_p5_crash_after_successor_history_write_burns_request(self):
        claim,_=self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        cid, pins = self.pins(OTHER)
        admission = dict(pins, run_id=102, run_attempt=1, now=self.now,
                         preflight=admission_preflight(OTHER, self.now), **recovery_pins)
        history_key=self.latch.HISTORY_PREFIX+cid+".json"
        latch_versions=len(self.versions[self.latch.KEY])
        self._next_put_crash("after")
        with self.assertRaises(self.Crash):
            self.store.reserve(cid, **admission)
        self.assertEqual(len(self.versions[history_key]),1)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        restarted=self.latch.DispatchLatch(self.client)
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            restarted.reserve(cid, **admission)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        successor = self.reserve_successor(recovery_pins, "9" * 40, 103)
        self.assertEqual(successor["row"]["generation"],2)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions+1)

    def test_p5_crash_after_successor_latch_write_keeps_single_authority(self):
        claim,_=self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        cid, pins = self.pins(OTHER)
        admission = dict(pins, run_id=102, run_attempt=1, now=self.now,
                         preflight=admission_preflight(OTHER, self.now), **recovery_pins)
        latch_versions=len(self.versions[self.latch.KEY])
        self.crash=("put",self.counts["put"]+2,"after")  # history, then latch CAS
        with self.assertRaises(self.Crash):
            self.store.reserve(cid, **admission)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions+1)
        current=self.store.inspect()
        self.assertEqual((current["row"]["generation"],current["row"]["phase"]),
                         (2,"reserved"))
        restarted=self.latch.DispatchLatch(self.client)
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            restarted.reserve(cid, **admission)
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            self.reserve("8"*40,103)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions+1)
        self.client.send_command.assert_not_called()

    def test_concurrent_claims_with_distinct_epochs_single_winner(self):
        claim,_=self.failed_claim()
        recovery,dossier=self.dossier()
        latch_claim=self.store.inspect()
        first=recovery.build_claim(latch_claim,exclusion_epoch=1,
                                   reason="owner-requested",now=self.now)
        second=recovery.build_claim(latch_claim,exclusion_epoch=2,
                                    reason="owner-requested",now=self.now)
        winner=dossier.create_claim(first)
        with self.assertRaisesRegex(recovery.Blocked,"recovery-claim-conflict"):
            dossier.create_claim(second)
        key=recovery.claim_key(first["correlation_id"])
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(winner["version_id"],self.versions[key][0]["VersionId"])

    def test_concurrent_closeouts_single_slot_winner(self):
        claim,_=self.failed_claim()
        _,_,values=self.failure_closeout_args(claim)
        key=self.latch.CLOSEOUT_PREFIX+claim["row"]["correlation_id"]+".json"
        first=self.store.closeout_failed_no_effect(claim,**values)
        with self.assertRaisesRegex(self.latch.Blocked,"closeout-conflict"):
            self.store.closeout_failed_no_effect(
                claim,**dict(values,verifier_attestation="c"*64))
        self.assertEqual(len(self.versions[key]),1)
        self.assertEqual(first["version_id"],self.versions[key][0]["VersionId"])

    def test_successor_after_recovery_closeout_is_one_generation(self):
        claim,_=self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        successor = self.reserve_successor(recovery_pins)
        self.assertEqual(successor["row"]["generation"],2)
        self.assertNotEqual(successor["row"]["correlation_id"],
                            claim["row"]["correlation_id"])
        self.assertNotEqual(successor["row"]["nonce"],claim["row"]["nonce"])
        self.assertIsNone(successor["row"]["command_id"])
        latch_versions=len(self.versions[self.latch.KEY])
        with self.assertRaises(self.latch.Blocked):
            self.reserve("9"*40,103)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        self.assertEqual(self.store.inspect(),successor)

    def test_latch_advance_after_recovery_closeout_blocks_succession(self):
        claim,_=self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        self.store.advance(claim,"reconciliation-required",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            self.reserve_successor(recovery_pins)
        self.assertEqual(self.store.inspect()["row"]["generation"],1)

    def test_dispatcher_advance_first_makes_closeout_stale(self):
        claim,_=self.failed_claim()
        _,_,values=self.failure_closeout_args(claim)
        self.store.advance(claim,"reconciliation-required",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"stale-claim"):
            self.store.closeout_failed_no_effect(claim,**values)
        self.assertIsNone(self.store.read_closeout(claim["row"]["correlation_id"]))
        with self.assertRaisesRegex(self.latch.Blocked,"target-held"):
            self.reserve(OTHER,102)

    def test_double_reserve_loser_is_consumed_never_reused(self):
        claim,_=self.failed_claim()
        recovery_pins = self.committed_recovery(claim)
        first = self.reserve_successor(recovery_pins)
        self.assertEqual(first["row"]["generation"],2)
        self.assertRegex(first["row"]["nonce"],r"^[0-9a-f]{64}$")
        self.assertNotEqual(first["row"]["nonce"],claim["row"]["nonce"])
        cid,pins=self.pins("9"*40)
        history_key=self.latch.HISTORY_PREFIX+cid+".json"
        latch_versions=len(self.versions[self.latch.KEY])
        with patch.object(self.store,"inspect",return_value=claim):
            with self.assertRaisesRegex(self.latch.Blocked,
                                        "reconciliation-required"):
                self.store.reserve(cid, **pins, run_id=103, run_attempt=1, now=self.now,
                                   preflight=admission_preflight("9" * 40, self.now),
                                   **recovery_pins)
        self.assertEqual(len(self.versions[history_key]),1)
        self.assertEqual(len(self.versions[self.latch.KEY]),latch_versions)
        self.store.advance(first,"cancelled-before-send",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            self.reserve("9"*40,104)

    def test_gen15_preserved_byte_for_byte_and_old_replay_rejected(self):
        claim,_=self.failed_claim()
        old_raw=self.requests._canonical(claim["row"])
        old_version=claim["version_id"]
        history_key=self.latch.HISTORY_PREFIX+claim["row"]["correlation_id"]+".json"
        old_history_raw=self.objects[history_key]["raw"]
        old_history_version=self.objects[history_key]["VersionId"]
        recovery_pins = self.committed_recovery(claim)
        successor = self.reserve_successor(recovery_pins)
        self.assertEqual(successor["row"]["generation"],2)
        versions=self.versions[self.latch.KEY]
        self.assertIn(old_version,[row["VersionId"] for row in versions])
        self.assertFalse(any(row.get("DeleteMarker") for row in versions))
        preserved=self.client.get_object(Bucket=self.requests.BUCKET,
                                         Key=self.latch.KEY,VersionId=old_version)
        self.assertEqual(preserved["Body"].read(),old_raw)
        history=self.client.get_object(Bucket=self.requests.BUCKET,Key=history_key,
                                       VersionId=old_history_version)
        self.assertEqual(history["Body"].read(),old_history_raw)
        self.client.delete_object.assert_not_called()
        self.client.delete_object_tagging.assert_not_called()
        self.client.delete_objects.assert_not_called()
        self.client.put_bucket_policy.assert_not_called()
        self.client.put_bucket_lifecycle_configuration.assert_not_called()
        with self.assertRaisesRegex(self.latch.Blocked,"stale-claim"):
            self.store.closeout(claim,expected={},receipt_version="receipt-v1",
                                receipt_sha256="a"*64,started_at=self.now,now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"stale-claim"):
            self.store.advance(claim,"reconciliation-required",now=self.now)
        self.store.advance(successor,"cancelled-before-send",now=self.now)
        with self.assertRaisesRegex(self.latch.Blocked,"request-already-seen"):
            self.reserve(SHA,105)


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
        checked={"evidence":{"sha":SHA},"preflight_sha256":"a"*64}
        with patch.object(self.dispatch,"prepare_request",return_value=(request,payload)), \
             patch.object(self.dispatch.staging,"validate_result",
                          side_effect=lambda result,*,plan:result):
            receipt=self.dispatch.execute(
                self.plan,authorization="AUTORIZO DESPLEGAR EN PRODUCCION",
                owner_sub=self.owner,run_id=101,run_attempt=1,intake=self.intake(),
                durable=durable,send=send,now=self.now,preflight=lambda:checked)
        self.assertEqual(receipt["state"],"dispatched")
        self.assertEqual(receipt["command_id"],self.command)
        self.assertFalse(receipt["deployment_verified"])
        self.assertEqual(receipt["intake_version"],"v1")
        self.assertEqual(receipt["preflight_sha256"],"a"*64)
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
        checked={"evidence":{"sha":SHA},"preflight_sha256":"a"*64}
        with patch.object(self.dispatch,"prepare_request",return_value=(request,{})), \
             patch.object(self.dispatch.staging,"validate_result",
                          side_effect=lambda result,*,plan:result):
            receipt=self.dispatch.execute(
                self.plan,authorization="AUTORIZO DESPLEGAR EN PRODUCCION",
                owner_sub=self.owner,run_id=101,run_attempt=1,intake=self.intake(),
                durable=Durable(),send=send,now=self.now,preflight=lambda:checked)
        self.assertEqual(receipt["state"],"reconciliation-required")
        self.assertFalse(receipt["dispatched"])
        send.assert_called_once()

    def _run_execute(self, *, durable, send, follow=None, preflight=None,
                     on_command_failure="record-only"):
        import release_center
        request={"correlation_id":release_center.correlation_id(SHA,"production",5,1,9)}
        checked={"evidence":{"sha":SHA},"preflight_sha256":"a"*64}
        with patch.object(self.dispatch,"prepare_request",return_value=(request,{})), \
             patch.object(self.dispatch.staging,"validate_result",
                          side_effect=lambda result,*,plan:result):
            return self.dispatch.execute(
                self.plan,authorization="AUTORIZO DESPLEGAR EN PRODUCCION",
                owner_sub=self.owner,run_id=101,run_attempt=1,intake=self.intake(),
                durable=durable,send=send,now=self.now,
                preflight=preflight or (lambda:checked),follow=follow,
                on_command_failure=on_command_failure)

    def _durable(self):
        class Durable:
            def __init__(self): self.phases=[]
            def reserve(self,cid,**kw):
                self.phases.append(("reserve",kw.get("preflight")))
                return {"row":{"phase":"reserved","correlation_id":cid,
                               "generation":1,"command_id":None},
                        "etag":"e1","version_id":"l1"}
            def advance(self,claim,phase,**kw):
                self.phases.append((phase,kw.get("command_id")))
                command=kw.get("command_id",claim["row"].get("command_id"))
                return {"row":{"phase":phase,
                               "correlation_id":claim["row"]["correlation_id"],
                               "generation":claim["row"]["generation"],
                               "command_id":command},
                        "etag":"e"+str(len(self.phases)),"version_id":"l"+str(len(self.phases))}
        return Durable()

    def _followed(self, status, code):
        return {"state":"succeeded" if status=="Success" else "failed",
                "status":status,"response_code":code,"command_id":self.command,
                "instance_id":"mi-00a0a0f9c8820db5c",
                "document":"Bakata-Prod-Deploy","document_version":"2",
                "plugin_name":"installProdRelease"}

    def test_preflight_failure_never_writes_or_sends(self):
        class Untouched:
            def reserve(self,*a,**k): raise AssertionError("reserve must not run")
            def advance(self,*a,**k): raise AssertionError("advance must not run")
        intake=self.intake()
        send=self.Mock()
        def denied(): raise self.dispatch.Blocked("staging-selection-zero")
        with self.assertRaisesRegex(self.dispatch.Blocked,"staging-selection-zero"):
            self._run_execute(durable=Untouched(),send=send,preflight=denied)
        intake.put_object.assert_not_called()
        send.assert_not_called()

    def test_preflight_is_required_and_binds_the_reservation(self):
        durable=self._durable()
        seen=[]
        checked={"evidence":{"sha":SHA},"preflight_sha256":"a"*64}
        receipt=self._run_execute(durable=durable,send=self.Mock(return_value=self.command),
                                  preflight=lambda:(seen.append(checked) or checked))
        self.assertEqual(seen,[checked])
        self.assertEqual(durable.phases[0],("reserve",checked))

    def test_failed_command_is_never_a_green_deployment(self):
        durable=self._durable()
        receipt=self._run_execute(
            durable=durable,send=self.Mock(return_value=self.command),
            follow=lambda command_id:self._followed("Failed",2))
        self.assertEqual(receipt["state"],"dispatched")
        self.assertEqual(receipt["command"]["state"],"failed")
        self.assertFalse(receipt["deployment_verified"])
        self.assertFalse(receipt["command"]["deployment_verified"])
        self.assertEqual(self.dispatch.exit_code(receipt),2)
        # record-only is the default: the latch is not transitioned.
        self.assertEqual(receipt["latch_after"]["phase"],"command-recorded")
        self.assertNotIn(("reconciliation-required",None),durable.phases)

    def test_reconcile_on_failure_is_an_explicit_owner_mode(self):
        durable=self._durable()
        receipt=self._run_execute(
            durable=durable,send=self.Mock(return_value=self.command),
            follow=lambda command_id:self._followed("Failed",2),
            on_command_failure="reconcile")
        self.assertEqual(receipt["command"]["state"],"failed")
        self.assertEqual(receipt["latch_after"]["phase"],"reconciliation-required")
        self.assertEqual(durable.phases[-1][0],"reconciliation-required")
        self.assertEqual(receipt["latch_after"]["command_id"],self.command)

    def test_success_command_is_still_not_a_deployment(self):
        receipt=self._run_execute(
            durable=self._durable(),send=self.Mock(return_value=self.command),
            follow=lambda command_id:self._followed("Success",0))
        self.assertEqual(receipt["command"]["state"],"success")
        self.assertFalse(receipt["deployment_verified"])
        self.assertEqual(self.dispatch.exit_code(receipt),0)

    def test_unobserved_or_blocked_command_is_red(self):
        for follow in (None, lambda command_id:{"state":"blocked","status":"Mystery",
                                                "response_code":None,
                                                "command_id":self.command,
                                                "instance_id":"mi-00a0a0f9c8820db5c",
                                                "document":"Bakata-Prod-Deploy",
                                                "document_version":"2",
                                                "plugin_name":"installProdRelease"}):
            with self.subTest(follow=follow):
                receipt=self._run_execute(
                    durable=self._durable(),send=self.Mock(return_value=self.command),
                    follow=follow)
                self.assertEqual(self.dispatch.exit_code(receipt),2)
                self.assertFalse(receipt["deployment_verified"])

    def test_blocked_follow_with_pending_invocation_is_never_progress(self):
        followed=self._followed("Pending",None)
        followed.update(state="blocked",identity_mismatch=True)
        receipt=self._run_execute(
            durable=self._durable(),send=self.Mock(return_value=self.command),
            follow=lambda command_id:followed)
        self.assertEqual(receipt["command"]["state"],"blocked")
        self.assertTrue(receipt["command"]["identity_mismatch"])
        self.assertEqual(receipt["command"]["reason"],"identity-mismatch")
        self.assertEqual(self.dispatch.exit_code(receipt),2)

    def test_blocked_follow_without_identity_mismatch_is_red(self):
        followed=self._followed("Pending",None)
        followed.update(state="blocked")
        receipt=self._run_execute(
            durable=self._durable(),send=self.Mock(return_value=self.command),
            follow=lambda command_id:followed)
        self.assertEqual(receipt["command"]["state"],"blocked")
        self.assertEqual(receipt["command"]["reason"],"follow-blocked")
        self.assertEqual(self.dispatch.exit_code(receipt),2)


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

    def test_ssh_transport_is_refused_without_minting_a_command_id(self):
        env = self.env(SSM_Sha=None, SSM_CorrelationId=None, SSM_COMMAND_ID=None)
        env["BAKATA_DEPLOY_TRANSPORT"] = "ssh"
        with self.assertRaisesRegex(ValueError,
                                    "ssh-transport-control-admission-pending"):
            self.publisher.context(env)

    def test_ssh_transport_publishes_its_own_receipt_from_the_ledger(self):
        import tempfile
        from unittest import mock
        row = {"sha": SHA, "correlation_id": "c" * 64,
               "release": "/srv/bakata/releases/" + SHA + "-" + "d" * 64,
               "state": "succeeded", "verification_scope": "runtime-callback"}
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "ledger.jsonl"
            ledger.write_text(json.dumps(row) + "\n")
            store = mock.Mock()
            store.put_object.return_value = {"VersionId": "v1"}
            session = mock.Mock()
            session.client.side_effect = lambda service: (
                mock.Mock(assume_role=lambda **kwargs: {"Credentials": {
                    "AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c"}})
                if service == "sts" else store)
            output = Path(directory) / "out.json"
            with mock.patch.object(self.publisher, "LEDGER", ledger), \
                 mock.patch.dict(self.publisher.os.environ, {}, clear=True), \
                 mock.patch("boto3.Session", return_value=session):
                code = self.publisher.main(["--ssh-sha", SHA, "--ssh-cid", "c" * 64,
                                            "--output", str(output)])
            self.assertEqual(code, 0)
            written = store.put_object.call_args.kwargs
            self.assertEqual(written["Key"],
                             "observability/releases/production/ssh-receipts/"
                             + "c" * 64 + ".json")
            self.assertEqual(written["IfNoneMatch"], "*")
            self.assertIsNone(json.loads(written["Body"])["github"])
            self.assertEqual(json.loads(output.read_text())["state"], "published")

    def test_ssh_transport_needs_exactly_one_ledger_row(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "ledger.jsonl"
            ledger.write_text("")
            with mock.patch.object(self.publisher, "LEDGER", ledger):
                with self.assertRaisesRegex(ValueError, "ssh-ledger-not-unique"):
                    self.publisher.ssh_receipt(SHA, "c" * 64, {})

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


class StorageDenyContractTests(unittest.TestCase):
    """C2: the dispatch/history/latch/closeout/ledger Deny set never weakens."""

    ARN = "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3"
    DISPATCHER = "arn:aws:iam::765761474007:role/BakataControlProductionDispatcher"
    CLOSEOUT_ROLE = "arn:aws:iam::765761474007:role/BakataControlProductionCloseout"

    def deny(self, sid, action, resource, condition=None):
        row = {"Sid": sid, "Effect": "Deny", "Principal": "*",
               "Action": action, "Resource": resource}
        if condition is not None:
            row["Condition"] = condition
        return row

    def expected(self):
        arn = self.ARN
        requests = arn + "/observability/releases/production/requests/*"
        latch = arn + "/observability/releases/production/dispatch-latch.json"
        history = arn + "/observability/releases/production/dispatch-history/*"
        closeout = arn + "/observability/releases/production/dispatch-closeout/*"
        receipts = arn + "/observability/releases/production/receipts/*"
        ledger = arn + "/observability/releases/ledger.jsonl"
        host = arn + "/observability/host-agent/bakata-prod-4gb"
        claims = host + "/claims/*"
        host_receipts = host + "/receipts/*"
        slot = host + "/slot.json"
        artifacts = host + "/artifacts/*"
        approvals = host + "/approvals/*"
        intake = "arn:aws:iam::765761474007:role/BakataControlReleaseRequestIntake"
        executor = "arn:aws:iam::765761474007:role/BakataHostAgentExecutor"
        approval = "arn:aws:iam::765761474007:role/BakataControlHostPullApproval"
        publisher = "arn:aws:iam::765761474007:role/bakata-control-receipt-publisher"
        return {row["Sid"]: row for row in (
            # Release-request intake.
            self.deny("DenyForeignReleaseRequestWriter", "s3:PutObject", requests,
                      {"ArnNotEquals": {"aws:PrincipalArn": intake}}),
            self.deny("DenyNonConditionalReleaseRequestWrite", "s3:PutObject",
                      requests,
                      {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            self.deny("DenyReleaseRequestDeletion",
                      ["s3:DeleteObject", "s3:DeleteObjectVersion"], requests),
            # Dispatch history and latch.
            self.deny("DenyForeignDispatchWriter", "s3:PutObject", history,
                      {"ArnNotEquals": {"aws:PrincipalArn": self.DISPATCHER}}),
            self.deny("DenyForeignDispatchLatchWriter", "s3:PutObject", latch,
                      {"ArnNotEquals": {"aws:PrincipalArn": [
                          self.DISPATCHER, executor]}}),
            self.deny("DenyExecutorLatchWithoutInstallPurpose", "s3:PutObject",
                      latch,
                      {"ArnEquals": {"aws:PrincipalArn": executor},
                       "StringNotEqualsIfExists": {
                           "aws:PrincipalTag/bakata:purpose": "release-install-latch"}}),
            self.deny("DenyExecutorLatchWithoutStageService", "s3:PutObject",
                      latch,
                      {"ArnEquals": {"aws:PrincipalArn": executor},
                       "StringNotEqualsIfExists": {
                           "aws:PrincipalTag/bakata:service": "stage"}}),
            self.deny("DenyExecutorLatchWithoutPinnedHost", "s3:PutObject",
                      latch,
                      {"ArnEquals": {"aws:PrincipalArn": executor},
                       "StringNotEqualsIfExists": {
                           "aws:PrincipalTag/bakata:host": "bakata-prod-4gb"}}),
            self.deny("DenyExecutorLatchWithoutMatch", "s3:PutObject", latch,
                      {"ArnEquals": {"aws:PrincipalArn": executor},
                       "Null": {"s3:if-match": "true"}}),
            self.deny("DenyPullSlotWriterLatchWrite", "s3:PutObject", latch,
                      {"StringEquals": {
                          "aws:PrincipalTag/bakata:purpose": "release-pull-slot-writer"}}),
            self.deny("DenyNonConditionalDispatchHistoryWrite", "s3:PutObject", history,
                      {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            self.deny("DenyUnconditionalDispatchLatchWrite", "s3:PutObject", latch,
                      {"Null": {"s3:if-match": "true", "s3:if-none-match": "true"}}),
            self.deny("DenyInvalidDispatchLatchCreate", "s3:PutObject", latch,
                      {"Null": {"s3:if-none-match": "false"},
                       "StringNotEquals": {"s3:if-none-match": "*"}}),
            self.deny("DenyWildcardDispatchLatchMatch", "s3:PutObject", latch,
                      {"StringEquals": {"s3:if-match": "*"}}),
            self.deny("DenyDualDispatchLatchConditions", "s3:PutObject", latch,
                      {"Null": {"s3:if-match": "false", "s3:if-none-match": "false"}}),
            self.deny("DenyUnencryptedDispatchWrite", "s3:PutObject", [history, latch],
                      {"StringNotEqualsIfExists": {
                          "s3:x-amz-server-side-encryption": "AES256"}}),
            self.deny("DenyDispatchDeletion",
                      ["s3:DeleteObject", "s3:DeleteObjectVersion"], [history, latch]),
            # Closeout dossiers.
            self.deny("DenyForeignCloseoutWriter", "s3:PutObject", closeout,
                      {"ArnNotEquals": {"aws:PrincipalArn": self.CLOSEOUT_ROLE}}),
            self.deny("DenyNonConditionalCloseoutWrite", "s3:PutObject", closeout,
                      {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            self.deny("DenyUnencryptedCloseoutWrite", "s3:PutObject", closeout,
                      {"StringNotEqualsIfExists": {
                          "s3:x-amz-server-side-encryption": "AES256"}}),
            self.deny("DenyCloseoutDeletion",
                      ["s3:DeleteObject", "s3:DeleteObjectVersion"], closeout),
            # Receipts.
            self.deny("DenyForeignReceiptWriter", "s3:PutObject", receipts,
                      {"ArnNotEquals": {"aws:PrincipalArn": publisher}}),
            self.deny("DenyNonConditionalReceiptWrite", "s3:PutObject", receipts,
                      {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            self.deny("DenyUnencryptedReceiptWrite", "s3:PutObject", receipts,
                      {"StringNotEqualsIfExists": {
                          "s3:x-amz-server-side-encryption": "AES256"}}),
            self.deny("DenyReceiptDeletion",
                      ["s3:DeleteObject", "s3:DeleteObjectVersion"], receipts),
            # Ledger writers.
            self.deny("DenyForeignLedgerWriter", "s3:PutObject", ledger,
                      {"ArnNotEquals": {"aws:PrincipalArn": self.CLOSEOUT_ROLE}}),
            self.deny("DenyUnencryptedLedgerWrite", "s3:PutObject", ledger,
                      {"StringNotEqualsIfExists": {
                          "s3:x-amz-server-side-encryption": "AES256"}}),
            # Host agent claims and receipts.
            self.deny("DenyForeignHostAgentWriter", "s3:PutObject",
                      [claims, host_receipts],
                      {"ArnNotEquals": {"aws:PrincipalArn": executor}}),
            self.deny("DenyNonConditionalHostAgentWrite", "s3:PutObject",
                      [claims, host_receipts],
                      {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            self.deny("DenyUnencryptedHostAgentWrite", "s3:PutObject",
                      [claims, host_receipts],
                      {"StringNotEqualsIfExists": {
                          "s3:x-amz-server-side-encryption": "AES256"}}),
            self.deny("DenyHostAgentDeletion",
                      ["s3:DeleteObject", "s3:DeleteObjectVersion"], host + "/*"),
            # Host-pull slot and artifact projections.
            self.deny("DenyHostAgentSlotOverwrite", "s3:PutObject", slot,
                      {"ArnNotEquals": {"aws:PrincipalArn": self.DISPATCHER}}),
            self.deny("DenyForeignHostAgentArtifactWriter", "s3:PutObject",
                      artifacts,
                      {"ArnNotEquals": {"aws:PrincipalArn": self.DISPATCHER}}),
            self.deny("DenyHostPullProjectionWithoutWriterPurpose", "s3:PutObject",
                      [slot, artifacts],
                      {"StringNotEqualsIfExists": {
                          "aws:PrincipalTag/bakata:purpose": "release-pull-slot-writer"}}),
            self.deny("DenyUnconditionalHostPullSlotWrite", "s3:PutObject", slot,
                      {"Null": {"s3:if-match": "true", "s3:if-none-match": "true"}}),
            self.deny("DenyWildcardHostPullSlotMatch", "s3:PutObject", slot,
                      {"StringEquals": {"s3:if-match": "*"}}),
            self.deny("DenyInvalidHostPullSlotCreate", "s3:PutObject", slot,
                      {"Null": {"s3:if-none-match": "false"},
                       "StringNotEquals": {"s3:if-none-match": "*"}}),
            self.deny("DenyDualHostPullSlotConditions", "s3:PutObject", slot,
                      {"Null": {"s3:if-match": "false", "s3:if-none-match": "false"}}),
            self.deny("DenyForeignHostPullApprovalWriter", "s3:PutObject",
                      approvals,
                      {"ArnNotEquals": {"aws:PrincipalArn": approval}}),
            self.deny("DenyNonConditionalHostPullInputWrite", "s3:PutObject",
                      [approvals, artifacts],
                      {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}),
            self.deny("DenyUnencryptedHostPullProjectionWrite", "s3:PutObject",
                      [approvals, artifacts, slot],
                      {"StringNotEqualsIfExists": {
                          "s3:x-amz-server-side-encryption": "AES256"}}),
            # Ledger conditional and deletion guards.
            self.deny("DenyUnconditionalLedgerWrite", "s3:PutObject", ledger,
                      {"Null": {"s3:if-match": "true", "s3:if-none-match": "true"}}),
            self.deny("DenyWildcardLedgerMatch", "s3:PutObject", ledger,
                      {"StringEquals": {"s3:if-match": "*"}}),
            self.deny("DenyDualLedgerConditions", "s3:PutObject", ledger,
                      {"Null": {"s3:if-match": "false", "s3:if-none-match": "false"}}),
            self.deny("DenyInvalidLedgerCreate", "s3:PutObject", ledger,
                      {"Null": {"s3:if-none-match": "false"},
                       "StringNotEquals": {"s3:if-none-match": "*"}}),
            self.deny("DenyLedgerDeletion",
                      ["s3:DeleteObject", "s3:DeleteObjectVersion"], ledger),
        )}

    def test_dispatch_closeout_ledger_denies_are_exact(self):
        document = json.loads((ROOT / "infra/ops-control/storage-template.json").read_text())
        statements = document["Resources"]["PackagePolicy"]["Properties"][
            "PolicyDocument"]["Statement"]
        self.assertTrue(all(row.get("Sid") for row in statements))
        # DenyInsecureTransport is the only statement not pinned here; it is
        # checked separately below so nothing in the policy goes unasserted.
        by_sid = {row["Sid"]: row for row in statements
                  if row["Sid"] != "DenyInsecureTransport"}
        self.assertEqual(by_sid, self.expected())
        tls = [row for row in statements if row["Sid"] == "DenyInsecureTransport"]
        self.assertEqual(len(tls), 1)
        self.assertEqual(tls[0]["Effect"], "Deny")
        self.assertEqual(tls[0]["Principal"], "*")
        self.assertEqual(tls[0]["Action"], "s3:*")
        self.assertEqual(tls[0]["Condition"],
                         {"Bool": {"aws:SecureTransport": "false"}})
        # No unconditional writer can be added for these prefixes later.
        for row in statements:
            if any(prefix in str(row.get("Resource"))
                   for prefix in ("dispatch-latch", "dispatch-history",
                                  "dispatch-closeout", "ledger.jsonl",
                                  "host-agent/")):
                self.assertEqual(row["Effect"], "Deny")

    # Every removal mechanism S3 lifecycle offers for versioned evidence.
    LIFECYCLE_REMOVALS = ("Expiration", "ExpiredObjectDeleteMarker",
                          "NoncurrentVersionExpiration",
                          "AbortIncompleteMultipartUpload")

    def _protected_control_keys(self):
        latch = "observability/releases/production/dispatch-latch.json"
        return (latch,
                "observability/releases/production/dispatch-history/",
                "observability/releases/production/dispatch-closeout/",
                "observability/releases/ledger.jsonl")

    def _assert_no_lifecycle_removal(self, rules):
        protected = self._protected_control_keys()
        for rule in rules:
            prefix = rule.get("Prefix", rule.get("Filter", {}).get("Prefix", ""))
            # A rule applies to every key that starts with its prefix; a broad
            # parent prefix such as "observability/" covers the control keys.
            if not any(key.startswith(prefix) for key in protected):
                continue
            for key in self.LIFECYCLE_REMOVALS:
                self.assertNotIn(key, rule, (rule.get("Id"), prefix, key))

    def test_no_lifecycle_removal_of_control_evidence(self):
        document = json.loads((ROOT / "infra/ops-control/storage-template.json").read_text())
        properties = document["Resources"]["PackageBucket"]["Properties"]
        self.assertEqual(properties["VersioningConfiguration"], {"Status": "Enabled"})
        rules = properties.get("LifecycleConfiguration", {}).get("Fn::If", [None, None])[1]
        self.assertIs(type(rules), dict)
        rule_list = rules.get("Rules", []) if type(rules) is dict else []
        # No rule whose prefix covers a protected control key may remove it.
        self._assert_no_lifecycle_removal(rule_list)
        allowed_noncurrent = {
            "observability/p0/current.json", "observability/p1/current.json",
            "observability/p2/current.json", "observability/host/current.json",
            "observability/billing/current.json"}
        for rule in rule_list:
            prefix = rule.get("Prefix", "")
            with self.subTest(prefix=prefix or "<all>"):
                self.assertFalse(prefix.startswith("observability/releases"))
                self.assertNotIn("dispatch", prefix)
                self.assertNotIn("ledger", prefix)
                for key in ("Expiration", "ExpiredObjectDeleteMarker",
                            "AbortIncompleteMultipartUpload"):
                    self.assertNotIn(key, rule)
                if "NoncurrentVersionExpiration" in rule:
                    self.assertIn(prefix, allowed_noncurrent)
        # The guard is not vacuous: any removal on a covering prefix fails it.
        for key in self.LIFECYCLE_REMOVALS:
            forged = list(rule_list) + [{"Id": "Forged", "Status": "Enabled",
                                         "Prefix": "observability/releases/",
                                         key: {"Days": 1} if key != "ExpiredObjectDeleteMarker" else True}]
            with self.subTest(removal=key):
                with self.assertRaises(AssertionError):
                    self._assert_no_lifecycle_removal(forged)


class RecoveryContractTests(unittest.TestCase):
    """Pure decision and dossier contracts (M2-M6 recovery part, no AWS)."""

    OLD_CID = "1" * 64
    OLD_CMD = "660a307b-1111-4111-8111-111111111115"

    def setUp(self):
        import release_recovery as recovery
        self.recovery = recovery

    def clean(self):
        return recovery_evidence(correlation_id=self.OLD_CID,
                                 command_id=self.OLD_CMD, generation=15, sha=SHA)

    def decide(self, mutate=None):
        row = self.clean()
        if mutate is not None:
            mutate(row)
        return self.recovery.evaluate(row)

    def assertBlocked(self, decision, reason, detail):
        self.assertEqual(decision["decision"], "block")
        self.assertEqual(decision["reason"], reason)
        self.assertEqual(decision["detail"], detail)
        self.assertFalse(decision["execution_authorized"])

    def test_clean_evidence_releases_only_without_authority(self):
        decision = self.decide()
        self.assertEqual(decision["decision"], "release-verified-no-effect")
        self.assertEqual(decision["reason"], "no-effect-verified")
        self.assertIsNone(decision["detail"])
        self.assertFalse(decision["execution_authorized"])
        self.assertEqual(len(decision["evidence_sha256"]), 64)
        self.assertEqual(decision, self.decide())
        self.recovery.validate_decision(decision)

    def test_partial_effects_are_uncertain(self):
        cases = {
            "release-partial": (lambda r: r["host"].update(staging_count=1),
                                "recovery-uncertain", "release-partial"),
            "release-verified": (lambda r: r["host"].update(staging_count=1,
                                                            staging_verified=True),
                                 "recovery-uncertain", "release-present"),
            "release-ambiguous": (lambda r: r["host"].update(staging_count=2),
                                  "recovery-uncertain", "release-ambiguous"),
            "policy-repinned": (lambda r: r["host"].update(policy_sha256="9" * 64),
                                "recovery-uncertain", "policy-changed"),
            "current-changed": (lambda r: r["host"].update(
                current_target="/srv/bakata/releases/other"),
                "recovery-uncertain", "current-changed"),
            "journal-switching": (lambda r: r["host"].update(journal_state="switching"),
                                  "recovery-uncertain", "journal-transaction"),
            "journal-verifying": (lambda r: r["host"].update(journal_state="verifying"),
                                  "recovery-uncertain", "journal-transaction"),
            "journal-reconciliation": (lambda r: r["host"].update(
                journal_state="reconciliation-required"),
                "recovery-uncertain", "journal-transaction"),
            "journal-succeeded-this-sha": (lambda r: r["host"].update(
                journal_target="/srv/bakata/releases/candidate"),
                "recovery-uncertain", "journal-transaction"),
        }
        for name, (mutate, reason, detail) in cases.items():
            with self.subTest(name=name):
                self.assertBlocked(self.decide(mutate), reason, detail)
                # No closeout decision record is ever produced for a block.
                self.assertNotEqual(self.decide(mutate)["decision"],
                                    "release-verified-no-effect")

    def test_active_command_blocks_without_ttl(self):
        for status, detail in (("pending", "pending"), ("in-progress", "in-progress"),
                               ("delayed", "delayed"), ("cancelling", "cancelling")):
            with self.subTest(status=status):
                decision = self.decide(lambda r: r["ssm"].update(status=status))
                self.assertBlocked(decision, "recovery-active", detail)
        # The decision has no clock input and the evidence schema has no
        # expiry field: age can never open a held target.
        self.assertBlocked(
            self.recovery.evaluate(dict(self.clean(),
                                        expires_at="2099-01-01T00:00:00+00:00")),
            "recovery-invalid", "evidence-invalid")

    def test_receipt_absence_alone_never_proves_no_effect(self):
        for name, mutate, detail in (
                ("no-host-observation",
                 lambda r: r["host"].update(state="unobserved"), "host-unreadable"),
                ("baseline-missing",
                 lambda r: r["host"].update(baseline_candidates=[]), "baseline-missing"),
                ("receipt-absence-unproven",
                 lambda r: r.update(receipt_absence_proven=False), "receipt-read-failed"),
                ("s3-only-evidence",
                 lambda r: r["host"].update(state="unobserved"), "host-unreadable"),
                ("host-unreadable",
                 lambda r: r["host"].update(state="unreadable"), "host-unreadable")):
            with self.subTest(name=name):
                decision = self.decide(mutate)
                self.assertEqual(decision["decision"], "block")
                self.assertIn(decision["reason"],
                              {"recovery-unavailable", "recovery-uncertain"})
                self.assertEqual(decision["detail"], detail)

    def test_contradictory_evidence_never_picks_a_side(self):
        cases = {
            "current-changed": (lambda r: r["host"].update(
                current_target="/srv/bakata/releases/other"),
                "recovery-uncertain", "current-changed"),
            "journal-transaction": (lambda r: r["host"].update(
                journal_state="succeeded",
                journal_target="/srv/bakata/releases/candidate"),
                "recovery-uncertain", "journal-transaction"),
            "ssm-success": (lambda r: r["ssm"].update(status="success",
                                                     response_code=0),
                            "recovery-conflict", "ssm-success"),
            "ssm-identity": (lambda r: r["ssm"].update(
                command_id="7b2c4d5e-2222-4222-8222-222222222216"),
                "recovery-conflict", "ssm-identity-mismatch"),
            "receipt-present": (lambda r: r["host"].update(receipt_present=True),
                                "recovery-uncertain", "receipt-present"),
            "closeout-present": (lambda r: r["host"].update(closeout_present=True),
                                 "recovery-conflict", "closeout-present"),
            "ledger-success": (lambda r: r.update(ledger="success"),
                               "recovery-conflict", "ledger-success"),
            "two-baselines": (lambda r: r["host"].update(
                baseline_candidates=["e" * 64, "d" * 64]),
                "recovery-conflict", "two-baselines"),
        }
        for name, (mutate, reason, detail) in cases.items():
            with self.subTest(name=name):
                self.assertBlocked(self.decide(mutate), reason, detail)

    def test_unreadable_sources_block(self):
        for name, mutate in (
                ("ssm-timeout", lambda r: r["ssm"].update(readable=False)),
                ("ssm-throttle", lambda r: r["ssm"].update(readable=False)),
                ("ssm-5xx", lambda r: r["ssm"].update(readable=False)),
                ("ssm-empty", lambda r: r["ssm"].update(status="unknown")),
                ("host-timeout", lambda r: r["host"].update(state="timeout")),
                ("host-garbled", lambda r: r["host"].update(state="unreadable")),
                ("ledger-unreadable", lambda r: r.update(ledger="unreadable"))):
            with self.subTest(name=name):
                decision = self.decide(mutate)
                self.assertEqual(decision["decision"], "block")
                self.assertIn(decision["reason"],
                              {"recovery-unavailable", "recovery-invalid"})

    def test_stale_latch_and_authorization(self):
        for mutate, reason, detail in (
                (lambda r: r["latch"].update(etag_pinned=False),
                 "recovery-stale", "latch-etag-changed"),
                (lambda r: r["latch"].update(generation_current=False),
                 "recovery-stale", "generation-not-current"),
                (lambda r: r["latch"].update(clock_regressed=True),
                 "recovery-stale", "clock-regressed"),
                (lambda r: r.update(authorization="missing"),
                 "recovery-unauthorized", "authorization-missing"),
                (lambda r: r.update(authorization="mismatch"),
                 "recovery-unauthorized", "authorization-mismatch")):
            with self.subTest(detail=detail):
                self.assertBlocked(self.decide(mutate), reason, detail)

    def test_invalid_evidence_blocks(self):
        for mutate in (lambda r: r.pop("host"),
                       lambda r: r.update(extra="x"),
                       lambda r: r["host"].update(journal_target=7),
                       lambda r: r["latch"].update(phase="unknown-phase"),
                       lambda r: r["ssm"].update(instance_id="mi-other"),
                       lambda r: r.update(schema="other")):
            with self.subTest(mutate=mutate):
                decision = self.decide(mutate)
                self.assertBlocked(decision, "recovery-invalid", "evidence-invalid")

    def test_decision_record_is_closed(self):
        good = self.decide()
        for change in ({"execution_authorized": True}, {"detail": "pending"},
                       {"reason": "unknown"}, {"extra": "x"},
                       {"decision": "block"}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    self.recovery.validate_decision(dict(good, **change))

    def test_manifest_and_events_are_closed_and_chained(self):
        import datetime as dt
        recovery = self.recovery
        now = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)
        entry = {"key": recovery.evidence_key(self.OLD_CID, "a" * 64),
                 "version_id": "v1", "sha256": "a" * 64, "size": 10,
                 "source": "ssm-invocation", "identity": self.OLD_CID,
                 "captured_at": now.isoformat(), "challenge": "c" * 64,
                 "evaluation": "pass"}
        manifest = recovery.build_manifest(self.OLD_CID, epoch=1,
                                           entries=[entry], now=now)
        recovery.validate_manifest(manifest)
        for change in ({"epoch": 0}, {"execution_authorized": True},
                       {"entries": []}, {"created_at": "2026-12-16T12:00:00Z"}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    recovery.validate_manifest(dict(manifest, **change))
        bad = dict(entry, key=recovery.evidence_key(self.OLD_CID, "b" * 64))
        with self.assertRaises(ValueError):
            recovery.build_manifest(self.OLD_CID, epoch=1, entries=[bad], now=now)
        blob = recovery.build_evidence(b"original bytes")
        parsed = recovery.parse_evidence(blob["raw"])
        self.assertEqual(parsed["content_b64"],
                         __import__("base64").b64encode(b"original bytes").decode())
        tampered = dict(blob["row"], content_b64=__import__("base64").b64encode(
            b"tampered bytes").decode())
        with self.assertRaises(ValueError):
            recovery.parse_evidence(recovery._raw(tampered))
        claim = recovery.build_claim(
            {"row": {"schema": "bakata-control-prod-dispatch-latch-v1",
                     "target": "production", "correlation_id": self.OLD_CID,
                     "request_sha256": "b" * 64, "generation": 15,
                     "nonce": "a" * 64, "run_id": 1, "run_attempt": 1,
                     "phase": "command-recorded", "command_id": self.OLD_CMD,
                     "updated_at": now.isoformat(), "execution_authorized": False},
             "etag": '"' + "d" * 32 + '"', "version_id": "latch-v15"},
            exclusion_epoch=1, reason="owner-requested", now=now)
        first = {"ordinal": 0, "version_id": "claim-v1",
                 "sha256": __import__("hashlib").sha256(
                     recovery._raw(claim)).hexdigest(), "state": None}
        event = recovery.build_event(claim=claim, previous=first,
                                     state="recovery-claimed",
                                     reason="owner-requested", detail=None,
                                     evidence=[], now=now)
        recovery.validate_event(event)
        with self.assertRaisesRegex(ValueError, "invalid-state-transition"):
            recovery.build_event(claim=claim,
                                 previous={"ordinal": 1, "version_id": "e1",
                                           "sha256": "e" * 64,
                                           "state": "recovery-claimed"},
                                 state="released-after-verified-no-effect",
                                 reason="owner-approved", detail=None,
                                 evidence=[], now=now)

    # --- M8: one-fact-off evidence matrix (plan annex, adapted to evaluate) ---

    def one_fact_off(self):
        def ssm(**changes):
            return lambda r: r["ssm"].update(**changes)
        def host(**changes):
            return lambda r: r["host"].update(**changes)
        return (
            (1, "ssm-success", ssm(status="success", response_code=0),
             "recovery-conflict", "ssm-success"),
            (2, "ssm-pending", ssm(status="pending"),
             "recovery-active", "pending"),
            (3, "ssm-in-progress", ssm(status="in-progress"),
             "recovery-active", "in-progress"),
            (4, "ssm-command-id",
             ssm(command_id="7b2c4d5e-2222-4222-8222-222222222216"),
             "recovery-conflict", "ssm-identity-mismatch"),
             (5, "ssm-instance", ssm(instance_id="mi-00000000000000000"),
              "recovery-conflict", "ssm-identity-mismatch"),
             (6, "ssm-document", ssm(document="Other-Document"),
              "recovery-conflict", "ssm-identity-mismatch"),
            (7, "ssm-invocation-absent", ssm(status="unknown"),
             "recovery-unavailable", "ssm-read-failed"),
            (8, "ssm-timeout", ssm(readable=False),
             "recovery-unavailable", "ssm-read-failed"),
            (9, "host-timeout", host(state="timeout"),
             "recovery-unavailable", "host-timeout"),
            (10, "host-unreadable", host(state="unreadable"),
             "recovery-unavailable", "host-unreadable"),
            (11, "baseline-missing", host(baseline_candidates=[]),
             "recovery-uncertain", "baseline-missing"),
            (12, "current-changed",
             host(current_target="/srv/bakata/releases/other"),
             "recovery-uncertain", "current-changed"),
            (13, "release-partial", host(staging_count=1),
             "recovery-uncertain", "release-partial"),
            (14, "release-present", host(staging_count=1, staging_verified=True),
             "recovery-uncertain", "release-present"),
            (15, "release-ambiguous", host(staging_count=2),
             "recovery-uncertain", "release-ambiguous"),
            (16, "policy-changed", host(policy_sha256="9" * 64),
             "recovery-uncertain", "policy-changed"),
            (17, "journal-switching", host(journal_state="switching"),
             "recovery-uncertain", "journal-transaction"),
            (18, "journal-verifying", host(journal_state="verifying"),
             "recovery-uncertain", "journal-transaction"),
            (19, "journal-reconciliation",
             host(journal_state="reconciliation-required"),
             "recovery-uncertain", "journal-transaction"),
            (20, "journal-succeeded-this-sha",
             host(journal_target="/srv/bakata/releases/candidate"),
             "recovery-uncertain", "journal-transaction"),
            (21, "receipt-present", host(receipt_present=True),
             "recovery-uncertain", "receipt-present"),
            (22, "closeout-present", host(closeout_present=True),
             "recovery-conflict", "closeout-present"),
            (23, "ledger-success", lambda r: r.update(ledger="success"),
             "recovery-conflict", "ledger-success"),
            (24, "latch-etag-changed",
             lambda r: r["latch"].update(etag_pinned=False),
             "recovery-stale", "latch-etag-changed"),
            (25, "clock-regressed",
             lambda r: r["latch"].update(clock_regressed=True),
             "recovery-stale", "clock-regressed"),
            (26, "authorization-missing",
             lambda r: r.update(authorization="missing"),
             "recovery-unauthorized", "authorization-missing"),
            # PNE conditions beyond the plan's 26 rows: a missing absence proof
            # or an unreadable ledger must also keep the target held.
            (27, "receipt-absence-unproven",
             lambda r: r.update(receipt_absence_proven=False),
             "recovery-unavailable", "receipt-read-failed"),
            (28, "closeout-absence-unproven",
             lambda r: r.update(closeout_absence_proven=False),
             "recovery-unavailable", "closeout-read-failed"),
            (29, "ledger-unreadable", lambda r: r.update(ledger="unreadable"),
             "recovery-unavailable", "ledger-read-failed"),
        )

    def test_one_fact_off_matrix_never_releases(self):
        rows = self.one_fact_off()
        self.assertEqual(len([row for row in rows if row[0] <= 26]), 26)
        for number, name, mutate, reason, detail in rows:
            with self.subTest(row=number, name=name):
                self.assertBlocked(self.decide(mutate), reason, detail)

    def test_clean_fixture_is_the_only_release(self):
        # Every matrix row starts from this fixture, so it must release.
        self.assertEqual(self.decide()["decision"], "release-verified-no-effect")

    def test_ssm_document_version_identity_is_bound(self):
        self.assertBlocked(
            self.decide(lambda r: r["ssm"].update(document_version="9")),
            "recovery-conflict", "ssm-identity-mismatch")

    def test_ssm_plugin_identity_is_bound(self):
        self.assertBlocked(
            self.decide(lambda r: r["ssm"].update(plugin="otherPlugin")),
            "recovery-conflict", "ssm-identity-mismatch")


if __name__ == "__main__":
    unittest.main()
