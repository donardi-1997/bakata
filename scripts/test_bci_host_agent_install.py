"""Offline tests for the pull ``release.install`` executor.

No AWS, no network, no real installer, no SSM. Fake S3 (versioned,
conditional), a latch client that refuses unconditional writes, a fake
runner that records the exact argv, and a real temporary filesystem for the
binding/journal/marker/releases custody. POSIX-only behaviour is skipped on
Windows with an explicit reason; the install logic itself is platform-neutral.
"""
import base64
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import host_agent_catalog as catalog  # noqa: E402
import host_agent_claim as claim  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_install as install  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_session_policy as session_policy  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_stage as stage  # noqa: E402
import host_agent_state as state  # noqa: E402

import test_bci_host_agent as fixture  # noqa: E402

HOST = fixture.HOST
OP = fixture.OP
OTHER_OP = fixture.OTHER_OP
OTHER_NONCE = "e" * 64
NOW = fixture.NOW
SHA = fixture.SHA
CID = "7" * 64
COMMAND_ID = "12345678-1234-1234-1234-123456789abc"


def latch_row(**overrides):
    row = {
        "schema": install.LATCH_SCHEMA, "target": "production",
        "correlation_id": CID, "request_sha256": "8" * 64,
        "generation": 3, "nonce": "9" * 64, "run_id": 10, "run_attempt": 1,
        "phase": "command-recorded", "command_id": COMMAND_ID,
        "updated_at": (NOW - dt.timedelta(minutes=5)).isoformat(),
        "execution_authorized": False,
    }
    row.update(overrides)
    return install._validate_latch(row)


def install_pins(**overrides):
    row = latch_row()
    return {"latch_generation": row["generation"], "latch_nonce": row["nonce"],
            "reserve_pins": [row["request_sha256"]], **overrides}


class LatchS3:
    """Versioned latch object that *enforces* the exact predecessor CAS.

    Any write without ``If-Match`` fails loudly, a stale ``If-Match`` is a
    ``PreconditionFailed`` and a lost acknowledgement is injectable. Reads
    return the current version only, exactly like the real fixed-key object.
    """

    def __init__(self, row=None):
        self.records = []
        self.gets = []
        self.puts = []
        self.lose_ack = False
        if row is not None:
            self.records.append(self._record(envelope.canonical(row)))

    def _record(self, body):
        return {
            "Body": bytes(body),
            "VersionId": "latch-version-%04d" % (len(self.records) + 1),
            "ETag": '"' + hashlib.md5(body).hexdigest() + '"',
            "ChecksumSHA256": base64.b64encode(
                hashlib.sha256(body).digest()).decode(),
        }

    def current(self):
        return self.records[-1] if self.records else None

    def get_object(self, **kwargs):
        self.gets.append(dict(kwargs))
        if kwargs.get("Key") != install.LATCH_KEY:
            raise fixture.FakeError("NoSuchKey")
        record = self.current()
        if record is None:
            raise fixture.FakeError("NoSuchKey")
        return {"Body": io.BytesIO(record["Body"]),
                "ContentLength": len(record["Body"]),
                "VersionId": record["VersionId"], "ETag": record["ETag"],
                "ChecksumSHA256": record["ChecksumSHA256"],
                "ServerSideEncryption": "AES256",
                "ContentType": "application/json"}

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        if "IfMatch" not in kwargs:
            raise AssertionError("unconditional latch write attempted")
        current = self.current()
        if current is None or kwargs["IfMatch"] != current["ETag"]:
            raise fixture.FakeError("PreconditionFailed")
        record = self._record(kwargs["Body"])
        self.records.append(record)
        if self.lose_ack:
            raise TimeoutError("lost-latch-ack")
        return {"VersionId": record["VersionId"], "ETag": record["ETag"],
                "ChecksumSHA256": record["ChecksumSHA256"],
                "ServerSideEncryption": kwargs.get("ServerSideEncryption")}


class FakeRunner:
    """The only process double: records argv and mutates the fake world."""

    def __init__(self, harness):
        self.harness = harness
        self.calls = []
        self.returncode = 0
        self.stdout = None
        self.error = None
        self.before = None

    def __call__(self, argv, timeout):
        self.calls.append((tuple(argv), timeout))
        if self.error is not None:
            raise self.error
        if self.before is not None:
            self.before()
        stdout = self.stdout if self.stdout is not None else \
            self.harness.installer_stdout()
        return types.SimpleNamespace(
            returncode=self.returncode, stdout=stdout, stderr=b"")


class InstallHarness:
    """Real temp FS (binding, releases, journal, marker) + injected boundaries."""

    def __init__(self, test, *, staged=True):
        self.h = fixture.StageHarness(test)
        self.h.publish()
        self.params = dict(self.h.params)
        self.manifest_digest = self.params["manifest_digest"]
        self.production = fixture._posix_mkdir(self.h.root / "production")
        self.journal = self.production / "journal.json"
        self.marker = self.production / "installation-in-progress"
        self.h.journal = self.journal
        self.binding_path = self.h.root / "prod-deploy-adapter-binding.json"
        self.staged = self.h.releases / (SHA + "-" + self.manifest_digest)
        if staged:
            fixture._posix_mkdir(self.staged)
            (self.staged / "runtime-manifest.json").write_bytes(self.h.manifest_raw)
        self.current_target = self.h.previous
        self.latch_client = LatchS3(latch_row())
        self.latch = install.ReleaseLatch(self.latch_client)
        self.runner = FakeRunner(self)
        self.local = fixture.make_state(self.h.root / "state")
        self.write_binding()

    @property
    def s3(self):
        return self.h.s3

    # -- world -------------------------------------------------------------

    def write_binding(self, **overrides):
        row = {
            "schema": install.BINDING_SCHEMA,
            "account": slot.ACCOUNT, "region": slot.REGION,
            "environment": "production", "logical_instance": HOST,
            "document": {"executable": install.EXECUTABLE},
            "coordination": {
                "shared_lock": str(self.h.ops_lock_path),
                "installation_marker": str(self.marker),
                "backup_root": str(self.h.backups_root),
                "release_root": str(self.h.releases),
                "current_pointer": str(self.h.current),
                "journal": str(self.journal),
                "owner": "offline-test",
            },
        }
        row.update(overrides)
        self.binding_path.write_bytes(envelope.canonical(row))
        return row

    def write_journal(self, state_name="succeeded"):
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.journal.write_bytes(envelope.canonical(
            {"schema": install.JOURNAL_SCHEMA, "state": state_name}))

    def installer_stdout(self, **overrides):
        row = {"schema": install.INSTALLER_SCHEMA, "sha": SHA,
               "correlation_id": CID, "state": "succeeded",
               "verified": True, "activation": "active",
               "created": NOW.isoformat()}
        row.update(overrides)
        return envelope.canonical(row)

    def on_install(self):
        self.write_journal("succeeded")
        self.current_target = self.staged

    # -- executor/agent ----------------------------------------------------

    def executor(self, **overrides):
        options = dict(
            binding_path=self.binding_path, latch=self.latch,
            runner=self.runner, verify_runtime=self.h.verifier,
            disk_free=lambda path: stage.MIN_FREE,
            monotonic=self.h.clock.monotonic, utcnow=self.h.clock.now,
            fsync_dir=lambda path: None,
            read_current=lambda: self.current_target,
            custody_uid=self.h.custody_uid,
            operations_lock=self.h.fake_operations_lock,
            activation_path=self.h.activation,
            verify_backup=lambda path, now: dict(self.h.backup_receipt))
        options.update(overrides)
        return install.InstallExecutor(
            self.h.s3, HOST, state=self.local, **options)

    def operation(self, params=None, **overrides):
        params = self.params if params is None else params
        row = fixture.operation(
            kind="release.install", parameters=params,
            operation_id=params["operation_id"])
        row.update(overrides)
        return row

    def publish(self, operation=None, *, owner_pins=None):
        return fixture.publish(
            self.h.s3, operation or self.operation(),
            install_pins=owner_pins if owner_pins is not None else install_pins())

    def agent(self, executor=None, **overrides):
        return fixture.make_agent(
            self.h.s3, self.h.root / "state", clock=self.h.clock,
            local_state=self.local, install_executor=executor or self.executor(),
            **overrides)

    def process(self, agent=None):
        agent = agent or self.agent()[0]
        return agent.process(fixture.delivery(self.h.s3))


class InstallParameterTests(unittest.TestCase):
    def test_parameters_are_exactly_the_stage_pins_plus_correlation_and_operation(self):
        self.assertEqual(set(catalog.RELEASE_INSTALL_PARAMETERS),
                         set(catalog.RELEASE_STAGE_PARAMETERS))
        self.assertIn("correlation_id", catalog.RELEASE_INSTALL_PARAMETERS)
        self.assertIn("operation_id", catalog.RELEASE_INSTALL_PARAMETERS)
        self.assertTrue(catalog.operation_supported(catalog.RELEASE_INSTALL))
        self.assertNotIn(catalog.RELEASE_INSTALL, catalog.DECLARED_OPERATIONS)
        params = fixture.stage_parameters()
        row = fixture.operation(kind="release.install", parameters=params,
                                operation_id=params["operation_id"])
        self.assertEqual(envelope.parse_operation(envelope.canonical(row)), row)

    def test_no_path_bucket_host_command_executable_or_url_is_admitted(self):
        params = fixture.stage_parameters()
        for mutate in (
                dict(params, path="/srv/bakata/releases"),
                dict(params, bucket=slot.BUCKET),
                dict(params, host="bakata-prod-4gb"),
                dict(params, command="rm -rf /"),
                dict(params, executable=install.EXECUTABLE),
                dict(params, url="https://example.invalid/release"),
                dict(params, composite_version="null"),
                dict(params, sha="A" * 40),
                dict(params, operation_id=OTHER_OP),):
            with self.subTest(mutation=sorted(set(mutate) - set(params)) or "value"):
                with self.assertRaises(envelope.Invalid):
                    envelope.parse_operation(envelope.canonical(
                        fixture.operation(kind="release.install",
                                          parameters=mutate)))

    def test_unpinned_artifact_version_is_rejected_before_any_execution(self):
        # No composite VersionId pin: the envelope parser refuses the slot,
        # so no delivery, claim or install invocation can ever exist.
        params = fixture.stage_parameters()
        params.pop("composite_version")
        with self.assertRaises(envelope.Invalid):
            envelope.parse_operation(envelope.canonical(
                fixture.operation(kind="release.install", parameters=params)))

    def test_claim_and_receipt_accept_release_install(self):
        op = fixture.operation(kind="release.install",
                               parameters=fixture.stage_parameters())
        delivery = types.SimpleNamespace(
            version_id="slot-v1", etag='"0123456789abcdef0123456789abcdef"',
            sha256="a" * 64)
        approval = fixture.approval_for(op)
        row = claim.build(op, delivery, approval, NOW)
        self.assertEqual(claim.validate(row)["type"], "release.install")

    def test_session_policy_for_install_grants_no_artifact_and_no_ssm(self):
        op = fixture.operation(kind="release.install",
                               parameters=fixture.stage_parameters())
        policy = session_policy.build_session_policy(op, host_id=HOST)
        resources = json.dumps(policy)
        self.assertNotIn("artifacts/", resources)
        self.assertNotIn("ssm:", resources.lower())
        session_policy.validate_session_policy(policy, op, host_id=HOST)

    def test_install_path_has_no_ssm_client_or_send_command(self):
        source = Path(install.__file__).read_text(encoding="utf-8")
        self.assertNotIn("send_command", source)
        self.assertNotIn('client("ssm"', source)
        self.assertNotIn("client('ssm'", source)


class LatchContractTests(unittest.TestCase):
    def test_latch_constants_and_transitions_match_ops_control(self):
        import release_dispatch_latch as control
        self.assertEqual(install.LATCH_KEY, control.KEY)
        self.assertEqual(install.LATCH_SCHEMA, control.SCHEMA)
        self.assertEqual(set(install.LATCH_FIELDS), set(control.FIELDS))
        self.assertEqual(
            {name: set(successors)
             for name, successors in install.LATCH_SUCCESSORS.items()},
            {name: set(successors) for name, successors in control.NEXT.items()})

    def test_successor_write_is_conditional_on_the_exact_predecessor(self):
        row = latch_row()
        client = LatchS3(row)
        latch = install.ReleaseLatch(client)
        claim = latch.read()
        successor = latch.advance_successor(claim, now=NOW)
        self.assertEqual(len(client.puts), 1)
        self.assertEqual(client.puts[0]["IfMatch"], claim["etag"])
        self.assertNotIn("IfNoneMatch", client.puts[0])
        self.assertEqual(successor["row"]["phase"], "reconciliation-required")
        self.assertNotEqual(successor["etag"], claim["etag"])
        self.assertNotEqual(successor["version_id"], claim["version_id"])

    def test_stale_predecessor_etag_is_a_lost_cas_never_a_retry(self):
        row = latch_row()
        client = LatchS3(row)
        latch = install.ReleaseLatch(client)
        claim = latch.read()
        client.records.append(client._record(
            envelope.canonical(latch_row(updated_at=NOW.isoformat()))))
        with self.assertRaises(install.LatchReconciliation):
            latch.advance_successor(claim, now=NOW)
        self.assertEqual(len(client.puts), 1)

    def test_absent_or_metadata_incomplete_latch_is_never_free(self):
        with self.assertRaises(install.LatchUnavailable):
            install.ReleaseLatch(LatchS3()).read()
        client = LatchS3(latch_row())
        record = client.current()
        record["VersionId"] = None
        with self.assertRaises(install.LatchInvalid):
            install.ReleaseLatch(client).read()

    def test_lost_cas_ack_is_reconciliation_not_ownership(self):
        client = LatchS3(latch_row())
        client.lose_ack = True
        latch = install.ReleaseLatch(client)
        claim = latch.read()
        with self.assertRaises(install.LatchReconciliation):
            latch.advance_successor(claim, now=NOW)


class LocalCidCustodyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.local = fixture.make_state(self.root)

    def test_cid_is_consumed_once_and_survives_a_restart(self):
        self.assertIsNone(self.local.read_install_cid(CID))
        self.local.record_install_cid(CID, OP, NOW.isoformat())
        restarted = fixture.make_state(self.root)
        stored = restarted.read_install_cid(CID)
        self.assertEqual(stored["operation_id"], OP)
        with self.assertRaises(state.AlreadyConsumed):
            restarted.record_install_cid(CID, OTHER_OP, NOW.isoformat())

    def test_corrupt_cid_record_is_invalid_custody_never_absence(self):
        self.local.record_install_cid(CID, OP, NOW.isoformat())
        path = self.root / "install-cids" / (CID + ".json")
        path.write_bytes(b'{"schema":"broken"}')
        with self.assertRaises(state.StateInvalid):
            self.local.read_install_cid(CID)


class InstallRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.h = InstallHarness(self)

    # -- positive ----------------------------------------------------------

    def test_success_invokes_the_one_fixed_executable_and_seals_accreditation(self):
        op = self.h.publish()
        self.h.runner.before = self.h.on_install
        agent, local, _clock, calls = self.h.agent()
        result = agent.process(fixture.delivery(self.h.s3))
        self.assertEqual(result["state"], "succeeded", result)
        self.assertEqual(calls, [])
        # Exactly the fixed executable and the two pins: no shell, no path,
        # no command from the envelope.
        self.assertEqual(len(self.h.runner.calls), 1)
        argv, timeout = self.h.runner.calls[0]
        self.assertEqual(argv, (install.EXECUTABLE, SHA, CID))
        self.assertGreater(timeout, 0)
        # Latch successor written once with the exact predecessor ETag.
        self.assertEqual(len(self.h.latch_client.puts), 1)
        self.assertEqual(self.h.latch_client.puts[0]["IfMatch"],
                         self.h.latch_client.records[0]["ETag"])
        self.assertNotIn("IfNoneMatch", self.h.latch_client.puts[0])
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)["row"]
        self.assertEqual(stored["type"], "release.install")
        self.assertIsNone(stored["profile"])
        self.assertIs(stored["deployment_verified"], False)
        self.assertIs(stored["execution_authorized"], False)
        self.assertEqual(stored["release_name"],
                         SHA + "-" + self.h.manifest_digest)
        observation = stored["observation"]
        self.assertEqual(install.validate_accreditation(observation),
                         observation)
        self.assertEqual(observation["latch"]["phase_before"],
                         "command-recorded")
        self.assertEqual(observation["latch"]["phase_after"],
                         "reconciliation-required")
        self.assertEqual(observation["installer"]["state"], "succeeded")
        # No SSM field is ever fabricated into the closed host receipt.
        for forbidden in ("command_id", "managed_node", "document"):
            self.assertNotIn(forbidden, receipt.FIELDS)
            self.assertNotIn(forbidden, stored)
        consumed = local.read_install_cid(CID)
        self.assertEqual(consumed["operation_id"], OP)

    def test_replay_of_the_same_delivery_never_reinvokes(self):
        self.h.publish()
        self.h.runner.before = self.h.on_install
        agent, _local, _clock, _calls = self.h.agent()
        self.assertEqual(agent.process(
            fixture.delivery(self.h.s3))["state"], "succeeded")
        for _ in range(3):
            self.assertEqual(agent.process(
                fixture.delivery(self.h.s3))["state"], "done")
        self.assertEqual(len(self.h.runner.calls), 1)
        self.assertEqual(len(self.h.latch_client.puts), 1)

    def test_new_operation_with_the_same_cid_never_reinvokes(self):
        self.h.publish()
        self.h.runner.before = self.h.on_install
        agent, _local, _clock, _calls = self.h.agent()
        self.assertEqual(agent.process(
            fixture.delivery(self.h.s3))["state"], "succeeded")
        # A fresh slot version/operation id replaying the same correlation:
        # the CID record is create-only, so the second delivery is refused
        # before any claim or second invocation.
        params = dict(self.h.params, operation_id=OTHER_OP)
        self.h.publish(self.h.operation(
            params=params, operation_id=OTHER_OP, nonce=OTHER_NONCE,
            sequence=2))
        second = agent.process(fixture.delivery(self.h.s3))
        # The CID is consumed: the correlated delivery is refused (pending or
        # quarantined), never installed a second time.
        self.assertIn(second["state"], ("blocked", "quarantined"))
        self.assertEqual(second["reason"], "correlation-already-consumed")
        self.assertEqual(len(self.h.runner.calls), 1)

    # -- negatives: no invocation -----------------------------------------

    def _assert_no_install(self, *, latch_writes=0):
        self.assertEqual(self.h.runner.calls, [])
        self.assertEqual(len(self.h.latch_client.puts), latch_writes)
        self.assertIsNone(self.h.local.read_install_cid(CID))
        self.assertNotIn(slot.receipt_key(HOST, OP), self.h.s3.objects)

    def test_signed_install_without_latch_pins_never_claims(self):
        fixture.publish(self.h.s3, self.h.operation())
        result = self.h.process()
        self.assertEqual((result["state"], result["reason"]),
                         ("quarantined", "approval-unverified"))
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
        self._assert_no_install()

    def test_signed_install_with_different_latch_pins_never_claims(self):
        for overrides in ({"latch_generation": 4}, {"latch_nonce": "0" * 64},
                          {"reserve_pins": ["0" * 64]}):
            with self.subTest(overrides=overrides):
                self.h.publish(owner_pins=install_pins(**overrides))
                result = self.h.process()
                self.assertEqual((result["state"], result["reason"]),
                                 ("quarantined", "latch-approval-mismatch"))
                self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)
                self._assert_no_install()

    def test_foreign_host_never_invokes(self):
        self.h.publish(self.h.operation(host_id="other-host"))
        result = self.h.process()
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["reason"], "foreign-host")
        self._assert_no_install()

    def test_missing_artifact_version_pin_never_invokes(self):
        params = dict(self.h.params)
        params.pop("composite_version")
        row = fixture.operation(kind="release.install", parameters=params,
                                operation_id=params["operation_id"])
        fixture.publish(self.h.s3, row)
        with self.assertRaises(slot.SlotInvalid):
            slot.SlotReader(self.h.s3, HOST).read()
        self._assert_no_install()

    def test_active_installation_marker_never_invokes(self):
        self.h.publish()
        self.h.marker.write_bytes(b"in-progress")
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "installation-marker-present")
        self._assert_no_install()

    def test_backup_failure_never_invokes(self):
        self.h.publish()

        def failing_backup(path, now):
            raise ValueError("backup-too-old")

        agent, _local, _clock, _calls = self.h.agent(
            executor=self.h.executor(verify_backup=failing_backup))
        result = agent.process(fixture.delivery(self.h.s3))
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "backup-unverified")
        self._assert_no_install()

    def test_busy_latch_never_invokes(self):
        self.h.publish()
        self.h.latch_client = LatchS3(latch_row(phase="reserved", command_id=None))
        self.h.latch = install.ReleaseLatch(self.h.latch_client)
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "latch-busy")
        self._assert_no_install()

    def test_latch_for_another_correlation_never_invokes(self):
        self.h.publish()
        self.h.latch_client = LatchS3(latch_row(correlation_id="6" * 64))
        self.h.latch = install.ReleaseLatch(self.h.latch_client)
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "latch-mismatch")
        self._assert_no_install()

    def test_lost_latch_cas_never_invokes_and_burns_the_cid(self):
        self.h.publish()
        self.h.latch_client.lose_ack = True
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "latch-reconciliation-required")
        self.assertEqual(self.h.runner.calls, [])
        self.assertEqual(len(self.h.latch_client.puts), 1)
        self.assertIsNotNone(self.h.local.read_install_cid(CID))

    def test_binding_with_foreign_executable_never_invokes(self):
        self.h.write_binding(document={"executable": "/bin/sh"})
        self.h.publish()
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "binding-executable-mismatch")
        self._assert_no_install()

    def test_binding_for_another_host_never_invokes(self):
        self.h.write_binding(logical_instance="other-host")
        self.h.publish()
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "binding-host-mismatch")
        self._assert_no_install()

    def test_binding_is_read_only_and_unchanged_by_the_install(self):
        self.h.publish()
        before = self.h.binding_path.read_bytes()
        self.h.runner.before = self.h.on_install
        self.assertEqual(self.h.process()["state"], "succeeded")
        self.assertEqual(self.h.binding_path.read_bytes(), before)

    def test_installer_failure_seals_failed_with_executed_true(self):
        self.h.publish()
        self.h.runner.returncode = 1
        result = self.h.process()
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["reason"], "install-failed")
        self.assertIs(result["executed"], True)
        self.assertEqual(len(self.h.runner.calls), 1)

    def test_installer_success_without_journal_is_never_sealed_as_success(self):
        self.h.publish()
        # The runner returns 0 but the transaction journal never reaches
        # succeeded: a discrepancy, never a succeeded receipt.
        result = self.h.process()
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["reason"], "installation-journal-mismatch")
        self.assertIs(result["executed"], True)

    def test_installer_success_but_pointer_not_switched_is_a_discrepancy(self):
        self.h.publish()

        def journal_only():
            self.h.write_journal("succeeded")

        self.h.runner.before = journal_only
        result = self.h.process()
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["reason"], "installation-current-mismatch")
        self.assertIs(result["executed"], True)

    def test_timeout_is_never_sealed_as_a_false_effect(self):
        self.h.publish()
        self.h.runner.error = subprocess.TimeoutExpired("install", 1)
        result = self.h.process()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["reason"], "receipt-reconciliation-required")
        self.assertIsNone(result["executed"])
        self.assertIsNone(result["receipt"])

    def test_installer_stdout_must_be_the_closed_release_receipt(self):
        self.h.publish()
        self.h.runner.before = self.h.on_install
        self.h.runner.stdout = b'{"schema":"other","state":"succeeded"}'
        result = self.h.process()
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["reason"], "installer-output-invalid")
        self.assertIs(result["executed"], True)

    # -- unit filters ------------------------------------------------------

    def test_stage_only_skips_install_without_claiming(self):
        self.h.publish()
        agent, local, _clock, _calls = self.h.agent(stage_only=True)
        result = agent.process(fixture.delivery(self.h.s3))
        self.assertEqual(result["state"], "skipped")
        self.assertEqual(result["reason"], "operation-type-filtered")
        self.assertEqual(self.h.runner.calls, [])
        self.assertFalse(local.consumed(OP))
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)

    def test_install_only_skips_observe_without_claiming(self):
        fixture.publish(self.h.s3, fixture.operation())
        agent, local, _clock, calls = self.h.agent(install_only=True)
        result = agent.process(fixture.delivery(self.h.s3))
        self.assertEqual(result["state"], "skipped")
        self.assertEqual(result["reason"], "operation-type-filtered")
        self.assertEqual(calls, [])
        self.assertFalse(local.consumed(OP))
        self.assertNotIn(slot.claim_key(HOST, OP), self.h.s3.objects)


class InstallReceiptTests(unittest.TestCase):
    """The install receipt is closed and carries no SSM projection."""

    def setUp(self):
        self.h = InstallHarness(self)

    def _success_receipt(self):
        self.h.publish()
        self.h.runner.before = self.h.on_install
        self.assertEqual(self.h.process()["state"], "succeeded")
        stored = receipt.ReceiptStore(self.h.s3, HOST).read(OP)
        return stored["row"], fixture.delivery(self.h.s3).operation

    def test_success_receipt_validates_and_matches_the_delivery(self):
        row, operation = self._success_receipt()
        self.assertEqual(receipt.validate(row), row)
        binding = dict(
            slot_version_id=row["slot_version_id"],
            slot_sha256=row["slot_sha256"],
            claim_version_id=row["claim_version_id"],
            claim_sha256=row["claim_sha256"])
        self.assertTrue(receipt.matches_delivery(row, operation, **binding))

    def test_receipt_pins_are_cotejados_against_the_operation(self):
        row, operation = self._success_receipt()
        binding = dict(
            slot_version_id=row["slot_version_id"],
            slot_sha256=row["slot_sha256"],
            claim_version_id=row["claim_version_id"],
            claim_sha256=row["claim_sha256"])

        def mutated(mutator):
            clone = json.loads(json.dumps(row))
            mutator(clone)
            clone["observation_sha256"] = envelope.digest(
                envelope.canonical(clone["observation"]))
            return clone

        for label, mutator in (
                ("correlation", lambda r: r["observation"].update(
                    correlation_id="8" * 64)),
                ("sha", lambda r: r["observation"].update(sha="9" * 40)),
                ("release-digest", lambda r: (
                    r["observation"].update(release_digest="9" * 64),
                    r.update(release_digest="9" * 64,
                             release_name=SHA + "-" + "9" * 64))),
                ("operation", lambda r: r["observation"].update(
                    operation_id=OTHER_OP))):
            with self.subTest(pin=label):
                self.assertFalse(receipt.matches_delivery(
                    mutated(mutator), operation, **binding))


if __name__ == "__main__":
    unittest.main()
