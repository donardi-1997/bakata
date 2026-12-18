"""Offline tests for the Ed25519 key ceremony and custody restore.

Every generated key lives only in a temporary directory for the duration
of one test and the custody passphrase is injected through the module API.
No AWS, network, host, real custody or persistent key material is touched.
"""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402

PASSPHRASE = "correct horse battery staple 7"
FAR_FUTURE = 4102444800


def host_registry_succession(previous_raw, new_raw):
    """Run the Host runtime's registry succession rule.

    ``check_registry_succession`` exists on the host-agent candidate but
    not yet on this branch's base, so while the runtime lacks it the same
    closed rule is applied through the runtime's own ``Registry`` parser.
    As soon as the runtime exposes it, only the runtime function runs.
    """
    if hasattr(ed, "check_registry_succession"):
        return ed.check_registry_succession(previous_raw, new_raw)
    previous = ed.Registry.from_document(previous_raw)
    new = ed.Registry.from_document(new_raw)
    if new.updated_at <= previous.updated_at:
        raise ed.Invalid("registry-not-newer")
    for key_id, old in previous.keys.items():
        current = new.keys.get(key_id)
        if current is None:
            raise ed.Invalid("registry-key-removed")
        if (current.purpose, current.public_key, current.not_before,
                current.not_after) != (old.purpose, old.public_key,
                                       old.not_before, old.not_after):
            raise ed.Invalid("registry-key-changed")
        if old.revoked_at is not None and current.revoked_at != old.revoked_at:
            raise ed.Invalid("registry-revocation-lifted")
    return new


class CeremonyTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        self.out = self.root / "custody"

    def run_ceremony(self, passphrase=PASSPHRASE):
        with contextlib.redirect_stdout(io.StringIO()):
            key_ceremony.ceremony(self.out, passphrase=passphrase)

    def fresh_custody(self, name):
        self.out = self.root / name
        self.run_ceremony()
        return self.out

    def custody_payload(self):
        return json.loads((self.out / key_ceremony.CUSTODY_FILE).read_bytes())

    def custody_material(self, payload=None):
        payload = payload or self.custody_payload()
        kdf = payload["kdf"]
        key = key_ceremony._derive(
            PASSPHRASE, base64.b64decode(kdf["salt_b64"]), kdf["iterations"])
        return json.loads(Fernet(key).decrypt(payload["token"].encode("ascii")))

    def rewrite_custody(self, *, mutate_payload=None, mutate_material=None):
        path = self.out / key_ceremony.CUSTODY_FILE
        payload = self.custody_payload()
        kdf = payload["kdf"]
        key = key_ceremony._derive(
            PASSPHRASE, base64.b64decode(kdf["salt_b64"]), kdf["iterations"])
        material = self.custody_material(payload)
        if mutate_material is not None:
            mutate_material(material)
        payload["token"] = Fernet(key).encrypt(
            json.dumps(material, sort_keys=True).encode()).decode("ascii")
        if mutate_payload is not None:
            mutate_payload(payload)
        path.write_bytes(
            json.dumps(payload, sort_keys=True, indent=2).encode() + b"\n")

    def rewrite_public(self, mutate):
        path = self.out / key_ceremony.PUBLIC_FILE
        public = json.loads(path.read_bytes())
        mutate(public)
        raw = json.dumps(public, sort_keys=True, indent=2).encode() + b"\n"
        path.write_bytes(raw)
        (self.out / key_ceremony.SUMS_FILE).write_text(
            hashlib.sha256(raw).hexdigest() + "  "
            + key_ceremony.PUBLIC_FILE + "\n", encoding="ascii")

    def host_registry(self, updated_at, revoked_at=None):
        """Minimal Host registry derived from the ceremony public keys."""
        public = json.loads((self.out / key_ceremony.PUBLIC_FILE).read_bytes())
        entries = []
        for item in public["keys"]:
            raw = base64.b64decode(item["public_key_b64"], validate=True)
            public_b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
            entries.append({
                "key_id": ed.key_id_for(item["purpose"], public_b64),
                "purpose": item["purpose"],
                "public_key": public_b64,
                "not_before": 0,
                "not_after": FAR_FUTURE,
                "revoked_at": (revoked_at if item["purpose"]
                               == key_ceremony.PURPOSES[0] else None),
            })
        return envelope.canonical({"schema": ed.REGISTRY_SCHEMA,
                                   "updated_at": updated_at, "keys": entries})

    # -- purposes (Host registry contract) --------------------------------

    def test_purposes_match_host_registry_contract(self):
        self.assertEqual(set(key_ceremony.PURPOSES), set(ed.PURPOSES))
        for legacy in ("owner", "verifier", "observer"):
            self.assertNotIn(legacy, key_ceremony.PURPOSES)
        self.assertIn("host-identity", key_ceremony.PURPOSES)

    # -- ceremony ---------------------------------------------------------

    def test_ceremony_writes_only_public_artifacts_in_clear(self):
        self.run_ceremony()
        custody_raw = (self.out / key_ceremony.CUSTODY_FILE).read_bytes()
        public_raw = (self.out / key_ceremony.PUBLIC_FILE).read_bytes()
        sums_raw = (self.out / key_ceremony.SUMS_FILE).read_bytes()
        public = json.loads(public_raw)
        self.assertEqual(public["schema"], key_ceremony.SCHEMA_PUB)
        self.assertEqual([entry["purpose"] for entry in public["keys"]],
                         list(key_ceremony.PURPOSES))
        self.assertEqual(sums_raw.decode("ascii").split(),
                         [hashlib.sha256(public_raw).hexdigest(),
                          key_ceremony.PUBLIC_FILE])
        for entry in public["keys"]:
            raw = base64.b64decode(entry["public_key_b64"], validate=True)
            self.assertEqual(entry["fingerprint_sha256"],
                             hashlib.sha256(raw).hexdigest())
            self.assertEqual(
                entry["key_id"],
                ed.key_id_for(entry["purpose"],
                              base64.urlsafe_b64encode(raw)
                              .rstrip(b"=").decode("ascii")))
        material = self.custody_material()
        for item in material.values():
            secret = item["private_raw_b64"].encode("ascii")
            self.assertNotIn(secret, public_raw)
            self.assertNotIn(secret, sums_raw)
            self.assertNotIn(secret, custody_raw)

    def test_custody_file_is_private_and_never_overwritten(self):
        self.run_ceremony()
        path = self.out / key_ceremony.CUSTODY_FILE
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        original = path.read_bytes()
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "refusing to overwrite"):
            self.run_ceremony()
        self.assertEqual(path.read_bytes(), original)

    def test_main_refuses_out_inside_git_worktree(self):
        repository = self.root / "repository"
        (repository / ".git").mkdir(parents=True)
        with self.assertRaises(SystemExit) as caught:
            key_ceremony.main(["--out", str(repository / "nested" / "custody")])
        self.assertIn("git worktree", str(caught.exception))
        self.assertFalse((repository / "nested" / "custody").exists())

        linked = self.root / "linked"
        linked.mkdir()
        (linked / ".git").write_text("gitdir: elsewhere\n", encoding="ascii")
        with self.assertRaises(SystemExit) as caught:
            key_ceremony.main(["--out", str(linked / "custody")])
        self.assertIn("git worktree", str(caught.exception))

    def test_passphrase_entropy_is_enforced(self):
        for weak in ("short", "            ", "aaaaaaaaaaaa",
                     "abababababab"):
            with self.subTest(passphrase=weak):
                with self.assertRaises(key_ceremony.CeremonyError):
                    self.run_ceremony(passphrase=weak)
        self.assertFalse((self.out / key_ceremony.CUSTODY_FILE).exists())

    # -- restore ----------------------------------------------------------

    def test_restore_roundtrip(self):
        self.run_ceremony()
        key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_tampered_sums(self):
        self.run_ceremony()
        (self.out / key_ceremony.SUMS_FILE).write_text(
            "0" * 64 + "  " + key_ceremony.PUBLIC_FILE + "\n", encoding="ascii")
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: .*digest mismatch"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_public_key_not_matching_fingerprint(self):
        self.run_ceremony()

        def mutate(public):
            public["keys"][0]["fingerprint_sha256"] = "0" * 64

        self.rewrite_public(mutate)
        with self.assertRaisesRegex(
                key_ceremony.CeremonyError,
                "RESTORE FAILED: public key does not match fingerprint"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_private_public_mismatch(self):
        self.run_ceremony()

        def mutate(material):
            first, second = key_ceremony.PURPOSES[0], key_ceremony.PURPOSES[1]
            material[first]["public_raw_b64"] = \
                material[second]["public_raw_b64"]

        self.rewrite_custody(mutate_material=mutate)
        with self.assertRaisesRegex(
                key_ceremony.CeremonyError,
                "RESTORE FAILED: custody public key does not match"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_published_key_not_derived_from_private(self):
        self.run_ceremony()
        first, second = key_ceremony.PURPOSES[0], key_ceremony.PURPOSES[1]
        replacement = self.custody_material()[second]["public_raw_b64"]

        def mutate_public(public):
            for entry in public["keys"]:
                if entry["purpose"] == first:
                    entry["public_key_b64"] = replacement
                    entry["fingerprint_sha256"] = hashlib.sha256(
                        base64.b64decode(replacement)).hexdigest()

        self.rewrite_public(mutate_public)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: fingerprint mismatch"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_kdf_out_of_bounds(self):
        self.fresh_custody("custody-iterations")

        def bad_iterations(payload):
            payload["kdf"]["iterations"] = 1

        self.rewrite_custody(mutate_payload=bad_iterations)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: kdf iterations"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

        self.fresh_custody("custody-name")

        def bad_name(payload):
            payload["kdf"]["name"] = "scrypt"

        self.rewrite_custody(mutate_payload=bad_name)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: unsupported kdf"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_wrong_passphrase(self):
        self.run_ceremony()
        with self.assertRaisesRegex(
                key_ceremony.CeremonyError,
                "RESTORE FAILED: wrong passphrase or corrupted custody file"):
            key_ceremony.verify_restore(
                self.out, passphrase="another correct horse battery")

    def test_restore_rejects_malformed_custody(self):
        self.run_ceremony()
        (self.out / key_ceremony.CUSTODY_FILE).write_bytes(b"not-json")
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: invalid JSON"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    def test_restore_rejects_missing_purpose(self):
        self.run_ceremony()

        def mutate(material):
            material.pop(key_ceremony.PURPOSES[-1])

        self.rewrite_custody(mutate_material=mutate)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: custody purposes"):
            key_ceremony.verify_restore(self.out, passphrase=PASSPHRASE)

    # -- ceremony artifact bound to the anti-rollback registry ------------

    def test_ceremony_registry_is_bound_to_anti_rollback(self):
        self.run_ceremony()
        old = self.host_registry(1000)
        parsed = ed.Registry.from_document(old)
        self.assertEqual({entry.purpose for entry in parsed.keys.values()},
                         set(key_ceremony.PURPOSES))
        newer = self.host_registry(2000)
        host_registry_succession(old, newer)
        with self.assertRaisesRegex(ed.Invalid, "registry-not-newer"):
            host_registry_succession(newer, old)
        revoked = self.host_registry(3000, revoked_at=2500)
        host_registry_succession(newer, revoked)
        lifted = self.host_registry(4000)
        with self.assertRaisesRegex(ed.Invalid, "registry-revocation-lifted"):
            host_registry_succession(revoked, lifted)


if __name__ == "__main__":
    unittest.main()
