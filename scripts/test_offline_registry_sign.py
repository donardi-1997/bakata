"""Offline tests for the owner-registry signing tool.

Every generated key lives only in a temporary custody directory for the
duration of the test class, and the per-identity custody passphrases are
injected through the module API. No AWS, network, host, real custody or persistent key
material is touched.
"""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402
import offline_registry_sign as registry_sign  # noqa: E402

OWNER = "owner-authorization"
VERIFIER = "verifier-attestation"
HOST = "host-identity"
OBSERVER = "observer-attestation"
PASSPHRASES = {
    OWNER: "correct horse battery staple 7",
    VERIFIER: "violet harbor lantern quiver 22",
    HOST: "granite meadow whistle copper 91",
    OBSERVER: "saffron ladder monsoon pebble 48",
}
PASSPHRASE = PASSPHRASES[OWNER]
NOW = 1_800_000_000
MAX_AGE = registry_sign.DEFAULT_VALID_DAYS * 86400


class RegistrySignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls._temporary.name)
        cls.public = cls.root / "ceremony"
        cls.owner_custody = cls.root / "disk-d" / "owner"
        with contextlib.redirect_stdout(io.StringIO()):
            result = key_ceremony.ceremony(
                cls.public, passphrases=dict(PASSPHRASES),
                custody_dirs={OWNER: cls.owner_custody})
        cls.custody_dirs = result["custody"]
        cls.custody = cls.owner_custody

    @classmethod
    def tearDownClass(cls):
        cls._temporary.cleanup()

    def setUp(self):
        self._case = tempfile.TemporaryDirectory()
        self.addCleanup(self._case.cleanup)
        self.case = Path(self._case.name)

    def sign(self, name, *, now=NOW, previous=None, revoke=(),
             passphrase=PASSPHRASE, revoke_at=None, valid_days=7,
             public=None, custody=None, retire_superseded=False):
        out = self.case / name
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            result = registry_sign.build(
                custody or self.custody, out, public_dir=public or self.public,
                passphrase=passphrase, now=now,
                valid_days=valid_days, previous_dir=previous, revoke=revoke,
                revoke_at=revoke_at, retire_superseded=retire_superseded)
        return out, result, printed.getvalue()

    def rotated_ceremony(self):
        """A second, independent synthetic ceremony (the rotation target)."""
        public = self.case / "ceremony-2"
        custody = self.case / "disk-2" / "owner"
        with contextlib.redirect_stdout(io.StringIO()):
            key_ceremony.ceremony(public, passphrases=dict(PASSPHRASES),
                                  custody_dirs={OWNER: custody})
        return public, custody

    def rotate(self, name, previous, **options):
        public, custody = self.rotated_ceremony() if not hasattr(
            self, "_rot") else self._rot
        self._rot = (public, custody)
        return self.sign(name, previous=previous, public=public,
                         custody=custody, **options)

    def active(self, registry, at):
        return sorted((key.purpose, key.key_id) for key in
                      registry.keys.values() if key.reason(at) is None)

    @staticmethod
    def read(directory, name):
        return (Path(directory) / name).read_bytes()

    def registry(self, directory):
        return ed.Registry.from_document(
            self.read(directory, registry_sign.REGISTRY_FILE))

    # -- roundtrip --------------------------------------------------------

    def test_roundtrip_is_valid_and_public_only(self):
        custody_before = self.read(self.custody, key_ceremony.CUSTODY_FILE)
        public_before = self.read(self.public, key_ceremony.PUBLIC_FILE)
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
        self.assertEqual(self.read(self.public, key_ceremony.PUBLIC_FILE),
                         public_before)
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

    def test_revoke_only_retires_the_old_key_never_the_successor(self):
        first, _, _ = self.sign("first", now=NOW)
        old_ids = set(self.registry(first).keys)
        grace = NOW + 100 + registry_sign.REVOKE_GRACE
        second, result, _ = self.rotate("second", first, now=NOW + 100,
                                        revoke=[OWNER])
        registry = ed.Registry.from_document(result["registry"])
        self.assertEqual(len(registry.keys), 8)
        for key in registry.keys.values():
            old = key.key_id in old_ids
            if key.purpose == OWNER and old:
                self.assertEqual(key.revoked_at, grace)
            else:
                self.assertIsNone(key.revoked_at, key.key_id)
        new_owner = [k for k in registry.keys.values()
                     if k.purpose == OWNER and k.key_id not in old_ids]
        self.assertEqual(len(new_owner), 1)
        self.assertEqual(json.loads(result["anchor"])["key_id"],
                         new_owner[0].key_id)
        # the old owner is dropped after the grace, the successor stays valid
        self.assertEqual(
            [p for p, _ in self.active(registry, grace + 1) if p == OWNER],
            [OWNER])
        registry_sign.check_registry_succession(
            self.read(first, registry_sign.REGISTRY_FILE), result["registry"])

    def test_consecutive_renewals_after_a_rotation_keep_verifying(self):
        # P2-2 probe: the third anchor links to a non-genesis anchor.
        first, _, _ = self.sign("first", now=NOW)
        second, _, _ = self.rotate("second", first, now=NOW + 100,
                                   revoke=[OWNER])
        public, custody = self._rot
        previous = second
        for step in range(3, 7):
            previous, result, _ = self.sign(
                "step-%d" % step, now=NOW + 100 * step, previous=previous,
                public=public, custody=custody)
            self.assertEqual(result["ledger_seq"], step)
            self.assertEqual(len(ed.Registry.from_document(
                result["registry"]).keys), 8)
        # a later revoke of the OLD set keeps working on a long chain
        _, result, _ = self.sign(
            "retire", now=NOW + 1000, previous=previous, public=public,
            custody=custody, revoke=[VERIFIER], revoke_at=NOW + 1000)
        self.assertEqual(sum(1 for key in ed.Registry.from_document(
            result["registry"]).keys.values()
            if key.revoked_at is not None), 2)

    def test_revoke_requires_a_previous_key_other_than_the_custody_key(self):
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "cannot revoke owner-authorization"):
            self.sign("alone", revoke=[OWNER])
        first, _, _ = self.sign("first")
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "cannot revoke owner-authorization"):
            self.sign("self-revoke", now=NOW + 100, previous=first,
                      revoke=[OWNER])
        self.assertFalse((self.case / "self-revoke").exists())

    def test_retire_superseded_leaves_only_the_new_set_active(self):
        # P2-3: a three-key set succeeded by four new keys leaves 7 active
        # keys unless the superseded ones are retired.
        evidence = self.make_three_key_evidence("evidence-3key", NOW - 1000)
        old = ed.Registry.from_document(
            self.read(evidence, registry_sign.REGISTRY_FILE))
        _, kept, _ = self.sign("kept", previous=evidence)
        after_grace = NOW + registry_sign.REVOKE_GRACE + 1
        self.assertEqual(len(self.active(ed.Registry.from_document(
            kept["registry"]), after_grace)), 7)

        out, result, _ = self.sign("retired", previous=evidence,
                                   retire_superseded=True)
        registry = ed.Registry.from_document(result["registry"])
        self.assertEqual(len(registry.keys), 7)
        self.assertEqual(len(self.active(registry, NOW)), 7)  # grace period
        live = self.active(registry, after_grace)
        self.assertEqual(len(live), 4)
        self.assertEqual({purpose for purpose, _ in live}, set(ed.PURPOSES))
        self.assertTrue(all(key_id not in old.keys for _, key_id in live))
        for key_id in old.keys:
            self.assertEqual(registry.keys[key_id].revoked_at,
                             NOW + registry_sign.REVOKE_GRACE)
        # anti-rollback is intact: revocations are never lifted, the floor and
        # updated_at only advance, and the old registry stays refused.
        evidence_registry = self.read(evidence, registry_sign.REGISTRY_FILE)
        registry_sign.check_registry_succession(
            evidence_registry, result["registry"])
        lifted = json.loads(result["registry"])
        lifted["updated_at"] = NOW + 1
        for entry in lifted["keys"]:
            entry["revoked_at"] = None
        with self.assertRaisesRegex(ed.Invalid, "registry-revocation-lifted"):
            registry_sign.check_registry_succession(
                result["registry"], envelope.canonical(lifted))
        with self.assertRaisesRegex(ed.Invalid, "registry-rollback"):
            ed.verify_anchor(
                self.read(evidence, registry_sign.ANCHOR_FILE),
                evidence_registry,
                updated_at_floor=registry_sign.parse_floor(result["floor"]),
                max_age=MAX_AGE, now=NOW)

    def test_previous_anchor_must_match_the_previous_registry(self):
        first, _, _ = self.sign("first", now=NOW)
        other, _, _ = self.rotate("other", None, now=NOW)
        with self.assertRaisesRegex(ed.Invalid, "registry-digest-mismatch"):
            registry_sign.validate_artifacts(
                self.read(first, registry_sign.REGISTRY_FILE),
                self.read(first, registry_sign.ANCHOR_FILE),
                self.read(first, registry_sign.FLOOR_FILE),
                previous_anchor_raw=self.read(other, registry_sign.ANCHOR_FILE),
                previous_registry_raw=self.read(first, registry_sign.REGISTRY_FILE),
                now=NOW)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "previous registry is required"):
            registry_sign.validate_artifacts(
                self.read(first, registry_sign.REGISTRY_FILE),
                self.read(first, registry_sign.ANCHOR_FILE),
                self.read(first, registry_sign.FLOOR_FILE),
                previous_anchor_raw=self.read(other, registry_sign.ANCHOR_FILE),
                now=NOW)

    def test_lifted_revocation_rejected_and_never_lifted(self):
        first, _, _ = self.sign("first", now=NOW)
        revoked, _, _ = self.rotate(
            "revoked", first, now=NOW + 50, revoke=["owner-authorization"],
            revoke_at=NOW + registry_sign.REVOKE_GRACE)
        registry_raw = self.read(revoked, registry_sign.REGISTRY_FILE)
        owner = [key for key in ed.Registry.from_document(
            registry_raw).keys.values()
            if key.purpose == "owner-authorization"][0]
        self.assertEqual(owner.revoked_at,
                         NOW + registry_sign.REVOKE_GRACE)

        renewal, _, _ = self.sign("renewal", now=NOW + 100,
                                 previous=revoked, public=self._rot[0],
                                 custody=self._rot[1])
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
                registry_sign.main(["--owner-custody", str(self.custody),
                                    "--public", str(self.public),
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
                                public_dir=self.public,
                                passphrase=PASSPHRASE, now=NOW)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "must differ"):
            registry_sign.build(self.custody, self.public,
                                public_dir=self.public,
                                passphrase=PASSPHRASE, now=NOW)

    def test_custody_inside_git_worktree_refused(self):
        repository = self.case / "repository"
        (repository / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "git worktree"):
            registry_sign.build(repository / "custody", self.case / "out",
                                public_dir=self.public,
                                passphrase=PASSPHRASE, now=NOW)
        self.assertFalse((self.case / "out").exists())

    # -- four identities --------------------------------------------------

    def test_four_key_registry_is_accepted_by_the_runtime(self):
        out, _, _ = self.sign("four")
        registry_raw = self.read(out, registry_sign.REGISTRY_FILE)
        anchor_raw = self.read(out, registry_sign.ANCHOR_FILE)
        floor_raw = self.read(out, registry_sign.FLOOR_FILE)
        registry = ed.Registry.from_document(registry_raw)
        by_purpose = {key.purpose: key for key in registry.keys.values()}
        self.assertEqual(len(registry.keys), 4)
        self.assertEqual(set(by_purpose),
                         {OWNER, VERIFIER, HOST, OBSERVER})
        self.assertEqual(set(by_purpose), set(key_ceremony.PURPOSES))
        publics = {key.public_key for key in registry.keys.values()}
        self.assertEqual(len(publics), 4)
        self.assertNotEqual(by_purpose[OBSERVER].public_key,
                            by_purpose[HOST].public_key)
        self.assertTrue(by_purpose[OBSERVER].key_id.startswith(
            "observer-attestation-1-"))
        # the registry keys are exactly the ceremony's published keys
        published = key_ceremony.load_published(self.public)
        for purpose, raw in published.items():
            self.assertEqual(by_purpose[purpose].public_key,
                             registry_sign._public_b64(raw))
        # the runtime independence rule holds on the signed registry
        ed.check_observer_independence(
            registry_raw, by_purpose[OBSERVER].key_id,
            observer_identity="observer-1", owner_identity="owner-1",
            verifier_identity="verifier-1")

        # anchor and floor are coherent and signed by the owner key
        floor = registry_sign.parse_floor(floor_raw)
        anchor = ed.verify_anchor(
            anchor_raw, registry_raw, updated_at_floor=floor,
            max_age=MAX_AGE, now=NOW)
        self.assertEqual(anchor["key_id"], by_purpose[OWNER].key_id)
        self.assertEqual(floor, registry.updated_at)
        self.assertEqual(anchor["anchored_at"], registry.updated_at)
        self.assertEqual(anchor["keys_sha256"],
                         hashlib.sha256(registry_raw).hexdigest())
        with self.assertRaisesRegex(ed.Invalid, "registry-rollback"):
            ed.verify_anchor(anchor_raw, registry_raw,
                             updated_at_floor=floor + 1, max_age=MAX_AGE,
                             now=NOW)

    def test_signer_only_opens_the_owner_custody(self):
        opened = []
        real = key_ceremony.open_custody

        def spy(directory, purpose, passphrase, published):
            opened.append((Path(directory), purpose))
            return real(directory, purpose, passphrase, published)

        with mock.patch.object(key_ceremony, "open_custody", spy):
            self.sign("spy")
        self.assertEqual(opened, [(self.custody, OWNER)])
        for purpose in (VERIFIER, HOST, OBSERVER):
            self.assertNotIn(self.custody_dirs[purpose],
                             [item[0] for item in opened])

    def test_signer_works_without_the_other_identities_custody(self):
        # a machine holding only the owner custody + the public bundle
        isolated = self.case / "owner-machine"
        isolated.mkdir()
        shutil.copytree(self.custody, isolated / "owner")
        shutil.copy(self.public / key_ceremony.PUBLIC_FILE, isolated)
        shutil.copy(self.public / key_ceremony.SUMS_FILE, isolated)
        out = self.case / "out"
        with contextlib.redirect_stdout(io.StringIO()):
            registry_sign.build(isolated / "owner", out, public_dir=isolated,
                                passphrase=PASSPHRASE, now=NOW)
        self.assertEqual(len(self.registry(out).keys), 4)

    def test_other_identity_passphrase_cannot_sign(self):
        for purpose in (VERIFIER, HOST, OBSERVER):
            with self.subTest(purpose=purpose):
                with self.assertRaisesRegex(
                        registry_sign.RegistrySignError,
                        "CUSTODY FAILED: wrong passphrase or corrupted"):
                    self.sign("cross-" + purpose,
                              passphrase=PASSPHRASES[purpose])
                self.assertFalse((self.case / ("cross-" + purpose)).exists())

    def test_other_identity_custody_cannot_stand_in_for_the_owner(self):
        for purpose in (VERIFIER, HOST, OBSERVER):
            with self.subTest(purpose=purpose):
                slot = self.case / ("owner-as-" + purpose)
                slot.mkdir()
                shutil.copy(self.custody_dirs[purpose]
                            / key_ceremony.CUSTODY_FILE, slot)
                with self.assertRaisesRegex(
                        registry_sign.RegistrySignError,
                        "CUSTODY FAILED: custody file does not belong to "
                        + OWNER):
                    registry_sign.build(
                        slot, self.case / ("out-" + purpose),
                        public_dir=self.public,
                        passphrase=PASSPHRASES[purpose], now=NOW)
                self.assertFalse((self.case / ("out-" + purpose)).exists())

    def test_observer_reusing_the_host_key_is_refused(self):
        bundle = self.case / "bundle"
        shutil.copytree(self.public, bundle,
                        ignore=shutil.ignore_patterns(
                            key_ceremony.CUSTODY_SUBDIR))
        public = json.loads(self.read(bundle, key_ceremony.PUBLIC_FILE))
        host = next(item for item in public["keys"]
                    if item["purpose"] == HOST)
        for item in public["keys"]:
            if item["purpose"] == OBSERVER:
                item["public_key_b64"] = host["public_key_b64"]
                item["fingerprint_sha256"] = host["fingerprint_sha256"]
        raw = json.dumps(public, sort_keys=True, indent=2).encode() + b"\n"
        (bundle / key_ceremony.PUBLIC_FILE).write_bytes(raw)
        (bundle / key_ceremony.SUMS_FILE).write_text(
            hashlib.sha256(raw).hexdigest() + "  "
            + key_ceremony.PUBLIC_FILE + "\n", encoding="ascii")
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "reused under another purpose"):
            self.sign("reuse", public=bundle)
        self.assertFalse((self.case / "reuse").exists())

    def test_three_key_evidence_is_kept_and_succeeded(self):
        evidence = self.make_three_key_evidence("evidence-3key", NOW - 1000)
        before = {name: self.read(evidence, name) for name in
                  (registry_sign.REGISTRY_FILE, registry_sign.ANCHOR_FILE,
                   registry_sign.FLOOR_FILE, registry_sign.SUMS_FILE)}
        old = ed.Registry.from_document(before[registry_sign.REGISTRY_FILE])
        self.assertEqual(len(old.keys), 3)
        self.assertNotIn(OBSERVER, {key.purpose for key in old.keys.values()})

        out, result, _ = self.sign("four-after-three", previous=evidence)
        registry = ed.Registry.from_document(result["registry"])
        self.assertEqual(len(registry.keys), 7)
        self.assertEqual(
            sum(1 for key in registry.keys.values()
                if key.purpose == OBSERVER), 1)
        for key_id in old.keys:
            self.assertIn(key_id, registry.keys)
        registry_sign.check_registry_succession(
            before[registry_sign.REGISTRY_FILE], result["registry"])
        self.assertEqual(result["ledger_seq"], 2)
        floor = registry_sign.parse_floor(result["floor"])
        self.assertGreaterEqual(
            floor, registry_sign.parse_floor(before[registry_sign.FLOOR_FILE]))
        registry_sign.validate_artifacts(
            result["registry"], result["anchor"], result["floor"],
            previous_anchor_raw=before[registry_sign.ANCHOR_FILE],
            previous_registry_raw=before[registry_sign.REGISTRY_FILE], now=NOW,
            max_age=MAX_AGE)
        # evidence untouched, output in a NEW directory, never overwritten
        for name, raw in before.items():
            self.assertEqual(self.read(evidence, name), raw)
        self.assertNotEqual(out.resolve(), evidence.resolve())
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "refusing to overwrite existing"):
            self.sign("four-after-three", now=NOW + 1, previous=evidence)
        with self.assertRaisesRegex(registry_sign.RegistrySignError,
                                    "refusing to overwrite existing"):
            registry_sign.build(
                self.custody, evidence, public_dir=self.public,
                passphrase=PASSPHRASE, now=NOW + 2, previous_dir=evidence)
        for name, raw in before.items():
            self.assertEqual(self.read(evidence, name), raw)

    def make_three_key_evidence(self, name, now):
        """Legacy signed set with the three historical purposes only."""
        directory = self.case / name
        directory.mkdir()
        entries, owner = [], None
        for purpose in (OWNER, VERIFIER, HOST):
            private = Ed25519PrivateKey.generate()
            public_key = registry_sign._public_b64(
                private.public_key().public_bytes(
                    serialization.Encoding.Raw,
                    serialization.PublicFormat.Raw))
            key_id = ed.key_id_for(purpose, public_key, 1)
            entries.append({"key_id": key_id, "purpose": purpose,
                            "public_key": public_key,
                            "not_before": now - 300,
                            "not_after": now + 7 * 86400,
                            "revoked_at": None})
            if purpose == OWNER:
                owner = (private, key_id)
        registry_raw = envelope.canonical(
            {"schema": ed.REGISTRY_SCHEMA, "updated_at": now,
             "keys": entries})
        anchor_raw = registry_sign._sign_anchor(
            owner[0], owner[1], registry_raw, ledger_seq=1,
            previous_anchor_raw=None, anchored_at=now)
        floor_raw = registry_sign.floor_document(now)
        artifacts = {registry_sign.REGISTRY_FILE: registry_raw,
                     registry_sign.ANCHOR_FILE: anchor_raw,
                     registry_sign.FLOOR_FILE: floor_raw}
        artifacts[registry_sign.SUMS_FILE] = registry_sign._sums(artifacts)
        for file_name, raw in artifacts.items():
            (directory / file_name).write_bytes(raw)
        return directory


if __name__ == "__main__":
    unittest.main()
