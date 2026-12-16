from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import stat
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from intelligence import boot_identity_observations as observations
from intelligence import catalog_census_runtime as runtime

NOW = 1796830000


@contextmanager
def owned():
    """Present root ownership for journal metadata in temporary fixtures."""
    original = Path.lstat
    def metadata(path):
        info = original(path)
        mode = info.st_mode & 0o777
        if stat.S_ISDIR(info.st_mode):
            mode &= ~0o022
        return SimpleNamespace(st_mode=(info.st_mode & 0o170000) | mode,
            st_uid=0, st_gid=0, st_nlink=1, st_size=info.st_size,
            st_dev=info.st_dev, st_ino=info.st_ino, st_mtime_ns=info.st_mtime_ns)
    with patch.object(Path, "lstat", metadata):
        yield


def daemon_old():
    return {"MainPID": "111", "InvocationID": "1"*32, "ActiveState": "active"}


def daemon_new():
    return {"MainPID": "222", "InvocationID": "2"*32, "ActiveState": "active"}


def commerce(release, wp_id, db_id, started):
    return {"mode": "composite", "release": release,
            "wp": {"id": wp_id, "name": "/bakata-wp", "started_at": started},
            "db": {"id": db_id, "name": "/bakata-db", "started_at": started}}


def commerce_old():
    return commerce("release-a", "a"*64, "b"*64, "2026-12-09T00:00:00.000000000Z")


def commerce_new():
    return commerce("release-b", "c"*64, "d"*64, "2026-12-10T00:00:00.000000000Z")


def commerce_rolled_back():
    return commerce("release-c", "e"*64, "f"*64, "2026-12-11T00:00:00.000000000Z")


def receipt():
    return {"schema": "bakata-boot-install-accepted-v1",
            "state": "PRODUCTION_PERMANENT_GUARDS_INSTALL_PASS",
            "commit": "a"*40, "package_sha256": "b"*64,
            "release": "/opt/bakata/research-boot/releases/"+"a"*40,
            "units": {}, "dropin": "c"*64, "links": {},
            "docker": daemon_old(), "commerce": commerce_old()}


class BootIdentityObservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.receipt_path = self.root/"accepted.json"
        self.receipt_path.write_bytes(
            json.dumps(receipt(), sort_keys=True).encode())
        self.receipt_sha = hashlib.sha256(self.receipt_path.read_bytes()).hexdigest()
        self.journal = self.root/"identity-observations.jsonl"

    def record_swap(self):
        observations.record(receipt(), kind="daemon", observed=daemon_new(),
                            observed_at=NOW, approval_ref="boot-swap-2026-12-10",
                            full_ci=111, journal_path=self.journal, now=NOW)
        observations.record(receipt(), kind="commerce", observed=commerce_new(),
                            observed_at=NOW, approval_ref="boot-swap-2026-12-10",
                            full_ci=111, journal_path=self.journal, now=NOW)

    def test_swap_readmitted_through_chain_receipt_bytes_unchanged(self):
        with owned():
            self.record_swap()
            docker, commerce_value = observations.resolve(
                receipt(), journal_path=self.journal, now=NOW)
            self.assertEqual(docker, daemon_new())
            self.assertEqual(commerce_value, commerce_new())
            entries = observations.read_entries(
                self.journal, receipt_sha256=observations.receipt_digest(receipt()),
                now=NOW)
            self.assertEqual([entry["seq"] for entry in entries], [1, 2])
            self.assertEqual(entries[0]["prev_sha256"],
                             observations.receipt_digest(receipt()))
            self.assertEqual(entries[1]["prev_sha256"], entries[0]["entry_sha256"])
        self.assertEqual(hashlib.sha256(self.receipt_path.read_bytes()).hexdigest(),
                         self.receipt_sha)

    def test_unaccredited_drift_resolves_to_receipt_identity(self):
        with owned():
            docker, commerce_value = observations.resolve(
                receipt(), journal_path=self.journal, now=NOW)
            self.assertEqual(docker, daemon_old())
            self.assertEqual(commerce_value, commerce_old())

    def test_tampered_entry_and_broken_chain_block(self):
        with owned():
            self.record_swap()
            lines = self.journal.read_bytes().splitlines()
            tampered = json.loads(lines[0])
            tampered["approval_ref"] = "forged-approval"
            self.journal.write_bytes(
                observations.production_host.canonical(tampered) + b"\n" + lines[1] + b"\n")
            with self.assertRaisesRegex(ValueError, "chain broken"):
                observations.resolve(receipt(), journal_path=self.journal, now=NOW)
            self.journal.write_bytes(lines[1] + b"\n")  # seq gap
            with self.assertRaisesRegex(ValueError, "chain broken"):
                observations.resolve(receipt(), journal_path=self.journal, now=NOW)

    def test_receipt_anchor_mismatch_blocks(self):
        with owned():
            self.record_swap()
            other = receipt()
            other["commit"] = "9"*40
            with self.assertRaisesRegex(ValueError, "chain broken"):
                observations.resolve(other, journal_path=self.journal, now=NOW)

    def test_future_regressing_and_invalid_observations_block(self):
        with owned():
            with self.assertRaises(ValueError):
                observations.record(receipt(), kind="daemon", observed=daemon_new(),
                                    observed_at=NOW+1, approval_ref="boot-swap-x",
                                    full_ci=1, journal_path=self.journal, now=NOW)
            self.record_swap()
            with self.assertRaisesRegex(ValueError, "regresses"):
                observations.record(receipt(), kind="daemon", observed=daemon_old(),
                                    observed_at=NOW-1, approval_ref="boot-swap-y",
                                    full_ci=1, journal_path=self.journal, now=NOW)
            for kind, observed in (
                    ("daemon", {"MainPID": "0", "InvocationID": "2"*31,
                                "ActiveState": "active"}),
                    ("commerce", commerce("release-b", "c"*64, "c"*64, "2026-12-10"))):
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    observations.record(receipt(), kind=kind, observed=observed,
                                        observed_at=NOW, approval_ref="bad shape!",
                                        full_ci=1, journal_path=self.journal, now=NOW)

    def test_rollback_identity_readmitted_without_rewriting_receipt(self):
        with owned():
            self.record_swap()
            observations.record(receipt(), kind="commerce",
                                observed=commerce_rolled_back(),
                                observed_at=NOW+3600,
                                approval_ref="boot-rollback-2026-12-11",
                                full_ci=222, journal_path=self.journal, now=NOW+3600)
            docker, commerce_value = observations.resolve(
                receipt(), journal_path=self.journal, now=NOW+3600)
            self.assertEqual(docker, daemon_new())
            self.assertEqual(commerce_value, commerce_rolled_back())
            entries = observations.read_entries(
                self.journal, receipt_sha256=observations.receipt_digest(receipt()),
                now=NOW+3600)
            self.assertEqual(len(entries), 3)
            self.assertTrue(all(entry["receipt_sha256"] ==
                                observations.receipt_digest(receipt())
                                for entry in entries))
        self.assertEqual(hashlib.sha256(self.receipt_path.read_bytes()).hexdigest(),
                         self.receipt_sha)

    def test_future_observed_at_rejected_on_read_and_resolve(self):
        # Written under an injected future clock, the entry is accepted
        # by record() but must fail closed on any later read whose clock
        # has not reached observed_at (zero skew tolerance).
        with owned():
            future = NOW + 365*86400
            observations.record(receipt(), kind="daemon", observed=daemon_new(),
                                observed_at=future,
                                approval_ref="boot-swap-future-clock",
                                full_ci=111, journal_path=self.journal, now=future)
            with self.assertRaisesRegex(ValueError, "from the future"):
                observations.read_entries(
                    self.journal,
                    receipt_sha256=observations.receipt_digest(receipt()), now=NOW)
            with self.assertRaisesRegex(ValueError, "from the future"):
                observations.resolve(receipt(), journal_path=self.journal, now=NOW)
            # Appending is likewise blocked while the chain is future-dated.
            with self.assertRaisesRegex(ValueError, "from the future"):
                observations.record(receipt(), kind="commerce",
                                    observed=commerce_new(), observed_at=NOW,
                                    approval_ref="boot-swap-blocked",
                                    full_ci=111, journal_path=self.journal, now=NOW)
            entries = observations.read_entries(
                self.journal,
                receipt_sha256=observations.receipt_digest(receipt()), now=future)
            self.assertEqual([entry["seq"] for entry in entries], [1])
            # Without an injected clock the system clock governs writes too.
            with self.assertRaisesRegex(ValueError, "from the future"):
                observations.record(receipt(), kind="daemon", observed=daemon_new(),
                                    observed_at=4102444800,
                                    approval_ref="boot-swap-far-future",
                                    full_ci=111, journal_path=self.journal)

    def test_archive_journal_for_receipt_preserves_chain_and_never_overwrites(self):
        with owned():
            self.record_swap()
            before = self.journal.read_bytes()
            anchor = observations.receipt_digest(receipt())
            other = receipt()
            other["commit"] = "9"*40
            with self.assertRaisesRegex(ValueError, "chain broken"):
                observations.archive_journal_for_receipt(
                    other, journal_path=self.journal, now=NOW)
            self.assertEqual(self.journal.read_bytes(), before)
            attestation = observations.archive_journal_for_receipt(
                receipt(), journal_path=self.journal, now=NOW)
            archive = self.root/f"identity-observations-{anchor}.jsonl"
            entries = observations.read_entries(
                archive, receipt_sha256=anchor, now=NOW)
            self.assertEqual([entry["seq"] for entry in entries], [1, 2])
            self.assertEqual(attestation, {
                "receipt_sha256": anchor, "archived_journal": archive.name,
                "entries": 2, "last_entry_sha256": entries[-1]["entry_sha256"],
                "journal_sha256": hashlib.sha256(before).hexdigest()})
            self.assertFalse(self.journal.exists())
            self.assertEqual(archive.read_bytes(), before)
            self.assertIsNone(observations.archive_journal_for_receipt(
                receipt(), journal_path=self.journal, now=NOW))
            # A fresh journal for the same receipt archives to the same
            # name: the second archive must refuse, not overwrite.
            self.record_swap()
            with self.assertRaisesRegex(ValueError, "already exists"):
                observations.archive_journal_for_receipt(
                    receipt(), journal_path=self.journal, now=NOW)
            self.assertEqual(archive.read_bytes(), before)
            self.assertTrue(self.journal.exists())

    def test_journal_anchored_to_new_receipt_verifies_after_archive(self):
        with owned():
            self.record_swap()
            before = self.journal.read_bytes()
            anchor = observations.receipt_digest(receipt())
            observations.archive_journal_for_receipt(
                receipt(), journal_path=self.journal, now=NOW)
            new_receipt = receipt()
            new_receipt["commit"] = "9"*40
            observations.record(new_receipt, kind="daemon", observed=daemon_new(),
                                observed_at=NOW,
                                approval_ref="boot-swap-new-receipt",
                                full_ci=222, journal_path=self.journal, now=NOW)
            docker, commerce_value = observations.resolve(
                new_receipt, journal_path=self.journal, now=NOW)
            self.assertEqual(docker, daemon_new())
            self.assertEqual(commerce_value, commerce_old())
            entries = observations.read_entries(
                self.journal,
                receipt_sha256=observations.receipt_digest(new_receipt), now=NOW)
            self.assertEqual(entries[0]["receipt_sha256"],
                             observations.receipt_digest(new_receipt))
            archive = self.root/f"identity-observations-{anchor}.jsonl"
            self.assertEqual(archive.read_bytes(), before)
            self.assertEqual(len(observations.read_entries(
                archive, receipt_sha256=anchor, now=NOW)), 2)

    def _runtime_options(self):
        return {
            "verify_boot_receipt": patch.object(
                runtime, "verify_boot_receipt", return_value=receipt()),
            "resolve": patch.object(
                runtime, "resolve_boot_identity",
                side_effect=lambda value: observations.resolve(
                    value, journal_path=self.journal, now=NOW)),
            "docker": patch.object(runtime, "docker_identity",
                                   return_value=daemon_new()),
            "commerce": patch.object(runtime, "commerce_identity"),
            "no_pilot": patch.object(runtime, "no_pilot"),
            "load_intent": patch.object(runtime, "load_intent"),
            "stop": patch.object(runtime, "EmergencyStop"),
            "historical": patch.object(runtime, "historical_stops"),
            "stock": patch.object(runtime, "verify_stock_stop"),
            "boot": patch.object(runtime, "verify_boot_stop"),
            "recurring": patch.object(runtime, "recurring_stops"),
        }

    def test_runtime_admission_uses_chained_identity_after_swap(self):
        options = self._runtime_options()
        with owned(), options["verify_boot_receipt"], options["resolve"], \
                options["docker"], options["commerce"] as commerce_mock, \
                options["no_pilot"], options["load_intent"], options["stop"], \
                options["historical"], options["stock"], options["boot"], \
                options["recurring"]:
            self.record_swap()
            self.assertTrue(runtime.production_admission())
        effective = commerce_mock.call_args.args[0]
        self.assertEqual(effective["commerce"], commerce_new())
        self.assertEqual(effective["docker"], daemon_old())

    def test_runtime_admission_rejects_unaccredited_drift(self):
        options = self._runtime_options()
        with owned(), options["verify_boot_receipt"], options["resolve"], \
                options["docker"], options["commerce"] as commerce_mock, \
                options["no_pilot"], options["load_intent"], options["stop"], \
                options["historical"], options["stock"], options["boot"], \
                options["recurring"]:
            with self.assertRaisesRegex(ValueError, "Docker identity changed"):
                runtime.production_admission()
        commerce_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
