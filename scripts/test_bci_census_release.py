"""Verify the actual immutable census package; no host writes or credentials."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
import zipfile

from research_census_release_package import pack, verify, sha, git, ROOT, SERVICE, TIMER, DROP, CONTROLLER, INITIAL, INFRA, PUBLISHER
from research_census_install_rehearsal import rehearse
from research_census_install_transaction import Transaction, package_plan, stage_for, STATE, PRIVATE, HISTORY, LOCK


class CensusReleaseTests(unittest.TestCase):
    def test_exact_commit_package_and_isolated_import(self):
        commit = git("rev-parse", "HEAD").decode().strip()
        raw = pack(commit)
        self.assertEqual(raw, pack(commit))
        digest = sha(raw)
        manifest = verify(raw, commit, digest)
        with self.assertRaises(ValueError):
            verify(raw+b"x", commit, digest)
        # Piece-3/4 manifest collection: the runtime binding modules travel
        # transitively with catalog_census_runtime; the offline issuer and
        # host installers must NOT travel in the census release package.
        files = set(manifest["files"])
        prefix = "release/services/intelligence/intelligence/"
        for name in ("research_reader_identity.py", "research_reader_window.py",
                     "research_reader_stop_watchdog.py", "catalog_census_runtime.py"):
            self.assertIn(prefix + name, files)
        for name in ("research_reader_pki.py", "research_reader_pki_install.py",
                     "research_census_install_transaction.py", "safe_temp_guard.py"):
            self.assertNotIn("release/scripts/" + name, files)
        with tempfile.TemporaryDirectory(prefix="bk-census-package-") as temp:
            root = Path(temp)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                # verify() has already compared every member to the reviewed
                # git tree, including path names and file types.
                z.extractall(root)
            release = root/"release"
            deployment = root/"deployment"
            unit = (deployment/SERVICE).read_text()
            self.assertIn("WorkingDirectory="+ROOT+commit, unit)
            self.assertIn("PYTHONPATH="+ROOT+commit+"/services/intelligence:", unit)
            self.assertIn("--publisher "+ROOT+commit+"/"+INFRA+PUBLISHER, unit)
            self.assertIn("--close-active", unit)
            self.assertIn("Persistent=false", (deployment/TIMER).read_text())
            self.assertEqual((root/"boot/research_live_census_boot.py").read_bytes(),
                             (release/"services/intelligence/intelligence/research_live_census_boot.py").read_bytes())
            self.assertFalse(json.loads((deployment/INITIAL).read_text())["approved"])
            template = json.loads((deployment/CONTROLLER).read_text())
            for name in ("ControllerAnchor", "ControllerProfile"):
                self.assertIs(template["Resources"][name]["Properties"]["Enabled"], False)
            env = {"PATH":os.environ.get("PATH","/usr/bin:/bin"),
                   "PYTHONPATH":str(release/"services/intelligence")+os.pathsep+str(release/"scripts"),
                   "PYTHONDONTWRITEBYTECODE":"1", "HOME":str(root),
                   "AWS_EC2_METADATA_DISABLED":"true"}
            subprocess.run([sys.executable,"-c",
                "import intelligence.catalog_census_runtime, intelligence.catalog_census_coordinator, intelligence.research_live_census_boot, research_live_pki, research_live_guarded_service"],
                env=env, cwd=release, check=True, timeout=20)
            # Validate PHP without loading WordPress or executing publication.
            subprocess.run(["php","-l",str(release/INFRA/PUBLISHER)],
                           env=env, cwd=release, check=True, timeout=15)
        recovery = rehearse(raw, commit, digest)
        self.assertEqual(recovery["state"], "CENSUS_INSTALL_RECOVERY_REHEARSAL_PASS")
        self.assertIs(recovery["activation"], False)
        self.assertTrue(recovery["rollback_interrupt_recovered"])
        print(json.dumps(recovery, sort_keys=True), flush=True)
        self.transaction_scenarios(package_plan(raw, commit, digest), commit, digest)
        print(json.dumps({"state":"CENSUS_RELEASE_PACKAGE_VERIFIED",
                          "commit":commit,"sha256":digest,
                          "files":len(manifest["files"]),"bytes":len(raw),
                          "activation":False},sort_keys=True),flush=True)


    def transaction_scenarios(self, plan, commit, digest):
        class Interrupted(Exception):
            pass

        names = list(plan)
        cases = [("journal", ""), ("staged", names[0]),
                 ("staged", names[-1]), ("published", names[0]),
                 ("published", names[len(names)//2]),
                 ("published", names[-1]), ("validated", "")]
        for phase, target in cases:
            with self.subTest(phase=phase, target=target), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                tx = Transaction(root, plan, commit, digest, {"fixture": True})
                marker = root/"history"
                marker.write_bytes(b"preserve")
                def inject(at, name):
                    if (at, name) == (phase, target):
                        raise Interrupted()
                def validate():
                    inject("validated", "")
                with self.assertRaises(Interrupted):
                    tx.install(validate=validate, fault=inject)
                self.assertTrue(tx.journal.is_file())
                with self.assertRaises(ValueError):
                    tx.install()
                # Interrupt deletion once, then recover repeatedly.
                if any((root/n).exists() or stage_for(root/n).exists() for n in names):
                    def stop_remove(at, name):
                        if at == "removed":
                            raise Interrupted()
                    with self.assertRaises(Interrupted):
                        tx.rollback(fault=stop_remove)
                result = tx.rollback()
                self.assertEqual(result["state"], "CENSUS_INSTALL_ROLLBACK_PASS")
                self.assertEqual(tx.rollback(), result)
                self.assertTrue(all(not os.path.lexists(root/n) and
                                    not os.path.lexists(stage_for(root/n)) for n in names))
                self.assertEqual(marker.read_bytes(), b"preserve")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            with tx.locked():
                with self.assertRaises(BlockingIOError):
                    tx.install()
            # Reject a dangling link at a destination before journal creation.
            late = root/names[-1]
            late.parent.mkdir(parents=True)
            late.symlink_to(root/"missing")
            with self.assertRaises(ValueError):
                tx.install()
            self.assertFalse(tx.journal.exists())
            late.unlink()
            result = tx.install()
            self.assertEqual(result["state"], "CENSUS_INACTIVE_INSTALL_PASS")
            self.assertFalse(result["activation"])
            self.assertTrue(all((root/n).read_bytes() == plan[n][0] for n in names))
            self.assertTrue(all((root/n).stat().st_mode & 0o777 == plan[n][1] for n in names))
            # Existing historical state must prevent rollback.
            history = root/PRIVATE[0]/"history"
            history.write_bytes(b"adopted")
            with self.assertRaises(ValueError):
                tx.rollback()
            history.unlink()
            late.chmod(0o600)
            before = {n: (root/n).read_bytes() for n in names}
            with self.assertRaises(ValueError):
                tx.rollback()
            self.assertEqual(before, {n: (root/n).read_bytes() for n in names})
            late.chmod(plan[names[-1]][1])
            original = tx.journal.read_bytes()
            tx.journal.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                tx.rollback()
            self.assertEqual(before, {n: (root/n).read_bytes() for n in names})
            tx.journal.write_bytes(original)
            tx.rollback()
            self.assertTrue(tx.receipt.exists() and tx.recovered.exists())
        print(json.dumps({"state": "CENSUS_TRANSACTION_FIXTURES_PASS",
                          "fault_cases": len(cases), "activation": False}), flush=True)


    def test_archive_rolled_back_and_bounded_resume(self):
        commit = git("rev-parse", "HEAD").decode().strip()
        raw = pack(commit)
        digest = sha(raw)
        plan = package_plan(raw, commit, digest)
        # Happy path: archive preserves evidence, bounded resume reinstalls
        # the exact package, and a second archive under the same op collides.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            archived = tx.archive_rolled_back("op-archive-1")
            self.assertEqual(archived["state"], "CENSUS_ROLLED_BACK_ARCHIVED")
            self.assertFalse(archived["activation"])
            hist = root/HISTORY/(commit+"-op-archive-1")
            self.assertEqual((hist/"transaction.json").read_bytes(), tx.expected)
            self.assertEqual((hist/"rolled-back.json").read_bytes(), tx.rolled_back)
            self.assertEqual((hist/"installed.json").read_bytes(), tx.accepted)
            self.assertTrue((root/HISTORY/(commit+"-op-archive-1.json")).is_file())
            self.assertFalse(tx.journal.exists())
            # CORTE-1: the lock stays at its stable path outside the moved
            # tree; the archived directory carries no lock file.
            self.assertTrue((root/LOCK).is_file())
            self.assertFalse((hist/"lock").exists())
            resumed = tx.install_after_archive("op-archive-1")
            self.assertEqual(resumed["state"], "CENSUS_INACTIVE_INSTALL_PASS")
            self.assertTrue(all((root/n).read_bytes() == plan[n][0] for n in plan))
            # Evidence of the first cycle survives the resumed install.
            self.assertEqual((hist/"rolled-back.json").read_bytes(), tx.rolled_back)
            tx.rollback()
            with self.assertRaises(ValueError):
                tx.archive_rolled_back("op-archive-1")
            self.assertEqual((hist/"transaction.json").read_bytes(), tx.expected)
            self.assertTrue(tx.journal.exists())
        # Out-of-window rejection: pre-B not accredited -> nothing installed.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            tx.archive_rolled_back("op-preb")
            def deny_pre_b():
                raise ValueError("pre-B not accredited")
            with self.assertRaisesRegex(ValueError, "pre-B not accredited"):
                tx.install_after_archive("op-preb", pre_validate=deny_pre_b)
            self.assertFalse(tx.journal.exists())
            self.assertTrue(all(not os.path.lexists(root/n) for n in plan))
        # Tampered archived history -> resume refuses, targets stay absent.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            tx.archive_rolled_back("op-tamper")
            hist = root/HISTORY/(commit+"-op-tamper")
            (hist/"transaction.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                tx.install_after_archive("op-tamper")
            self.assertTrue(all(not os.path.lexists(root/n) for n in plan))
        # Archive without a rolled-back receipt refuses.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            with self.assertRaises((ValueError, OSError)):
                tx.archive_rolled_back("op-empty")
        print(json.dumps({"state": "CENSUS_ARCHIVE_RESUME_FIXTURES_PASS",
                          "activation": False}), flush=True)

    def test_archive_cut_after_rename_resumes_receipt(self):
        # CORTE-1: cut after the rename but before the archive receipt,
        # two distinct commits with exact old receipts, destination
        # collision, a second process holding the stable lock, and the
        # pre-B STOP gates (roots/boot/controller via validate).
        commit = git("rev-parse", "HEAD").decode().strip()
        raw = pack(commit)
        digest = sha(raw)
        plan = package_plan(raw, commit, digest)
        other_commit = "b" * 40
        other_digest = "c" * 64

        class Interrupted(Exception):
            pass

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            # Cut between rename and receipt publication.
            def cut(phase):
                if phase == "archived-renamed":
                    raise Interrupted()
            with self.assertRaises(Interrupted):
                tx.archive_rolled_back("op-cut", fault=cut)
            hist = root/HISTORY/(commit+"-op-cut")
            self.assertTrue(hist.is_dir())
            self.assertEqual((hist/"transaction.json").read_bytes(), tx.expected)
            self.assertEqual((hist/"rolled-back.json").read_bytes(), tx.rolled_back)
            self.assertFalse((root/HISTORY/(commit+"-op-cut.json")).exists())
            self.assertFalse(tx.journal.exists())
            self.assertTrue((root/LOCK).is_file())
            # Resume publishes the receipt idempotently and exactly.
            resumed = tx.archive_rolled_back("op-cut")
            self.assertEqual(resumed["state"], "CENSUS_ROLLED_BACK_ARCHIVED")
            self.assertEqual(resumed["commit"], commit)
            import hashlib as _hashlib
            self.assertEqual(resumed["files_sha256"]["transaction.json"],
                             _hashlib.sha256(tx.expected).hexdigest())
            receipt_doc = json.loads((root/HISTORY/(commit+"-op-cut.json")).read_text())
            self.assertEqual(receipt_doc, resumed)
            self.assertEqual(tx.archive_rolled_back("op-cut"), resumed)
            # A different commit cannot resume this history nor consume it.
            tx_other = Transaction(root, plan, other_commit, other_digest,
                                   {"fixture": True, "second": True})
            with self.assertRaises(ValueError):
                tx_other.install_after_archive("op-cut")
            with self.assertRaises(ValueError):
                tx_other.archive_rolled_back("op-cut")
            # The other commit installs on its own exact inputs, archives
            # under its own name, and the first history stays byte-exact.
            tx_other.install()
            tx_other.rollback()
            archived_other = tx_other.archive_rolled_back("op-other")
            self.assertEqual(archived_other["commit"], other_commit)
            self.assertEqual((hist/"rolled-back.json").read_bytes(), tx.rolled_back)
            hist_other = root/HISTORY/(other_commit+"-op-other")
            self.assertEqual((hist_other/"transaction.json").read_bytes(), tx_other.expected)
            self.assertNotEqual(tx.expected, tx_other.expected)
            resumed_other = tx_other.install_after_archive("op-other")
            self.assertEqual(resumed_other["state"], "CENSUS_INACTIVE_INSTALL_PASS")
        # Collision: a pre-existing history target refuses before rename.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            hist_root = root/HISTORY
            hist_root.mkdir(parents=True, mode=0o700)
            clash = hist_root/(commit+"-op-clash")
            clash.mkdir(mode=0o700)
            (clash/"junk").write_bytes(b"preserve")
            with self.assertRaises(ValueError):
                tx.archive_rolled_back("op-clash")
            self.assertTrue(tx.journal.exists())
            self.assertEqual((clash/"junk").read_bytes(), b"preserve")
        # Another process holding the stable lock excludes archive.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            with tx.locked():
                with self.assertRaises(BlockingIOError):
                    tx.archive_rolled_back("op-locked")
            self.assertTrue(tx.journal.exists())
            self.assertFalse((root/HISTORY/(commit+"-op-locked")).exists())
        # Pre-B STOP (validate) refuses before any rename.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            tx = Transaction(root, plan, commit, digest, {"fixture": True})
            tx.install()
            tx.rollback()
            def deny():
                raise ValueError("pre-B not accredited")
            with self.assertRaisesRegex(ValueError, "pre-B not accredited"):
                tx.archive_rolled_back("op-stop", validate=deny)
            self.assertTrue(tx.journal.exists())
            self.assertFalse((root/HISTORY/(commit+"-op-stop")).exists())
        print(json.dumps({"state": "CENSUS_ARCHIVE_CUT_RESUME_FIXTURES_PASS",
                          "activation": False}), flush=True)

    def test_controller_partial_inspect_and_quarantine(self):
        # CORTE-4: partial namespace is diagnosed by step and quarantined
        # explicitly (rename + receipt) before any fresh prepare; a
        # complete namespace is never quarantined into a reissue.
        from research_catalog_controller_pki import (
            prepare, inspect_partial, quarantine_partial,
            ISSUER, IDENTITY, STAGING)
        now = datetime.now(timezone.utc)
        approval = {"approval_ref": "synthetic-fixture-only"}

        class Interrupted(Exception):
            pass

        for phase, expected_state in (("reserved", "reserved"),
                                      ("staged", "staged"),
                                      ("issuer-published", "issuer-published"),
                                      ("client-published", "client-published-no-receipt")):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temp:
                base = Path(temp).resolve()
                empty = inspect_partial(base)
                self.assertEqual(empty["state"], "namespace-empty")
                with self.assertRaises(ValueError):
                    quarantine_partial(base, "op-quar-empty", "approval-quar")
                def fault(at):
                    if at == phase:
                        raise Interrupted()
                with self.assertRaises(Interrupted):
                    prepare(base, approval, now, fault=fault)
                diag = inspect_partial(base)
                self.assertEqual(diag["state"], expected_state, diag)
                with self.assertRaisesRegex(ValueError, "quarantine"):
                    prepare(base, approval, now)
                preserved = {}
                for rel in (Path(ISSUER)/"ca.pem",):
                    p = base/rel
                    if p.is_file():
                        preserved[rel] = p.read_bytes()
                    sp = base/STAGING/rel
                    if sp.is_file():
                        preserved[rel] = sp.read_bytes()
                receipt = quarantine_partial(base, "op-quar-1", "approval-quar")
                self.assertEqual(receipt["state"],
                                 "CENSUS_CONTROLLER_PKI_PARTIAL_QUARANTINED")
                self.assertEqual(receipt["diagnosis_state"], expected_state)
                self.assertTrue(receipt["moved"])
                for name in (STAGING, ISSUER, IDENTITY):
                    self.assertFalse((base/name).exists(), name)
                quar = base/".quarantine-op-quar-1-receipt.json"
                self.assertTrue(quar.is_file())
                self.assertEqual(json.loads(quar.read_text()), receipt)
                for rel, raw in preserved.items():
                    found = [p for n in (STAGING, ISSUER, IDENTITY)
                             for p in (base/f".quarantine-op-quar-1-{n}").rglob(rel.name)
                             if p.is_file() and p.read_bytes() == raw]
                    self.assertTrue(found, rel)
                fresh = prepare(base, approval, now)
                self.assertEqual(fresh["state"], "CENSUS_CONTROLLER_PKI_LOCAL_PASS")
        # Complete namespace: inspect says complete; quarantine refuses.
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            prepare(base, approval, now)
            diag = inspect_partial(base)
            self.assertEqual(diag["state"], "complete")
            self.assertTrue(diag["installed_verified"])
            with self.assertRaisesRegex(ValueError, "complete"):
                quarantine_partial(base, "op-quar-complete", "approval-quar")
            with self.assertRaises(ValueError):
                prepare(base, approval, now)
        print(json.dumps({"state": "CENSUS_CONTROLLER_QUARANTINE_FIXTURES_PASS",
                          "activation": False}), flush=True)

    def test_controller_pki_isolated_issuance(self):
        from research_catalog_controller_pki import prepare, verify_on_disk, ISSUER, IDENTITY, STAGING
        now = datetime.now(timezone.utc)
        approval = {"approval_ref": "synthetic-fixture-only"}
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            marker = base/"existing-reader"
            marker.write_bytes(b"preserve")
            result = prepare(base, approval, now)
            self.assertEqual(result["state"], "CENSUS_CONTROLLER_PKI_LOCAL_PASS")
            self.assertFalse(result["activation"])
            self.assertFalse(result["aws_resources_created"])
            self.assertEqual(result["provider_calls"], 0)
            self.assertNotEqual(result["ca_sha256"], result["client_sha256"])
            verified = verify_on_disk(base/ISSUER, base/IDENTITY)
            self.assertEqual(verified["ca_sha256"], result["ca_sha256"])
            self.assertEqual(verified["client_sha256"], result["client_sha256"])
            subprocess.run(["openssl", "verify", "-purpose", "sslclient", "-CAfile",
                            str(base/ISSUER/"ca.pem"), str(base/IDENTITY/"client/client.pem")],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
            with self.assertRaises(ValueError):
                prepare(base, approval, now)
            self.assertEqual(marker.read_bytes(), b"preserve")
            key = base/IDENTITY/"client/client.key"
            key.chmod(0o644)
            with self.assertRaises(ValueError):
                verify_on_disk(base/ISSUER, base/IDENTITY)
        class Interrupted(Exception):
            pass
        for phase in ("reserved", "staged", "issuer-published", "client-published"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temp:
                base = Path(temp).resolve()
                def fault(at):
                    if at == phase:
                        raise Interrupted()
                with self.assertRaises(Interrupted):
                    prepare(base, approval, now, fault=fault)
                self.assertFalse((base/STAGING/"receipt.json").exists())
                with self.assertRaises(ValueError):
                    prepare(base, approval, now)
        print(json.dumps({"state": "CENSUS_CONTROLLER_PKI_FIXTURES_PASS",
                          "fault_cases": 4, "activation": False}), flush=True)


if __name__ == "__main__":
    unittest.main()
