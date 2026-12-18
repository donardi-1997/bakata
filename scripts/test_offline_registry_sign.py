"""Offline tests for the owner-registry signing tool.

Every generated key lives only in a temporary custody directory for the
duration of the test class, and the custody passphrase is injected through
the module API. No AWS, network, host, real custody or persistent key
material is touched.
"""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402
import offline_registry_sign as registry_sign  # noqa: E402

PASSPHRASE = "correct horse battery staple 7"
NOW = 1_800_000_000
MAX_AGE = registry_sign.DEFAULT_VALID_DAYS * 86400


class RegistrySignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls._temporary.name)
        cls.custody = cls.root / "custody"
        with contextlib.redirect_stdout(io.StringIO()):
            key_ceremony.ceremony(cls.custody, passphrase=PASSPHRASE)

    @classmethod
    def tearDownClass(cls):
        cls._temporary.cleanup()

    def setUp(self):
        self._case = tempfile.TemporaryDirectory()
        self.addCleanup(self._case.cleanup)
        self.case = Path(self._case.name)

    def sign(self, name, *, now=NOW, previous=None, revoke=(),
             passphrase=PASSPHRASE, revoke_at=None, valid_days=7):
        out = self.case / name
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            result = registry_sign.build(
                self.custody, out, passphrase=passphrase, now=now,
                valid_days=valid_days, previous_dir=previous, revoke=revoke,
                revoke_at=revoke_at)
        return out, result, printed.getvalue()

    @staticmethod
    def read(directory, name):
        return (Path(directory) / name).read_bytes()

    def registry(self, directory):
        return ed.Registry.from_document(
            self.read(directory, registry_sign.REGISTRY_FILE))

    # -- roundtrip --------------------------------------------------------

    def test_roundtrip_is_valid_and_public_only(self):
        custody_before = self.read(self.custody, key_ceremony.CUSTODY_FILE)
        out, _, printed = self.sign("out")
        registry_raw = self.read(out, registry_sign.REGISTRY_FILE)
        anchor_raw = self.read(out, registry_sign.ANCHOR_FILE)
        floor_raw = self.read(out, registry_sign.FLOOR_FILE)
        sums_raw = self.read(out, registry_sign.SUMS_FILE)

        row = json.loads(registry_raw)
        self.assertEqual(set(row), {"schema", "updated_at", "keys"})
        self.assertEqual(row["schema"], ed.REGISTRY_SCHEMA)
        self.assertEqual(row["updated_at"], NOW)
        self.assertEqual(envelope.canonical(row), registry_raw)

        registry = ed.Registry.from_document(registry_raw)
        self.assertEqual({key.purpose for key in registry.keys.values()},
                         set(ed.PURPOSES))
        for key in registry.keys.values():
            generation = int(key.key_id.rsplit("-", 2)[1])
            self.assertEqual(key.key_id,
                             ed.key_id_for(key.purpose, key.public_key,
                                           generation))
            self.assertEqual(generation, 1)
            self.assertIsNone(key.revoked_at)
            self.assertLessEqual(key.not_before, NOW)
            self.assertLess(NOW, key.not_after)
            self.assertNotIn("=", key.public_key)

        floor = registry_sign.parse_floor(floor_raw)
        self.assertEqual(floor, NOW)
        self.assertEqual(registry.updated_at, floor)
        ed.verify_anchor(anchor_raw, registry_raw, updated_at_floor=floor,
                         max_age=MAX_AGE, now=NOW)
        anchor = json.loads(anchor_raw)
        self.assertEqual(anchor["keys_sha256"],
                         hashlib.sha256(registry_raw).hexdigest())
        self.assertEqual(anchor["prev_anchor_sha256"], ed.GENESIS)
        self.assertEqual(anchor["ledger_seq"], 1)

        lines = sums_raw.decode("ascii").splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            digest, name = line.split()
            self.assertEqual(digest,
                             hashlib.sha256(self.read(out, name)).hexdigest())

        self.assertEqual(self.read(self.custody, key_ceremony.CUSTODY_FILE),
                         custody_before)
        for raw in (registry_raw, anchor_raw, floor_raw, sums_raw):
            self.assertNotIn(PASSPHRASE.encode("utf-8"), raw)
            self.assertNotIn(b"private_raw_b64", raw)
        self.assertNotIn(PASSPHRASE, printed)

    def test_renewal_advances_floor_and_anchor_chain(self):
        first, _, _ = self.sign("first", now=NOW)
        second, _, _ = self.sign("second", now=NOW + 100, previous=first)
        registry_first = self.read(first, registry_sign.REGISTRY_FILE)
        registry_second = self.read(second, registry_sign.REGISTRY_FILE)
        anchor_first = self.read(first, registry_sign.ANCHOR_FILE)
        anchor_second = self.read(second, registry_sign.ANCHOR_FILE)

        self.assertEqual(ed.Registry.from_document(
            registry_second).updated_at, NOW + 100)
        self.assertEqual(registry_sign.parse_floor(
            self.read(second, registry_sign.FLOOR_FILE)), NOW + 100)
        ed.verify_anchor_chain([anchor_first, anchor_second], registry_second,
                               updated_at_floor=NOW + 100, max_age=MAX_AGE,
                               now=NOW + 100)
        anchor = json.loads(anchor_second)
        self.assertEqual(anchor["ledger_seq"], 2)
        self.assertEqual(anchor["prev_anchor_sha256"],
                         hashlib.sha256(anchor_first).hexdigest())
        self.assertEqual(
            [entry.key_id for entry in ed.Registry.from_document(
                registry_second).keys.values()],
            [entry.key_id for entry in ed.Registry.from_document(
                registry_first).keys.values()])

    # -- anti-rollback ----------------------------------------------------

    def test_old_registry_rejected(self):
        first, _, _ = self.sign("first", now=NOW + 1000)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "registry-not-newer"):
            self.sign("second", now=NOW, previous=first)
        self.assertFalse((self.case / "second" /
                          registry_sign.REGISTRY_FILE).exists())
        with self.assertRaisesRegex(ed.Invalid, "registry-rollback"):
            ed.verify_anchor(
                self.read(first, registry_sign.ANCHOR_FILE),
                self.read(first, registry_sign.REGISTRY_FILE),
                updated_at_floor=NOW + 1001, max_age=MAX_AGE, now=NOW + 1000)

    def test_lifted_revocation_rejected_and_never_lifted(self):
        revoked, _, _ = self.sign(
            "revoked", now=NOW, revoke=["owner-authorization"],
            revoke_at=NOW + registry_sign.REVOKE_GRACE)
        registry_raw = self.read(revoked, registry_sign.REGISTRY_FILE)
        owner = [key for key in ed.Registry.from_document(
            registry_raw).keys.values()
            if key.purpose == "owner-authorization"][0]
        self.assertEqual(owner.revoked_at,
                         NOW + registry_sign.REVOKE_GRACE)

        renewal, _, _ = self.sign("renewal", now=NOW + 100,
                                 previous=revoked)
        renewed_owner = [key for key in self.registry(renewal).keys.values()
                         if key.purpose == "owner-authorization"][0]
        self.assertEqual(renewed_owner.revoked_at, owner.revoked_at)

        lifted = json.loads(registry_raw)
        lifted["updated_at"] = NOW + 200
        for entry in lifted["keys"]:
            if entry["purpose"] == "owner-authorization":
                entry["revoked_at"] = None
        with self.assertRaisesRegex(ed.Invalid,
                                    "registry-revocation-lifted"):
            registry_sign.check_registry_succession(
                registry_raw, envelope.canonical(lifted))

    def test_expired_owner_key_requires_rotation(self):
        first, _, _ = self.sign("first", now=NOW, valid_days=1)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "OWNER KEY UNAVAILABLE"):
            self.sign("second", now=NOW + 2 * 86400, previous=first,
                      valid_days=1)

    # -- integrity --------------------------------------------------------

    def test_tampered_anchor_rejected(self):
        first, _, _ = self.sign("first", now=NOW)
        anchor_path = first / registry_sign.ANCHOR_FILE
        anchor = json.loads(anchor_path.read_bytes())
        signature = anchor["signature_ed25519"]
        anchor["signature_ed25519"] = (
            "A" if signature[0] != "A" else "B") + signature[1:]
        anchor_path.write_bytes(envelope.canonical(anchor))
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "invalid-anchor-signature"):
            self.sign("second", now=NOW + 100, previous=first)
        self.assertFalse((self.case / "second" /
                          registry_sign.REGISTRY_FILE).exists())

        out, _, _ = self.sign("head", now=NOW)
        tampered = json.loads(self.read(out, registry_sign.ANCHOR_FILE))
        tampered["keys_sha256"] = "0" * 64
        with self.assertRaisesRegex(ed.Invalid, "registry-digest-mismatch"):
            registry_sign.validate_artifacts(
                self.read(out, registry_sign.REGISTRY_FILE),
                envelope.canonical(tampered),
                self.read(out, registry_sign.FLOOR_FILE), now=NOW)

    def test_wrong_passphrase_is_controlled(self):
        wrong = "another correct horse battery"
        with self.assertRaises(registry_sign.RegistrySignError) as caught:
            self.sign("out", passphrase=wrong)
        self.assertIn("wrong passphrase or corrupted custody file",
                      str(caught.exception))
        self.assertNotIn(wrong, str(caught.exception))
        self.assertFalse((self.case / "out").exists())

    # -- custody and output hygiene ---------------------------------------

    def test_cli_asks_passphrase_exactly_once(self):
        out = self.case / "cli"
        with mock.patch("offline_registry_sign.getpass.getpass",
                        return_value=PASSPHRASE) as prompt:
            with contextlib.redirect_stdout(io.StringIO()):
                registry_sign.main(["--custody", str(self.custody),
                                    "--out", str(out), "--now", str(NOW)])
        self.assertEqual(prompt.call_count, 1)
        self.assertNotIn(PASSPHRASE, prompt.call_args.args[0])
        self.assertTrue((out / registry_sign.ANCHOR_FILE).exists())

    def test_refuses_overwrite_and_same_directory(self):
        out, _, _ = self.sign("out")
        original = self.read(out, registry_sign.REGISTRY_FILE)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "refusing to overwrite existing"):
            self.sign("out", now=NOW + 1)
        self.assertEqual(self.read(out, registry_sign.REGISTRY_FILE),
                         original)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "must differ"):
            registry_sign.build(self.custody, self.custody,
                                passphrase=PASSPHRASE, now=NOW)

    def test_custody_inside_git_worktree_refused(self):
        repository = self.case / "repository"
        (repository / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "git worktree"):
            registry_sign.build(repository / "custody", self.case / "out",
                                passphrase=PASSPHRASE, now=NOW)
        self.assertFalse((self.case / "out").exists())


if __name__ == "__main__":
    unittest.main()
