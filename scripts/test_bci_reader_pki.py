"""Disposable local tests for the reader PKI pieces 1-2.

All CA/recipient material is generated here in temporary directories and
destroyed at test close. No AWS, host, Dropi or real material is touched.
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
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


def _posix_owner():
    if os.name == "posix":
        return {"expected_uid": os.getuid(), "expected_gid": os.getgid()}
    return {}


def cand_kw(pin, crl=1):
    kw = {"expected_ca_pin": pin, "expected_crl_number": crl}
    kw.update(_posix_owner())
    return kw


def dest_kw(root, dest, pin, crl=1):
    kw = cand_kw(pin, crl)
    kw["expected_dest"] = dest
    if os.name == "posix":
        kw["ancestor_root"] = root
    return kw


def rec_kw(dest, pin, crl=1):
    return {"expected_ca_pin": pin, "expected_crl_number": crl,
            "expected_dest": dest}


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

    def _pin_of(self, vault):
        return issuer_pki.load_inventory(vault)["ca_sha256"]

    def _issued(self, root, vault, priv_path, op_id="op-issue-1", now=NOW,
                fault=None, expected_crl_number=None,
                expected_ledger_sha256=None):
        staging = root / ("staging-" + op_id)
        csr_receipt = host.generate_csr(staging, op_id, now=now)
        issued = root / ("issued-" + op_id)
        inv = issuer_pki.load_inventory(vault)
        # Adjustment 1: issue/rotate always pin a CRL floor. By default
        # the helper pins the vault's current CRL number (the operator's
        # known-good floor); tests may pin a higher floor explicitly.
        floor = inv["crl_number"] if expected_crl_number is None \
            else expected_crl_number
        receipt = issuer_pki.op_issue(
            vault, staging / "client.csr", issued, priv_path,
            self.recipient_pin, op_id, "approval-issue-1", now=now,
            expected_ca_pin=inv["ca_sha256"],
            expected_crl_number=floor,
            expected_ledger_sha256=expected_ledger_sha256,
            fault=fault or (lambda phase: None))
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
            verify = issuer_pki.op_verify(
                vault=vault, pin=receipt["ca_sha256"],
                expected_crl_number=1, now=NOW)
            self.assertEqual(verify["ca_sha256"], receipt["ca_sha256"])
            restored = issuer_pki.op_restore_check(
                vault, copy2, priv, self.recipient_pin, now=NOW,
                expected_ca_pin=receipt["ca_sha256"],
                expected_crl_number=1)
            self.assertEqual(restored["state"], "READER_VAULT_RESTORE_OK")
            self.assertEqual(restored["crl_number"], 1)
            self.assertIn("ledger_sha256", restored)
            # Tamper one byte of the ciphertext: GCM tag must reject before parse.
            env = json.loads(copy2.read_text())
            raw = bytearray(issuer_pki.base64.b64decode(env["ciphertext"]))
            raw[0] ^= 1
            env["ciphertext"] = issuer_pki.base64.b64encode(bytes(raw)).decode()
            tampered = root / "tampered.json"
            tampered.write_text(json.dumps(env))
            with self.assertRaises(ValueError):
                issuer_pki.op_restore_check(
                    vault, tampered, priv, self.recipient_pin, now=NOW,
                    expected_ca_pin=receipt["ca_sha256"],
                    expected_crl_number=1)
            # Wrong recipient pin pair.
            with self.assertRaises(ValueError):
                issuer_pki.op_restore_check(
                    vault, copy2, priv, self.wrong_pin, now=NOW,
                    expected_ca_pin=receipt["ca_sha256"],
                    expected_crl_number=1)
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
            init_out = json.loads(r.stdout)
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
                         "--recipient-pin", self.recipient_pin,
                         "--expected-ca-pin", init_out["ca_sha256"],
                         "--expected-crl-number", "1"], cwd=str(root))
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("PRIVATE KEY", r.stdout + r.stderr)

    # 2. csr -> issue -> verify_candidate -> install -----------------------
    def test_full_flow_and_serial_in_inventory(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-flow-") as td:
            root = Path(td)
            vault, _pub, priv, _c2, init_receipt = self._vault(root)
            staging, issued, _csr_r, receipt = self._issued(root, vault, priv)
            self.assertEqual(receipt["state"], "READER_LEAF_ISSUED")
            cand = host.verify_candidate(
                issued, staging, now=NOW,
                **cand_kw(init_receipt["ca_sha256"], crl=receipt["crl_number"]))
            self.assertTrue(cand["pair_ok"] and cand["chain_ok"])
            self.assertEqual(cand["leaf_serial"], receipt["leaf_serial"])
            dest = root / "reader-identity"
            journal = root / "journal.json"
            out = host.publish_generation(
                dest, issued, staging, "op-install-1", journal=journal,
                now=NOW,
                **dest_kw(root, dest, init_receipt["ca_sha256"],
                          crl=receipt["crl_number"]))
            self.assertEqual(out["state"], "READER_GENERATION_PUBLISHED")
            self.assertEqual(out["leaf_serial"], receipt["leaf_serial"])
            inv = issuer_pki.load_inventory(vault)
            entry = issuer_pki.find_entry(inv, receipt["leaf_serial"])
            self.assertIsNotNone(entry)
            self.assertEqual(entry["state"], "issued")
            install_receipt = json.loads(
                (dest / "client/leaf-receipt.json").read_text())
            marked = issuer_pki.mark_installed(
                vault, install_receipt, now=NOW,
                expected_ca_pin=init_receipt["ca_sha256"],
                expected_dest=dest, expected_install_op_id="op-install-1")
            self.assertEqual(marked["state"], "READER_LEAF_MARKED_INSTALLED")
            inv = issuer_pki.load_inventory(vault)
            self.assertEqual(issuer_pki.find_entry(
                inv, receipt["leaf_serial"])["state"], "installed")
            installed = host.verify_installed(
                dest, journal=journal, now=NOW,
                **dest_kw(root, dest, init_receipt["ca_sha256"],
                          crl=receipt["crl_number"]))
            self.assertTrue(installed["pair_ok"])
            self.assertEqual(host.check_expiry(dest, now=NOW)["alert_count"], 0)
            rec = host.reconcile(
                dest, staging=staging, journal=journal, now=NOW,
                **rec_kw(dest, init_receipt["ca_sha256"],
                         crl=receipt["crl_number"]))
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")
            # Unique serial: a second issue differs and never collides.
            _s2, _i2, _c, receipt2 = self._issued(root, vault, priv,
                                                  op_id="op-issue-2", now=NOW)
            self.assertNotEqual(receipt2["leaf_serial"], receipt["leaf_serial"])

    # REC-4 watchdog: unified per-identity expiry report -------------------
    def _host_expiry_dest(self, root, name, ca_days, leaf_days, crl_days,
                          crl_number=7):
        """Manual host fixture (public files only, no key) at NOW-relative
        expiries; the serials/dates below never touch real material."""
        check = issuer_pki.trunc(NOW)
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_cn = "bakata-prod-dropi-reader-ca-20261207-g01"
        ca = (x509.CertificateBuilder().subject_name(issuer_pki.name(ca_cn))
              .issuer_name(issuer_pki.name(ca_cn))
              .public_key(ca_key.public_key()).serial_number(0xCA01)
              .not_valid_before(check - timedelta(days=1))
              .not_valid_after(check + timedelta(days=ca_days))
              .sign(ca_key, hashes.SHA256()))
        leaf_key = ec.generate_private_key(ec.SECP256R1())
        leaf = (x509.CertificateBuilder()
                .subject_name(issuer_pki.name(issuer_pki.LEAF_CN))
                .issuer_name(ca.subject)
                .public_key(leaf_key.public_key()).serial_number(0x1EAF01)
                .not_valid_before(check - timedelta(days=1))
                .not_valid_after(check + timedelta(days=leaf_days))
                .sign(ca_key, hashes.SHA256()))
        crl = (x509.CertificateRevocationListBuilder()
               .issuer_name(ca.subject)
               .last_update(check - timedelta(days=1))
               .next_update(check + timedelta(days=crl_days))
               .add_extension(x509.CRLNumber(crl_number), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                   ca_key.public_key()), critical=False)
               .sign(ca_key, hashes.SHA256()))
        dest = root / name
        (dest / "client").mkdir(parents=True)
        (dest / "ca.pem").write_bytes(ca.public_bytes(
            serialization.Encoding.PEM))
        (dest / "client" / "client.pem").write_bytes(leaf.public_bytes(
            serialization.Encoding.PEM))
        (dest / "crl.pem").write_bytes(crl.public_bytes(
            serialization.Encoding.PEM))
        return dest, check

    @staticmethod
    def _identities(out, kind):
        return [i for i in out["identities"] if i["identity_kind"] == kind]

    def test_rec4_host_buckets_crl_always_order_and_legacy_warn(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec4-host-") as td:
            root = Path(td)
            # Clean far-future tree: CRL reported (never threshold-only),
            # no alert, recommended exit 0, legacy fields intact.
            dest, check = self._host_expiry_dest(root, "far", 300, 200, 200)
            out = host.check_expiry(dest, now=check)
            self.assertEqual(out["alert_count"], 0)
            self.assertEqual(out["alert_exit_recommended"], 0)
            self.assertTrue({"state", "alert_count", "alerts", "ca_sha256",
                             "leaf_serial", "activation", "aws_calls",
                             "provider_calls"} <= set(out))
            self.assertEqual({i["identity_kind"] for i in out["identities"]},
                             {"ca", "leaf", "crl"})
            self.assertTrue(all(i["alert_bucket"] == "none"
                                for i in out["identities"]))
            self.assertTrue(all(i["expires_at_utc"].endswith("Z")
                                for i in out["identities"]))
            self.assertTrue(all(i["generation"] == 1
                                for i in out["identities"]))
            self.assertTrue(all(i["ca_fingerprint"] == out["ca_sha256"]
                                for i in out["identities"]))
            crl_row = self._identities(out, "crl")[0]
            self.assertEqual(crl_row["crl_number"], 7)
            self.assertEqual(crl_row["next_update_utc"],
                             crl_row["expires_at_utc"])
            self.assertEqual(crl_row["next_update_utc"],
                             issuer_pki.iso_z(check + timedelta(days=200)))
            self.assertEqual(out["crl_number"], 7)
            self.assertEqual(out["checked_at_utc"], issuer_pki.iso_z(check))
            # Every REC-4 bucket per type fires exactly one alert.
            scenarios = [
                ("leaf", 30, "D-30"), ("leaf", 14, "D-14"),
                ("leaf", 7, "D-7"), ("leaf", 1, "D-1"),
                ("leaf", -1, "expired"),
                ("ca", 120, "D-120"), ("ca", 90, "D-90"), ("ca", 30, "D-30"),
                ("ca", -1, "expired"),
                ("crl", 30, "D-30"), ("crl", 14, "D-14"), ("crl", 7, "D-7"),
                ("crl", -1, "expired"),
            ]
            far = {"ca": 300, "leaf": 200, "crl": 200}
            for idx, (kind, days, bucket) in enumerate(scenarios):
                kw = dict(far, **{kind: days})
                dest_i, _ = self._host_expiry_dest(
                    root, "s%d" % idx, kw["ca"], kw["leaf"], kw["crl"])
                out_i = host.check_expiry(dest_i, now=check)
                rows = self._identities(out_i, kind)
                self.assertEqual(len(rows), 1, (kind, bucket))
                self.assertEqual(rows[0]["alert_bucket"], bucket)
                self.assertEqual(rows[0]["expired"], bucket == "expired")
                self.assertEqual(rows[0]["days_remaining"], days)
                fired = [a for a in out_i["alerts"]
                         if a["identity_kind"] == kind]
                self.assertEqual(len(fired), 1, (kind, bucket))
                self.assertEqual(fired[0]["subject"], kind)
                self.assertEqual(fired[0]["not_after"],
                                 rows[0]["expires_at_utc"])
                self.assertEqual(fired[0]["days_remaining"], days)
                if kind == "leaf":
                    self.assertEqual(out_i["leaf_serial"], "1eaf01")
                    self.assertEqual(fired[0]["serial"], "1eaf01")
                if kind == "crl":
                    self.assertEqual(fired[0]["crl_number"], 7)
                # Actionable (<=D-30 or expired) drives recommended exit;
                # a lone CA D-120/D-90 alert stays exit 0 by design.
                actionable = bucket in ("expired", "D-1", "D-7", "D-14",
                                        "D-30")
                self.assertEqual(out_i["alert_exit_recommended"],
                                 1 if actionable else 0, (kind, bucket))
            # Stable most-urgent-first ordering across repeated calls.
            dest_o, _ = self._host_expiry_dest(root, "ordered", 10, 2, 20)
            first = host.check_expiry(dest_o, now=check)
            second = host.check_expiry(dest_o, now=check)
            self.assertEqual(first, second)
            self.assertEqual([a["subject"] for a in first["alerts"]],
                             ["leaf", "ca", "crl"])
            self.assertEqual([a["days_remaining"] for a in first["alerts"]],
                             [2, 10, 20])
            # Legacy warn_days still widens (bucket stays "none", exit 0).
            dest_w, _ = self._host_expiry_dest(root, "wide", 300, 45, 200)
            wide = host.check_expiry(dest_w, now=check, warn_days=60)
            self.assertEqual([a["subject"] for a in wide["alerts"]], ["leaf"])
            self.assertEqual(wide["alerts"][0]["alert_bucket"], "none")
            self.assertEqual(wide["alert_exit_recommended"], 0)
            # A CRL row with no future nextUpdate (None) is expired.
            none_row = issuer_pki.expiry_identity(
                "crl", generation=1, serial=None, ca_fingerprint="0" * 64,
                expires_at=None, now=check, crl_number=9)
            self.assertEqual(none_row["alert_bucket"], "expired")
            self.assertTrue(none_row["expired"])
            self.assertIsNone(none_row["days_remaining"])
            _, none_alerts, rec = issuer_pki.finalize_expiry_identities(
                [none_row], check)
            self.assertEqual(len(none_alerts), 1)
            self.assertEqual(rec, 1)

    def test_rec4_host_missing_crl_expired_not_rejected(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec4-host-") as td:
            root = Path(td)
            # Host fixture with valid CA/leaf but no crl.pem: the CRL row
            # reports expired with crl_number=None (the host has no
            # ledger to supply a number) instead of rejecting the check.
            dest, check = self._host_expiry_dest(root, "missing", 300, 200, 200)
            (dest / "crl.pem").unlink()
            out = host.check_expiry(dest, now=check)
            self.assertEqual(out["state"], "READER_HOST_EXPIRY_CHECK")
            self.assertEqual({i["identity_kind"] for i in out["identities"]},
                             {"ca", "leaf", "crl"})
            crl_rows = self._identities(out, "crl")
            self.assertEqual(len(crl_rows), 1)
            self.assertEqual(crl_rows[0]["alert_bucket"], "expired")
            self.assertTrue(crl_rows[0]["expired"])
            self.assertIsNone(crl_rows[0]["crl_number"])
            self.assertIsNone(crl_rows[0]["next_update_utc"])
            self.assertIsNone(crl_rows[0]["expires_at_utc"])
            self.assertIsNone(crl_rows[0]["days_remaining"])
            crl_alerts = [a for a in out["alerts"]
                          if a["identity_kind"] == "crl"]
            self.assertEqual(len(crl_alerts), 1)
            self.assertEqual(crl_alerts[0]["alert_bucket"], "expired")
            self.assertIsNone(crl_alerts[0]["crl_number"])
            self.assertIsNone(crl_alerts[0]["next_update_utc"])
            self.assertEqual(out["alert_exit_recommended"], 1)
            # Legacy CRL fields mirror the missing file; CA/leaf intact.
            self.assertIsNone(out["crl_number"])
            self.assertIsNone(out["crl_next_update_utc"])
            self.assertIsNone(out["crl_days_remaining"])
            for kind in ("ca", "leaf"):
                rows = self._identities(out, kind)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["alert_bucket"], "none")
                self.assertIsNotNone(rows[0]["expires_at_utc"])
            self.assertEqual(out["leaf_serial"], "1eaf01")
            # CLI: actionable exit 1 with the JSON report, no traceback.
            script = str(SCRIPTS / "research_reader_pki_install.py")
            r = run_cli([script, "check-expiry", "--dest", str(dest),
                         "--now", issuer_pki.iso_z(check)], cwd=str(root))
            self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
            self.assertNotIn("Traceback", r.stderr + r.stdout)
            cli_out = json.loads(r.stdout)
            self.assertEqual(cli_out["state"], "READER_HOST_EXPIRY_CHECK")
            self.assertEqual(cli_out["alert_exit_recommended"], 1)
            cli_crl = self._identities(cli_out, "crl")
            self.assertEqual(len(cli_crl), 1)
            self.assertEqual(cli_crl[0]["alert_bucket"], "expired")
            self.assertIsNone(cli_crl[0]["crl_number"])
            self.assertIsNone(cli_crl[0]["next_update_utc"])
            # CRL present: previous behaviour intact (no regression).
            dest_ok, _ = self._host_expiry_dest(root, "present", 300, 200, 200)
            ok = host.check_expiry(dest_ok, now=check)
            self.assertEqual(ok["alert_exit_recommended"], 0)
            self.assertEqual(ok["alert_count"], 0)
            ok_crl = self._identities(ok, "crl")[0]
            self.assertEqual(ok_crl["crl_number"], 7)
            self.assertEqual(ok_crl["alert_bucket"], "none")
            self.assertFalse(ok_crl["expired"])
            self.assertEqual(ok_crl["next_update_utc"],
                             issuer_pki.iso_z(check + timedelta(days=200)))
            self.assertEqual(ok["crl_number"], 7)
            self.assertEqual(ok["crl_next_update_utc"],
                             ok_crl["next_update_utc"])

    def test_rec4_vault_buckets_crl_missing_and_dedupe(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec4-vault-") as td:
            root = Path(td)
            vault, _pub, priv, _c2, _init = self._vault(root)
            _staging, _issued, _csr, receipt = self._issued(
                root, vault, priv)
            inv = issuer_pki.load_inventory(vault)
            ca = issuer_pki.load_ca(vault)
            _, ca_end = issuer_pki.validity(ca)
            entry = issuer_pki.find_entry(inv, receipt["leaf_serial"])
            leaf_end = issuer_pki._aware_utc(
                datetime.fromisoformat(entry["not_after"]))
            crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            _, crl_next = issuer_pki.crl_validity(crl)
            base = issuer_pki.op_check_expiry(vault, now=NOW)
            self.assertTrue({"state", "alerts", "alert_count", "ca_sha256",
                             "ca_days_remaining", "crl_number",
                             "ledger_sha256", "schema", "environment",
                             "activation", "aws_calls", "provider_calls"}
                            <= set(base))
            self.assertEqual(base["alert_count"], 0)
            self.assertEqual(base["alert_exit_recommended"], 0)
            self.assertEqual(base["ca_days_remaining"],
                             (ca_end - issuer_pki.trunc(NOW)).days)
            self.assertEqual({i["identity_kind"] for i in base["identities"]},
                             {"ca", "leaf", "crl"})
            crl_row = self._identities(base, "crl")[0]
            self.assertEqual(crl_row["crl_number"], inv["crl_number"])
            self.assertEqual(crl_row["next_update_utc"],
                             issuer_pki.iso_z(crl_next))
            self.assertEqual(base["crl_next_update_utc"],
                             crl_row["next_update_utc"])
            leaf_row = self._identities(base, "leaf")[0]
            self.assertEqual(leaf_row["serial"], receipt["leaf_serial"])
            self.assertEqual(leaf_row["generation"], inv["generation"])
            self.assertEqual(leaf_row["expires_at_utc"],
                             issuer_pki.iso_z(leaf_end))
            scenarios = [
                ("leaf", leaf_end - timedelta(days=30), "D-30"),
                ("leaf", leaf_end - timedelta(days=14), "D-14"),
                ("leaf", leaf_end - timedelta(days=7), "D-7"),
                ("leaf", leaf_end - timedelta(days=1), "D-1"),
                ("leaf", leaf_end, "expired"),
                ("ca", ca_end - timedelta(days=120), "D-120"),
                ("ca", ca_end - timedelta(days=90), "D-90"),
                ("ca", ca_end - timedelta(days=30), "D-30"),
                ("ca", ca_end, "expired"),
                ("crl", crl_next - timedelta(days=30), "D-30"),
                ("crl", crl_next - timedelta(days=14), "D-14"),
                ("crl", crl_next - timedelta(days=7), "D-7"),
                ("crl", crl_next, "expired"),
            ]
            for kind, at, bucket in scenarios:
                out = issuer_pki.op_check_expiry(vault, now=at)
                rows = self._identities(out, kind)
                self.assertEqual(len(rows), 1, (kind, bucket))
                self.assertEqual(rows[0]["alert_bucket"], bucket)
                self.assertTrue(all(i["expires_at_utc"] is None
                                    or i["expires_at_utc"].endswith("Z")
                                    for i in out["identities"]))
                fired = [a for a in out["alerts"]
                         if a["identity_kind"] == kind]
                self.assertEqual(len(fired), 1, (kind, bucket))
                self.assertEqual(fired[0]["subject"], kind)
                self.assertEqual(fired[0]["days_remaining"],
                                 rows[0]["days_remaining"])
                if kind == "ca":
                    self.assertEqual(fired[0]["ca_sha256"],
                                     out["ca_sha256"])
                if kind == "leaf":
                    self.assertEqual(fired[0]["serial"],
                                     receipt["leaf_serial"])
                    self.assertEqual(fired[0]["op_id"], entry["op_id"])
                if kind == "crl":
                    self.assertEqual(fired[0]["crl_number"],
                                     inv["crl_number"])
                again = issuer_pki.op_check_expiry(vault, now=at)
                self.assertEqual(out, again)
            # Duplicate serial in the ledger alerts once, most urgent wins.
            dup_at = leaf_end - timedelta(days=14)
            inv2 = issuer_pki.load_inventory(vault)
            dup = dict(entry)
            dup["op_id"] = "op-duplicate"
            dup["not_after"] = issuer_pki.iso_z(
                leaf_end - timedelta(days=8))
            inv2["entries"].append(dup)
            issuer_pki.save_inventory(vault, inv2)
            out_dup = issuer_pki.op_check_expiry(vault, now=dup_at)
            leaf_rows = self._identities(out_dup, "leaf")
            self.assertEqual(len(leaf_rows), 1)
            self.assertEqual(leaf_rows[0]["alert_bucket"], "D-7")
            leaf_fired = [a for a in out_dup["alerts"]
                          if a["identity_kind"] == "leaf"]
            self.assertEqual(len(leaf_fired), 1)
            # Missing CRL file: ledger number reported, row expired.
            (vault / "crl.pem").unlink()
            out_missing = issuer_pki.op_check_expiry(vault, now=NOW)
            gone_rows = self._identities(out_missing, "crl")
            self.assertEqual(len(gone_rows), 1)
            self.assertEqual(gone_rows[0]["alert_bucket"], "expired")
            self.assertIsNone(gone_rows[0]["next_update_utc"])
            self.assertEqual(gone_rows[0]["crl_number"], inv["crl_number"])
            self.assertEqual(out_missing["alert_exit_recommended"], 1)

    def test_rec4_cli_now_and_exit_codes(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec4-cli-") as td:
            root = Path(td)
            dest, check = self._host_expiry_dest(root, "host", 300, 7, 200)
            script = str(SCRIPTS / "research_reader_pki_install.py")
            r = run_cli([script, "check-expiry", "--dest", str(dest),
                         "--now", issuer_pki.iso_z(check)], cwd=str(root))
            self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
            out = json.loads(r.stdout)
            self.assertEqual(out["alert_exit_recommended"], 1)
            self.assertEqual(out["identities"][0]["identity_kind"], "leaf")
            r0 = run_cli([script, "check-expiry", "--dest", str(dest),
                          "--now", issuer_pki.iso_z(
                              check - timedelta(days=100))],
                         cwd=str(root))
            self.assertEqual(r0.returncode, 0, r0.stderr + r0.stdout)
            self.assertEqual(json.loads(r0.stdout)
                             ["alert_exit_recommended"], 0)
            naive = run_cli([script, "check-expiry", "--dest", str(dest),
                             "--now", "2027-01-01T00:00:00"], cwd=str(root))
            self.assertEqual(naive.returncode, 2)
            # Vault CLI: injected clock drives buckets and the exit code.
            pub = root / "r.pub"
            pub.write_bytes(cls_pub(self.recipient))
            vault = root / "vault"
            r = run_cli([str(SCRIPTS / "research_reader_pki.py"), "init-ca",
                         "--vault", str(vault), "--recipient", str(pub),
                         "--recipient-pin", self.recipient_pin,
                         "--generation", "1", "--op-id", "op-init-1",
                         "--approval-ref", "approval-ca-1"], cwd=str(root))
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            init_out = json.loads(r.stdout)
            ca_end = issuer_pki._aware_utc(
                datetime.fromisoformat(init_out["ca_not_after"]))
            clean_now = ca_end - timedelta(days=300)
            r0 = run_cli([str(SCRIPTS / "research_reader_pki.py"),
                          "check-expiry", "--vault", str(vault),
                          "--now", issuer_pki.iso_z(clean_now)],
                         cwd=str(root))
            self.assertEqual(r0.returncode, 0, r0.stderr + r0.stdout)
            clean = json.loads(r0.stdout)
            self.assertEqual(clean["alert_exit_recommended"], 0)
            self.assertIn("crl",
                          {i["identity_kind"] for i in clean["identities"]})
            self.assertNotIn("PRIVATE KEY", r0.stdout)
            hot_now = ca_end - timedelta(days=10)
            r1 = run_cli([str(SCRIPTS / "research_reader_pki.py"),
                          "check-expiry", "--vault", str(vault),
                          "--now", issuer_pki.iso_z(hot_now)],
                         cwd=str(root))
            self.assertEqual(r1.returncode, 1, r1.stderr + r1.stdout)
            hot = json.loads(r1.stdout)
            self.assertEqual(hot["alert_exit_recommended"], 1)
            ca_rows = self._identities(hot, "ca")
            self.assertEqual(ca_rows[0]["alert_bucket"], "D-30")
            self.assertNotIn("PRIVATE KEY", r1.stdout)

    def test_install_rollback_restores_previous_generation(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-rb-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-g1", now=NOW)
            dest = root / "reader-identity"
            host.publish_generation(dest, i1, s1, "op-g1", journal=root / "j.json",
                                    now=NOW, **dest_kw(root, dest, pin, crl=r1["crl_number"]))
            before = (dest / "client/client.pem").read_bytes()
            s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-g2", now=NOW)

            def boom(phase):
                if phase == "dest-published":
                    raise RuntimeError("injected cut")

            with self.assertRaises(RuntimeError):
                host.publish_generation(dest, i2, s2, "op-g2",
                                        journal=root / "j2.json", now=NOW,
                                        fault=boom,
                                        **dest_kw(root, dest, pin, crl=r2["crl_number"]))
            self.assertEqual((dest / "client/client.pem").read_bytes(), before)

    # 3. Rejections ---------------------------------------------------------
    def test_rejections(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-rej-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            # Wrong CA pin.
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(vault=vault, pin=self.wrong_pin,
                                     expected_crl_number=1, now=NOW)
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging, now=NOW,
                                      **cand_kw(self.wrong_pin))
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
                issuer_pki.validate_issuer(
                    controller_ca,
                    pin=issuer_pki.fingerprint(controller_ca), now=NOW)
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
                issuer_pki.validate_leaf(
                    leaf, ca, now=leaf_end - timedelta(days=10),
                    pin=issuer_pki.fingerprint(ca))
            # Pair mismatch (other candidate key).
            other = ec.generate_private_key(ec.SECP256R1())
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging, now=NOW,
                                      key_override=other,
                                      **cand_kw(init_receipt["ca_sha256"]))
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
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-old", now=NOW)
            _s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-new", now=NOW)
            issuer_pki.op_revoke(vault, r1["leaf_serial"], "superseded", priv,
                                 self.recipient_pin, "op-revoke-1",
                                 "approval-revoke-1", now=NOW,
                                 expected_ca_pin=pin, expected_crl_number=1)
            crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            ca = x509.load_pem_x509_certificate((vault / "ca.pem").read_bytes())
            self.assertEqual(issuer_pki.validate_crl(crl, ca, pin=pin, now=NOW), 2)
            old_leaf = x509.load_pem_x509_certificate((i1 / "leaf.pem").read_bytes())
            with self.assertRaises(ValueError):
                issuer_pki.validate_leaf(old_leaf, ca, now=NOW, crl=crl,
                                         pin=pin, expected_crl_number=2)
            new_leaf = x509.load_pem_x509_certificate((i2 / "leaf.pem").read_bytes())
            info = issuer_pki.validate_leaf(new_leaf, ca, now=NOW, crl=crl,
                                            pin=pin, expected_crl_number=2)
            self.assertEqual(info["crl_number"], 2)
            self.assertFalse(info["revoked"])

    # 5. Permissions / symlink / no secrets --------------------------------
    @unittest.skipUnless(os.name == "posix", "POSIX modes")
    def test_permissions_and_symlink_rejection(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-perm-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            self.assertEqual(mode_of(vault), 0o700)
            self.assertEqual(mode_of(vault / "ca.pem"), 0o400)
            self.assertEqual(mode_of(vault / "inventory.json"), 0o600)
            self.assertEqual(mode_of(vault / "ca-envelope.json"), 0o600)
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            self.assertEqual(mode_of(staging), 0o700)
            self.assertEqual(mode_of(staging / "client.key"), 0o400)
            dest = root / "reader-identity"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=root / "j.json", now=NOW,
                                    **dest_kw(root, dest,
                                              init_receipt["ca_sha256"],
                                              crl=receipt["crl_number"]))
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
                                    journal=root / "j.json", now=NOW,
                                    **dest_kw(root, dest,
                                              issue_receipt["ca_sha256"],
                                              crl=issue_receipt["crl_number"]))
            out = host.retire(dest, "op-retire-1", now=NOW,
                              expected_dest=dest)
            self.assertEqual(out["state"], "READER_GENERATION_RETIRED")
            self.assertFalse(os.path.lexists(dest))

    def test_lost_staging_reconciles_without_regeneration(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-lost-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            staging, issued, _cr, _receipt = self._issued(root, vault, priv)
            # Existing staging blocks silent regeneration of the same identity.
            with self.assertRaises(ValueError):
                host.generate_csr(staging, "op-issue-1", now=NOW)
            # Lost candidate key: verify fails closed; reconcile reports it.
            temp_guard.safe_unlink_regular_file(
                staging / "client.key", expected_parent=staging,
                expected_name="client.key")
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging, now=NOW,
                                      **cand_kw(init_receipt["ca_sha256"]))
            rec = host.reconcile(root / "reader-identity", staging=staging,
                                 now=NOW,
                                 **rec_kw(root / "reader-identity",
                                          init_receipt["ca_sha256"]))
            self.assertIn(rec["state"], ("READER_STAGING_LOST_OR_PENDING",
                                         "READER_NO_INSTALL"))
            self.assertEqual(rec["aws_calls"], 0)

    # 6. B2: stranded reservations, abandon/revoke, no serial reuse -------
    def test_b2_abandon_stranded_reservation_and_revoke_maybe_signed(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b2-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]

            def crash_at(phase):
                def fault(p):
                    if p == phase:
                        raise RuntimeError("injected cut at " + p)
                return fault

            # Stranded by a cut right after the reservation is durable.
            with self.assertRaises(RuntimeError):
                self._issued(root, vault, priv, op_id="op-strand",
                             fault=crash_at("serial-reserved"))
            listed = issuer_pki.list_reservations(vault, now=NOW,
                                                  state="reserved")
            self.assertEqual(listed["count"], 1)
            stranded = listed["reservations"][0]
            self.assertEqual(stranded["op_id"], "op-strand")
            self.assertIsNone(stranded["leaf_sha256"])
            self.assertEqual(stranded["age_seconds"], 0)
            serial = stranded["serial"]
            # Wrong pin: refused.
            with self.assertRaises(ValueError):
                issuer_pki.abandon_reserved_serial(
                    vault, serial, "issuer crash before signing",
                    "never_signed", "approval-abandon-1", "op-abandon-1",
                    now=NOW, expected_ca_pin=self.wrong_pin)
            # Doubt about the signature: abandon refused, revoke directed.
            with self.assertRaises(ValueError):
                issuer_pki.abandon_reserved_serial(
                    vault, serial, "issuer crash before signing",
                    "signature_may_have_exited", "approval-abandon-1",
                    "op-abandon-1", now=NOW, expected_ca_pin=pin)
            # Never-signed attestation: abandon succeeds, motive persisted.
            done = issuer_pki.abandon_reserved_serial(
                vault, serial, "issuer crash before signing",
                "never_signed", "approval-abandon-1", "op-abandon-1",
                now=NOW, expected_ca_pin=pin)
            self.assertEqual(done["state"], "READER_SERIAL_ABANDONED")
            self.assertFalse(done["serial_reusable"])
            inv = issuer_pki.load_inventory(vault)
            entry = issuer_pki.find_entry(inv, serial)
            self.assertEqual(entry["state"], "abandoned")
            self.assertEqual(entry["abandon_reason"],
                             "issuer crash before signing")
            self.assertEqual(entry["abandon_op_id"], "op-abandon-1")
            self.assertEqual(entry["abandon_approval_ref"],
                             "approval-abandon-1")
            self.assertTrue(issuer_pki.serial_is_burned(inv, serial))
            # Reuse prohibited: redraws and the next issue never reuse it.
            drawn = {issuer_pki.serial_hex(
                issuer_pki.random_unique_serial(inv)) for _ in range(20)}
            self.assertNotIn(serial, drawn)
            _s, _i, _c2, receipt = self._issued(root, vault, priv,
                                                op_id="op-after-abandon")
            self.assertNotEqual(receipt["leaf_serial"], serial)
            # Double abandon refused; issued entries cannot be abandoned.
            with self.assertRaises(ValueError):
                issuer_pki.abandon_reserved_serial(
                    vault, serial, "again", "never_signed",
                    "approval-abandon-2", "op-abandon-2", now=NOW,
                    expected_ca_pin=pin)
            with self.assertRaises(ValueError):
                issuer_pki.abandon_reserved_serial(
                    vault, receipt["leaf_serial"], "nope", "never_signed",
                    "approval-abandon-3", "op-abandon-3", now=NOW,
                    expected_ca_pin=pin)
            # Stranded AFTER signing in memory: may have exited -> revoke.
            with self.assertRaises(RuntimeError):
                self._issued(root, vault, priv, op_id="op-strand2",
                             fault=crash_at("leaf-signed"))
            listed2 = issuer_pki.list_reservations(vault, now=NOW,
                                                   state="reserved")
            self.assertEqual(listed2["count"], 1)
            serial2 = listed2["reservations"][0]["serial"]
            with self.assertRaises(ValueError):
                issuer_pki.abandon_reserved_serial(
                    vault, serial2, "signed in crashed process",
                    "signature_may_have_exited", "approval-abandon-4",
                    "op-abandon-4", now=NOW, expected_ca_pin=pin)
            with self.assertRaises(ValueError):
                issuer_pki.op_revoke(vault, serial2, "key_compromise", priv,
                                     self.recipient_pin, "op-revoke-res",
                                     "approval-revoke-res", now=NOW,
                                     expected_ca_pin=pin,
                                     expected_crl_number=1)
            revoked = issuer_pki.op_revoke(
                vault, serial2, "key_compromise", priv, self.recipient_pin,
                "op-revoke-res", "approval-revoke-res", now=NOW,
                expected_ca_pin=pin, expected_crl_number=1,
                signature_may_have_exited=True)
            self.assertEqual(revoked["state"], "READER_LEAF_REVOKED")
            crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            ca = x509.load_pem_x509_certificate((vault / "ca.pem").read_bytes())
            self.assertEqual(
                issuer_pki.validate_crl(crl, ca, pin=pin, now=NOW,
                                        expected_crl_number=revoked["crl_number"]),
                revoked["crl_number"])
            self.assertIsNotNone(
                crl.get_revoked_certificate_by_serial_number(
                    int(serial2, 16)))

    def test_b2_mark_installed_receipt_validation(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b2mi-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            dest = root / "reader-identity"
            journal = root / "journal.json"
            out = host.publish_generation(
                dest, issued, staging, "op-install-1", journal=journal,
                now=NOW, **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            install_receipt = json.loads(
                (dest / "client/leaf-receipt.json").read_text())
            # Tampered fingerprint / wrong pin / wrong dest / wrong op.
            bad = dict(install_receipt, leaf_sha256="0" * 64)
            with self.assertRaises(ValueError):
                issuer_pki.mark_installed(
                    vault, bad, now=NOW, expected_ca_pin=pin,
                    expected_dest=dest, expected_install_op_id="op-install-1")
            with self.assertRaises(ValueError):
                issuer_pki.mark_installed(
                    vault, install_receipt, now=NOW,
                    expected_ca_pin=self.wrong_pin, expected_dest=dest)
            with self.assertRaises(ValueError):
                issuer_pki.mark_installed(
                    vault, install_receipt, now=NOW, expected_ca_pin=pin,
                    expected_dest=root / "elsewhere")
            with self.assertRaises(ValueError):
                issuer_pki.mark_installed(
                    vault, install_receipt, now=NOW, expected_ca_pin=pin,
                    expected_dest=dest, expected_install_op_id="op-other")
            marked = issuer_pki.mark_installed(
                vault, install_receipt, now=NOW, expected_ca_pin=pin,
                expected_dest=dest, expected_install_op_id="op-install-1")
            self.assertEqual(marked["state"], "READER_LEAF_MARKED_INSTALLED")
            # Idempotent with the publish output form of the same receipt.
            again = issuer_pki.mark_installed(
                vault, out, now=NOW, expected_ca_pin=pin, expected_dest=dest)
            self.assertEqual(again["state"], "READER_LEAF_ALREADY_INSTALLED")
            self.assertTrue(again["idempotent"])
            # Conflict: same leaf, different destination receipt.
            conflict = dict(install_receipt, dest=str(root / "other-dest"))
            with self.assertRaises(ValueError):
                issuer_pki.mark_installed(
                    vault, conflict, now=NOW, expected_ca_pin=pin,
                    expected_dest=root / "other-dest")

    # 7. B3: resumable init-ca ---------------------------------------------
    def _write_recipient(self, root):
        pub_path = root / "recipient.pub"
        pub_path.write_bytes(cls_pub(self.recipient))
        return pub_path

    def test_b3_init_ca_resumes_after_each_step(self):
        for step in issuer_pki.INIT_STEPS:
            with self.subTest(step=step):
                with temp_guard.exclusive_temp_dir(
                        prefix="bk-reader-pki-b3-") as td:
                    root = Path(td)
                    pub = self._write_recipient(root)
                    vault = root / "vault"
                    copy2 = root / "ca-envelope-copy2.json"
                    fired = {"done": False}

                    def fault(phase, _step=step, _fired=fired):
                        if phase == _step and not _fired["done"]:
                            _fired["done"] = True
                            raise RuntimeError("injected cut at " + phase)

                    with self.assertRaises(RuntimeError):
                        issuer_pki.op_init_ca(
                            vault, pub, self.recipient_pin, 1, "op-init-1",
                            "approval-ca-1", copy2=copy2, now=NOW, fault=fault)
                    doc = issuer_pki.load_init_journal(vault)
                    self.assertIsNotNone(doc, step)
                    ca_before = doc["ca_sha256"]
                    receipt = issuer_pki.op_init_ca(
                        vault, pub, self.recipient_pin, 1, "op-init-1",
                        "approval-ca-1", copy2=copy2, now=NOW)
                    self.assertEqual(receipt["ca_sha256"], ca_before)
                    self.assertEqual(receipt["envelope_copies"], 2)
                    # Sealed capsule, public CA + CRL and inventory converged.
                    self.assertEqual((vault / "ca-envelope.json").read_bytes(),
                                     copy2.read_bytes())
                    verify = issuer_pki.op_verify(
                        vault=vault, pin=ca_before, expected_crl_number=1,
                        now=NOW)
                    self.assertEqual(verify["ca_sha256"], ca_before)
                    # Idempotent third run: still the same CA, no regeneration.
                    again = issuer_pki.op_init_ca(
                        vault, pub, self.recipient_pin, 1, "op-init-1",
                        "approval-ca-1", copy2=copy2, now=NOW)
                    self.assertEqual(again["ca_sha256"], ca_before)

    def test_b3_init_ca_incompatible_partial_states_rejected(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b3bad-") as td:
            root = Path(td)
            pub = self._write_recipient(root)
            vault = root / "vault"
            fired = {"done": False}

            def fault(phase):
                if phase == "envelope-published" and not fired["done"]:
                    fired["done"] = True
                    raise RuntimeError("injected cut")

            with self.assertRaises(RuntimeError):
                issuer_pki.op_init_ca(vault, pub, self.recipient_pin, 1,
                                      "op-init-1", "approval-ca-1", now=NOW,
                                      fault=fault)
            doc = issuer_pki.load_init_journal(vault)
            env_path = vault / "ca-envelope.json"
            if os.name == "posix":
                os.chmod(env_path, 0o600)
            env_path.write_bytes(b"corrupt-not-json")
            with self.assertRaises(ValueError) as ctx:
                issuer_pki.op_init_ca(vault, pub, self.recipient_pin, 1,
                                      "op-init-1", "approval-ca-1", now=NOW)
            self.assertIn("envelope-published", str(ctx.exception))
            self.assertEqual(issuer_pki.load_init_journal(vault)["ca_sha256"],
                             doc["ca_sha256"])
            self.assertFalse(os.path.lexists(vault / "inventory.json"))
            # A different op_id cannot adopt or regenerate this vault.
            with self.assertRaises(ValueError):
                issuer_pki.op_init_ca(vault, pub, self.recipient_pin, 1,
                                      "op-init-2", "approval-ca-1", now=NOW)
            self.assertEqual(issuer_pki.load_init_journal(vault)["ca_sha256"],
                             doc["ca_sha256"])

    # 8. B4: pinning is mandatory -------------------------------------------
    def test_b4_pinning_and_receipt_required(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b4-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            # No pin / no CRL floor at the public entry points: TypeError.
            with self.assertRaises(TypeError):
                issuer_pki.op_verify(vault=vault, now=NOW)
            with self.assertRaises(TypeError):
                issuer_pki.op_verify(vault=vault, pin=pin, now=NOW)
            with self.assertRaises(TypeError):
                host.verify_candidate(issued, staging, now=NOW)
            with self.assertRaises(TypeError):
                host.verify_installed(root / "reader-identity", now=NOW)
            with self.assertRaises(TypeError):
                issuer_pki.op_issue(vault, staging / "client.csr", root / "o",
                                    priv, self.recipient_pin, "op-x",
                                    "approval-x", now=NOW)
            # Adjustment 1: the CRL floor is equally mandatory for issue.
            with self.assertRaises(TypeError):
                issuer_pki.op_issue(vault, staging / "client.csr", root / "o",
                                    priv, self.recipient_pin, "op-x",
                                    "approval-x", now=NOW,
                                    expected_ca_pin=pin)
            with self.assertRaises(TypeError):
                issuer_pki.op_revoke(vault, receipt["leaf_serial"],
                                     "superseded", priv, self.recipient_pin,
                                     "op-x", "approval-x", now=NOW)
            # Malformed / wrong pin and CRL floor above the actual number.
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(vault=vault, pin="zz",
                                     expected_crl_number=1, now=NOW)
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(vault=vault, pin=pin,
                                     expected_crl_number=99, now=NOW)
            with self.assertRaises(ValueError):
                host.verify_candidate(issued, staging, now=NOW,
                                      **cand_kw(pin, crl=99))
            # Leaf verification without a CRL file is refused.
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(ca_pem=issued / "ca.pem",
                                     leaf_pem=issued / "leaf.pem", pin=pin,
                                     expected_crl_number=1, now=NOW)
            # Issuance receipt required and bound to the CRL number.
            no_receipt = root / "issued-no-receipt"
            no_receipt.mkdir()
            for name in ("ca.pem", "leaf.pem", "crl.pem"):
                (no_receipt / name).write_bytes((issued / name).read_bytes())
            with self.assertRaises(ValueError):
                host.verify_candidate(no_receipt, staging, now=NOW,
                                      **cand_kw(pin))
            tampered = root / "issued-tampered"
            tampered.mkdir()
            for name in ("ca.pem", "leaf.pem", "crl.pem"):
                (tampered / name).write_bytes((issued / name).read_bytes())
            doc = json.loads((issued / "receipt.json").read_text())
            doc["crl_number"] = 99
            (tampered / "receipt.json").write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                host.verify_candidate(tampered, staging, now=NOW,
                                      **cand_kw(pin))
            # CLI: verify/init pin flags are required by argparse (exit 2).
            r = run_cli([str(SCRIPTS / "research_reader_pki.py"), "verify",
                         "--vault", str(vault)], cwd=str(root))
            self.assertEqual(r.returncode, 2)
            r = run_cli([str(SCRIPTS / "research_reader_pki_install.py"),
                         "verify-candidate", "--issued", str(issued),
                         "--staging", str(staging)], cwd=str(root))
            self.assertEqual(r.returncode, 2)

    # 9. B5/B6: host preconditions, reconcile lock, orphan sweep ------------
    @unittest.skipUnless(os.name == "posix", "POSIX host preconditions")
    def test_b5_host_preconditions_rejections(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b5-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            dest = root / "reader-identity"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=root / "j.json", now=NOW,
                                    **dest_kw(root, dest, pin,
                                              crl=receipt["crl_number"]))
            good = dest_kw(root, dest, pin, crl=receipt["crl_number"])
            host.verify_installed(dest, now=NOW, **good)
            # Destination outside the allowlist.
            with self.assertRaises(ValueError):
                host.verify_installed(
                    root / "other-identity", now=NOW,
                    **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            # Unexpected uid/gid (production expects root:root).
            if os.getuid() != 0:
                with self.assertRaises(ValueError):
                    host.verify_installed(
                        dest, now=NOW, expected_ca_pin=pin,
                        expected_crl_number=receipt["crl_number"],
                        expected_dest=dest, expected_uid=0, expected_gid=0,
                        ancestor_root=root)
            # Group/other-writable ancestor.
            os.chmod(root, 0o777)
            try:
                with self.assertRaises(ValueError):
                    host.verify_installed(dest, now=NOW, **good)
            finally:
                os.chmod(root, 0o700)
            # Symlink in place of a material file.
            victim = dest / "client/client.pem"
            real_pem = victim.read_bytes()
            os.unlink(victim)
            os.symlink(root / "issued-op-issue-1/leaf.pem", victim)
            with self.assertRaises(ValueError):
                host.verify_installed(dest, now=NOW, **good)
            os.unlink(victim)
            victim.write_bytes(real_pem)
            if os.name == "posix":
                os.chmod(victim, 0o400)
            host.verify_installed(dest, now=NOW, **good)

    @unittest.skipUnless(os.name == "posix", "POSIX flock semantics")
    def test_b6_reconcile_and_sweep_reject_while_lock_held(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b6lk-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            dest = root / "reader-identity"
            journal = root / "journal.json"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=journal, now=NOW,
                                    **dest_kw(root, dest, pin,
                                              crl=receipt["crl_number"]))
            with host.install_lock(dest):
                with self.assertRaises(ValueError):
                    host.reconcile(
                        dest, journal=journal, now=NOW,
                        **rec_kw(dest, pin, crl=receipt["crl_number"]))
                with self.assertRaises(ValueError):
                    host.sweep_orphans(dest, journal=journal, now=NOW,
                                       expected_dest=dest)
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin,
                                          crl=receipt["crl_number"]))
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")

    def test_b6_sweep_shreds_orphan_previous_keeps_live(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-b6-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            dest = root / "reader-identity"
            journal = root / "journal.json"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=journal, now=NOW,
                                    **dest_kw(root, dest, pin,
                                              crl=receipt["crl_number"]))
            key_before = (dest / "client/client.key").read_bytes()
            # Orphaned previous generation: exact install-tree shape with
            # key material and its public receipt, no active journal.
            orphan = root / ".previous-op-old"
            issuer_pki.ensure_private_dir(orphan)
            issuer_pki.ensure_private_dir(orphan / "client")
            for rel in ("ca.pem", "crl.pem", "client/client.pem",
                        "client/client.key", "client/leaf-receipt.json"):
                raw = (dest / rel).read_bytes()
                issuer_pki.write_new(orphan / rel, raw, 0o400)
            listing = host.list_generations(dest, journal=journal,
                                            expected_dest=dest)
            self.assertEqual([g["kind"] for g in listing["kept"]], ["live"])
            self.assertEqual(len(listing["orphans"]), 1)
            self.assertEqual(listing["orphans"][0]["kind"], "previous")
            dry = host.sweep_orphans(dest, journal=journal, now=NOW,
                                     dry_run=True, expected_dest=dest)
            self.assertEqual(dry["state"], "READER_ORPHANS_LISTED")
            self.assertTrue(os.path.lexists(orphan / "client/client.key"))
            swept = host.sweep_orphans(dest, journal=journal, now=NOW,
                                       expected_dest=dest)
            self.assertEqual(swept["state"], "READER_ORPHANS_SWEPT")
            self.assertFalse(os.path.lexists(orphan))
            evidence = swept["swept"][0]["evidence"]
            self.assertEqual(evidence["leaf_serial"], receipt["leaf_serial"])
            self.assertEqual(evidence["leaf_sha256"], receipt["leaf_sha256"])
            self.assertIn("client/client.key", evidence["files_sha256"])
            # Adjustment 8: evidence keys are POSIX-relative on every OS.
            self.assertTrue(all("\\" not in k
                                for k in evidence["files_sha256"]))
            # Live generation untouched: same key bytes, verify still passes.
            self.assertEqual((dest / "client/client.key").read_bytes(),
                             key_before)
            installed = host.verify_installed(
                dest, journal=journal, now=NOW,
                **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            self.assertTrue(installed["pair_ok"])
            # A candidate tied to an active (prepared) journal is kept.
            active_journal = root / "journal-active.json"
            cand = root / ".candidate-op-active"
            issuer_pki.ensure_private_dir(cand)
            issuer_pki.ensure_private_dir(cand / "client")
            issuer_pki.write_new(cand / "client/client.key", b"junk-key",
                                 0o400)
            issuer_pki.write_atomic(
                active_journal,
                json.dumps({"schema": host.JOURNAL_SCHEMA,
                            "op_id": "op-active", "phase": "prepared",
                            "dest": str(dest), "files_sha256": {},
                            "leaf_serial": receipt["leaf_serial"],
                            "ca_sha256": pin,
                            "activation": False}).encode(), 0o600)
            kept = host.sweep_orphans(dest, journal=active_journal, now=NOW,
                                      expected_dest=dest)
            self.assertTrue(os.path.lexists(cand / "client/client.key"))
            self.assertIn("candidate",
                          [g["kind"] for g in kept["kept"]])
            # Without the active journal it becomes an orphan and is swept.
            host.sweep_orphans(dest, journal=journal, now=NOW,
                               expected_dest=dest)
            self.assertFalse(os.path.lexists(cand))

    # 10. SubQ-B1..B4 + hardenings -------------------------------------------
    def test_subq_b1_ledger_crl_rollback_rejected(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sb1-") as td:
            root = Path(td)
            vault, _p, priv, copy2, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, issued, _c, receipt = self._issued(root, vault, priv)
            inv1 = (vault / "inventory.json").read_bytes()
            crl1 = (vault / "crl.pem").read_bytes()
            revoked = issuer_pki.op_revoke(
                vault, receipt["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-revoke-1", "approval-revoke-1",
                now=NOW, expected_ca_pin=pin, expected_crl_number=1)
            self.assertEqual(revoked["crl_number"], 2)
            self.assertIn("ledger_sha256", revoked)
            inv2 = (vault / "inventory.json").read_bytes()
            crl2 = (vault / "crl.pem").read_bytes()
            # Old CRL alone (joint rollback, part 1): equality check fires.
            issuer_pki.write_atomic(vault / "crl.pem", crl1, 0o400)
            with self.assertRaises(ValueError):
                issuer_pki.load_inventory(vault)
            # Restore new CRL, roll back only the inventory: also fires.
            issuer_pki.write_atomic(vault / "crl.pem", crl2, 0o400)
            issuer_pki.write_atomic(vault / "inventory.json", inv1, 0o600)
            with self.assertRaises(ValueError):
                issuer_pki.load_inventory(vault)
            # Full old pair is internally consistent, so the pinned floor /
            # ledger digest are what reject it (single mechanism, B1).
            issuer_pki.write_atomic(vault / "crl.pem", crl1, 0o400)
            self.assertIsNotNone(issuer_pki.load_inventory(vault))
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(vault=vault, pin=pin,
                                     expected_crl_number=2, now=NOW)
            with self.assertRaises(ValueError):
                issuer_pki.op_verify(
                    vault=vault, pin=pin, expected_crl_number=1,
                    expected_ledger_sha256=revoked["ledger_sha256"], now=NOW)
            with self.assertRaises(ValueError):
                issuer_pki.op_restore_check(
                    vault, copy2, priv, self.recipient_pin, now=NOW,
                    expected_ca_pin=pin, expected_crl_number=2)
            with self.assertRaises(ValueError):
                issuer_pki.op_revoke(
                    vault, receipt["leaf_serial"], "superseded", priv,
                    self.recipient_pin, "op-revoke-2", "approval-revoke-2",
                    now=NOW, expected_ca_pin=pin, expected_crl_number=2)
            # Restore the served pair; a lower reimported CRL is rejected.
            issuer_pki.write_atomic(vault / "inventory.json", inv2, 0o600)
            issuer_pki.write_atomic(vault / "crl.pem", crl2, 0o400)
            self.assertIsNotNone(issuer_pki.load_inventory(vault))
            issuer_pki.write_atomic(vault / "crl.pem", crl1, 0o400)
            with self.assertRaises(ValueError):
                issuer_pki.load_inventory(vault)

    def test_subq_b2_repo_root_dest_rejected_before_any_rename(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sb2-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            simrepo = root / "sim-worktree"
            (simrepo / ".git").mkdir(parents=True)
            witness = simrepo / "WORKING.txt"
            witness.write_text("keep-me")
            journal = root / "journal.json"
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                host.publish_generation(
                    simrepo, issued, staging, "op-install-1",
                    journal=journal, now=NOW,
                    **dest_kw(root, simrepo, pin, crl=receipt["crl_number"]))
            self.assertEqual(witness.read_text(), "keep-me")
            self.assertTrue((simrepo / ".git").is_dir())
            self.assertFalse(os.path.lexists(root / ".previous-op-install-1"))
            self.assertFalse(os.path.lexists(root / ".candidate-op-install-1"))
            self.assertFalse(os.path.lexists(journal))
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                host.retire(simrepo, "op-retire-1", expected_dest=simrepo)
            self.assertEqual(witness.read_text(), "keep-me")
            self.assertFalse(os.path.lexists(root / ".retired-op-retire-1"))
            # Ancestor-of-repo direction: a dest containing a nested worktree.
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                host.publish_generation(
                    root, issued, staging, "op-install-2",
                    journal=root / "j2.json", now=NOW,
                    **dest_kw(root, root, pin, crl=receipt["crl_number"]))
            self.assertEqual(witness.read_text(), "keep-me")
            # Teardown: drop the empty fake .git marker so the owned-tree
            # cleanup guard (descendant scan) can remove the fixture root.
            os.rmdir(simrepo / ".git")

    def test_subq_b2_guard_rejects_nested_worktree_in_owned_tree(self):
        owned = temp_guard.make_exclusive_temp_dir(
            prefix="bk-reader-pki-nested-")
        try:
            wt = owned / "nested-wt"
            (wt / ".git").mkdir(parents=True)
            witness = wt / "WORKING.txt"
            witness.write_text("nested-keep")
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.safe_rmtree(owned)
            self.assertEqual(witness.read_text(), "nested-keep")
        finally:
            temp_guard.remove_tree_no_follow(owned)

    def test_subq_b3_no_private_key_digest_in_journal_or_receipts(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sb3-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            dest = root / "reader-identity"
            journal = root / "journal.json"
            out = host.publish_generation(
                dest, issued, staging, "op-install-1", journal=journal,
                now=NOW, **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            import hashlib as _hl
            key_sha = _hl.sha256(
                (dest / "client/client.key").read_bytes()).hexdigest()
            journal_doc = json.loads(journal.read_text())
            self.assertNotIn("client/client.key",
                             journal_doc["files_sha256"])
            self.assertNotIn("client/client.key", out["files_sha256"])
            self.assertTrue(journal_doc["private_key_present"])
            self.assertTrue(out["private_key_present"])
            blob = (json.dumps(journal_doc) + json.dumps(out)
                    + (dest / "client/leaf-receipt.json").read_text())
            self.assertNotIn(key_sha, blob)
            # Public-only journal still reconciles the published tree.
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin,
                                          crl=receipt["crl_number"]))
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")

    def test_subq_b4_empty_and_wrong_pins_rejected_everywhere(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sb4-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            ca = x509.load_pem_x509_certificate((issued / "ca.pem").read_bytes())
            leaf = x509.load_pem_x509_certificate(
                (issued / "leaf.pem").read_bytes())
            for bad_pin in (None, "", self.wrong_pin):
                with self.assertRaises(ValueError):
                    issuer_pki.validate_issuer(ca, pin=bad_pin, now=NOW)
                with self.assertRaises(ValueError):
                    issuer_pki.validate_leaf(leaf, ca, now=NOW, pin=bad_pin)
                with self.assertRaises(ValueError):
                    issuer_pki.op_verify(vault=vault, pin=bad_pin,
                                         expected_crl_number=1, now=NOW)
                with self.assertRaises(ValueError):
                    host.verify_candidate(issued, staging, now=NOW,
                                          **cand_kw(bad_pin))
                with self.assertRaises(ValueError):
                    host.publish_generation(
                        root / "reader-identity", issued, staging,
                        "op-install-1", journal=root / "j.json", now=NOW,
                        **dest_kw(root, root / "reader-identity", bad_pin))
            self.assertFalse(os.path.lexists(root / "reader-identity"))

    def test_subq_reconcile_published_but_dest_diverges_is_explicit(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sdiv-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(root, vault, priv)
            dest = root / "reader-identity"
            journal = root / "journal.json"
            host.publish_generation(dest, issued, staging, "op-install-1",
                                    journal=journal, now=NOW,
                                    **dest_kw(root, dest, pin,
                                              crl=receipt["crl_number"]))
            ca_bytes = (dest / "ca.pem").read_bytes()
            issuer_pki.write_atomic(dest / "ca.pem", b"tampered", 0o400)
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin,
                                          crl=receipt["crl_number"]))
            self.assertEqual(rec["state"],
                             "READER_RECONCILED_PUBLISHED_BUT_DEST_DIVERGES")
            self.assertTrue(rec["action_required"].startswith("blocking"))
            issuer_pki.write_atomic(dest / "ca.pem", ca_bytes, 0o400)
            host.retire(dest, "op-retire-1", journal=journal, now=NOW,
                        expected_dest=dest)
            # Adjustment 9: a legitimate retire tombstones the journal, so
            # reconcile reports the terminal retired state instead of
            # remaining stuck in the published-but-diverges blocking state.
            rec2 = host.reconcile(dest, journal=journal, now=NOW,
                                  **rec_kw(dest, pin,
                                           crl=receipt["crl_number"]))
            self.assertEqual(rec2["state"], "READER_RECONCILED_RETIRED")
            self.assertEqual(rec2["action_required"], "none")
            self.assertEqual(rec2["journal"]["phase"], "retired")

    def test_subq_journal_published_cut_leaves_previous_for_sweep(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-sprev-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-g1")
            dest = root / "reader-identity"
            host.publish_generation(dest, i1, s1, "op-g1",
                                    journal=root / "j1.json", now=NOW,
                                    **dest_kw(root, dest, pin,
                                              crl=r1["crl_number"]))
            s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-g2")

            def boom(phase):
                if phase == "journal-published":
                    raise RuntimeError("cut after journal publish")

            with self.assertRaises(RuntimeError):
                host.publish_generation(dest, i2, s2, "op-g2",
                                        journal=root / "j2.json", now=NOW,
                                        fault=boom,
                                        **dest_kw(root, dest, pin,
                                                  crl=r2["crl_number"]))
            prev = root / ".previous-op-g2"
            self.assertTrue(os.path.lexists(prev / "client/client.key"))
            swept = host.sweep_orphans(dest, journal=root / "j2.json",
                                       now=NOW, expected_dest=dest)
            self.assertFalse(os.path.lexists(prev))
            self.assertEqual(swept["swept"][0]["evidence"]["leaf_serial"],
                             r1["leaf_serial"])
            installed = host.verify_installed(
                dest, journal=root / "j2.json", now=NOW,
                **dest_kw(root, dest, pin, crl=r2["crl_number"]))
            self.assertEqual(installed["leaf_serial"], r2["leaf_serial"])

    def test_hardening_rsa_type_clean_and_issue_outdir_empty(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-hard-") as td:
            root = Path(td)
            vault, pub_path, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            ec_pub = ec.generate_private_key(ec.SECP256R1()).public_key()
            ec_pub_path = root / "ec.pub"
            ec_pub_path.write_bytes(ec_pub.public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo))
            with self.assertRaises(ValueError):
                issuer_pki.load_recipient_pub(ec_pub_path)
            with self.assertRaises(ValueError):
                issuer_pki.seal_vault(b"x", ec_pub, purpose="reader-ca",
                                      environment="prod", generation=1,
                                      op_id="op-x", ca_sha256=pin)
            # Non-empty issue output dir: refused before reserving a serial.
            staging = root / "staging-hard"
            host.generate_csr(staging, "op-hard", now=NOW)
            out_dir = root / "issued-hard"
            out_dir.mkdir()
            if os.name == "posix":
                os.chmod(out_dir, 0o700)
            (out_dir / "junk.txt").write_text("junk")
            before = len(issuer_pki.load_inventory(vault)["entries"])
            with self.assertRaises(ValueError):
                issuer_pki.op_issue(vault, staging / "client.csr", out_dir,
                                    priv, self.recipient_pin, "op-hard",
                                    "approval-hard", now=NOW,
                                    expected_ca_pin=pin,
                                    expected_crl_number=1)
            self.assertEqual(
                len(issuer_pki.load_inventory(vault)["entries"]), before)

    # 11. SubQ re-review adjustments on PR #737 (pre-merge) ----------------
    def test_adj1_issue_requires_floor_and_rollback_never_resigns(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj1-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, _i, _cr, receipt = self._issued(
                root, vault, priv, op_id="op-adj1-first")
            inv1 = (vault / "inventory.json").read_bytes()
            crl1 = (vault / "crl.pem").read_bytes()
            revoked = issuer_pki.op_revoke(
                vault, receipt["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-adj1-revoke", "approval-adj1-revoke",
                now=NOW, expected_ca_pin=pin, expected_crl_number=1)
            self.assertEqual(revoked["crl_number"], 2)
            staging = root / "staging-adj1"
            host.generate_csr(staging, "op-adj1", now=NOW)
            csr = staging / "client.csr"
            out_attempt = root / "issued-adj1-attempt"
            before = len(issuer_pki.load_inventory(vault)["entries"])
            # Without a floor after CRL #2 is known: hard rejection (TypeError
            # when omitted, ValueError when explicitly None), nothing signed.
            with self.assertRaises(TypeError):
                issuer_pki.op_issue(
                    vault, csr, out_attempt, priv, self.recipient_pin,
                    "op-adj1", "approval-adj1", now=NOW,
                    expected_ca_pin=pin)
            with self.assertRaises(ValueError):
                issuer_pki.op_issue(
                    vault, csr, out_attempt, priv, self.recipient_pin,
                    "op-adj1", "approval-adj1", now=NOW,
                    expected_ca_pin=pin, expected_crl_number=None)
            # CLI: --expected-crl-number is required by argparse (exit 2).
            cli_out = root / "issued-adj1-cli"
            r = run_cli([str(SCRIPTS / "research_reader_pki.py"), "issue",
                         "--vault", str(vault), "--csr", str(csr),
                         "--out", str(cli_out), "--decrypt-key", str(priv),
                         "--recipient-pin", self.recipient_pin,
                         "--expected-ca-pin", pin, "--op-id", "op-adj1-cli",
                         "--approval-ref", "approval-adj1"], cwd=str(root))
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(cli_out / "leaf.pem"))
            # Consistent joint rollback to CRL #1: floor=2 rejects before
            # any reservation/signature; no leaf is produced.
            issuer_pki.write_atomic(vault / "inventory.json", inv1, 0o600)
            issuer_pki.write_atomic(vault / "crl.pem", crl1, 0o400)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 1)
            with self.assertRaises(ValueError):
                issuer_pki.op_issue(
                    vault, csr, out_attempt, priv, self.recipient_pin,
                    "op-adj1-rb", "approval-adj1", now=NOW,
                    expected_ca_pin=pin, expected_crl_number=2)
            # The optional exact ledger pin is likewise enforced on issue.
            with self.assertRaises(ValueError):
                issuer_pki.op_issue(
                    vault, csr, out_attempt, priv, self.recipient_pin,
                    "op-adj1-rb2", "approval-adj1", now=NOW,
                    expected_ca_pin=pin, expected_crl_number=1,
                    expected_ledger_sha256=revoked["ledger_sha256"])
            self.assertEqual(
                len(issuer_pki.load_inventory(vault)["entries"]), before)
            self.assertFalse(os.path.lexists(out_attempt / "leaf.pem"))

    @unittest.skipUnless(os.name == "posix", "POSIX dest-parent modes")
    def test_adj2_dest_parent_existing_0755_accepted_0777_rejected(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj2-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(
                root, vault, priv, op_id="op-adj2")
            # Unit level: created-if-missing is 0700 (existing flows); an
            # existing parent is accepted without group/other write and
            # with correct owners, rejected otherwise.
            for mode, ok in ((0o700, True), (0o755, True), (0o777, False)):
                parent = root / ("parent-%o" % mode)
                parent.mkdir()
                os.chmod(parent, mode)
                try:
                    if ok:
                        host._ensure_dest_parent(
                            parent, expected_uid=os.getuid(),
                            expected_gid=os.getgid())
                    else:
                        with self.assertRaises(ValueError):
                            host._ensure_dest_parent(
                                parent, expected_uid=os.getuid(),
                                expected_gid=os.getgid())
                finally:
                    os.chmod(parent, 0o700)
            with self.assertRaises(ValueError):
                host._ensure_dest_parent(
                    root, expected_uid=os.getuid() + 4242,
                    expected_gid=os.getgid())
            with self.assertRaises(ValueError):
                host._ensure_dest_parent(
                    root, expected_uid=os.getuid(),
                    expected_gid=os.getgid() + 4242)
            # Integration: publish under a pre-existing 0755 parent (the
            # HOST-FACTS shape) succeeds and verifies.
            host_parent = root / "host-0755"
            host_parent.mkdir()
            os.chmod(host_parent, 0o755)
            dest = host_parent / "reader-identity"
            journal = root / "j-adj2.json"
            out = host.publish_generation(
                dest, issued, staging, "op-install-0755", journal=journal,
                now=NOW,
                **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            self.assertEqual(out["state"], "READER_GENERATION_PUBLISHED")
            installed = host.verify_installed(
                dest, journal=journal, now=NOW,
                **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            self.assertTrue(installed["pair_ok"])
            # Integration: a 0777 parent rejects before dest/journal exist.
            bad_parent = root / "host-0777"
            bad_parent.mkdir()
            os.chmod(bad_parent, 0o777)
            bad_dest = bad_parent / "reader-identity"
            bad_journal = root / "j-adj2-bad.json"
            try:
                with self.assertRaises(ValueError):
                    host.publish_generation(
                        bad_dest, issued, staging, "op-install-bad",
                        journal=bad_journal, now=NOW,
                        **dest_kw(root, bad_dest, pin,
                                  crl=receipt["crl_number"]))
                self.assertFalse(os.path.lexists(bad_dest))
                self.assertFalse(os.path.lexists(bad_journal))
            finally:
                os.chmod(bad_parent, 0o700)

    def test_adj3_truncated_deep_scan_fails_closed(self):
        # A .git below the scan depth cap: the unscanned remainder could
        # hide a worktree, so cleanup is refused and nothing is deleted.
        owned = temp_guard.make_exclusive_temp_dir(prefix="bk-adj3-deep-")
        try:
            deep = owned / "a" / "b" / "c" / "d" / "e" / "f" / "g"
            deep.mkdir(parents=True)
            witness = deep / "WORKING.txt"
            witness.write_text("deep-keep")
            (deep / ".git").mkdir()
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.safe_rmtree(owned)
            self.assertEqual(witness.read_text(), "deep-keep")
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.assert_not_repo_or_system_root(owned)
            self.assertTrue((deep / ".git").is_dir())
        finally:
            temp_guard.remove_tree_no_follow(owned)
        # Deep chain without any marker is still incomplete: fail closed.
        owned2 = temp_guard.make_exclusive_temp_dir(prefix="bk-adj3-nogit-")
        try:
            deep2 = owned2 / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "h"
            deep2.mkdir(parents=True)
            (deep2 / "WORKING.txt").write_text("deep-nogit-keep")
            with self.assertRaises(temp_guard.UnsafeCleanupPath):
                temp_guard.assert_not_repo_or_system_root(owned2)
            self.assertEqual((deep2 / "WORKING.txt").read_text(),
                             "deep-nogit-keep")
        finally:
            temp_guard.remove_tree_no_follow(owned2)
        # Shallow, complete, marker-free scan: allowed and cleans up whole.
        owned3 = temp_guard.make_exclusive_temp_dir(prefix="bk-adj3-shallow-")
        (owned3 / "nested").mkdir()
        (owned3 / "nested" / "f.txt").write_text("gone")
        temp_guard.assert_not_repo_or_system_root(owned3)
        temp_guard.safe_rmtree(owned3)
        self.assertFalse(os.path.lexists(owned3))

    def test_adj4_validate_leaf_with_crl_requires_floor(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj4-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, issued, _cr, _r = self._issued(root, vault, priv,
                                               op_id="op-adj4")
            ca = x509.load_pem_x509_certificate((issued / "ca.pem").read_bytes())
            leaf = x509.load_pem_x509_certificate(
                (issued / "leaf.pem").read_bytes())
            crl = x509.load_pem_x509_crl((issued / "crl.pem").read_bytes())
            with self.assertRaises(ValueError):
                issuer_pki.validate_leaf(leaf, ca, now=NOW, crl=crl, pin=pin)
            with self.assertRaises(ValueError):
                issuer_pki.validate_leaf(
                    leaf, ca, now=NOW, crl=crl, pin=pin,
                    expected_crl_number=0)
            info = issuer_pki.validate_leaf(
                leaf, ca, now=NOW, crl=crl, pin=pin, expected_crl_number=1)
            self.assertEqual(info["crl_number"], 1)
            # No CRL supplied: floor is not demanded (construction path).
            info2 = issuer_pki.validate_leaf(leaf, ca, now=NOW, pin=pin)
            self.assertIsNone(info2["crl_number"])

    def test_adj5_op_verify_without_crl_omits_synthetic_fields(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj5-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, issued, _cr, receipt = self._issued(root, vault, priv,
                                                    op_id="op-adj5")
            ca_only = issuer_pki.op_verify(
                ca_pem=issued / "ca.pem", pin=pin, expected_crl_number=1,
                now=NOW)
            self.assertNotIn("crl_number", ca_only)
            self.assertNotIn("ledger_sha256", ca_only)
            ca_crl = issuer_pki.op_verify(
                ca_pem=issued / "ca.pem", crl_pem=issued / "crl.pem",
                pin=pin, expected_crl_number=1, now=NOW)
            self.assertEqual(ca_crl["crl_number"], receipt["crl_number"])
            self.assertNotIn("ledger_sha256", ca_crl)
            leaf_crl = issuer_pki.op_verify(
                ca_pem=issued / "ca.pem", leaf_pem=issued / "leaf.pem",
                crl_pem=issued / "crl.pem", pin=pin,
                expected_crl_number=1, now=NOW)
            self.assertEqual(leaf_crl["crl_number"], receipt["crl_number"])
            self.assertNotIn("ledger_sha256", leaf_crl)
            # Vault verify reads a real ledger: both fields are genuine.
            inv = issuer_pki.load_inventory(vault)
            vault_out = issuer_pki.op_verify(
                vault=vault, pin=pin, expected_crl_number=1, now=NOW)
            self.assertEqual(vault_out["crl_number"], inv["crl_number"])
            self.assertEqual(vault_out["ledger_sha256"],
                             issuer_pki.ledger_sha256(inv))

    def test_adj6_reconcile_published_rechecks_key_pair(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj6-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            staging, issued, _cr, receipt = self._issued(
                root, vault, priv, op_id="op-adj6")
            dest = root / "reader-identity"
            journal = root / "journal.json"
            host.publish_generation(
                dest, issued, staging, "op-install-1", journal=journal,
                now=NOW,
                **dest_kw(root, dest, pin, crl=receipt["crl_number"]))
            rec = host.reconcile(
                dest, journal=journal, now=NOW,
                **rec_kw(dest, pin, crl=receipt["crl_number"]))
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")
            self.assertTrue(rec["pair_ok"])
            # Swap only the private key: every public hash still matches
            # the journal, yet reconcile must diverge on the SPKI pair.
            key_bytes = (dest / "client/client.key").read_bytes()
            other = ec.generate_private_key(ec.SECP256R1())
            issuer_pki.write_atomic(dest / "client/client.key",
                                    issuer_pki.key_pem(other), 0o400)
            rec2 = host.reconcile(
                dest, journal=journal, now=NOW,
                **rec_kw(dest, pin, crl=receipt["crl_number"]))
            self.assertEqual(rec2["state"],
                             "READER_RECONCILED_PUBLISHED_BUT_DEST_DIVERGES")
            self.assertFalse(rec2["pair_ok"])
            self.assertTrue(rec2["dest_matches_journal"])
            self.assertTrue(rec2["action_required"].startswith("blocking"))
            issuer_pki.write_atomic(dest / "client/client.key",
                                    key_bytes, 0o400)
            rec3 = host.reconcile(
                dest, journal=journal, now=NOW,
                **rec_kw(dest, pin, crl=receipt["crl_number"]))
            self.assertEqual(rec3["state"], "READER_RECONCILED_PUBLISHED")
            self.assertTrue(rec3["pair_ok"])

    @unittest.skipUnless(os.name == "posix", "POSIX ancestor modes")
    def test_adj7_check_parents_private_walks_chain(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj7-") as td:
            root = Path(td)
            mid = root / "mid"
            mid.mkdir()
            os.chmod(mid, 0o700)
            vault = mid / "vault"
            issuer_pki.ensure_private_dir(vault)
            issuer_pki.check_parents_private(vault)
            # A group/other-writable *grandparent* (not the nearest
            # ancestor) is now caught: the whole chain below the temp
            # boundary is walked, not just the nearest existing ancestor.
            os.chmod(mid, 0o777)
            try:
                with self.assertRaises(ValueError):
                    issuer_pki.check_parents_private(vault)
            finally:
                os.chmod(mid, 0o700)
            issuer_pki.check_parents_private(vault)
            os.chmod(vault, 0o777)
            try:
                with self.assertRaises(ValueError):
                    issuer_pki.check_parents_private(vault)
            finally:
                os.chmod(vault, 0o700)

    def test_adj9_retire_tombstones_journal_then_republish_allowed(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj9-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-adj9-g1")
            dest = root / "reader-identity"
            journal = root / "journal.json"
            host.publish_generation(
                dest, i1, s1, "op-install-1", journal=journal, now=NOW,
                **dest_kw(root, dest, pin, crl=r1["crl_number"]))
            out = host.retire(dest, "op-retire-1", journal=journal, now=NOW,
                              expected_dest=dest)
            self.assertEqual(out["state"], "READER_GENERATION_RETIRED")
            self.assertTrue(out["journal_archived"])
            self.assertEqual(out["journal_phase"], "retired")
            self.assertFalse(os.path.lexists(dest))
            doc = json.loads(journal.read_text())
            self.assertEqual(doc["phase"], "retired")
            self.assertEqual(doc["previous_phase"], "published")
            self.assertEqual(doc["retire_op_id"], "op-retire-1")
            self.assertEqual(doc["op_id"], "op-install-1")
            rec = host.reconcile(
                dest, journal=journal, now=NOW,
                **rec_kw(dest, pin, crl=r1["crl_number"]))
            self.assertEqual(rec["state"], "READER_RECONCILED_RETIRED")
            self.assertEqual(rec["action_required"], "none")
            # A fresh generation publishes over the retired journal.
            s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-adj9-g2")
            out2 = host.publish_generation(
                dest, i2, s2, "op-install-2", journal=journal, now=NOW,
                **dest_kw(root, dest, pin, crl=r2["crl_number"]))
            self.assertEqual(out2["state"], "READER_GENERATION_PUBLISHED")
            self.assertEqual(json.loads(journal.read_text())["phase"],
                             "published")
            installed = host.verify_installed(
                dest, journal=journal, now=NOW,
                **dest_kw(root, dest, pin, crl=r2["crl_number"]))
            self.assertTrue(installed["pair_ok"])

    @unittest.skipUnless(os.name == "posix", "POSIX artifact modes")
    def test_adj10_init_resume_rejects_wrong_artifact_mode(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-adj10-") as td:
            root = Path(td)
            pub = self._write_recipient(root)
            vault = root / "vault"
            copy2 = root / "ca-envelope-copy2.json"
            fired = {"done": False}

            def fault(phase):
                if phase == "envelope-published" and not fired["done"]:
                    fired["done"] = True
                    raise RuntimeError("injected cut")

            with self.assertRaises(RuntimeError):
                issuer_pki.op_init_ca(
                    vault, pub, self.recipient_pin, 1, "op-init-1",
                    "approval-ca-1", copy2=copy2, now=NOW, fault=fault)
            ca_before = issuer_pki.load_init_journal(vault)["ca_sha256"]
            env_path = vault / "ca-envelope.json"
            self.assertEqual(mode_of(env_path), 0o600)
            # Same bytes, wrong mode: resume must refuse to adopt it.
            os.chmod(env_path, 0o644)
            try:
                with self.assertRaises(ValueError) as ctx:
                    issuer_pki.op_init_ca(
                        vault, pub, self.recipient_pin, 1, "op-init-1",
                        "approval-ca-1", copy2=copy2, now=NOW)
                self.assertIn("envelope-published", str(ctx.exception))
                self.assertIn("mode", str(ctx.exception))
                self.assertFalse(os.path.lexists(vault / "inventory.json"))
            finally:
                os.chmod(env_path, 0o600)
            receipt = issuer_pki.op_init_ca(
                vault, pub, self.recipient_pin, 1, "op-init-1",
                "approval-ca-1", copy2=copy2, now=NOW)
            self.assertEqual(receipt["ca_sha256"], ca_before)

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
            # Teardown: the descendant scan now (correctly) refuses the
            # owned root while the fake .git markers exist; remove those
            # empty marker dirs so context cleanup can proceed.
            for marker in (simrepo / ".git", wt / ".git"):
                try:
                    os.rmdir(marker)
                except OSError:
                    pass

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


    # 7. Piece 3 binding (runtime) + piece 5 retire note ------------------
    def _reader_runtime(self):
        svc = str(SCRIPTS.parent / "services" / "intelligence")
        if svc not in sys.path:
            sys.path.insert(0, svc)
        import intelligence.research_reader_identity as rt
        return rt

    def _binding_kwargs(self, root):
        kw = {}
        if os.name == "posix":
            kw = {"expected_uid": os.getuid(), "expected_gid": os.getgid(),
                  "ancestor_root": root}
        return kw

    def _installed_with_binding(self, root, op="op-piece3"):
        rt = self._reader_runtime()
        vault, _p, priv, _c, init_receipt = self._vault(root)
        pin = init_receipt["ca_sha256"]
        staging, issued, _csr, receipt = self._issued(root, vault, priv, op_id=op)
        dest = root / "reader-identity"
        host.publish_generation(dest, issued, staging, "op-install-piece3",
                                now=NOW, **dest_kw(root, dest, pin,
                                                    crl=receipt["crl_number"]))
        helper = root / "aws_signing_helper"
        helper.write_bytes(b"fixture-helper\n")
        if os.name == "posix":
            helper.chmod(0o755)
        helper_sha = hashlib.sha256(helper.read_bytes()).hexdigest()
        binding = {"schema": rt.TRUST_SCHEMA, "generation": 2,
                   "account": rt.ACCOUNT, "region": rt.REGION,
                   "role_arn": rt.ROLE_ARN,
                   "anchor_arn": f"arn:aws:rolesanywhere:{rt.REGION}:{rt.ACCOUNT}:trust-anchor/11111111-1111-4111-8111-111111111111",
                   "profile_arn": f"arn:aws:rolesanywhere:{rt.REGION}:{rt.ACCOUNT}:profile/22222222-2222-4222-8222-222222222222",
                   "ca_sha256": pin, "expected_crl_number": receipt["crl_number"]}
        trust = dest.parent / "reader-identity-trust.json"
        trust.write_bytes(json.dumps(binding, sort_keys=True).encode() + b"\n")
        if os.name == "posix":
            trust.chmod(0o600)
        return rt, dest, pin, receipt, binding, helper, helper_sha

    def _verify_kw(self, root, helper, helper_sha):
        kw = self._binding_kwargs(root)
        kw.update({"now": NOW, "require_root": False, "helper": helper,
                   "expected_helper_sha": helper_sha})
        return kw

    def test_piece3_verify_local_binding_pin_and_pair(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-piece3-") as td:
            root = Path(td)
            rt, dest, pin, receipt, binding, helper, helper_sha = \
                self._installed_with_binding(root)
            kw = self._verify_kw(root, helper, helper_sha)
            load_kw = {k: v for k, v in self._binding_kwargs(root).items()
                       if k in ("expected_uid", "expected_gid")}
            loaded = rt.load_binding(dest=dest, **load_kw)
            self.assertEqual(loaded, binding)
            info = rt.verify_local(binding, expected_ca_pin=pin, dest=dest, **kw)
            self.assertTrue(info["pair_ok"] and info["chain_ok"])
            self.assertEqual(info["leaf_serial"], receipt["leaf_serial"])
            self.assertEqual(info["ca_sha256"], pin)
            # Pin wrong (independent or in binding) and absent all block.
            with self.assertRaises(ValueError):
                rt.verify_local(binding, expected_ca_pin="b" * 64, dest=dest, **kw)
            with self.assertRaises(ValueError):
                rt.verify_local(dict(binding, ca_sha256="b" * 64), dest=dest, **kw)
            no_pin = dict(binding)
            del no_pin["ca_sha256"]
            with self.assertRaises(ValueError):
                rt.verify_local(no_pin, dest=dest, **kw)
            with self.assertRaises(ValueError):
                rt.validate_binding(dict(binding, ca_sha256=rt.RETIRED_CA_PIN))
            # Pair divergence: a different key under the leaf blocks.
            keyp = dest / "client/client.key"
            other = ec.generate_private_key(ec.SECP256R1())
            if os.name == "posix":
                keyp.chmod(0o600)
            keyp.write_bytes(issuer_pki.key_pem(other))
            if os.name == "posix":
                keyp.chmod(0o400)
            with self.assertRaisesRegex(ValueError, "pair"):
                rt.verify_local(binding, dest=dest, **kw)
            # Restore the genuine key bytes from the staged generation:
            # republish is the supported path, here rewrite via staging.
            staging = root / "staging-op-piece3"
            if os.name == "posix":
                keyp.chmod(0o600)
            keyp.write_bytes(host.load_staged_key(staging) and
                             issuer_pki.key_pem(host.load_staged_key(staging)))
            if os.name == "posix":
                keyp.chmod(0o400)
            self.assertTrue(rt.verify_local(binding, dest=dest, **kw)["pair_ok"])
            # Non-terminal journal blocks.
            journal = dest.parent / "reader-pki-journal.json"
            doc = json.loads(journal.read_text())
            doc["phase"] = "prepared"
            journal.write_text(json.dumps(doc, sort_keys=True))
            with self.assertRaisesRegex(ValueError, "journal"):
                rt.verify_local(binding, dest=dest, **kw)
            doc["phase"] = "published"
            journal.write_text(json.dumps(doc, sort_keys=True))
            # helper_args: exact new targets, paths only, no secrets.
            args = rt.helper_args(binding, dest=dest, helper=helper)
            self.assertIn(binding["anchor_arn"], args)
            self.assertIn(binding["profile_arn"], args)
            self.assertNotIn(rt.RETIRED_ANCHOR_ARN, args)
            self.assertNotIn("PRIVATE", " ".join(args))
            # Divergence after retire blocks (archive dest + retired journal).
            host.retire(dest, "op-retire-piece3", now=NOW, expected_dest=dest)
            with self.assertRaises(ValueError):
                rt.verify_local(binding, dest=dest, **kw)
            state = rt.probe_state(binding, dest=dest)
            self.assertFalse(state["dest_present"])
            self.assertEqual(state["journal_phase"], "retired")

    def test_piece5_retire_reconciles_prepared_journal(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-retire5-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-r5-g1")
            dest = root / "reader-identity"
            journal = root / "journal.json"
            host.publish_generation(dest, i1, s1, "op-r5-install1", journal=journal,
                                    now=NOW, **dest_kw(root, dest, pin, crl=r1["crl_number"]))
            # Crashed second publish leaves a prepared journal for op2.
            s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-r5-g2")

            def boom(phase):
                if phase == "journal-prepared":
                    raise RuntimeError("injected cut")

            with self.assertRaises(RuntimeError):
                host.publish_generation(dest, i2, s2, "op-r5-install2", journal=journal,
                                        now=NOW, fault=boom,
                                        **dest_kw(root, dest, pin, crl=r2["crl_number"]))
            self.assertEqual(json.loads(journal.read_text())["phase"], "prepared")
            self.assertTrue(os.path.lexists(dest))
            cand = dest.parent / ".candidate-op-r5-install2"
            cand.mkdir()
            (cand / "leftover.txt").write_text("candidate-key-fixture")
            # Retire reconciles first (candidate cleaned, match recorded),
            # only then tombstones; the live tree is retired whole.
            out = host.retire(dest, "op-r5-retire", journal=journal, now=NOW,
                              expected_dest=dest)
            self.assertEqual(out["state"], "READER_GENERATION_RETIRED")
            self.assertTrue(out["reconciled_prepared"]["candidate_cleaned"])
            self.assertFalse(out["reconciled_prepared"]["dest_matched_prepared_journal"])
            self.assertFalse(os.path.lexists(cand))
            self.assertFalse(os.path.lexists(dest))
            doc = json.loads(journal.read_text())
            self.assertEqual(doc["phase"], "retired")
            self.assertEqual(doc["previous_phase"], "prepared")
            self.assertEqual(doc["reconciled_prepared"]["prepared_op_id"], "op-r5-install2")
            # Malformed prepared journal (no op_id) rejects BEFORE rename.
            s3, i3, _c3, r3 = self._issued(root, vault, priv, op_id="op-r5-g3")
            host.publish_generation(dest, i3, s3, "op-r5-install3", journal=journal,
                                    now=NOW, **dest_kw(root, dest, pin, crl=r3["crl_number"]))
            journal.write_text(json.dumps(
                {"schema": host.JOURNAL_SCHEMA, "phase": "prepared"}, sort_keys=True))
            with self.assertRaises(ValueError):
                host.retire(dest, "op-r5-retire2", journal=journal, now=NOW,
                            expected_dest=dest)
            self.assertTrue(os.path.lexists(dest))
            self.assertEqual(json.loads(journal.read_text())["phase"], "prepared")

    def test_piece3_templates_retarget_no_old_fallback(self):
        import re as _re
        base = SCRIPTS.parent / "infra" / "research-worker"
        old_ids = ("bab496f6-d084-4b2b-903a-4766c7f692f2",
                   "e4832a27-3259-44e5-a53d-92bd746fa470",
                   "5a498627a0991b99575be5f8d67ee23b32a28669c7c8a4bbaf206e42b6cd18a4")
        new_anchor = "arn:aws:rolesanywhere:us-east-1:765761474007:trust-anchor/11111111-1111-4111-8111-111111111111"
        new_profile = "arn:aws:rolesanywhere:us-east-1:765761474007:profile/22222222-2222-4222-8222-222222222222"
        pem = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
        params = {"ReaderCaCertificate": pem, "ReaderCaPinSha256": "c" * 64,
                  "ReaderGeneration": "g02",
                  "SecretArn": "arn:aws:secretsmanager:us-east-1:765761474007:secret:bakata/research/dropify/intelligence-AbC123",
                  "SecretVersionId": "a" * 32, "ControllerCaCertificate": pem,
                  "ReaderAnchorArn": new_anchor, "ReaderProfileArn": new_profile,
                  "AWS::AccountId": "765761474007"}
        getatt = {"ReaderAnchorV2": new_anchor, "ReaderProfileV2": new_profile,
                  "ReaderRole": "arn:aws:iam::765761474007:role/BakataIntelligenceDropiCatalogReader",
                  "ControllerAnchor": "arn:aws:rolesanywhere:us-east-1:765761474007:trust-anchor/33333333-3333-4333-8333-333333333333",
                  "ControllerProfile": "arn:aws:rolesanywhere:us-east-1:765761474007:profile/44444444-4444-4444-8444-444444444444",
                  "ControllerRole": "arn:aws:iam::765761474007:role/BakataIntelligenceCatalogCensusController",
                  "StopGroup": "arn:aws:scheduler:us-east-1:765761474007:schedule-group/bakata-prod-reader-stop",
                  "StopRole": "arn:aws:iam::765761474007:role/bakata-prod-reader-stop-watchdog-StopRole-0ypMK9tAkkcX"}

        def render(node):
            if isinstance(node, dict):
                if set(node) == {"Ref"}:
                    return params.get(node["Ref"], getatt.get(node["Ref"], node["Ref"]))
                if set(node) == {"Fn::GetAtt"}:
                    return getatt[node["Fn::GetAtt"][0]]
                if set(node) == {"Fn::Sub"}:
                    return _re.sub(r"\$\{([^}]+)\}",
                                   lambda m: str(params[m.group(1)]), node["Fn::Sub"])
                return {k: render(v) for k, v in node.items()}
            if isinstance(node, list):
                return [render(v) for v in node]
            return node

        docs = {}
        for name in ("reader-identity", "catalog-census-controller", "reader-stop-watchdog"):
            raw = (base / (name + ".template.json")).read_text()
            for old in old_ids:
                self.assertNotIn(old, raw, name)
            docs[name] = render(json.loads(raw))
            rendered = json.dumps(docs[name])
            for old in old_ids:
                self.assertNotIn(old, rendered, name + " rendered")
        reader_doc = docs["reader-identity"]
        self.assertNotIn("EnableReader", json.dumps(reader_doc))
        self.assertEqual(set(reader_doc["Resources"]),
                         {"ReaderAnchorV2", "ReaderRole", "ReaderProfileV2"})
        self.assertIs(reader_doc["Resources"]["ReaderAnchorV2"]["Properties"]["Enabled"], False)
        self.assertIs(reader_doc["Resources"]["ReaderProfileV2"]["Properties"]["Enabled"], False)
        self.assertEqual(reader_doc["Resources"]["ReaderProfileV2"]["Properties"]["DurationSeconds"], 900)
        self.assertEqual(reader_doc["Resources"]["ReaderProfileV2"]["Properties"]["RoleArns"],
                         ["arn:aws:iam::765761474007:role/BakataIntelligenceDropiCatalogReader"])
        trust = reader_doc["Resources"]["ReaderRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        self.assertEqual(len(trust), 1)
        self.assertEqual(trust[0]["Condition"]["ArnEquals"]["aws:SourceArn"], new_anchor)
        self.assertEqual(reader_doc["Outputs"]["ReaderCaPinSha256"]["Value"], "c" * 64)
        # No AllowedValues pinning any reader ARN param to a literal.
        for name in ("catalog-census-controller", "reader-stop-watchdog"):
            for param in ("ReaderAnchorArn", "ReaderProfileArn"):
                spec = json.loads((base / (name + ".template.json")).read_text())["Parameters"][param]
                self.assertNotIn("AllowedValues", spec)
                self.assertIn("AllowedPattern", spec)
        ctrl = docs["catalog-census-controller"]
        stmts = {s["Sid"]: s for s in
                 ctrl["Resources"]["ControllerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
        self.assertEqual(stmts["ExactReaderProfile"]["Resource"], new_profile)
        self.assertEqual(stmts["ExactReaderAnchor"]["Resource"], new_anchor)
        self.assertEqual(sorted(stmts["ExactReaderProfile"]["Action"]),
                         ["rolesanywhere:DisableProfile", "rolesanywhere:EnableProfile", "rolesanywhere:GetProfile"])
        session = json.loads(ctrl["Resources"]["ControllerProfile"]["Properties"]["SessionPolicy"])
        sstmts = {s["Sid"]: s for s in session["Statement"]}
        self.assertEqual(sstmts["ExactReaderProfile"]["Resource"], new_profile)
        self.assertEqual(sstmts["ExactReaderAnchor"]["Resource"], new_anchor)
        wd = docs["reader-stop-watchdog"]
        wstmts = wd["Resources"]["StopRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        by_action = {s["Action"]: s["Resource"] for s in wstmts}
        self.assertEqual(by_action, {"rolesanywhere:DisableProfile": new_profile,
                                     "rolesanywhere:DisableTrustAnchor": new_anchor})


    # Canonical CRL + custody (Sol delta / CORTE-2) ---------------------
    def test_issue_reuses_canonical_vault_crl(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-canon-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            vault_crl = (vault / "crl.pem").read_bytes()
            vault_crl_obj = x509.load_pem_x509_crl(vault_crl)
            der_sha = hashlib.sha256(
                vault_crl_obj.public_bytes(serialization.Encoding.DER)).hexdigest()
            _s1, i1, _c1, r1 = self._issued(root, vault, priv, op_id="op-canon-1", now=NOW)
            _s2, i2, _c2, r2 = self._issued(root, vault, priv, op_id="op-canon-2", now=NOW)
            for issued, receipt in ((i1, r1), (i2, r2)):
                self.assertEqual((issued / "crl.pem").read_bytes(), vault_crl)
                self.assertEqual(receipt["crl_sha256"], der_sha)
                self.assertEqual(receipt["crl_number"], 1)
            bundle_obj = x509.load_pem_x509_crl((i2 / "crl.pem").read_bytes())
            self.assertEqual(hashlib.sha256(
                bundle_obj.public_bytes(serialization.Encoding.DER)).hexdigest(), der_sha)

    def test_revoke_cut_resumes_publication_deterministically(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-revcut-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, _i, _c1, receipt = self._issued(root, vault, priv, op_id="op-rev-1", now=NOW)
            pre_ledger = issuer_pki.ledger_sha256(issuer_pki.load_inventory(vault))
            out_crl = root / "out-crl.pem"
            state = {"cut": True}

            def fault(phase):
                if phase == "revoke-inventory-published" and state["cut"]:
                    state["cut"] = False
                    raise RuntimeError("simulated cut")
            with self.assertRaises(RuntimeError):
                issuer_pki.op_revoke(
                    vault, receipt["leaf_serial"], "superseded", priv,
                    self.recipient_pin, "op-revoke-cut", "approval-revoke-cut",
                    out_crl=out_crl, now=NOW, expected_ca_pin=pin,
                    expected_crl_number=1, expected_ledger_sha256=pre_ledger,
                    fault=fault)
            # Ordinary ops fail closed on the pending mismatch...
            with self.assertRaises(ValueError):
                issuer_pki.load_inventory(vault)
            # ...a different revocation cannot hijack the resume...
            with self.assertRaises(ValueError):
                issuer_pki.op_revoke(
                    vault, receipt["leaf_serial"], "key_compromise", priv,
                    self.recipient_pin, "op-revoke-cut", "approval-revoke-cut",
                    out_crl=out_crl, now=NOW, expected_ca_pin=pin,
                    expected_crl_number=1, expected_ledger_sha256=pre_ledger)
            # ...and the same attempt resumes to one canonical DER object.
            resumed = issuer_pki.op_revoke(
                vault, receipt["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-revoke-cut", "approval-revoke-cut",
                out_crl=out_crl, now=NOW, expected_ca_pin=pin,
                expected_crl_number=1, expected_ledger_sha256=pre_ledger)
            self.assertEqual(resumed["state"], "READER_LEAF_REVOKED")
            self.assertEqual(resumed["crl_number"], 2)
            vault_crl = (vault / "crl.pem").read_bytes()
            self.assertEqual(out_crl.read_bytes(), vault_crl)
            crl_obj = x509.load_pem_x509_crl(vault_crl)
            self.assertEqual(resumed["crl_sha256"], hashlib.sha256(
                crl_obj.public_bytes(serialization.Encoding.DER)).hexdigest())
            self.assertIsNotNone(issuer_pki.load_inventory(vault))
            again = issuer_pki.op_revoke(
                vault, receipt["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-revoke-cut", "approval-revoke-cut",
                out_crl=out_crl, now=NOW, expected_ca_pin=pin,
                expected_crl_number=1, expected_ledger_sha256=pre_ledger)
            self.assertEqual(again, resumed)
            self.assertEqual((vault / "crl.pem").read_bytes(), vault_crl)

    # REC-2: CRL refresh + monotonic journal + AWS readback -------------
    def _refresh(self, vault, priv, pin, op_id, floor, **kw):
        kw.setdefault("now", NOW)
        return issuer_pki.op_refresh_crl(
            vault, priv, self.recipient_pin, op_id,
            kw.pop("approval_ref", "approval-" + op_id),
            expected_ca_pin=pin, expected_crl_number=floor, **kw)

    @staticmethod
    def _crl_revoked_serials(crl_obj):
        return {format(rc.serial_number, "x") for rc in crl_obj}

    def _assert_journal_chain(self, vault, expected):
        """Chain-verify the CRL journal and bind its tail to the vault.

        ``load_crl_journal`` already validates contiguity and the entry
        hash chain; this helper additionally recomputes every entry
        hash, checks the prev_hash linkage from genesis, and requires
        the last entry to match the current inventory number and the
        vault CRL DER hash.
        """
        inv = issuer_pki.load_inventory(vault)
        journal = issuer_pki.load_crl_journal(vault, inv=inv)
        self.assertIsNotNone(journal)
        self.assertEqual(
            [(e["seq"], e["crl_number"], e["kind"], e["op_id"])
             for e in journal["entries"]],
            expected)
        prev_hash = issuer_pki._CRL_GENESIS_PREV_HASH
        for entry in journal["entries"]:
            self.assertEqual(entry["prev_hash"], prev_hash)
            self.assertEqual(entry["entry_hash"],
                             issuer_pki._crl_journal_entry_hash(entry))
            prev_hash = entry["entry_hash"]
        vault_crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
        last = journal["entries"][-1]
        self.assertEqual(last["crl_number"], inv["crl_number"])
        self.assertEqual(last["crl_sha256"], hashlib.sha256(
            vault_crl.public_bytes(serialization.Encoding.DER)).hexdigest())
        return journal

    def test_rec2_refresh_consecutive_preserves_revocation_and_leaf(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-ref-") as td:
            root = Path(td)
            # Empty revocation set: two refreshes, consecutive numbers.
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            f1 = self._refresh(vault, priv, pin, "op-ref-empty-1", 1)
            f2 = self._refresh(vault, priv, pin, "op-ref-empty-2", 2)
            self.assertEqual((f1["crl_number"], f2["crl_number"]), (2, 3))
            for receipt in (f1, f2):
                self.assertEqual(receipt["state"], "READER_CRL_REFRESHED")
                self.assertEqual(receipt["revoked_serials_count"], 0)
                self.assertEqual(receipt["ca_fingerprint"], pin)
                self.assertEqual(receipt["generation"], 1)
                self.assertTrue(receipt["next_update_utc"].endswith("Z"))
                self.assertNotIn("PRIVATE KEY", json.dumps(receipt))
            vault_crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            self.assertEqual(f2["crl_sha256"], hashlib.sha256(
                vault_crl.public_bytes(serialization.Encoding.DER)).hexdigest())
            self.assertEqual(self._crl_revoked_serials(vault_crl), set())
            journal = issuer_pki.load_crl_journal(
                vault, inv=issuer_pki.load_inventory(vault))
            self.assertEqual(
                [(e["seq"], e["crl_number"], e["kind"]) for e in journal["entries"]],
                [(1, 1, "init"), (2, 2, "refresh"), (3, 3, "refresh")])
            self.assertEqual(f2["next_update_utc"],
                             issuer_pki.iso_z(issuer_pki.crl_next_update(vault_crl)))
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-ref2-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _sk, keep_dir, _ck, keep = self._issued(
                root, vault, priv, op_id="op-ref-keep")
            _sr, _ir, _cr, doomed = self._issued(
                root, vault, priv, op_id="op-ref-doomed")
            issuer_pki.op_revoke(
                vault, doomed["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-ref-revoke", "approval-ref-revoke",
                now=NOW, expected_ca_pin=pin, expected_crl_number=1)
            f1 = self._refresh(vault, priv, pin, "op-ref-rev-1", 2)
            f2 = self._refresh(vault, priv, pin, "op-ref-rev-2", 3)
            self.assertEqual((f1["crl_number"], f2["crl_number"]), (3, 4))
            self.assertEqual(f1["revoked_serials_count"], 1)
            self.assertEqual(f2["revoked_serials_count"], 1)
            vault_crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            self.assertEqual(self._crl_revoked_serials(vault_crl),
                             {doomed["leaf_serial"]})
            # Refresh revoked nobody new: the healthy leaf still verifies
            # under the refreshed CRL; the revoked one still rejects.
            ca = issuer_pki.load_ca(vault)
            keep_leaf = x509.load_pem_x509_certificate(
                (keep_dir / "leaf.pem").read_bytes())
            info = issuer_pki.validate_leaf(
                keep_leaf, ca, now=NOW, crl=vault_crl, pin=pin,
                expected_crl_number=4, require_crl=True)
            self.assertTrue(info["chain_ok"])
            doomed_leaf = x509.load_pem_x509_certificate(
                (_ir / "leaf.pem").read_bytes())
            with self.assertRaisesRegex(ValueError, "revoked"):
                issuer_pki.validate_leaf(
                    doomed_leaf, ca, now=NOW, crl=vault_crl, pin=pin,
                    expected_crl_number=4, require_crl=True)

    def test_rec2_refresh_cut_after_inventory_resumes_same_der(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-cut-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, _i, _c1, receipt = self._issued(root, vault, priv, op_id="op-cut-1")
            pre_ledger = issuer_pki.ledger_sha256(
                issuer_pki.load_inventory(vault))
            state = {"cut": True}

            def fault(phase):
                if phase == "refresh-inventory-published" and state["cut"]:
                    state["cut"] = False
                    raise RuntimeError("simulated cut")
            with self.assertRaises(RuntimeError):
                self._refresh(vault, priv, pin, "op-cut-refresh",
                              1, fault=fault, approval_ref="approval-cut")
            # Ordinary ops fail closed on the pending mismatch.
            with self.assertRaises(ValueError):
                issuer_pki.load_inventory(vault)
            staging2 = root / "staging-after-cut"
            host.generate_csr(staging2, "op-after-cut", now=NOW)
            out_dir = root / "should-stay-empty"
            with self.assertRaises(ValueError):
                issuer_pki.op_issue(
                    vault, staging2 / "client.csr", out_dir, priv,
                    self.recipient_pin, "op-after-cut", "approval-x",
                    now=NOW, expected_ca_pin=pin, expected_crl_number=1)
            self.assertEqual(list(out_dir.iterdir()), [])
            # Neither a different op nor a different approval may hijack.
            with self.assertRaises(ValueError):
                self._refresh(vault, priv, pin, "op-other-refresh", 1,
                              approval_ref="approval-cut")
            with self.assertRaises(ValueError):
                self._refresh(vault, priv, pin, "op-cut-refresh", 1,
                              approval_ref="approval-wrong")
            out_crl = root / "resumed-crl.pem"
            resumed = self._refresh(
                vault, priv, pin, "op-cut-refresh", 1, out_crl=out_crl,
                approval_ref="approval-cut",
                expected_ledger_sha256=pre_ledger)
            self.assertEqual(resumed["crl_number"], 2)
            self.assertEqual(resumed["crl_sha256"], hashlib.sha256(
                x509.load_pem_x509_crl(out_crl.read_bytes()).public_bytes(
                    serialization.Encoding.DER)).hexdigest())
            self.assertEqual(out_crl.read_bytes(),
                             (vault / "crl.pem").read_bytes())
            vault_crl_bytes = (vault / "crl.pem").read_bytes()
            receipt_bytes = (vault / "receipt-refresh-crl.json").read_bytes()
            journal = issuer_pki.load_crl_journal(
                vault, inv=issuer_pki.load_inventory(vault))
            self.assertEqual(
                [(e["crl_number"], e["kind"], e["op_id"])
                 for e in journal["entries"]],
                [(1, "init", "op-init-1"), (2, "refresh", "op-cut-refresh")])
            # Second resume: same receipt, same bytes everywhere.
            again = self._refresh(
                vault, priv, pin, "op-cut-refresh", 1, out_crl=out_crl,
                approval_ref="approval-cut",
                expected_ledger_sha256=pre_ledger)
            self.assertEqual(again, resumed)
            self.assertEqual((vault / "crl.pem").read_bytes(), vault_crl_bytes)
            self.assertEqual(
                (vault / "receipt-refresh-crl.json").read_bytes(), receipt_bytes)
            # A cut right after the intent (before inventory) also resumes.
            state2 = {"cut": True}

            def fault2(phase):
                if phase == "refresh-journal-published" and state2["cut"]:
                    state2["cut"] = False
                    raise RuntimeError("simulated cut")
            with self.assertRaises(RuntimeError):
                self._refresh(vault, priv, pin, "op-cut-refresh-2", 2,
                              fault=fault2, approval_ref="approval-cut-2")
            # Even before the inventory advance, the recorded intent is a
            # pending publication: ordinary loads fail closed until resume.
            with self.assertRaisesRegex(ValueError, "Pending CRL refresh"):
                issuer_pki.load_inventory(vault)
            done = self._refresh(vault, priv, pin, "op-cut-refresh-2", 2,
                                 approval_ref="approval-cut-2")
            self.assertEqual(done["crl_number"], 3)

    def test_rec2_refresh_rejects_lower_and_unaccredited(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-low-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            self._issued(root, vault, priv, op_id="op-low-1")
            inv1 = (vault / "inventory.json").read_bytes()
            crl1 = (vault / "crl.pem").read_bytes()
            self._refresh(vault, priv, pin, "op-low-ref-1", 1)
            self._refresh(vault, priv, pin, "op-low-ref-2", 2)
            inv3 = (vault / "inventory.json").read_bytes()
            crl3 = (vault / "crl.pem").read_bytes()
            journal3 = (vault / "crl-journal.json").read_bytes()
            # Rolled-back pair (#1) under a journal that accredited #3:
            # advancing from the lower number is detected and refused.
            issuer_pki.write_atomic(vault / "inventory.json", inv1, 0o600)
            issuer_pki.write_atomic(vault / "crl.pem", crl1, 0o400)
            with self.assertRaises(ValueError):
                self._refresh(vault, priv, pin, "op-low-ref-3", 1)
            issuer_pki.write_atomic(vault / "inventory.json", inv3, 0o600)
            issuer_pki.write_atomic(vault / "crl.pem", crl3, 0o400)
            # Replaying an already-completed refresh op never advances again.
            with self.assertRaises(ValueError):
                self._refresh(vault, priv, pin, "op-low-ref-1", 3)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 3)
            self.assertEqual((vault / "crl.pem").read_bytes(), crl3)
            # Dropping the last journal entry loses accreditation of #3.
            doc = json.loads(journal3.decode())
            doc["entries"] = doc["entries"][:2]
            (vault / "crl-journal.json").write_text(
                json.dumps(doc, sort_keys=True))
            with self.assertRaises(ValueError):
                self._refresh(vault, priv, pin, "op-low-ref-4", 3)
            # A duplicated lower number in the journal breaks the chain.
            doc = json.loads(journal3.decode())
            doc["entries"][1]["crl_number"] = 1
            (vault / "crl-journal.json").write_text(
                json.dumps(doc, sort_keys=True))
            with self.assertRaises(ValueError):
                self._refresh(vault, priv, pin, "op-low-ref-5", 3)
            (vault / "crl-journal.json").write_bytes(journal3)
            done = self._refresh(vault, priv, pin, "op-low-ref-6", 3)
            self.assertEqual(done["crl_number"], 4)

    def test_rec2_b1_refresh_revoke_refresh_sequence_keeps_vault_usable(self):
        # SubQ-B1 regression: refresh (#2) -> revoke (#3) -> second
        # refresh (#4). The completed refresh intent (to_number=2) must
        # be inert history once revoke advances the number, not a
        # permanent "Pending CRL refresh publication" rejection.
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-b1-seq-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            self._assert_journal_chain(vault, [(1, 1, "init", "op-init-1")])
            _s, _i, _c1, doomed = self._issued(
                root, vault, priv, op_id="op-b1-doomed")
            f1 = self._refresh(vault, priv, pin, "op-b1-ref-1", 1)
            self.assertEqual(f1["crl_number"], 2)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 2)
            self._assert_journal_chain(
                vault, [(1, 1, "init", "op-init-1"),
                        (2, 2, "refresh", "op-b1-ref-1")])
            revoked = issuer_pki.op_revoke(
                vault, doomed["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-b1-revoke", "approval-b1-revoke",
                now=NOW, expected_ca_pin=pin, expected_crl_number=2)
            self.assertEqual(revoked["crl_number"], 3)
            # The vault must stay usable at #3 despite the intent
            # still recording to_number=2 (retained inert history).
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 3)
            intent_doc = json.loads(
                (vault / issuer_pki.CRL_REFRESH_JOURNAL_NAME).read_text())
            self.assertEqual((intent_doc["op_id"], intent_doc["to_number"]),
                             ("op-b1-ref-1", 2))
            self._assert_journal_chain(
                vault, [(1, 1, "init", "op-init-1"),
                        (2, 2, "refresh", "op-b1-ref-1"),
                        (3, 3, "revoke", "op-b1-revoke")])
            f2 = self._refresh(vault, priv, pin, "op-b1-ref-2", 3)
            self.assertEqual(f2["crl_number"], 4)
            self.assertEqual(f2["revoked_serials_count"], 1)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 4)
            journal = self._assert_journal_chain(
                vault, [(1, 1, "init", "op-init-1"),
                        (2, 2, "refresh", "op-b1-ref-1"),
                        (3, 3, "revoke", "op-b1-revoke"),
                        (4, 4, "refresh", "op-b1-ref-2")])
            self.assertEqual(f2["crl_sha256"],
                             journal["entries"][-1]["crl_sha256"])
            vault_crl = x509.load_pem_x509_crl((vault / "crl.pem").read_bytes())
            self.assertEqual(self._crl_revoked_serials(vault_crl),
                             {doomed["leaf_serial"]})

    def test_rec2_b1_rollback_below_completed_refresh_intent_rejected(self):
        # SubQ-B1 guardrail: after refresh #2 + revoke #3, restoring an
        # older inventory+CRL pair (#2 or #1) must still be rejected at
        # load; the completed-intent tolerance (>= its to_number, tail
        # bound) must not swallow the regression because the journal
        # tail (#3) no longer matches the rolled-back pair.
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-b1-rb-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _s, _i, _c1, doomed = self._issued(
                root, vault, priv, op_id="op-b1-rb-doomed")
            inv1 = (vault / "inventory.json").read_bytes()
            crl1 = (vault / "crl.pem").read_bytes()
            f1 = self._refresh(vault, priv, pin, "op-b1-rb-ref", 1)
            self.assertEqual(f1["crl_number"], 2)
            inv2 = (vault / "inventory.json").read_bytes()
            crl2 = (vault / "crl.pem").read_bytes()
            revoked = issuer_pki.op_revoke(
                vault, doomed["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-b1-rb-revoke", "approval-b1-rb-revoke",
                now=NOW, expected_ca_pin=pin, expected_crl_number=2)
            self.assertEqual(revoked["crl_number"], 3)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 3)
            inv3 = (vault / "inventory.json").read_bytes()
            crl3 = (vault / "crl.pem").read_bytes()

            def restore(inv_bytes, crl_bytes):
                issuer_pki.write_atomic(vault / "inventory.json", inv_bytes, 0o600)
                issuer_pki.write_atomic(vault / "crl.pem", crl_bytes, 0o400)

            # Rollback to the intent's own number (#2): rejected.
            restore(inv2, crl2)
            with self.assertRaisesRegex(ValueError, "Pending CRL refresh"):
                issuer_pki.load_inventory(vault)
            restore(inv3, crl3)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 3)
            # Rollback below the intent (#1): rejected.
            restore(inv1, crl1)
            with self.assertRaisesRegex(ValueError, "Pending CRL refresh"):
                issuer_pki.load_inventory(vault)
            # Restoring the current pair loads again; journal untouched.
            restore(inv3, crl3)
            self.assertEqual(issuer_pki.load_inventory(vault)["crl_number"], 3)
            self._assert_journal_chain(
                vault, [(1, 1, "init", "op-init-1"),
                        (2, 2, "refresh", "op-b1-rb-ref"),
                        (3, 3, "revoke", "op-b1-rb-revoke")])

    def test_rec2_b1_incomplete_refresh_intent_blocks_until_resume(self):
        # SubQ-B1 guardrail: a cut right after the intent is durable
        # (before inventory/CRL/journal publication) is NOT completed:
        # ordinary ops and any other op_id stay blocked until the
        # recorded op_id resumes it, completing the same DER, and a
        # second resume is idempotent. (Existing cut-after-inventory
        # coverage stays in test_rec2_refresh_cut_after_inventory_*.)
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-b1-cut-") as td:
            root = Path(td)
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            self._issued(root, vault, priv, op_id="op-b1-cut-1")
            pre_ledger = issuer_pki.ledger_sha256(
                issuer_pki.load_inventory(vault))
            state = {"cut": True}

            def fault(phase):
                if phase == "refresh-journal-published" and state["cut"]:
                    state["cut"] = False
                    raise RuntimeError("simulated cut")
            with self.assertRaises(RuntimeError):
                self._refresh(vault, priv, pin, "op-b1-cut-ref", 1,
                              fault=fault, approval_ref="approval-b1-cut")
            # Ordinary loads fail closed on the pending intent...
            with self.assertRaisesRegex(ValueError, "Pending CRL refresh"):
                issuer_pki.load_inventory(vault)
            # ...ordinary issuance stays blocked and writes nothing...
            staging2 = root / "staging-b1-after-cut"
            host.generate_csr(staging2, "op-b1-after-cut", now=NOW)
            out_dir = root / "b1-should-stay-empty"
            with self.assertRaises(ValueError):
                issuer_pki.op_issue(
                    vault, staging2 / "client.csr", out_dir, priv,
                    self.recipient_pin, "op-b1-after-cut", "approval-x",
                    now=NOW, expected_ca_pin=pin, expected_crl_number=1)
            self.assertEqual(list(out_dir.iterdir()), [])
            # ...and a different op_id cannot start a competing refresh.
            with self.assertRaisesRegex(ValueError, "different op_id"):
                self._refresh(vault, priv, pin, "op-b1-other-ref", 1,
                              approval_ref="approval-b1-cut")
            # The recorded op_id resumes to exactly the intended DER.
            out_crl = root / "b1-resumed-crl.pem"
            resumed = self._refresh(
                vault, priv, pin, "op-b1-cut-ref", 1, out_crl=out_crl,
                approval_ref="approval-b1-cut",
                expected_ledger_sha256=pre_ledger)
            self.assertEqual(resumed["crl_number"], 2)
            self.assertEqual(out_crl.read_bytes(),
                             (vault / "crl.pem").read_bytes())
            self.assertEqual(resumed["crl_sha256"], hashlib.sha256(
                x509.load_pem_x509_crl(out_crl.read_bytes()).public_bytes(
                    serialization.Encoding.DER)).hexdigest())
            self._assert_journal_chain(
                vault, [(1, 1, "init", "op-init-1"),
                        (2, 2, "refresh", "op-b1-cut-ref")])
            vault_crl_bytes = (vault / "crl.pem").read_bytes()
            receipt_bytes = (vault / "receipt-refresh-crl.json").read_bytes()
            # Second resume: same receipt, same bytes, no re-publication.
            again = self._refresh(
                vault, priv, pin, "op-b1-cut-ref", 1, out_crl=out_crl,
                approval_ref="approval-b1-cut",
                expected_ledger_sha256=pre_ledger)
            self.assertEqual(again, resumed)
            self.assertEqual((vault / "crl.pem").read_bytes(), vault_crl_bytes)
            self.assertEqual(
                (vault / "receipt-refresh-crl.json").read_bytes(), receipt_bytes)
            self._assert_journal_chain(
                vault, [(1, 1, "init", "op-init-1"),
                        (2, 2, "refresh", "op-b1-cut-ref")])

    def _readback_doc(self, rt, dest, pin, generation, number, **over):
        crl_obj = x509.load_pem_x509_crl((dest / "crl.pem").read_bytes())
        doc = {"schema": rt.READBACK_SCHEMA, "ca_fingerprint": pin,
               "generation": generation, "crl_number": number,
               "crl_sha256": hashlib.sha256(
                   crl_obj.public_bytes(serialization.Encoding.DER)).hexdigest(),
               "next_update_utc": issuer_pki.iso_z(
                   issuer_pki.crl_next_update(crl_obj)),
               "readback_at_utc": issuer_pki.iso_z(NOW),
               "crl_id": "fixture-crl-%d" % number,
               "anchor_id": rt.arn_id(
                   "arn:aws:rolesanywhere:%s:%s:trust-anchor/11111111-1111-4111-8111-111111111111" % (rt.REGION, rt.ACCOUNT), "anchor"),
               "profile_id": rt.arn_id(
                   "arn:aws:rolesanywhere:%s:%s:profile/22222222-2222-4222-8222-222222222222" % (rt.REGION, rt.ACCOUNT), "profile")}
        doc.update(over)
        return doc

    def test_rec2_readback_valid_and_rejections_verify_local(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-rec2-rb-") as td:
            root = Path(td)
            rt = self._reader_runtime()
            vault, _p, priv, _c, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            _sa, _ia, _ca, ra = self._issued(
                root, vault, priv, op_id="op-rb-doomed")
            issuer_pki.op_revoke(
                vault, ra["leaf_serial"], "superseded", priv,
                self.recipient_pin, "op-rb-revoke", "approval-rb-revoke",
                now=NOW, expected_ca_pin=pin, expected_crl_number=1)
            sb, ib, _cb, rb = self._issued(
                root, vault, priv, op_id="op-rb-keeper",
                expected_crl_number=2)
            self.assertEqual(rb["crl_number"], 2)
            dest = root / "reader-identity"
            host.publish_generation(
                dest, ib, sb, "op-rb-install", now=NOW,
                **dest_kw(root, dest, pin, crl=2))
            helper = root / "aws_signing_helper"
            helper.write_bytes(b"fixture-helper\n")
            if os.name == "posix":
                helper.chmod(0o755)
            helper_sha = hashlib.sha256(helper.read_bytes()).hexdigest()
            binding = {"schema": rt.TRUST_SCHEMA, "generation": 2,
                       "account": rt.ACCOUNT, "region": rt.REGION,
                       "role_arn": rt.ROLE_ARN,
                       "anchor_arn": "arn:aws:rolesanywhere:%s:%s:trust-anchor/11111111-1111-4111-8111-111111111111" % (rt.REGION, rt.ACCOUNT),
                       "profile_arn": "arn:aws:rolesanywhere:%s:%s:profile/22222222-2222-4222-8222-222222222222" % (rt.REGION, rt.ACCOUNT),
                       "ca_sha256": pin, "expected_crl_number": 2}
            kw = self._verify_kw(root, helper, helper_sha)
            doc = self._readback_doc(rt, dest, pin, 2, 2)
            # Valid explicit fixture receipt: same result as before + fence.
            info = rt.verify_local(binding, expected_ca_pin=pin, dest=dest,
                                   crl_readback=doc, **kw)
            self.assertTrue(info["pair_ok"] and info["chain_ok"])
            self.assertTrue(info["crl_readback_ok"])
            self.assertEqual(info["crl_number"], 2)
            self.assertEqual(info["crl_id"], "fixture-crl-2")
            self.assertEqual(info["crl_sha256"], doc["crl_sha256"])
            # Valid via the sibling file with require flag (production path).
            rb_path = dest.parent / "reader-crl-readback.json"
            rb_path.write_bytes(json.dumps(doc, sort_keys=True).encode() + b"\n")
            if os.name == "posix":
                rb_path.chmod(0o600)
            self.assertTrue(rt.verify_local(
                binding, expected_ca_pin=pin, dest=dest,
                require_crl_readback=True, **kw)["crl_readback_ok"])
            os.unlink(rb_path)
            # Missing receipt: required paths fail closed.
            with self.assertRaises(ValueError):
                rt.verify_local(binding, expected_ca_pin=pin, dest=dest,
                                require_crl_readback=True, **kw)
            with self.assertRaises(ValueError):
                rt.verify_local(binding, expected_ca_pin=pin, dest=dest,
                                crl_readback=root / "missing-readback.json",
                                **kw)
            # Legacy pure route without any receipt input stays intact.
            self.assertTrue(rt.verify_local(
                binding, expected_ca_pin=pin, dest=dest, **kw)["pair_ok"])
            bad_variants = [
                dict(doc, crl_sha256="b" * 64),
                dict(doc, crl_number=1),          # inferior to local #2
                dict(doc, crl_number=3),          # different from local
                dict(doc, ca_fingerprint="b" * 64),
                dict(doc, generation=3),
                dict(doc, generation="2"),
                dict(doc, readback_at_utc=issuer_pki.iso_z(
                    NOW + timedelta(hours=1))),   # future
                dict(doc, readback_at_utc=issuer_pki.iso_z(
                    NOW - timedelta(days=8))),    # stale >7d
                dict(doc, next_update_utc=issuer_pki.iso_z(
                    NOW + timedelta(hours=12))),  # wrong/<24h margin
                dict(doc, anchor_id="00000000-0000-0000-0000-000000000000"),
                dict(doc, profile_arn=binding["anchor_arn"]),
                dict(doc, crlId="other-id"),
                dict(doc, surprise="unexpected"),
                dict(doc, schema="bakata-reader-crl-readback-v0"),
            ]
            for bad in bad_variants:
                with self.subTest(bad=sorted(bad.items())[:2]):
                    with self.assertRaises(ValueError):
                        rt.verify_local(binding, expected_ca_pin=pin,
                                        dest=dest, crl_readback=bad, **kw)

    def test_rec2_readback_direct_margin_issuer_and_expired(self):
        rt = self._reader_runtime()
        check = issuer_pki.trunc(NOW)
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_cn = "bakata-prod-dropi-reader-ca-20261207-g01"
        ca = (x509.CertificateBuilder()
              .subject_name(issuer_pki.name(ca_cn))
              .issuer_name(issuer_pki.name(ca_cn))
              .public_key(ca_key.public_key()).serial_number(0xCA02)
              .not_valid_before(check - timedelta(days=1))
              .not_valid_after(check + timedelta(days=300))
              .sign(ca_key, hashes.SHA256()))
        pin = ca.fingerprint(hashes.SHA256()).hex()
        leaf_key = ec.generate_private_key(ec.SECP256R1())
        leaf = (x509.CertificateBuilder()
                .subject_name(issuer_pki.name(issuer_pki.LEAF_CN))
                .issuer_name(ca.subject)
                .public_key(leaf_key.public_key()).serial_number(0x1EAF02)
                .not_valid_before(check - timedelta(days=1))
                .not_valid_after(check + timedelta(days=200))
                .sign(ca_key, hashes.SHA256()))
        binding = {"schema": rt.TRUST_SCHEMA, "generation": 2,
                   "account": rt.ACCOUNT, "region": rt.REGION,
                   "role_arn": rt.ROLE_ARN,
                   "anchor_arn": "arn:aws:rolesanywhere:%s:%s:trust-anchor/11111111-1111-4111-8111-111111111111" % (rt.REGION, rt.ACCOUNT),
                   "profile_arn": "arn:aws:rolesanywhere:%s:%s:profile/22222222-2222-4222-8222-222222222222" % (rt.REGION, rt.ACCOUNT),
                   "ca_sha256": pin, "expected_crl_number": 3}

        def make_crl(next_days, issuer_cn=None, last_days=1):
            return (x509.CertificateRevocationListBuilder()
                    .issuer_name(issuer_pki.name(issuer_cn or ca_cn))
                    .last_update(check - timedelta(days=last_days))
                    .next_update(check + timedelta(days=next_days)
                                 if not isinstance(next_days, timedelta)
                                 else check + next_days)
                    .add_extension(x509.CRLNumber(3), critical=False)
                    .add_extension(x509.AuthorityKeyIdentifier
                                   .from_issuer_public_key(ca_key.public_key()),
                                   critical=False)
                    .sign(ca_key, hashes.SHA256()))

        def receipt_for(crl_obj, at=None, **over):
            doc = {"schema": rt.READBACK_SCHEMA, "ca_fingerprint": pin,
                   "generation": 2, "crl_number": 3,
                   "crl_sha256": hashlib.sha256(crl_obj.public_bytes(
                       serialization.Encoding.DER)).hexdigest(),
                   "next_update_utc": issuer_pki.iso_z(
                       issuer_pki.crl_next_update(crl_obj)),
                   "readback_at_utc": issuer_pki.iso_z(at or check)}
            doc.update(over)
            return doc

        long_crl = make_crl(2)
        info = rt.validate_crl_readback(
            receipt_for(long_crl), binding=binding, crl=long_crl,
            leaf=leaf, now=check)
        self.assertEqual(info["crl_number"], 3)
        # <24h from the readback to nextUpdate (receipt otherwise exact).
        short_crl = make_crl(timedelta(hours=12))
        with self.assertRaisesRegex(ValueError, "margin"):
            rt.validate_crl_readback(
                receipt_for(short_crl), binding=binding, crl=short_crl,
                leaf=leaf, now=check)
        # Inferior number to the local CRL.
        with self.assertRaises(ValueError):
            rt.validate_crl_readback(
                receipt_for(long_crl, crl_number=2), binding=binding,
                crl=long_crl, leaf=leaf, now=check)
        # CRL issuer differs from the leaf issuer.
        bad_issuer = make_crl(2, issuer_cn="bakata-prod-dropi-reader-ca-20261208-g01")
        with self.assertRaisesRegex(ValueError, "issuer"):
            rt.validate_crl_readback(
                receipt_for(bad_issuer), binding=binding, crl=bad_issuer,
                leaf=leaf, now=check)
        # nextUpdate already expired at verification time.
        expired = make_crl(timedelta(hours=-1), last_days=2)
        with self.assertRaisesRegex(ValueError, "expired"):
            rt.validate_crl_readback(
                receipt_for(expired, at=check - timedelta(days=2)),
                binding=binding, crl=expired, leaf=leaf, now=check)

    def test_encrypted_recipient_unlock_and_restore_crl(self):
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-pki-custody-") as td:
            root = Path(td)
            vault, _p, priv, copy2, init_receipt = self._vault(root)
            pin = init_receipt["ca_sha256"]
            enc = root / "recipient-enc.key"
            enc.write_bytes(self.recipient.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.BestAvailableEncryption(b"fixture-passphrase")))
            # Encrypted without a provider: explicit rejection, no prompt.
            with self.assertRaisesRegex(ValueError, "interactive unlock"):
                issuer_pki.load_recipient_priv(enc, self.recipient_pin)
            # Wrong passphrase: parser rejects; nothing leaks to stdout here.
            with self.assertRaises(ValueError):
                issuer_pki.load_recipient_priv(
                    enc, self.recipient_pin,
                    password_provider=lambda: "wrong-passphrase")
            key = issuer_pki.load_recipient_priv(
                enc, self.recipient_pin,
                password_provider=lambda: "fixture-passphrase")
            self.assertEqual(issuer_pki.spki_sha256(key.public_key()),
                             self.recipient_pin)
            # Unencrypted key never calls the provider.
            def boom():
                raise AssertionError("provider must not be called")
            issuer_pki.load_recipient_priv(priv, self.recipient_pin,
                                           password_provider=boom)
            # restore-check with a corresponding separate CRL succeeds and
            # binds its digest; a foreign CRL is rejected.
            separate = root / "separate-crl.pem"
            separate.write_bytes((vault / "crl.pem").read_bytes())
            restored = issuer_pki.op_restore_check(
                vault, copy2, enc, self.recipient_pin, now=NOW,
                expected_ca_pin=pin, expected_crl_number=1,
                crl_path=separate,
                password_provider=lambda: "fixture-passphrase")
            self.assertEqual(restored["state"], "READER_VAULT_RESTORE_OK")
            crl_obj = x509.load_pem_x509_crl(separate.read_bytes())
            self.assertEqual(restored["crl_sha256"], hashlib.sha256(
                crl_obj.public_bytes(serialization.Encoding.DER)).hexdigest())
            other_root = root / "other"
            other_root.mkdir()
            other_vault, _op, _opr, _oc, _or = self._vault(other_root)
            foreign = root / "foreign-crl.pem"
            foreign.write_bytes((other_vault / "crl.pem").read_bytes())
            with self.assertRaises(ValueError):
                issuer_pki.op_restore_check(
                    vault, copy2, enc, self.recipient_pin, now=NOW,
                    expected_ca_pin=pin, expected_crl_number=1,
                    crl_path=foreign,
                    password_provider=lambda: "fixture-passphrase")

    def test_station_preflight_is_read_only(self):
        out = issuer_pki.op_station_preflight(now=NOW)
        self.assertEqual(out["state"], "READER_STATION_PREFLIGHT")
        self.assertIn("ok", out)
        self.assertTrue(out["python_version"])
        self.assertTrue(out["cryptography_version"])
        self.assertEqual(out["activation"], False)

    def test_no_leaf_transfer_surface(self):
        # The leaf always originates on the host (csr); there is no
        # transfer-receiver variant in issuer, installer or CLI surface.
        for rel in ("research_reader_pki.py", "research_reader_pki_install.py"):
            text = (SCRIPTS / rel).read_text()
            self.assertNotIn("leaf-transfer", text)
            self.assertNotIn("leaf_transfer", text)
            self.assertNotIn("transfer", text.lower())
        parser = issuer_pki.build_parser()
        commands = set(parser._subparsers._group_actions[0].choices)
        self.assertEqual(commands, {"plan", "verify", "check-expiry",
                                    "init-ca", "issue", "rotate", "revoke",
                                    "refresh-crl",
                                    "list-reservations", "abandon-reserved",
                                    "mark-installed", "restore-check",
                                    "station-preflight"})


    def test_prepared_reconcile_terminal_transitions(self):
        # CORTE-3: prepared journals resolve durably to published (only
        # after full accreditation) or aborted (serial retained); crossed
        # pairs / stray files never publish and never admit.
        with temp_guard.exclusive_temp_dir(prefix="bk-reader-prepared-") as td:
            root = Path(td)
            rt, dest, pin, receipt, binding, helper, helper_sha = \
                self._installed_with_binding(root)
            kw = self._verify_kw(root, helper, helper_sha)
            crl_number = receipt["crl_number"]
            journal = dest.parent / "reader-pki-journal.json"
            doc = json.loads(journal.read_text())
            self.assertEqual(doc["phase"], "published")
            # Simulated crash after rename, before journal-published.
            doc["phase"] = "prepared"
            journal.write_text(json.dumps(doc, sort_keys=True))
            with self.assertRaises(ValueError):
                rt.verify_local(binding, dest=dest, **kw)
            # Crash again between candidate cleanup and journal write:
            # candidate is gone, journal still prepared, retry completes.
            cand = dest.parent / (".candidate-" + doc["op_id"])
            cand.mkdir()
            (cand / "leftover").write_bytes(b"x")
            def cut(phase):
                if phase == "prepared-candidate-cleaned":
                    raise RuntimeError("simulated cut")
            with self.assertRaises(RuntimeError):
                host.reconcile(dest, journal=journal, now=NOW, fault=cut,
                               **rec_kw(dest, pin, crl_number))
            self.assertFalse(os.path.lexists(cand))
            self.assertEqual(json.loads(journal.read_text())["phase"], "prepared")
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin, crl_number))
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")
            self.assertEqual(rec["prepared_resolution"], "published")
            self.assertTrue(rec["pair_ok"] and rec["dest_matches_journal"])
            self.assertEqual(json.loads(journal.read_text())["phase"], "published")
            self.assertTrue(rt.verify_local(binding, dest=dest, **kw)["pair_ok"])
            self.assertTrue(host.verify_installed(
                dest, journal=journal, now=NOW,
                **dest_kw(root, dest, pin, crl_number))["pair_ok"])
            # Crossed pair under a prepared journal never publishes.
            doc = json.loads(journal.read_text())
            doc["phase"] = "prepared"
            journal.write_text(json.dumps(doc, sort_keys=True))
            keyp = dest / "client/client.key"
            genuine = keyp.read_bytes()
            other = ec.generate_private_key(ec.SECP256R1())
            if os.name == "posix":
                keyp.chmod(0o600)
            keyp.write_bytes(issuer_pki.key_pem(other))
            if os.name == "posix":
                keyp.chmod(0o400)
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin, crl_number))
            self.assertEqual(rec["state"], "READER_RECONCILED_PREPARED_DIVERGES")
            self.assertEqual(rec["prepared_resolution"], "diverges")
            self.assertTrue(rec["prepared_detail"])
            self.assertEqual(json.loads(journal.read_text())["phase"], "prepared")
            with self.assertRaises(ValueError):
                rt.verify_local(binding, dest=dest, **kw)
            if os.name == "posix":
                keyp.chmod(0o600)
            keyp.write_bytes(genuine)
            if os.name == "posix":
                keyp.chmod(0o400)
            # Stray file under a prepared journal never publishes.
            stray = dest / "client/stray.txt"
            stray.write_bytes(b"stray")
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin, crl_number))
            self.assertEqual(rec["state"], "READER_RECONCILED_PREPARED_DIVERGES")
            stray.unlink()
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin, crl_number))
            self.assertEqual(rec["state"], "READER_RECONCILED_PUBLISHED")
            # Prepared with no destination aborts durably, serial retained.
            doc = json.loads(journal.read_text())
            doc["phase"] = "prepared"
            journal.write_text(json.dumps(doc, sort_keys=True))
            cand = dest.parent / (".candidate-" + doc["op_id"])
            cand.mkdir()
            (cand / "leftover").write_bytes(b"x")
            serial = doc["leaf_serial"]
            temp_guard.remove_tree_no_follow(dest)
            rec = host.reconcile(dest, journal=journal, now=NOW,
                                 **rec_kw(dest, pin, crl_number))
            self.assertEqual(rec["state"], "READER_RECONCILED_PREPARED_ABORTED")
            self.assertEqual(rec["prepared_resolution"], "aborted")
            self.assertFalse(os.path.lexists(cand))
            aborted = json.loads(journal.read_text())
            self.assertEqual(aborted["phase"], "aborted")
            self.assertEqual(aborted["leaf_serial"], serial)
            self.assertEqual(aborted["reconciled_prepared"]["leaf_serial"], serial)
            self.assertIn("serial", rec["action_required"])
            with self.assertRaises(ValueError):
                rt.verify_local(binding, dest=dest, **kw)

    def test_research_root_mode_contract(self):
        # CORTE-4 pure mode contract: only the production research root
        # is demanded exactly 0700; fixture paths are unconstrained.
        self.assertFalse(host._research_root_mode_ok(
            Path("/etc/bakata/research"), 0o755))
        self.assertTrue(host._research_root_mode_ok(
            Path("/etc/bakata/research"), 0o700))
        self.assertTrue(host._research_root_mode_ok(
            Path("/tmp/fixture/reader-identity"), 0o755))


def cls_pub(key):
    return key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo)


if __name__ == "__main__":
    unittest.main()
