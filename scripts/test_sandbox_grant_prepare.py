"""Offline contract tests for the sandbox grant payload CLI."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid


CLI = Path(__file__).with_name("sandbox_grant_prepare.py")
FINGERPRINTS = {
    "owner": "e431a1ee26ae07cba3cd9c29e91ac525a27b880cb48d0d98919ed928b78db4d4",
    "verifier": "9f17e610a7be1fbe3ffb785c880572eec739a07588f8b28e0a5ef48e96e98e49",
}
SCHEMA = "bakata-control-sandbox-first-install-v1"
STAMP = "2026-12-20T00:00:00+00:00"
OFFLINE_GUARD = """
import runpy
import sys
sys.dont_write_bytecode = True
def deny(event, args):
    if (event.startswith(("socket.", "os.exec", "os.spawn")) or
        event in {"subprocess.Popen", "os.system"} or
        (event == "import" and args[0].split(".")[0] in {
            "boto3", "botocore", "cryptography", "owner_sign_approval",
            "owner_sign_host_approval", "offline_key_ceremony"})):
        raise AssertionError("unexpected offline capability: " + event)
sys.addaudithook(deny)
sys.argv = sys.argv[1:]
sys.path.insert(0, sys.argv[0].rsplit("/", 1)[0])
runpy.run_path(sys.argv[0], run_name="__main__")
"""
CAPABILITY_GUARD = r"""
import builtins
import json
import os
import runpy
import socket
import subprocess
import sys
sys.dont_write_bytecode = True
LOG = os.environ["BAKATA_TEST_CAPABILITY_LOG"]
USED = []
def deny(name):
    def trapped(*args, **kwargs):
        USED.append(name)
        raise AssertionError("unexpected offline capability: " + name)
    return trapped
for module, name in (
        (subprocess, "Popen"), (subprocess, "run"), (subprocess, "call"),
        (subprocess, "check_call"), (subprocess, "check_output"),
        (os, "system"), (os, "popen"), (os, "execv"), (os, "execve"),
        (os, "spawnv"), (os, "spawnve"),
        (socket, "socket"), (socket, "socketpair"), (socket, "create_connection"),
        (socket, "getaddrinfo")):
    setattr(module, name, deny(module.__name__ + "." + name))
# pathlib imports urllib.parse on Python 3.10, so that root stays importable;
# network use is still trapped at socket.socket/create_connection/getaddrinfo.
DENIED_IMPORTS = frozenset((
    "boto3", "botocore", "cryptography", "http", "offline_key_ceremony",
    "owner_sign_approval", "owner_sign_host_approval", "paramiko", "requests",
    "ssl"))
real_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name.split(".")[0] in DENIED_IMPORTS:
        USED.append("import " + name)
        raise AssertionError("unexpected offline capability: import " + name)
    return real_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
sys.argv = sys.argv[1:]
sys.path.insert(0, sys.argv[0].rsplit("/", 1)[0])
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit as finished:
    if finished.code not in (0, None):
        raise
finally:
    builtins.__import__ = real_import
    with open(LOG, "w", encoding="utf-8") as log_stream:
        json.dump(USED, log_stream)
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def reversed_keys(value):
    """The same JSON value with every object's keys in reverse order."""
    if isinstance(value, dict):
        return {key: reversed_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [reversed_keys(item) for item in value]
    return value


class PrepareTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=CLI.resolve().parents[2])
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.target = {
            "schema": "bakata-host-agent-sandbox-target-v1",
            "account": "123456789012", "bucket": "bakata-sbx-fixture",
            "host_id": "bakata-sbx-fixture", "role_suffix": "SbxFixture",
            "slot_writer_role_name": "bakata-sbx-fixture-slot",
            "approval_publisher_role_name": "bakata-sbx-fixture-approval",
        }
        params = {
            "sha": "a" * 40, "ci_run_id": 1, "ci_run_attempt": 1,
            "bpr_run_id": 2, "bpr_run_attempt": 1, "bpr_artifact_id": 3,
            "bpr_artifact_digest": "b" * 64, "composite_digest": "c" * 64,
            "manifest_digest": "d" * 64, "migration_policy_digest": "e" * 64,
            "executor_package_digest": "f" * 64, "correlation_id": "0" * 64,
            "operation_id": "1" * 64, "composite_version": "artifact-v1",
            "composite_bytes": 10,
        }
        self.operation = {
            "schema": "bakata-host-agent-operation-v1", "host_id": self.target["host_id"],
            "type": "release.install", "host_epoch": 1, "sequence": 2,
            "operation_id": params["operation_id"], "nonce": "2" * 64,
            "parameters": params, "parameters_sha256": hashlib.sha256(canonical(params)).hexdigest(),
            "not_before": STAMP, "claim_before": "2026-12-20T00:05:00+00:00",
            "approval": None,
        }
        self.latch = {
            "etag": '"' + "a" * 32 + '"', "version_id": "latch-v1",
            "row": {"schema": "bakata-control-prod-dispatch-latch-v1", "target": "production",
                    "correlation_id": params["correlation_id"], "request_sha256": "3" * 64,
                    "generation": 1, "nonce": "4" * 64, "run_id": 3, "run_attempt": 1,
                    "phase": "reserved", "command_id": None, "updated_at": STAMP,
                    "execution_authorized": False},
        }
        self.output = self.root / "unsigned payload.json"
        self.args = [
            "--target", str(self.root / "target.json"),
            "--operation", str(self.root / "operation.json"),
            "--latch", str(self.root / "latch.json"),
            "--intake-version-id", "intake-v1",
            "--output", str(self.output),
        ]

    def invoke(self, *, args=None, offline=False, raw=None, capability_log=None):
        for name in ("target", "operation", "latch"):
            document = canonical(getattr(self, name)) if raw is None else raw[name]
            (self.root / (name + ".json")).write_bytes(document)
        guard = None
        if offline:
            guard = OFFLINE_GUARD
        if capability_log is not None:
            guard = CAPABILITY_GUARD
        prefix = ["-c", guard] if guard is not None else []
        env = dict(os.environ, BAKATA_HOST_AGENT_SANDBOX_TARGET="ignored-ambient-setting")
        if capability_log is not None:
            env["BAKATA_TEST_CAPABILITY_LOG"] = str(capability_log)
        return subprocess.run(
            [sys.executable, *prefix, CLI.as_posix(), "payload",
             *(self.args if args is None else args)],
            cwd=self.root, env=env, capture_output=True, text=True, check=False,
        )

    def files(self, *, output=False):
        expected = {"target.json", "operation.json", "latch.json"}
        if output:
            expected.add(self.output.name)
        self.assertEqual({p.name for p in self.root.iterdir()}, expected)
        for name in ("target", "operation", "latch"):
            self.assertEqual((self.root / (name + ".json")).read_bytes(),
                             canonical(getattr(self, name)))

    def refused(self, reason, *, args=None, existing=None, offline=False):
        result = self.invoke(args=args, offline=offline)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, "", f"refused: {reason}\n"))
        self.files(output=existing is not None)
        if existing is not None:
            self.assertEqual(self.output.read_bytes(), existing)

    def instructions(self):
        lines = []
        for role, fingerprint in FINGERPRINTS.items():
            signer = str(uuid.uuid5(uuid.NAMESPACE_OID, SCHEMA + ":" + fingerprint))
            lines.append(json.dumps([
                "owner_sign_approval.py", "--payload", str(self.output), "--role", role,
                "--purpose", "sandbox-first-install-" + role, "--signer-id", signer,
            ]))
        return "\n".join(lines) + "\n"

    def test_canonical_payload_and_exact_signing_instructions(self):
        result = self.invoke()
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, self.instructions(), ""))
        expected = {
            **{k: self.operation[k] for k in (
                "host_epoch", "operation_id", "nonce", "sequence", "parameters_sha256",
                "not_before", "claim_before")},
            **{k: self.target[k] for k in ("account", "bucket", "host_id")},
            **{k: self.latch["row"][k] for k in (
                "correlation_id", "generation", "run_id", "run_attempt", "request_sha256")},
            "schema": SCHEMA, "latch_nonce": self.latch["row"]["nonce"],
            "intake_version_id": "intake-v1", "deviation": "D-1-one-human-two-pinned-capabilities",
            **{role + "_fingerprint": value for role, value in FINGERPRINTS.items()},
        }
        self.assertEqual(self.output.read_bytes(), canonical(expected))
        self.files(output=True)

    def test_deterministic_and_no_signing_or_network(self):
        # The guard raises on signing/custody/SDK imports, socket use or command launch.
        first = self.invoke(offline=True)
        self.assertEqual((first.returncode, first.stdout, first.stderr),
                         (0, self.instructions(), ""))
        first_path = self.output
        self.output = self.root / "second payload.json"
        second = self.invoke(args=[*self.args[:-1], str(self.output)], offline=True)
        self.assertEqual((second.returncode, second.stdout, second.stderr),
                         (0, self.instructions(), ""))
        self.assertEqual(first_path.read_bytes(), self.output.read_bytes())
        self.assertEqual({p.name for p in self.root.iterdir()},
                         {"target.json", "operation.json", "latch.json",
                          first_path.name, self.output.name})

    def test_existing_output_is_untouched(self):
        self.output.write_bytes(b"preserve me")
        self.refused("output-already-exists", existing=b"preserve me", offline=True)

    def test_non_sandbox_target_is_refused(self):
        self.target["schema"] = "not-a-sandbox-target"
        self.refused("sandbox-target-required")

    def test_missing_and_extra_cli_inputs_are_refused(self):
        for i in range(0, len(self.args), 2):
            with self.subTest(flag=self.args[i]):
                self.refused(f"the following arguments are required: {self.args[i]}",
                             args=self.args[:i] + self.args[i + 2:])
        self.refused("unrecognized arguments: --owner-fingerprint " + "0" * 64,
                     args=[*self.args, "--owner-fingerprint", "0" * 64])
        self.refused("duplicate-input: --target", args=[*self.args, *self.args[:2]])

    def test_missing_and_extra_document_fields_are_refused(self):
        operation = self.operation
        self.operation = {k: v for k, v in operation.items() if k != "nonce"}
        self.refused("invalid-operation")
        self.operation = dict(operation, extra=True)
        self.refused("invalid-operation")
        self.operation = operation
        row = self.latch["row"]
        self.latch["row"] = {k: v for k, v in row.items() if k != "run_id"}
        self.refused("latch-invalid")
        self.latch["row"] = dict(row, extra=True)
        self.refused("latch-invalid")
        self.latch["row"] = row
        self.latch.pop("etag")
        self.refused("install-latch-required")
        self.latch.update(etag='"' + "a" * 32 + '"', extra=True)
        self.refused("install-latch-required")

    def test_local_binding_mismatches_are_refused(self):
        self.latch["row"]["correlation_id"] = "9" * 64
        self.refused("install-latch-correlation-mismatch")
        self.latch["row"]["correlation_id"] = self.operation["parameters"]["correlation_id"]
        self.latch["row"]["generation"] = 2
        self.refused("sandbox-grant-binding-mismatch")
        self.latch["row"]["generation"] = 1
        self.operation["host_id"] = "other-sandbox"
        self.refused("invalid-host-id")
        self.operation["host_id"] = self.target["host_id"]
        self.operation["parameters_sha256"] = "0" * 64
        self.refused("parameters-hash-mismatch", offline=True)

    def test_invalid_etag_and_version_ids_are_refused(self):
        self.refused("invalid-version-id", args=[*self.args[:7], "null", *self.args[8:]])
        self.latch["version_id"] = "null"
        self.refused("invalid-version-id")
        self.latch["version_id"] = "latch-v1"
        self.latch["etag"] = "bad"
        self.refused("install-latch-not-admissible")


class PrepareEdgeTests(unittest.TestCase):
    """Complementary refusals and byte determinism through the same CLI.

    The fixtures and helpers of :class:`PrepareTests` are reused here.
    """

    setUp = PrepareTests.setUp
    invoke = PrepareTests.invoke
    files = PrepareTests.files
    refused = PrepareTests.refused
    instructions = PrepareTests.instructions

    def test_target_document_outside_the_sandbox_selection_is_refused(self):
        original = self.target
        documents = (
            ("extra field", dict(original, region="us-east-1")),
            ("missing required field", {k: v for k, v in original.items() if k != "bucket"}),
            ("missing control role", {k: v for k, v in original.items()
                                      if k != "slot_writer_role_name"}),
            ("not an object", [original]),
        )
        for label, document in documents:
            with self.subTest(label):
                self.target = document
                self.refused("sandbox-target-required")

    def test_latch_snapshot_without_its_identity_is_refused(self):
        original = self.latch
        snapshots = (
            ("missing version id", {k: v for k, v in original.items() if k != "version_id"}),
            ("missing row", {k: v for k, v in original.items() if k != "row"}),
        )
        for label, snapshot in snapshots:
            with self.subTest(label):
                self.latch = snapshot
                self.refused("install-latch-required")

    def test_noncanonical_latch_row_is_refused(self):
        original = copy.deepcopy(self.latch)
        changes = (
            ("noncanonical updated_at", {"updated_at": "2026-12-20T00:00:00Z"}),
            ("reserved row carrying a command id",
             {"command_id": "12345678-1234-1234-1234-123456789abc"}),
            ("row that authorizes execution", {"execution_authorized": True}),
            ("boolean generation", {"generation": True}),
        )
        for label, change in changes:
            with self.subTest(label):
                self.latch = copy.deepcopy(original)
                self.latch["row"].update(change)
                self.refused("latch-invalid")

    def test_operation_that_does_not_match_the_install_latch_is_refused(self):
        # release.stage and release.install share one closed parameter bag, so the
        # operation validator admits a stage envelope; only the install reservation
        # binding refuses it against this latch.
        self.operation["type"] = "release.stage"
        self.refused("sandbox-grant-binding-mismatch")
        self.operation["type"] = "release.install"
        # This CLI projects the reserved install latch only, never the
        # send-intent resume form, so a latch that moved on is refused.
        self.latch["row"]["phase"] = "send-intent"
        self.refused("sandbox-grant-binding-mismatch")

    def test_existing_output_survives_a_refusal_before_the_write(self):
        self.output.write_bytes(b"preserve me")
        self.latch["row"]["generation"] = 2
        self.refused("sandbox-grant-binding-mismatch", existing=b"preserve me", offline=True)

    def test_output_that_cannot_be_created_leaves_no_partial_file(self):
        absent = self.root / "absent"
        self.output = absent / "unsigned payload.json"
        result = self.invoke(args=[*self.args[:-1], str(self.output)])
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        # The OS error text is platform specific; the refusal prefix and the
        # refused destination are not.
        self.assertTrue(result.stderr.startswith("refused: "), result.stderr)
        self.assertTrue(result.stderr.rstrip().endswith(self.output.name + "'"),
                        result.stderr)
        self.assertFalse(absent.exists())
        self.files()

    def test_canonical_output_ignores_input_key_order(self):
        first = self.invoke()
        self.assertEqual((first.returncode, first.stdout, first.stderr),
                         (0, self.instructions(), ""))
        expected = self.output.read_bytes()
        reordered = {
            name: json.dumps(reversed_keys(getattr(self, name)), indent=2).encode()
            for name in ("target", "operation", "latch")
        }
        self.assertNotEqual(reordered["operation"], canonical(self.operation))
        self.output = self.root / "reordered payload.json"
        self.args = [*self.args[:-1], str(self.output)]
        second = self.invoke(args=self.args, raw=reordered)
        self.assertEqual((second.returncode, second.stdout, second.stderr),
                         (0, self.instructions(), ""))
        self.assertEqual(self.output.read_bytes(), expected)
        self.assertEqual(expected, canonical(json.loads(expected)))
        for name, raw in reordered.items():
            self.assertEqual((self.root / (name + ".json")).read_bytes(), raw)
        self.assertEqual({p.name for p in self.root.iterdir()},
                         {"target.json", "operation.json", "latch.json",
                          "unsigned payload.json", self.output.name})

    def test_signing_network_and_process_capabilities_are_never_used(self):
        # Every signing, SDK, socket and process entry point is patched to raise
        # and record its use, so an empty call log proves none was reached.
        scratch = tempfile.TemporaryDirectory(dir=CLI.resolve().parents[2])
        self.addCleanup(scratch.cleanup)
        log = Path(scratch.name) / "capability-log.json"
        result = self.invoke(capability_log=log)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, self.instructions(), ""))
        self.assertEqual(json.loads(log.read_bytes()), [])
        self.files(output=True)


if __name__ == "__main__":
    unittest.main()
