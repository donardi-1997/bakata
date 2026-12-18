"""Offline tests for the four-identity Ed25519 key ceremony and custody.

Every generated key lives only in a temporary directory for the duration
of one test and the custody passphrases are injected through the module API.
No AWS, network, host, real custody or persistent key material is touched.
"""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import offline_key_ceremony as key_ceremony  # noqa: E402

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
FAR_FUTURE = 4102444800


def host_registry_succession(previous_raw, new_raw):
    """Run the Host runtime's registry succession rule."""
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
        self.out = self.root / "ceremony"

    def run_ceremony(self, passphrases=None, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return key_ceremony.ceremony(
                self.out, passphrases=dict(passphrases or PASSPHRASES),
                **kwargs)

    def fresh(self, name):
        self.out = self.root / name
        self.run_ceremony()
        return self.out

    def custody_path(self, purpose, out=None):
        return (out or self.out) / key_ceremony.CUSTODY_SUBDIR / purpose \
            / key_ceremony.CUSTODY_FILE

    def payload(self, purpose):
        return json.loads(self.custody_path(purpose).read_bytes())

    def material(self, purpose, passphrase=None):
        payload = self.payload(purpose)
        kdf = payload["kdf"]
        key = key_ceremony._derive(
            passphrase or PASSPHRASES[purpose],
            base64.b64decode(kdf["salt_b64"]), kdf["iterations"])
        return json.loads(Fernet(key).decrypt(payload["token"].encode("ascii")))

    def rewrite_custody(self, purpose, *, mutate_payload=None,
                        mutate_material=None):
        payload = self.payload(purpose)
        kdf = payload["kdf"]
        key = key_ceremony._derive(
            PASSPHRASES[purpose], base64.b64decode(kdf["salt_b64"]),
            kdf["iterations"])
        material = self.material(purpose)
        if mutate_material is not None:
            mutate_material(material)
        payload["token"] = Fernet(key).encrypt(
            json.dumps(material, sort_keys=True).encode()).decode("ascii")
        if mutate_payload is not None:
            mutate_payload(payload)
        self.custody_path(purpose).write_bytes(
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

    def verify(self, passphrases=None, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            key_ceremony.verify_restore(
                self.out, passphrases=dict(passphrases or PASSPHRASES),
                **kwargs)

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
                "revoked_at": revoked_at if item["purpose"] == OWNER else None,
            })
        return envelope.canonical({"schema": ed.REGISTRY_SCHEMA,
                                   "updated_at": updated_at, "keys": entries})

    # -- purposes (Host registry contract) --------------------------------

    def test_purposes_match_host_registry_contract(self):
        self.assertEqual(set(key_ceremony.PURPOSES), set(ed.PURPOSES))
        self.assertEqual(len(key_ceremony.PURPOSES), 4)
        self.assertIn(OBSERVER, key_ceremony.PURPOSES)
        self.assertIn(HOST, key_ceremony.PURPOSES)
        for legacy in ("owner", "verifier", "observer"):
            self.assertNotIn(legacy, key_ceremony.PURPOSES)

    # -- ceremony: split custody ------------------------------------------

    def test_ceremony_writes_one_custody_file_per_identity(self):
        result = self.run_ceremony()
        self.assertEqual(set(result["custody"]), set(key_ceremony.PURPOSES))
        self.assertEqual(len({str(path) for path in result["custody"].values()}),
                         4)
        public_raw = (self.out / key_ceremony.PUBLIC_FILE).read_bytes()
        sums_raw = (self.out / key_ceremony.SUMS_FILE).read_bytes()
        public = json.loads(public_raw)
        self.assertEqual(public["schema"], key_ceremony.SCHEMA_PUB)
        self.assertEqual([entry["purpose"] for entry in public["keys"]],
                         list(key_ceremony.PURPOSES))
        self.assertEqual(sums_raw.decode("ascii").split(),
                         [hashlib.sha256(public_raw).hexdigest(),
                          key_ceremony.PUBLIC_FILE])
        self.assertEqual(len({entry["public_key_b64"]
                              for entry in public["keys"]}), 4)
        secrets_by_purpose = {}
        for purpose in key_ceremony.PURPOSES:
            directory = result["custody"][purpose]
            self.assertEqual([item.name for item in directory.iterdir()],
                             [key_ceremony.CUSTODY_FILE])
            payload = self.payload(purpose)
            self.assertEqual(payload["purpose"], purpose)
            material = self.material(purpose)
            self.assertEqual(material["purpose"], purpose)
            secrets_by_purpose[purpose] = \
                material["private_raw_b64"].encode("ascii")
        for purpose, secret in secrets_by_purpose.items():
            self.assertNotIn(secret, public_raw)
            self.assertNotIn(secret, sums_raw)
            for other in key_ceremony.PURPOSES:
                self.assertNotIn(secret, self.custody_path(other).read_bytes())
        for entry in public["keys"]:
            raw = base64.b64decode(entry["public_key_b64"], validate=True)
            self.assertEqual(entry["fingerprint_sha256"],
                             hashlib.sha256(raw).hexdigest())
            self.assertEqual(
                entry["key_id"],
                ed.key_id_for(entry["purpose"],
                              base64.urlsafe_b64encode(raw)
                              .rstrip(b"=").decode("ascii")))
        self.assertEqual(len(set(secrets_by_purpose.values())), 4)

    def test_every_identity_needs_a_distinct_passphrase(self):
        shared = dict(PASSPHRASES)
        shared[OBSERVER] = PASSPHRASES[HOST]
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "must differ: custody is per identity"):
            self.run_ceremony(shared)
        self.assertFalse(self.out.exists())
        single = {purpose: PASSPHRASES[OWNER]
                  for purpose in key_ceremony.PURPOSES}
        with self.assertRaises(key_ceremony.CeremonyError):
            self.run_ceremony(single)
        self.assertFalse(self.out.exists())
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "one passphrase per identity"):
            self.run_ceremony({OWNER: PASSPHRASES[OWNER]})

    def test_passphrase_entropy_is_enforced_per_identity(self):
        for weak in ("short", "            ", "aaaaaaaaaaaa",
                     "abababababab"):
            with self.subTest(passphrase=weak):
                broken = dict(PASSPHRASES)
                broken[OBSERVER] = weak
                with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                            OBSERVER):
                    self.run_ceremony(broken)
        self.assertFalse(self.out.exists())

    def test_custody_files_are_private_and_never_overwritten(self):
        self.run_ceremony()
        if os.name == "posix":
            for purpose in key_ceremony.PURPOSES:
                self.assertEqual(
                    stat.S_IMODE(self.custody_path(purpose).stat().st_mode),
                    0o600)
        before = {purpose: self.custody_path(purpose).read_bytes()
                  for purpose in key_ceremony.PURPOSES}
        public_before = (self.out / key_ceremony.PUBLIC_FILE).read_bytes()
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "refusing to overwrite"):
            self.run_ceremony()
        for purpose, raw in before.items():
            self.assertEqual(self.custody_path(purpose).read_bytes(), raw)
        self.assertEqual((self.out / key_ceremony.PUBLIC_FILE).read_bytes(),
                         public_before)

    def test_public_bundle_is_never_overwritten_and_failure_rolls_back(self):
        self.out.mkdir()
        (self.out / key_ceremony.PUBLIC_FILE).write_bytes(b"sentinel")
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "refusing to overwrite existing "
                                    "public-keys.json"):
            self.run_ceremony()
        self.assertEqual((self.out / key_ceremony.PUBLIC_FILE).read_bytes(),
                         b"sentinel")
        self.assertFalse((self.out / key_ceremony.CUSTODY_SUBDIR).exists())

        self.out = self.root / "partial"
        host = self.custody_path(HOST)
        host.parent.mkdir(parents=True)
        host.write_bytes(b"sentinel")
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "refusing to overwrite"):
            self.run_ceremony()
        self.assertEqual(host.read_bytes(), b"sentinel")
        self.assertFalse(self.custody_path(OWNER).exists())
        self.assertFalse((self.out / key_ceremony.PUBLIC_FILE).exists())

    def test_write_failure_removes_everything_it_created(self):
        real = key_ceremony._write_new
        calls = []

        def flaky(path, raw, mode):
            calls.append(path)
            if len(calls) == 3:
                raise key_ceremony.CeremonyError("cannot write injected")
            return real(path, raw, mode)

        with mock.patch.object(key_ceremony, "_write_new", flaky):
            with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                        "cannot write injected"):
                self.run_ceremony()
        self.assertFalse(self.out.exists())

    def test_legacy_three_key_evidence_is_never_touched(self):
        legacy = self.root / "evidence-3key"
        legacy.mkdir()
        files = {key_ceremony.LEGACY_CUSTODY_FILE: b"legacy-ciphertext",
                 key_ceremony.PUBLIC_FILE: b'{"schema":"bakata-public-keys-v1"}',
                 key_ceremony.SUMS_FILE: b"digest  public-keys.json\n"}
        for name, raw in files.items():
            (legacy / name).write_bytes(raw)
        self.out = legacy
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "refusing to overwrite existing "
                                    "private-keys.enc"):
            self.run_ceremony()
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "legacy three-key custody is evidence"):
            key_ceremony.open_custody(legacy, OWNER, PASSPHRASES[OWNER],
                                      {OWNER: b"\0" * 32})
        for name, raw in files.items():
            self.assertEqual((legacy / name).read_bytes(), raw)
        self.assertEqual(sorted(item.name for item in legacy.iterdir()),
                         sorted(files))
        # a new ceremony in a NEW directory leaves the evidence untouched
        self.out = self.root / "new-4key"
        self.run_ceremony()
        for name, raw in files.items():
            self.assertEqual((legacy / name).read_bytes(), raw)

    def test_legacy_three_key_public_bundle_is_rejected(self):
        self.run_ceremony()

        def mutate(public):
            public["schema"] = "bakata-public-keys-v1"
            public["keys"] = [entry for entry in public["keys"]
                              if entry["purpose"] != OBSERVER]

        self.rewrite_public(mutate)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: invalid public-keys.json"):
            self.verify()

        def three(public):
            public["schema"] = key_ceremony.SCHEMA_PUB

        self.rewrite_public(three)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "missing purposes"):
            self.verify()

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

    def test_custody_dir_inside_git_worktree_is_refused(self):
        repository = self.root / "repository"
        (repository / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "git worktree"):
            self.run_ceremony(custody_dirs={HOST: repository / "host"})
        self.assertFalse((repository / "host").exists())
        self.assertFalse(self.out.exists())

    # -- layout: owner outside the sandbox, services get only theirs ------

    def test_owner_custody_goes_outside_the_sandbox(self):
        sandbox = self.root / "sandbox"
        owner_disk = self.root / "disk-d" / "owner"
        self.out = sandbox / "ceremony"
        result = self.run_ceremony(
            custody_dirs={OWNER: owner_disk},
            forbid_owner_under=[sandbox])
        self.assertEqual(result["custody"][OWNER], owner_disk)
        self.assertTrue((owner_disk / key_ceremony.CUSTODY_FILE).exists())
        self.assertFalse(self.custody_path(OWNER).exists())
        # nothing under the sandbox decrypts to the owner key
        for item in sandbox.rglob(key_ceremony.CUSTODY_FILE):
            self.assertNotEqual(json.loads(item.read_bytes())["purpose"],
                                OWNER)
        self.verify(custody_dirs={OWNER: owner_disk})

        self.out = self.root / "sandbox2" / "ceremony"
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "owner custody must stay outside"):
            self.run_ceremony(forbid_owner_under=[self.root / "sandbox2"])
        self.assertFalse(self.out.exists())

    def test_each_service_receives_only_its_own_custody(self):
        self.run_ceremony()
        for purpose in key_ceremony.PURPOSES:
            service = self.root / ("service-" + purpose)
            service.mkdir()
            shutil.copy(self.custody_path(purpose),
                        service / key_ceremony.CUSTODY_FILE)
            # public bundle + its own directory are enough for that identity
            self.verify(custody_dirs={purpose: service}, only=[purpose])
            blob = (service / key_ceremony.CUSTODY_FILE).read_bytes()
            for other in key_ceremony.PURPOSES:
                if other != purpose:
                    secret = self.material(other)["private_raw_b64"]
                    self.assertNotIn(secret.encode("ascii"), blob)

    def test_custody_directories_must_be_separate_and_known(self):
        shared = self.root / "shared"
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "separate and not nested"):
            self.run_ceremony(custody_dirs={OBSERVER: shared, HOST: shared})
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "separate and not nested"):
            self.run_ceremony(custody_dirs={OWNER: shared,
                                            HOST: shared / "inner"})
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "unknown purpose"):
            self.run_ceremony(custody_dirs={"observer": shared})
        self.assertFalse(self.out.exists())

    def test_cli_asks_one_passphrase_per_identity(self):
        owner_disk = self.root / "disk-d" / "owner"
        answers = []
        for purpose in key_ceremony.PURPOSES:
            answers.extend([PASSPHRASES[purpose], PASSPHRASES[purpose]])
        with mock.patch("offline_key_ceremony.getpass.getpass",
                        side_effect=answers) as prompt:
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                key_ceremony.main(["--out", str(self.out),
                                   "--custody-dir",
                                   "%s=%s" % (OWNER, owner_disk)])
        self.assertEqual(prompt.call_count, 8)
        for call in prompt.call_args_list:
            for passphrase in PASSPHRASES.values():
                self.assertNotIn(passphrase, call.args[0])
        for passphrase in PASSPHRASES.values():
            self.assertNotIn(passphrase, printed.getvalue())
        self.assertTrue((owner_disk / key_ceremony.CUSTODY_FILE).exists())

        verify_answers = [PASSPHRASES[OWNER]]
        with mock.patch("offline_key_ceremony.getpass.getpass",
                        side_effect=verify_answers) as prompt:
            with contextlib.redirect_stdout(io.StringIO()):
                key_ceremony.main(["--out", str(self.out), "--verify-restore",
                                   "--only", OWNER, "--custody-dir",
                                   "%s=%s" % (OWNER, owner_disk)])
        self.assertEqual(prompt.call_count, 1)

        with self.assertRaises(SystemExit):
            key_ceremony.main(["--out", str(self.out), "--custody-dir",
                               "owner-authorization"])

    # -- restore ----------------------------------------------------------

    def test_restore_roundtrip_all_four(self):
        self.run_ceremony()
        self.verify()

    def test_restore_rejects_tampered_sums(self):
        self.run_ceremony()
        (self.out / key_ceremony.SUMS_FILE).write_text(
            "0" * 64 + "  " + key_ceremony.PUBLIC_FILE + "\n", encoding="ascii")
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: .*digest mismatch"):
            self.verify()

    def test_restore_rejects_public_key_not_matching_fingerprint(self):
        self.run_ceremony()

        def mutate(public):
            public["keys"][0]["fingerprint_sha256"] = "0" * 64

        self.rewrite_public(mutate)
        with self.assertRaisesRegex(
                key_ceremony.CeremonyError,
                "RESTORE FAILED: public key does not match fingerprint"):
            self.verify()

    def test_restore_rejects_private_public_mismatch(self):
        self.run_ceremony()

        def mutate(material):
            material["public_raw_b64"] = self.material(HOST)["public_raw_b64"]

        self.rewrite_custody(OBSERVER, mutate_material=mutate)
        with self.assertRaisesRegex(
                key_ceremony.CeremonyError,
                "RESTORE FAILED: custody public key does not match"):
            self.verify()

    def test_restore_rejects_published_key_not_derived_from_private(self):
        self.run_ceremony()
        replacement = self.material(HOST)["public_raw_b64"]

        def mutate_public(public):
            for entry in public["keys"]:
                if entry["purpose"] == OBSERVER:
                    entry["public_key_b64"] = replacement
                    entry["fingerprint_sha256"] = hashlib.sha256(
                        base64.b64decode(replacement)).hexdigest()

        self.rewrite_public(mutate_public)
        # the same bytes under two purposes is refused before any decrypt
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "reused under another purpose"):
            self.verify()

    def test_restore_rejects_kdf_out_of_bounds(self):
        self.fresh("iterations")

        def bad_iterations(payload):
            payload["kdf"]["iterations"] = 1

        self.rewrite_custody(OWNER, mutate_payload=bad_iterations)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: kdf iterations"):
            self.verify()

        self.fresh("name")

        def bad_name(payload):
            payload["kdf"]["name"] = "scrypt"

        self.rewrite_custody(OWNER, mutate_payload=bad_name)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: unsupported kdf"):
            self.verify()

    def test_restore_rejects_wrong_passphrase(self):
        self.run_ceremony()
        wrong = dict(PASSPHRASES)
        wrong[OBSERVER] = "another correct horse battery"
        with self.assertRaisesRegex(
                key_ceremony.CeremonyError,
                "RESTORE FAILED: wrong passphrase or corrupted custody file"):
            self.verify(wrong)

    def test_restore_rejects_malformed_custody(self):
        self.run_ceremony()
        self.custody_path(VERIFIER).write_bytes(b"not-json")
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "RESTORE FAILED: invalid JSON"):
            self.verify()

    def test_restore_rejects_extra_or_missing_material_fields(self):
        self.run_ceremony()

        def mutate(material):
            material["extra"] = "x"

        self.rewrite_custody(OWNER, mutate_material=mutate)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "invalid custody entry for " + OWNER):
            self.verify()

    # -- negative: independence, cross access, substitution ---------------

    def test_same_key_under_another_purpose_is_rejected_everywhere(self):
        self.run_ceremony()
        host_public = self.material(HOST)["public_raw_b64"]
        host_private = self.material(HOST)["private_raw_b64"]

        # (1) the runtime registry refuses one key under two purposes
        registry = json.loads(self.host_registry(1000))
        host = next(item for item in registry["keys"]
                    if item["purpose"] == HOST)
        clone = dict(host)
        clone["purpose"] = OBSERVER
        clone["key_id"] = ed.key_id_for(OBSERVER, host["public_key"])
        registry["keys"] = [item for item in registry["keys"]
                            if item["purpose"] != OBSERVER] + [clone]
        with self.assertRaisesRegex(ed.Invalid, "reused-public-key"):
            ed.Registry.from_document(envelope.canonical(registry))

        # (2) the published bundle refuses it before touching custody
        def mutate_public(public):
            for entry in public["keys"]:
                if entry["purpose"] == OBSERVER:
                    entry["public_key_b64"] = host_public
                    entry["fingerprint_sha256"] = hashlib.sha256(
                        base64.b64decode(host_public)).hexdigest()

        self.rewrite_public(mutate_public)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "reused under another purpose"):
            key_ceremony.load_published(self.out)

        # (3) a custody file holding the host key under the observer label
        #     is bound to the published observer key and fails
        self.fresh("reuse-custody")

        def mutate_material(material):
            material["private_raw_b64"] = host_private
            material["public_raw_b64"] = host_public

        self.rewrite_custody(OBSERVER, mutate_material=mutate_material)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "custody public key does not match|"
                                    "fingerprint mismatch"):
            self.verify()

    def test_cross_access_passphrase_never_opens_another_identity(self):
        self.run_ceremony()
        published = key_ceremony.load_published(self.out)
        for target in key_ceremony.PURPOSES:
            for holder in key_ceremony.PURPOSES:
                if holder == target:
                    key_ceremony.open_custody(
                        self.custody_path(target).parent, target,
                        PASSPHRASES[holder], published)
                    continue
                with self.subTest(target=target, holder=holder):
                    with self.assertRaisesRegex(
                            key_ceremony.CeremonyError,
                            "wrong passphrase or corrupted custody file"):
                        key_ceremony.open_custody(
                            self.custody_path(target).parent, target,
                            PASSPHRASES[holder], published)

    def test_identity_substitution_is_rejected(self):
        self.run_ceremony()
        published = key_ceremony.load_published(self.out)
        host_file = self.custody_path(HOST).read_bytes()

        # observer slot filled with the host-identity custody, even with the
        # host-identity passphrase: label and encrypted purpose refuse it
        for victim in (OBSERVER, OWNER, VERIFIER):
            with self.subTest(victim=victim):
                slot = self.root / ("slot-" + victim)
                slot.mkdir()
                (slot / key_ceremony.CUSTODY_FILE).write_bytes(host_file)
                for passphrase in PASSPHRASES.values():
                    with self.assertRaises(key_ceremony.CeremonyError):
                        key_ceremony.open_custody(slot, victim, passphrase,
                                                  published)
                with self.assertRaisesRegex(
                        key_ceremony.CeremonyError,
                        "custody file does not belong to " + victim):
                    key_ceremony.open_custody(slot, victim, PASSPHRASES[HOST],
                                              published)

        # the observer custody presented as host-identity or owner
        observer_file = self.custody_path(OBSERVER).read_bytes()
        for victim in (HOST, OWNER):
            with self.subTest(observer_as=victim):
                slot = self.root / ("observer-as-" + victim)
                slot.mkdir()
                (slot / key_ceremony.CUSTODY_FILE).write_bytes(observer_file)
                with self.assertRaisesRegex(
                        key_ceremony.CeremonyError,
                        "custody file does not belong to " + victim):
                    key_ceremony.open_custody(
                        slot, victim, PASSPHRASES[OBSERVER], published)

        # relabel only the clear purpose: the encrypted purpose still wins
        relabelled = json.loads(host_file)
        relabelled["purpose"] = OBSERVER
        slot = self.root / "relabelled"
        slot.mkdir()
        (slot / key_ceremony.CUSTODY_FILE).write_bytes(
            json.dumps(relabelled, sort_keys=True).encode())
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "custody file does not belong to "
                                    + OBSERVER):
            key_ceremony.open_custody(slot, OBSERVER, PASSPHRASES[HOST],
                                      published)

        # a forger who owns the host passphrase re-seals the host key with an
        # observer label: the published observer key refuses it
        host_material = self.material(HOST)
        forged = key_ceremony._seal(
            OBSERVER, base64.b64decode(host_material["private_raw_b64"]),
            base64.b64decode(host_material["public_raw_b64"]),
            PASSPHRASES[HOST])
        slot = self.root / "forged"
        slot.mkdir()
        (slot / key_ceremony.CUSTODY_FILE).write_bytes(forged)
        with self.assertRaisesRegex(key_ceremony.CeremonyError,
                                    "fingerprint mismatch for " + OBSERVER):
            key_ceremony.open_custody(slot, OBSERVER, PASSPHRASES[HOST],
                                      published)

    # -- ceremony artifact bound to the anti-rollback registry ------------

    def test_ceremony_registry_is_bound_to_anti_rollback(self):
        self.run_ceremony()
        old = self.host_registry(1000)
        parsed = ed.Registry.from_document(old)
        self.assertEqual({entry.purpose for entry in parsed.keys.values()},
                         set(key_ceremony.PURPOSES))
        self.assertEqual(len(parsed.keys), 4)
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
