import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT/"services/intelligence"))
sys.path.insert(0, str(ROOT/"scripts"))

spec = importlib.util.spec_from_file_location(
    "research_boot_identity_observe",
    ROOT/"scripts/research_boot_identity_observe.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

from intelligence import boot_identity_observations as observations  # noqa: E402

NOW = 1796830000


@contextlib.contextmanager
def owned():
    """Present root ownership for journal metadata in temporary fixtures."""
    original = Path.lstat

    def metadata(path):
        info = original(path)
        mode = info.st_mode & 0o777
        if stat.S_ISDIR(info.st_mode):
            mode &= ~0o022
        return SimpleNamespace(
            st_mode=(info.st_mode & 0o170000) | mode,
            st_uid=0, st_gid=0, st_nlink=1, st_size=info.st_size,
            st_dev=info.st_dev, st_ino=info.st_ino,
            st_mtime_ns=info.st_mtime_ns)

    with patch.object(Path, "lstat", metadata):
        yield


def daemon_new():
    return {"MainPID": "222", "InvocationID": "2" * 32, "ActiveState": "active"}


def commerce_new():
    return {"mode": "composite", "release": "release-b",
            "wp": {"id": "c" * 64, "name": "/bakata-wp",
                   "started_at": "2026-12-10T00:00:00.000000000Z"},
            "db": {"id": "d" * 64, "name": "/bakata-db",
                   "started_at": "2026-12-10T00:00:00.000000000Z"}}


def commerce_old():
    return {"mode": "composite", "release": "release-a",
            "wp": {"id": "a" * 64, "name": "/bakata-wp",
                   "started_at": "2026-12-09T00:00:00.000000000Z"},
            "db": {"id": "b" * 64, "name": "/bakata-db",
                   "started_at": "2026-12-09T00:00:00.000000000Z"}}


def receipt():
    return {"schema": "bakata-boot-install-accepted-v1",
            "state": "PRODUCTION_PERMANENT_GUARDS_INSTALL_PASS",
            "commit": "a" * 40, "package_sha256": "b" * 64,
            "release": "/opt/bakata/research-boot/releases/" + "a" * 40,
            "units": {}, "dropin": "c" * 64, "links": {},
            "docker": {"MainPID": "111", "InvocationID": "1" * 32,
                       "ActiveState": "active"},
            "commerce": commerce_old()}


@unittest.skipUnless(os.name == "posix", "POSIX journal custody fixture required")
class BootIdentityObserveCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.receipt_path = self.root/"accepted.json"
        self.receipt_path.write_bytes(
            json.dumps(receipt(), sort_keys=True).encode())
        self.journal = self.root/"identity-observations.jsonl"
        self.daemon_path = self.root/"daemon.json"
        self.daemon_path.write_bytes(
            json.dumps(daemon_new(), sort_keys=True).encode())
        self.commerce_path = self.root/"commerce.json"
        self.commerce_path.write_bytes(
            json.dumps(commerce_new(), sort_keys=True).encode())

    def argv(self, **overrides):
        args = {"kind": "daemon", "daemon_json": self.daemon_path,
                "receipt": self.receipt_path, "journal": self.journal,
                "observed_at": NOW, "approval_ref": "boot-swap-2026-12-10",
                "full_ci": 111}
        args.update(overrides)
        rendered = ["--kind", args["kind"]]
        if args.get("daemon_json") is not None:
            rendered += ["--daemon-json", str(args["daemon_json"])]
        if args.get("commerce_json") is not None:
            rendered += ["--commerce-json", str(args["commerce_json"])]
        rendered += ["--receipt", str(args["receipt"]),
                     "--journal", str(args["journal"]),
                     "--observed-at", str(args["observed_at"])]
        if args.get("approval_ref") is not None:
            rendered += ["--approval-ref", args["approval_ref"]]
        if args.get("full_ci") is not None:
            rendered += ["--full-ci", str(args["full_ci"])]
        return rendered

    def run_cli(self, args):
        out = io.StringIO()
        with owned(), patch.object(os, "geteuid", return_value=0, create=True), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            entry = cli.main(args, now=NOW)
        return entry, out.getvalue()

    def test_missing_approval_or_full_ci_rejected(self):
        for omitted in ("approval_ref", "full_ci"):
            with self.subTest(omitted=omitted), owned(), \
                    patch.object(os, "geteuid", return_value=0, create=True), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    cli.main(self.argv(**{omitted: None}), now=NOW)
            self.assertEqual(caught.exception.code, 2)
            self.assertFalse(self.journal.exists())
        # Present but invalid admission metadata is rejected by record().
        for changes in ({"approval_ref": "bad shape!"}, {"full_ci": 0}):
            with self.subTest(changes=changes), owned(), \
                    patch.object(os, "geteuid", return_value=0, create=True), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(ValueError):
                    cli.main(self.argv(**changes), now=NOW)
            self.assertFalse(self.journal.exists())
        # The identity file must match the declared kind.
        with owned(), patch.object(os, "geteuid", return_value=0, create=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(self.argv(kind="commerce"), now=NOW)
        self.assertFalse(self.journal.exists())

    def test_valid_observation_appends_and_resolves_public_receipt_only(self):
        entry, stdout = self.run_cli(self.argv())
        public = json.loads(stdout)
        self.assertEqual(set(public),
                         {"seq", "entry_sha256", "receipt_sha256"})
        self.assertEqual(public, {
            "seq": 1, "entry_sha256": entry["entry_sha256"],
            "receipt_sha256": observations.receipt_digest(receipt())})
        with owned():
            docker, commerce_value = observations.resolve(
                receipt(), journal_path=self.journal, now=NOW)
        self.assertEqual(docker, daemon_new())
        self.assertEqual(commerce_value, commerce_old())
        entry, stdout = self.run_cli(self.argv(
            kind="commerce", daemon_json=None,
            commerce_json=self.commerce_path))
        self.assertEqual(json.loads(stdout)["seq"], 2)
        with owned():
            docker, commerce_value = observations.resolve(
                receipt(), journal_path=self.journal, now=NOW)
        self.assertEqual(commerce_value, commerce_new())
        self.assertEqual(hashlib.sha256(
            self.receipt_path.read_bytes()).hexdigest(),
            hashlib.sha256(json.dumps(
                receipt(), sort_keys=True).encode()).hexdigest())

    def test_tampered_identity_json_rejected_by_chain_validation(self):
        daemon_extra = dict(daemon_new(), Injected="x")
        self.daemon_path.write_bytes(json.dumps(daemon_extra).encode())
        with owned(), patch.object(os, "geteuid", return_value=0, create=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(ValueError):
                cli.main(self.argv(), now=NOW)
        self.assertFalse(self.journal.exists())
        # A commerce identity whose containers collide is not admitted.
        self.daemon_path.write_bytes(
            json.dumps(daemon_new(), sort_keys=True).encode())
        tampered = commerce_new()
        tampered["db"] = dict(tampered["db"], id=tampered["wp"]["id"])
        self.commerce_path.write_bytes(json.dumps(tampered).encode())
        with owned(), patch.object(os, "geteuid", return_value=0, create=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(ValueError):
                cli.main(self.argv(kind="commerce", daemon_json=None,
                                   commerce_json=self.commerce_path), now=NOW)
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    unittest.main()
