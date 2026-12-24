import copy
import datetime as dt
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_ops_ssm as ssm  # noqa: E402
import bakata_ops_preflight as preflight  # noqa: E402
import bakata_ops_targets as targets  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)
SHA = "5" * 40
PREV_SHA = "6" * 40
MANIFEST = "a" * 64
PREV_MANIFEST = "b" * 64
AUX = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"
INTERNAL = "1" * 64
EXTERNAL = "2" * 64
COMMAND = "12345678-1234-1234-1234-123456789abc"
NODE = targets.PRODUCTION.managed_instance
HOSTNAME = targets.PRODUCTION.hostname
IP = targets.PRODUCTION.private_ip


def plan(**changes):
    row = {
        "candidate_sha": SHA, "target": "production",
        "ci": {"run_id": 5, "run_attempt": 1, "source_commit": SHA},
        "preparation_binding": {"schema": "bakata-bco-preparation-binding-v1",
                                "source_commit": SHA, "target": "production",
                                "github_artifact_sha256": EXTERNAL,
                                "github_artifact_id": 9},
        "selected_artifact_pin": {"github_artifact_id": 9,
                                  "github_artifact_sha256": "sha256:" + EXTERNAL},
        "artifact_receipt": {"deployment_authorized": False,
                             "deployment_performed": False,
                             "artifact_sha256": INTERNAL}}
    row.update(changes)
    return row


def observation(*, sha=SHA, **changes):
    row = {
        "schema": preflight.SCHEMA, "state": "observed", "transport": "ssm",
        "sha": sha,
        "host": {"managed_node": NODE, "hostname": HOSTNAME, "private_ipv4": IP,
                 "euid": 0, "account": targets.ACCOUNT, "region": targets.REGION},
        "releases_root": "/srv/bakata/releases",
        "selection": {"match_count": 1,
                      "matching_entries": [sha + "-" + MANIFEST],
                      "obstructions": []},
        "release": {"name": sha + "-" + MANIFEST,
                    "manifest_schema": "bakata-composite-runtime-v1",
                    "manifest_sha256": MANIFEST, "source_commit": sha,
                    "bpr_artifact_sha256": INTERNAL,
                    "auxiliary_manifest_sha256": AUX, "file_count": 934},
        "current": {"is_symlink": True,
                    "target": "/srv/bakata/releases/" + PREV_SHA + "-" + PREV_MANIFEST,
                    "manifest_sha256": PREV_MANIFEST, "source_commit": PREV_SHA,
                    "verified": True, "distinct_from_release": True},
        "journal": {"present": True, "state": "succeeded",
                    "target": "/srv/bakata/releases/" + PREV_SHA + "-" + PREV_MANIFEST,
                    "previous": "/srv/bakata/releases/" + "7" * 40 + "-" + "c" * 64,
                    "sha256": "d" * 64},
        "marker_present": False, "pointer_staging_present": False,
        "journal_staging_present": False, "incoming_present": False,
        "lock": {"present": True, "mode": "0600", "uid": 0, "device": 1,
                 "inode": 2, "shared_lock_acquired": True},
        "migration_policy": {"custody": "pass", "release_digest": MANIFEST,
                             "policy": "backward-compatible", "sha256": "e" * 64},
        "backup": {"candidates": 2, "latest": "backup-20261215T000000Z",
                   "latest_manifest_present": True,
                   "latest_captured": (NOW - dt.timedelta(hours=1)).isoformat()},
        "observe_command": {"document_name": "Bakata-Prod-Staging-Observe",
                            "document_version": "1"},
        "observed_at": (NOW - dt.timedelta(minutes=5)).isoformat(),
    }
    row.update(changes)
    return row


def text(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"))


def admission_preflight(sha, now):
    row = observation(sha=sha, observed_at=now.isoformat())
    return {"evidence": row, "preflight_sha256": hashlib.sha256(text(row).encode()).hexdigest()}


class ObservationParserTests(unittest.TestCase):
    def test_valid_observation_roundtrips(self):
        row = preflight.parse_observation(text(observation()))
        self.assertEqual(row["sha"], SHA)
        self.assertEqual(row["state"], "observed")
        self.assertEqual(preflight.parse_observation(text(row)), row)

    def test_blocked_observation_is_closed(self):
        row = {"schema": preflight.SCHEMA, "state": "blocked",
               "reason": "staging-selection-zero", "sha": SHA,
               "host": {"managed_node": NODE, "hostname": HOSTNAME},
               "observed_at": NOW.isoformat()}
        self.assertEqual(preflight.parse_observation(text(row))["reason"],
                         "staging-selection-zero")
        for changes in ({"reason": "free text from the host"},
                        {"reason": "unknown-code"},
                        {"extra": "field"},
                        {"host": {"managed_node": NODE}}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
                    preflight.parse_observation(text(dict(row, **changes)))

    def test_noncanonical_or_ambiguous_output_blocks(self):
        good = text(observation())
        cases = {
            "two-lines": good + "\n" + good,
            "trailing-noise": good + "\nnoise",
            "spaces": json.dumps(observation()),
            "unsorted": '{"state":"observed","schema":"' + preflight.SCHEMA + '"}',
            "duplicate": good[:-1] + ',"sha":"' + SHA + '"}',
            "oversize": "x" * (preflight.MAX_BYTES + 1),
            "empty": "",
            "not-json": "{not json}",
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
                    preflight.parse_observation(value)

    def test_closed_schema_rejects_extra_missing_and_mistyped_fields(self):
        base = observation()
        mutations = {
            "extra": lambda r: r.update(extra="x"),
            "missing": lambda r: r.pop("journal"),
            "sha": lambda r: r.update(sha="A" * 40),
            "match-count": lambda r: r["selection"].update(match_count=True),
            "entries": lambda r: r["selection"].update(matching_entries=["../x"]),
            "dup-entries": lambda r: r["selection"].update(
                matching_entries=[r["release"]["name"], r["release"]["name"]]),
            "obstruction": lambda r: r["selection"].update(obstructions=["x/../y"]),
            "manifest": lambda r: r["release"].update(manifest_sha256="short"),
            "current": lambda r: r["current"].update(target="/etc/passwd"),
            "journal": lambda r: r["journal"].update(state="bad state!"),
            "lock": lambda r: r["lock"].update(mode=600),
            "policy": lambda r: r["migration_policy"].update(policy="anything"),
            "backup": lambda r: r["backup"].update(candidates=2.5),
            "time": lambda r: r.update(observed_at="2026-12-16T12:00:00Z"),
            "host": lambda r: r["host"].update(managed_node="mi-other"),
            "base-coherence-extra": lambda r: r.update(
                base_coherence={"auxiliary_equal": True, "fonts_equal": True,
                                "vendor_equal": True, "staging_receipt_present": False}),
            "transport": lambda r: r.update(transport="s3"),
            "document-name": lambda r: r["observe_command"].update(
                document_name="AWS-RunShellScript"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                row = copy.deepcopy(base)
                mutate(row)
                expected = "host-identity-mismatch" if name == "host" else "observation-invalid"
                with self.assertRaisesRegex(preflight.Blocked, expected):
                    preflight.parse_observation(text(row))


class CompareTests(unittest.TestCase):
    def check(self, row=None, **changes):
        return preflight.compare(row if row is not None else observation(),
                                 plan=plan(), binding=preflight.validate_offline_binding(),
                                 auxiliary_manifest_sha256=AUX, now=NOW, **changes)

    def test_clean_observation_passes_deterministically(self):
        first = self.check()
        second = self.check()
        self.assertEqual(first["preflight_sha256"], second["preflight_sha256"])
        self.assertEqual(len(first["preflight_sha256"]), 64)
        self.assertIn("evidence", first)
        preflight.validate_result(first, plan=plan())
        with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
            preflight.validate_result(dict(first, preflight_sha256="f" * 64),
                                      plan=plan())

    def test_one_fact_off_never_passes(self):
        cases = {
            "zero": (lambda r: r["selection"].update(match_count=0, matching_entries=[]),
                     "staging-selection-zero"),
            "multiple": (lambda r: r["selection"].update(
                match_count=2, matching_entries=sorted([r["release"]["name"],
                                                        r["release"]["name"] + "x"])),
                         "staging-selection-multiple"),
            "obstructed": (lambda r: r["selection"].update(obstructions=["x-y"]),
                           "staging-selection-obstructed"),
            "identity": (lambda r: r["release"].update(name=SHA + "-" + "f" * 64),
                         "staging-identity-mismatch"),
            "source": (lambda r: r["release"].update(source_commit=PREV_SHA),
                       "staging-source-mismatch"),
            "not-composite": (lambda r: r["release"].update(manifest_schema="legacy"),
                              "staging-not-composite"),
            "external-pin-would-be-wrong": (lambda r: r["release"].update(
                bpr_artifact_sha256=EXTERNAL), "staging-artifact-mismatch"),
            "aux": (lambda r: r["release"].update(auxiliary_manifest_sha256="9" * 64),
                    "staging-identity-mismatch"),
            "current-not-symlink": (lambda r: r["current"].update(is_symlink=False),
                                    "current-not-symlink"),
            "current-unverified": (lambda r: r["current"].update(verified=False),
                                   "current-unverified"),
            "current-same": (lambda r: r["current"].update(distinct_from_release=False),
                             "current-equals-candidate"),
            "current-source": (lambda r: r["current"].update(source_commit=SHA),
                               "current-equals-candidate"),
            "journal-switching": (lambda r: r["journal"].update(state="switching"),
                                  "journal-blocking"),
            "journal-divergence": (lambda r: r["journal"].update(
                target="/srv/bakata/releases/" + "8" * 40 + "-" + "f" * 64),
                "journal-current-divergence"),
            "marker": (lambda r: r.update(marker_present=True),
                       "installation-marker-present"),
            "pointer": (lambda r: r.update(pointer_staging_present=True),
                        "pointer-staging-present"),
            "incoming": (lambda r: r.update(incoming_present=True),
                         "staging-in-progress"),
            "lock-busy": (lambda r: r["lock"].update(shared_lock_acquired=False),
                          "operations-lock-busy"),
            "lock-insecure": (lambda r: r["lock"].update(mode="0644"),
                              "operations-lock-unverified"),
            "policy": (lambda r: r["migration_policy"].update(release_digest="9" * 64),
                       "migration-policy-unverified"),
            "backup-missing": (lambda r: r["backup"].update(candidates=0, latest=None,
                                                             latest_captured=None,
                                                             latest_manifest_present=False),
                               "backup-missing"),
            "backup-unverified": (lambda r: r["backup"].update(
                latest_manifest_present=False, latest_captured=None), "backup-missing"),
            "backup-stale": (lambda r: r["backup"].update(
                latest_captured=(NOW - dt.timedelta(days=8)).isoformat()), "backup-stale"),
            "observed-future": (lambda r: r.update(
                observed_at=(NOW + dt.timedelta(minutes=5)).isoformat()),
                "observation-invalid"),
            "observed-stale": (lambda r: r.update(
                observed_at=(NOW - dt.timedelta(minutes=11)).isoformat()),
                "observation-invalid"),
            "document": (lambda r: r["observe_command"].update(document_name="AWS-RunShellScript"),
                         "observation-invalid"),
        }
        for name, (mutate, reason) in cases.items():
            with self.subTest(name=name):
                row = observation()
                mutate(row)
                with self.assertRaisesRegex(preflight.Blocked, reason):
                    self.check(row)

    def test_rollback_blocks_until_the_running_release_is_verified(self):
        # Neither pointer position proves which release the containers serve.
        failed = "/srv/bakata/releases/" + "8" * 40 + "-" + "f" * 64
        current = observation()["current"]["target"]
        for name, change in {
            "restored-pointer": dict(target=failed, previous=current),
            "failed-release-still-current": dict(target=current, previous=failed),
            "current-is-neither": dict(target=failed, previous=failed),
        }.items():
            with self.subTest(name):
                row = observation()
                row["journal"].update(state="rolled-back", **change)
                with self.assertRaisesRegex(preflight.Blocked, "^journal-rollback-unverified$"):
                    self.check(row)

    def test_blocked_host_evidence_propagates_fixed_reason(self):
        row = {"schema": preflight.SCHEMA, "state": "blocked",
               "reason": "staging-selection-multiple", "sha": SHA,
               "host": {"managed_node": NODE, "hostname": HOSTNAME},
               "observed_at": NOW.isoformat()}
        with self.assertRaisesRegex(preflight.Blocked, "staging-selection-multiple"):
            self.check(row)


class FakeSSM:
    """Minimal SSM fake: one sent command and a scripted invocation."""

    def __init__(self, *, status="Success", code=0, stdout="", instance=NODE,
                 document="Bakata-Prod-Staging-Observe", version="1"):
        self.sent = []
        self.status, self.code, self.stdout = status, code, stdout
        self.instance, self.document, self.version = instance, document, version

    def send_command(self, **kw):
        self.sent.append(kw)
        return {"Command": {"CommandId": COMMAND}}

    def get_command_invocation(self, CommandId, InstanceId):
        return {"Command": {"CommandId": CommandId, "InstanceId": InstanceId,
                            "DocumentName": self.document,
                            "DocumentVersion": self.version,
                            "PluginName": "observeStaging",
                            "Status": self.status, "ResponseCode": self.code,
                            "StandardOutputContent": self.stdout,
                            "StandardErrorContent": ""}}


class ObserveTransportTests(unittest.TestCase):
    def clock(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds
        return Clock()

    def run_observe(self, fake):
        clock = self.clock()
        binding = preflight.validate_offline_binding()
        return preflight.observe(
            fake, sha=SHA, document_version=binding["document_version"],
            document_hash=binding["document_sha256"], timeout_seconds=60,
            follow_timeout_seconds=120, interval_seconds=5,
            sleeper=clock.sleep, monotonic=clock.monotonic)

    def test_fixed_document_and_exact_payload(self):
        fake = FakeSSM(stdout=text(observation()))
        row = self.run_observe(fake)
        self.assertEqual(row["state"], "observed")
        self.assertEqual(len(fake.sent), 1)
        sent = fake.sent[0]
        binding = preflight.validate_offline_binding()
        self.assertEqual(sent["DocumentName"], "Bakata-Prod-Staging-Observe")
        self.assertNotEqual(sent["DocumentName"], "AWS-RunShellScript")
        self.assertEqual(sent["DocumentVersion"], binding["document_version"])
        self.assertEqual(sent["DocumentHash"], binding["document_sha256"])
        self.assertEqual(sent["DocumentHashType"], "Sha256")
        self.assertEqual(sent["Parameters"], {"Sha": [SHA]})
        self.assertEqual(sent["InstanceIds"], [NODE])
        self.assertEqual(sent["MaxConcurrency"], "1")
        self.assertEqual(sent["MaxErrors"], "0")
        self.assertNotIn("commands", sent)

    def test_failed_command_with_blocked_output_never_passes(self):
        blocked = {"schema": preflight.SCHEMA, "state": "blocked",
                   "reason": "staging-selection-zero", "sha": SHA,
                   "host": {"managed_node": NODE, "hostname": HOSTNAME},
                   "observed_at": NOW.isoformat()}
        fake = FakeSSM(status="Failed", code=2, stdout=text(blocked))
        with self.assertRaisesRegex(preflight.Blocked, "staging-selection-zero"):
            self.run_observe(fake)
        self.assertEqual(len(fake.sent), 1)

    def test_wrong_invocation_document_never_passes(self):
        fake = FakeSSM(document="AWS-RunShellScript", stdout=text(observation()))
        with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
            self.run_observe(fake)
        self.assertEqual(len(fake.sent), 1)

    def test_timeout_and_garbled_output_block_without_resend(self):
        fake = FakeSSM(status="InProgress", code=None)
        with self.assertRaisesRegex(preflight.Blocked, "observation-unavailable"):
            self.run_observe(fake)
        self.assertEqual(len(fake.sent), 1)
        fake = FakeSSM(stdout="observed but truncated")
        with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
            self.run_observe(fake)
        self.assertEqual(len(fake.sent), 1)


class DocumentBindingTests(unittest.TestCase):
    def test_offline_binding_pins_document_and_host(self):
        binding = preflight.validate_offline_binding(plan=plan())
        self.assertEqual(binding["document"], "Bakata-Prod-Staging-Observe")
        self.assertFalse(binding["activation"])
        self.assertFalse(binding["execution_authority"])
        self.assertEqual(binding["managed_node"], NODE)
        self.assertEqual(binding["hostname"], HOSTNAME)

    def test_document_change_breaks_the_binding(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "infra/ops-control").mkdir(parents=True)
            (root / "infra/ssm").mkdir(parents=True)
            source = ROOT / "infra/ssm/Bakata-Prod-Staging-Observe.json"
            document = json.loads(source.read_text())
            document["mainSteps"][0]["inputs"]["runCommand"].append("curl example")
            (root / "infra/ssm/Bakata-Prod-Staging-Observe.json").write_text(
                json.dumps(document))
            (root / "infra/ops-control/prod-staging-observe-binding.json").write_text(
                (ROOT / "infra/ops-control/prod-staging-observe-binding.json").read_text())
            with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
                preflight.validate_offline_binding(root)

    def test_empty_run_command_blocks_instead_of_raising_index_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "infra/ops-control").mkdir(parents=True)
            (root / "infra/ssm").mkdir(parents=True)
            document = json.loads(
                (ROOT / "infra/ssm/Bakata-Prod-Staging-Observe.json").read_text())
            document["mainSteps"][0]["inputs"]["runCommand"] = []
            (root / "infra/ssm/Bakata-Prod-Staging-Observe.json").write_text(
                json.dumps(document))
            (root / "infra/ops-control/prod-staging-observe-binding.json").write_text(
                (ROOT / "infra/ops-control/prod-staging-observe-binding.json").read_text())
            with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
                preflight.validate_offline_binding(root)

    def test_plan_pin_links_must_be_consistent(self):
        for changed in (
                plan(artifact_receipt={"deployment_authorized": False,
                                       "deployment_performed": False}),
                plan(selected_artifact_pin={"github_artifact_id": 9,
                                            "github_artifact_sha256": "sha256:" + "f" * 64}),
                plan(preparation_binding={"source_commit": SHA, "target": "production",
                                          "github_artifact_sha256": EXTERNAL,
                                          "github_artifact_id": 8})):
            with self.subTest(changed=changed["artifact_receipt"]):
                with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
                    preflight.compare(observation(), plan=changed,
                                      binding=preflight.validate_offline_binding(),
                                      auxiliary_manifest_sha256=AUX, now=NOW)


class HostObserverContractTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "infra/ops-control"))
        import prod_staging_observe as observer
        self.observer = observer

    def test_selection_classification_is_strict(self):
        sha = "a" * 40
        selection = self.observer.classify_entries(
            [(sha + "-" + "1" * 64, "dir"), (sha + "-" + "2" * 64, "dir"),
             (sha + "-bad", "symlink"), ("other-" + "3" * 64, "dir")], sha)
        self.assertEqual(selection["matching_entries"],
                         [sha + "-" + "1" * 64, sha + "-" + "2" * 64])
        self.assertEqual(selection["obstructions"], [sha + "-bad"])
        self.assertEqual(self.observer.selection_reason(selection),
                         "staging-selection-obstructed")
        self.assertEqual(self.observer.selection_reason(
            self.observer.classify_entries([], sha)), "staging-selection-zero")
        self.assertEqual(self.observer.selection_reason(
            self.observer.classify_entries([(sha + "-" + "1" * 64, "dir")], sha)), None)
        with self.assertRaises(ValueError):
            self.observer.classify_entries([("bad name", "dir")], sha)
        with self.assertRaises(ValueError):
            self.observer.classify_entries([], "A" * 40)

    def test_canonical_output_is_one_line(self):
        row = {"schema": "x", "state": "blocked", "reason": "r"}
        self.assertEqual(self.observer.canonical(row),
                         '{"reason":"r","schema":"x","state":"blocked"}')

    def test_observed_schema_is_closed(self):
        with self.assertRaises(ValueError):
            self.observer.observed({"schema": self.observer.SCHEMA,
                                    "state": "observed"})

    def _host_files(self, root):
        hostname = root / "hostname"
        hostname.write_text("ip-172-26-7-217\n", encoding="utf-8")
        return hostname

    def test_backup_uses_the_real_layout_without_manifest_json(self):
        import hashlib
        observer = self.observer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "backup-20261215T000000Z"
            folder.mkdir()
            for name, content in (("database.sql.gz", b"dump"),
                                  ("wordpress.tar.gz", b"archive")):
                (folder / name).write_bytes(content)
            (folder / "receipt.json").write_text("{}")
            (folder / "SHA256SUMS").write_text("".join(
                hashlib.sha256((folder / name).read_bytes()).hexdigest() + "  " + name + "\n"
                for name in ("database.sql.gz", "wordpress.tar.gz")), encoding="ascii")
            with patch.object(observer, "BACKUP_ROOT", root):
                row = observer._backup()
            self.assertEqual(row["latest"], folder.name)
            self.assertTrue(row["latest_manifest_present"])
            self.assertEqual(row["latest_captured"], "2026-12-15T00:00:00+00:00")
            (folder / "database.sql.gz").write_bytes(b"tampered")
            with patch.object(observer, "BACKUP_ROOT", root):
                row = observer._backup()
            self.assertFalse(row["latest_manifest_present"])
            self.assertEqual(row["latest_captured"], "2026-12-15T00:00:00+00:00")

    def test_lock_is_held_before_reads_and_closed_after_print(self):
        observer = self.observer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hostname = self._host_files(root)
            read_fd, write_fd = os.pipe()
            lock = {"present": True, "mode": "0600", "uid": 0, "device": 0,
                    "inode": 0, "shared_lock_acquired": True}
            events = []

            def fake_print(*args, **kwargs):
                os.fstat(read_fd)  # still open while the row is printed
                events.append("print")
                return None
            try:
                with patch.object(observer, "HOSTNAME", hostname), \
                        patch.object(observer, "RELEASES", root / "missing"), \
                        patch.object(observer, "_managed_node",
                                     return_value=targets.PRODUCTION.managed_instance), \
                        patch.object(observer, "_primary_ipv4",
                                     return_value=targets.PRODUCTION.private_ip), \
                        patch.object(observer, "_lock", return_value=(lock, read_fd)), \
                        patch.object(observer.os, "geteuid", return_value=0,
                                     create=True), \
                        patch("builtins.print", side_effect=fake_print):
                    self.assertEqual(observer.observe(SHA), 2)
                self.assertEqual(events, ["print"])
                with self.assertRaises(OSError):
                    os.fstat(read_fd)
            finally:
                os.close(write_fd)

    def test_busy_lock_blocks_before_any_read(self):
        observer = self.observer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hostname = self._host_files(root)
            busy = {"present": True, "mode": "0600", "uid": 0, "device": 0,
                    "inode": 0, "shared_lock_acquired": False}
            with patch.object(observer, "HOSTNAME", hostname), \
                    patch.object(observer, "_managed_node",
                                 return_value=targets.PRODUCTION.managed_instance), \
                    patch.object(observer, "_primary_ipv4",
                                 return_value=targets.PRODUCTION.private_ip), \
                    patch.object(observer, "_lock", return_value=(busy, None)), \
                    patch.object(observer, "RELEASES", Mock(
                        lstat=Mock(side_effect=AssertionError("read before lock")))), \
                    patch.object(observer.os, "geteuid", return_value=0, create=True), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(observer.observe(SHA), 2)

    def test_default_route_parser_never_guesses(self):
        header = ("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\t"
                  "Mask\tMTU\tWindow\tIRTT\n")
        rows = ("eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
                "eth1\t00000000\t0101A8C0\t0003\t0\t0\t10\t00000000\t0\t0\t0\n"
                "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
        self.assertEqual(self.observer._default_interface(header + rows), "eth1")
        with self.assertRaises(ValueError):
            self.observer._default_interface(header)

    def test_managed_node_comes_from_the_agent_registration(self):
        observer = self.observer
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registration"
            path.write_text(json.dumps({"ManagedInstanceID": "mi-" + "a" * 17}))
            self.assertEqual(observer._managed_node(path), "mi-" + "a" * 17)
            # A different real identity is returned as-is: no expected fallback.
            path.write_text(json.dumps({"ManagedInstanceID": "mi-" + "b" * 17}))
            self.assertEqual(observer._managed_node(path), "mi-" + "b" * 17)
            path.write_text(json.dumps({"ManagedInstanceID": "mi-expected"}))
            with self.assertRaises(ValueError):
                observer._managed_node(path)
            with self.assertRaises(OSError):
                observer._managed_node(Path(tmp) / "missing")

    def test_policy_custody_matches_the_release_executor(self):
        observer = self.observer
        digest = "a" * 64
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "migration-policy.json"
            path.write_text(json.dumps({"schema": observer.POLICY_SCHEMA,
                                        "release_digest": digest,
                                        "policy": "backward-compatible",
                                        "evidence": "reviewed"}))
            if os.name == "posix":
                path.chmod(0o600)
            with patch.object(observer, "POLICY", path):
                self.assertEqual(observer._policy(digest)["custody"], "pass")
            with patch.object(observer, "POLICY", path):
                self.assertEqual(observer._policy("b" * 64)["custody"], "fail")
            path.write_text(json.dumps({"schema": "other",
                                        "release_digest": digest,
                                        "policy": "backward-compatible",
                                        "evidence": "reviewed"}))
            with patch.object(observer, "POLICY", path):
                self.assertEqual(observer._policy(digest)["custody"], "fail")

    @unittest.skipIf(sys.platform.startswith("win"), "POSIX host observer")
    def test_posix_entrypoint_refuses_non_root(self):
        # Never executed on Windows; the real observation needs root on the host.
        self.assertEqual(self.observer.main([SHA]), 2)


class SharedContractTests(unittest.TestCase):
    def test_latch_and_parser_share_the_byte_limit(self):
        import hashlib
        import release_dispatch_latch as latch
        self.assertEqual(latch.PREFLIGHT_MAX_BYTES, preflight.MAX_BYTES)
        row = observation()
        row["selection"].update(
            match_count=64,
            matching_entries=sorted(SHA + "-" + "%03d" % index + "x" * 150
                                    for index in range(64)))
        raw = preflight._canonical(row)
        self.assertGreater(len(raw), preflight.MAX_BYTES)
        with self.assertRaisesRegex(preflight.Blocked, "observation-invalid"):
            preflight.parse_observation(raw.decode())
        checked = {"schema": latch.PREFLIGHT_SCHEMA, "observation": row,
                   "preflight_sha256": hashlib.sha256(raw).hexdigest()}
        with self.assertRaisesRegex(latch.Blocked, "preflight-invalid"):
            latch._validate_preflight(checked)

    def test_workflows_execute_this_suite(self):
        for name in ("ops-deploy.yml", "ops-control-validation.yml"):
            with self.subTest(workflow=name):
                text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
                self.assertIn("scripts/test_bakata_ops_preflight.py", text)


if __name__ == "__main__":
    unittest.main()
