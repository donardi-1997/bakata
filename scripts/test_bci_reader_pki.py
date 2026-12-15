"""Disposable local tests for the reader PKI pieces 1-2.

All CA/recipient material is generated here in temporary directories and
destroyed at test close. No AWS, host, Dropi or real material is touched.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

import research_reader_pki as issuer_pki
import research_reader_pki_install as host
import safe_temp_guard as temp_guard

SCRIPTS = Path(__file__).resolve().parent
NOW = issuer_pki.utcnow()


def mode_of(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def run_cli(args, cwd):
    return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True,
                          text=True, timeout=120)


class ReaderPkiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recipient = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        cls.wrong_recipient = rsa.generate_private_key(public_exponent=65537,
                                                       key_size=3072)
        cls.recipient_pin = issuer_pki.spki_sha256(cls.recipient.public_key())
        cls.wrong_pin = issuer_pki.spki_sha256(cls.wrong_recipient.public_key())

    def _vault(self, root):
        vault = root / "vault"
        pub_path = root / "recipient.pub"
        priv_path = root / "recipient.key"
        pub_path.write_bytes(cls_pub(self.recipient))
        priv_path.write_bytes(issuer_pki.key_pem(self.recipient))
        copy2 = root / "ca-envelope-copy2.json"
        receipt = issuer_pki.op_init_ca(
            vault, pub_path, self.recipient_pin, 1, "op-init-1",
            "approval-ca-1", copy2=copy2, now=NOW)
        return vault, pub_path, priv_path, copy2, receipt

    def _issued(self, root, vault, priv_path, op_id="op-issue-1", now=NOW):
        staging = root / ("staging-" + op_id)
        csr_receipt = host.generate_csr(staging, op_id, now=now)
        issued = root / ("issued-" + op_id)
        receipt = issuer_pki.op_issue(
            vault, staging / "client.csr", issued, priv_path,
            self.recipient_pin, op_id, "approval-issue-1", now=now)
        return staging, issued, csr_receipt, receipt

    # 1. init-ca -> plan/verify, restore second copy, tamper rejection ----
    def test_init_plan_verify_restore_and_tamper(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-") as td:
            root = Path(td)
            vault, _pub, priv, copy2, receipt = self._vault(root)
            self.assertEqual(receipt["state"], "READER_CA_INITIALIZED")
            self.assertEqual(receipt["envelope_copies"], 2)
            plan = issuer_pki.op_plan(vault, now=NOW)
            self.assertTrue(plan["vault_initialized"])
            verify = issuer_pki.op_verify(vault=vault, now=NOW)
            self.assertEqual(verify["ca_sha256"], receipt["ca_sha256"])
            restored = issuer_pki.op_restore_check(
                vault, copy2, priv, self.recipient_pin, now=NOW)
            self.assertEqual(restored["state"], "READER_VAULT_RESTORE_OK")
            # Tamper one byte of the ciphertext: GCM tag must reject before parse.
            env = json.loads(copy2.read_text())
            raw = bytearray(issuer_pki.base64.b64decode(env["ciphertext"]))
            raw[0] ^= 1
            env["ciphertext"] = issuer_pki.base64.b64encode(bytes(raw)).decode()
            tampered = root / "tampered.json"
            tampered.write_text(json.dumps(env))
            with self.assertRaises(ValueError):
                issuer_pki.op_restore_check(vault, tampered, priv,
                                            self.recipient_pin, now=NOW)
            # Wrong recipient pin pair.
            with self.assertRaises(ValueError):
                issuer_pki.op_restore_check(vault, copy2, priv, self.wrong_pin,
                                            now=NOW)
            self.assertFalse(os.path.lexists(root / "does-not-exist"))

    def test_cli_no_secrets_and_tamper_rejected(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-cli-") as td:
            root = Path(td)
            pub = root / "r.pub"; priv = root / "r.key"
            pub.write_bytes(cls_pub(self.recipient))
            priv.write_bytes(issuer_pki.key_pem(self.recipient))
            vault = root / "vault"
            r = run_cli([str(SCRIPTS / "research_reader_pki.py"), "init-ca",
                         "--vault", str(vault), "--recipient", str(pub),
                         "--recipient-pin", self.recipient_pin,
                         "--generation", "1", "--op-id", "op-init-1",
                         "--approval-ref", "approval-ca-1"], cwd=str(root))
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertNotIn("PRIVATE KEY", r.stdout)
            self.assertNotIn(issuer_pki.key_pem(self.recipient).decode(), r.stdout)
            r = run_cli([str(SCRIPTS / "research_reader_pki.py"), "plan",
                         "--vault", str(vault)], cwd=str(root))
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("READER_VAULT_PLAN", r.stdout)
            envp = vault / "ca-envelope.json"
            env = json.loads(envp.read_text())
            raw = bytearray(issuer_pki.base64.b64decode(env["ciphertext"]))
            raw[-1] ^= 1
            env["ciphertext"] = issuer_pki.base64.b64encode(bytes(raw)).decode()
            envp.write_text(json.dumps(env))
            r = run_cli([str(SCRIPTS / "research_reader_pki.py"), "restore-check",
                         "--vault", str(vault), "--envelope", str(envp),
                         "--decrypt-key", str(priv),
                         "--recipient-pin", self.recipient_pin], cwd=str(root))
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("PRIVATE KEY", r.stdout + r.stderr)

    # 2. csr -> issue -> verify_candidate -> install -----------------------
    def test_full_flow_and_serial_in_inventory(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-flow-") as td:
            root = Path(td)
            vault, _pub, priv, _c2, init_receipt = self._vault(root)
            staging, issued, _csr_r, receipt = self._issued(root, vault, priv)
            self.assertEqual(receipt["state"], "READER_LEAF_ISSUED")
            cand = host.verify_candidate(issued, staging, now=NOW)
            self.assertTrue(cand["pair_ok"] and cand["chain_ok"])
            self.assertEqual(cand["leaf_serial"], receipt["leaf_serial"])
            dest = root / "reader-identity"
            journal = root / "journal.json"
            out = host.publish_generation(dest, issued, staging, "op-install-1",
                                          expected_ca_pin=init_receipt["ca_sha256"],
                                          journal=journal, now=NOW)
            self.assertEqual(out["state"], "READER_GENERATION_PUBLISHED")
            self.assertEqual(out["leaf_serial"], receipt["leaf_serial"])
            inv = issuer_pki.load_inventory(vault)
            entry = issuer_pki.find_entry(inv, receipt["leaf_serial"])
            self.assertIsNotNone(entry)
            self.assertEqual(entry["state"], "issued")
            issuer_pki.mark_installed(vault, "op-issue-1", receipt["leaf_serial"],
                                      now=NOW)
            inv = issuer_pki.load_inventory(vault)
            self.assertEqual(issuer_pki.find_entry(
                inv, receipt["leaf_serial"])["state"], "installed")
            installed = host.verify_installed(
                dest, expected_ca_pin=init_receipt["ca_sha256"], now=NOW)
            self.assertTrue(installed["pair_ok"])
            self.assertEqual(host.check_expiry(dest, now=NOW)["alert_count"], 0)
            rec = host.reconcile(dest, staging=staging, journal=journal, now=NOW)
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")
            # Unique serial: a second issue differs and never collides.
            _s2, _i2, _c, receipt2 = self._issued(root, vault, priv,
                                                  op_id="op-issue-2", now=NOW)
            self.assertNotEqual(receipt2["leaf_serial"], receipt["leaf_serial"])

    def test_install_rollback_restores_previous_generation(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-rb-") as td:
            root = Path(td)
            vault, _p, priv, _c, _r = self._vault(root)
            s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-g1", now=NOW)
            dest = root / "reader-identity"
            host.publish_generation(dest, i1, s1, "op-g1", journal=root / "j.json",
                                    now=NOW)
            before = (dest / "client/client.pem").read_bytes()
            s2, i2, _c2, _r2 = self._issued(root, vault, priv, op_id="op-g2", now=NOW)

            def boom(phase):
                if phase == "dest-published":
                    raise RuntimeError("injected cut")

            with self.assertRaises(RuntimeError):
                host.publish_generation(dest, i2, s2, "op-g2",
                                        journal=root / "j2.json", now=NOW,
                                        fault=boom)
            self.assertEqual((dest / "client/client.pem").read_bytes(), before)

    # 3. Rejections ---------------------------------------------------------
    def test_rejections(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-rej-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            # Wrong CA pin.
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(vault=vault, pin=self.wrong_pin, now=NOW)
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging,
                                      expected_ca_pin=self.wrong_pin, now=NOW)
            # Controller CA as issuer: equivalent material built inline (the
            # controller module itself is POSIX-only), wrong CN pattern.
            ck = ec.generate_private_key(ec.SECP256R1())
            controller_ca = (
                x509.CertificateBuilder()
                .subject_name(issuer_pki.name(
                    "bakata-intelligence-catalog-census-controller-ca"))
                .issuer_name(issuer_pki.name(
                    "bakata-intelligence-catalog-census-controller-ca"))
                .public_key(ck.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(NOW - timedelta(seconds=120))
                .not_valid_after(NOW + timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0),
                               critical=True)
                .add_extension(x509.KeyUsage(False, False, False, False, False,
                                             True, True, False, False),
                               critical=True)
                .sign(ck, hashes.SHA256()))
            with self.assertRaises(ValueError):
                issuer_pki.validate_issuer(controller_ca, now=NOW)
            # Wrong CN in CSR.
            bad_key = ec.generate_private_key(ec.SECP256R1())
            bad_csr = (x509.CertificateSigningRequestBuilder()
                       .subject_name(issuer_pki.name("bakata-wrong-cn"))
                       .sign(bad_key, hashes.SHA256()))
            with self.assertRaises(ValueError):
                issuer_pki.validate_csr(bad_csr)
            # RSA key where ECDSA P-256 is required (CSR curve + would-be leaf).
            rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            rsa_csr = (x509.CertificateSigningRequestBuilder()
                       .subject_name(issuer_pki.name(issuer_pki.LEAF_CN))
                       .sign(rsa_key, hashes.SHA256()))
            with self.assertRaises(ValueError):
                issuer_pki.validate_csr(rsa_csr)
            # Leaf with <30 useful days at verification time.
            leaf = x509.load_pem_x509_certificate(
                (issued / "leaf.pem").read_bytes())
            ca = x509.load_pem_x509_certificate((issued / "ca.pem").read_bytes())
            _s, leaf_end = issuer_pki.validity(leaf)
            with self.assertRaises(ValueError):
                issuer_pki.validate_leaf(leaf, ca, now=leaf_end - timedelta(days=10))
            # Pair mismatch (other candidate key).
            other = ec.generate_private_key(ec.SECP256R1())
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging, now=NOW, key_override=other)
            # Duplicate serial guard: existing serials are never re-drawn.
            inv = issuer_pki.load_inventory(vault)
            drawn = {issuer_pki.random_unique_serial(inv) for _ in range(5)}
            existing = {int(e["serial"], 16) for e in inv["entries"]}
            self.assertFalse(drawn & existing)
            self.assertEqual(len(drawn), 5)

    # 4. Revoke + CRL -------------------------------------------------------
    def test_revoke_crl_rejects_revoked_accepts_current(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-crl-") as td:
            root = Path(td)
            vault, _p, priv, _c, _r = self._vault(root)
            _s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-old", now=NOW)
            _s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-new", now=NOW)
            issuer_pki.op_revoke(vault, r1["leaf_serial"], "superseded", priv,
                                 self.recipient_pin, "op-revoke-1",
                                 "approval-revoke-1", now=NOW)
            crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            ca = x509.load_pem_x509_certificate((vault / "ca.pem").read_bytes())
            self.assertEqual(issuer_pki.validate_crl(crl, ca, now=NOW), 2)
            old_leaf = x509.load_pem_x509_certificate((i1 / "leaf.pem").read_bytes())
            with self.assertRaises(ValueError):
                issuer_pki.validate_leaf(old_leaf, ca, now=NOW, crl=crl)
            new_leaf = x509.load_pem_x509_certificate((i2 / "leaf.pem").read_bytes())
            info = issuer_pki.validate_leaf(new_leaf, ca, now=NOW, crl=crl)
            self.assertEqual(info["crl_number"], 2)
            self.assertFalse(info["revoked"])

    # 5. Permissions / symlink / no secrets --------------------------------
    @unittest.skipUnless(os.name == "posix", "POSIX modes")
    def test_permissions_and_symlink_rejection(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-perm-") as td:
            root = Path(td)
            vault, _p, priv, _c, _r = self._vault(root)
            self.assertEqual(mode_of(vault), 0o700)
            self.assertEqual(mode_of(vault / "ca.pem"), 0o400)
            self.assertEqual(mode_of(vault / "inventory.json"), 0o600)
            self.assertEqual(mode_of(vault / "ca-envelope.json"), 0o600)
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            self.assertEqual(mode_of(staging), 0o700)
            self.assertEqual(mode_of(staging / "client.key"), 0o400)
            dest = root / "reader-identity"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=root / "j.json", now=NOW)
            self.assertEqual(mode_of(dest), 0o700)
            self.assertEqual(mode_of(dest / "client"), 0o700)
            self.assertEqual(mode_of(dest / "client/client.key"), 0o400)
            self.assertEqual(mode_of(dest / "client/client.pem"), 0o400)
            self.assertEqual(mode_of(dest / "ca.pem"), 0o400)
            # Symlink in a material path is rejected on read.
            link = root / "link.pem"
            try:
                os.symlink(vault / "ca.pem", link)
            except OSError:
                self.skipTest("symlink creation not permitted")
            vault2 = root / "vault2"
            issuer_pki.ensure_private_dir(vault2)
            os.symlink(vault / "ca.pem", vault2 / "ca.pem")
            with self.assertRaises(ValueError):
                issuer_pki.load_ca(vault2)

    def test_no_secret_material_in_receipts(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sec-") as td:
            root = Path(td)
            vault, _p, priv, _c, receipt = self._vault(root)
            blob = json.dumps(receipt)
            self.assertNotIn("PRIVATE KEY", blob)
            self.assertNotIn(issuer_pki.key_pem(self.recipient).decode(), blob)
            staging, issued, csr_receipt, issue_receipt = self._issued(
                root, vault, priv)
            for doc in (csr_receipt, issue_receipt):
                self.assertNotIn("PRIVATE KEY", json.dumps(doc))
            self.assertNotIn("PRIVATE KEY",
                             (issued / "receipt.json").read_text())
            # Retire removes the installed key entirely.
            dest = root / "reader-identity"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=root / "j.json", now=NOW)
            out = host.retire(dest, "op-retire-1", now=NOW)
            self.assertEqual(out["state"], "READER_GENERATION_RETIRED")
            self.assertFalse(os.path.lexists(dest))

    def test_lost_staging_reconciles_without_regeneration(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-lost-") as td:
            root = Path(td)
            vault, _p, priv, _c, _r = self._vault(root)
            staging, issued, _cr, _receipt = self._issued(root, vault, priv)
            # Existing staging blocks silent regeneration of the same identity.
            with self.assertRaises(ValueError):
                host.generate_csr(staging, "op-issue-1", now=NOW)
            # Lost candidate key: verify fails closed; reconcile reports it.
            temp_guard.safe_unlink_regular_file(
                staging / "client.key", expected_parent=staging,
                expected_name="client.key")
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging, now=NOW)
            rec = host.reconcile(root / "reader-identity", staging=staging,
                                 now=NOW)
            self.assertIn(rec["state"], ("READER_STAGING_LOST_OR_PENDING",
                                         "READER_NO_INSTALL"))
            self.assertEqual(rec["aws_calls"], 0)

    # 6. Safe-cleanup guard regression (worktree-wipe incident) ------------
    def test_safe_cleanup_guard_rejects_dangerous_paths(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-guard-") as td:
            root = Path(td)
            witness = root / "WORKING.txt"
            witness.write_text("keep-me")

            def intact():
                self.assertEqual(witness.read_text(), "keep-me")
                self.assertTrue(
                    (SCRIPTS / "test_bci_reader_pki.py").exists())

            # (a) Empty / None / degenerate variable values.
            for bad in (None, "", "   ", ".", "..", "../escape"):
                with self.assertRaises(temp_guard.UnsafeCleanupPath):
                    temp_guard.safe_rmtree(bad)
                intact()
            # (b) Simulated worktree root inside the temp prefix: a .git
            # marker makes its own root undeletable by the guard.
            simrepo = root / "sim-worktree"
            (simrepo / ".git").mkdir(parents=True)
            repo_witness = simrepo / "WORKING.txt"
            repo_witness.write_text("simrepo-keep")
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.safe_rmtree(simrepo)
            self.assertEqual(repo_witness.read_text(), "simrepo-keep")
            # (c) A worktree root and every ancestor of it.
            branch = root / "lca"
            wt = branch / "mid" / "wt"
            (wt / ".git").mkdir(parents=True)
            wt_witness = wt / "WORKING.txt"
            wt_witness.write_text("wt-keep")
            for target in (wt, branch / "mid", branch):
                with self.assertRaises(temp_guard.UnsafeCleanupPath):
                    temp_guard.safe_rmtree(target)
                self.assertEqual(wt_witness.read_text(), "wt-keep")
            intact()
            # Real repository root and its parent (incident class).
            real_root = SCRIPTS.parent
            for target in (real_root, real_root.parent):
                with self.assertRaises(temp_guard.UnsafeCleanupPath):
                    temp_guard.safe_rmtree(target)
                intact()
            # (d) Missing sentinel, stolen sentinel, name-edited sentinel.
            manual = root / "manual-no-sentinel"
            manual.mkdir()
            manual_witness = manual / "WORKING.txt"
            manual_witness.write_text("manual-keep")
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.safe_rmtree(manual)
            self.assertEqual(manual_witness.read_text(), "manual-keep")
            legit = temp_guard.make_exclusive_temp_dir(
                prefix="bk-reader-pki-stolen-src-")
            (legit / "WORKING.txt").write_text("legit-keep")
            victim = root / "victim-stolen"
            victim.mkdir()
            victim_witness = victim / "WORKING.txt"
            victim_witness.write_text("victim-keep")
            stolen_text = (legit / temp_guard.SENTINEL_NAME).read_text()
            (victim / temp_guard.SENTINEL_NAME).write_text(stolen_text)
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.safe_rmtree(victim)
            self.assertEqual(victim_witness.read_text(), "victim-keep")
            (victim / temp_guard.SENTINEL_NAME).write_text(
                stolen_text.replace(legit.name, victim.name))
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.safe_rmtree(victim)
            self.assertEqual(victim_witness.read_text(), "victim-keep")
            temp_guard.safe_rmtree(legit)
            self.assertFalse(os.path.lexists(legit))
            intact()
            # (f) `..` escapes and the system temp root itself.
            temp_root = Path(tempfile.gettempdir()).resolve()
            for target in (root / "sub" / ".." / ".." / "..",
                           temp_root / "bk-anything" / "..",
                           temp_root):
                with self.assertRaises(temp_guard.UnsafeCleanupPath):
                    temp_guard.safe_rmtree(target)
                intact()
                self.assertTrue(temp_root.is_dir())
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.assert_safe_cleanup_path(real_root)
            intact()

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_safe_cleanup_guard_symlink_escape_and_happy_path(self):
        with temp_guard.exclusive_temp_dir(
                prefix="bk-reader-pki-guard-sym-") as td:
            root = Path(td)
            outside = root / "outside-victim"
            outside.mkdir()
            outside_witness = outside / "WORKING.txt"
            outside_witness.write_text("outside-keep")
            link = root / "escape-link"
            try:
                os.symlink(outside, link, target_is_directory=True)
            except OSError:
                self.skipTest("symlink creation not permitted")
            # (e) Symlink root itself and a path through the symlink.
            for target in (link, link / "WORKING.txt"):
                with self.assertRaises(temp_guard.UnsafeCleanupPath):
                    temp_guard.safe_rmtree(target)
                self.assertEqual(outside_witness.read_text(), "outside-keep")
            # (g) Happy path: the owned tree goes whole, symlink targets
            # and sibling owned trees stay intact.
            owned = temp_guard.make_exclusive_temp_dir(
                prefix="bk-reader-pki-guard-happy-")
            (owned / "nested").mkdir()
            (owned / "nested" / "f.txt").write_text("gone")
            os.symlink(outside_witness, owned / "ext-file-link")
            os.symlink(outside, owned / "ext-dir-link",
                       target_is_directory=True)
            sibling = temp_guard.make_exclusive_temp_dir(
                prefix="bk-reader-pki-guard-sib-")
            (sibling / "keep.txt").write_text("sibling-keep")
            temp_guard.safe_rmtree(owned)
            self.assertFalse(os.path.lexists(owned))
            self.assertEqual(outside_witness.read_text(), "outside-keep")
            self.assertEqual((sibling / "keep.txt").read_text(),
                             "sibling-keep")
            temp_guard.safe_rmtree(sibling)
            self.assertFalse(os.path.lexists(sibling))


def cls_pub(key):
    return key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo)


if __name__ == "__main__":
    unittest.main()
