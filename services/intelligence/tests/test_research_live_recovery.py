from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
from dataclasses import asdict
import json
import os
import unittest

from intelligence.research_live_launcher import RuntimeBinding
from intelligence.research_live_recovery import (
    recover, load_binding, persist_binding, _remove_file, _validate_storage,
    cleanup_private_files,
)


def binding(state):
    root=state/"runs"/"pilot-ci"
    return RuntimeBinding("pilot-ci",110,"sha256:"+"a"*64,"b"*64,
        "sha256:"+"c"*64,"d"*64,"sha256:"+"e"*64,"f"*64,"1"*64,
        root,root/"pki-test"/"client","2"*64)


class RecoveryTests(unittest.TestCase):
    def test_order_and_preservation(self):
        r=Mock()
        b=binding(Path("/private"))
        cleanup=Mock()
        r.attach_mock(cleanup,"cleanup")
        result=recover(b,r,cleanup=cleanup)
        self.assertEqual([x[0] for x in r.mock_calls],
            ["remove_fixed","remove_workers","remove_fixed","confirm_absent","cleanup","confirm_absent"])
        self.assertEqual(r.remove_fixed.call_args_list[0].args,("proxy",))
        self.assertEqual(result["ledger"],"preserved")
        self.assertEqual(result["volumes"],"not-verified")

    def test_uncertain_inventory_preserves_files(self):
        for role in ("remove_fixed","remove_workers","confirm_absent"):
            r=Mock()
            getattr(r,role).side_effect=RuntimeError()
            cleanup=Mock()
            with self.assertRaisesRegex(RuntimeError,"Recovery unconfirmed"):
                recover(binding(Path("/private")),r,cleanup=cleanup)
            cleanup.assert_not_called()
            r.confirm_absent.assert_called_once()
            self.assertEqual(r.remove_fixed.call_count,2)

    def test_storage_scope(self):
        from dataclasses import replace
        state=Path("/private")
        b=binding(state)
        _validate_storage(state,b)
        for candidate in (replace(b,root=b.root.parent,client_pki=b.client_pki),
                          replace(b,client_pki=b.root/"other"/"client"),
                          replace(b,client_pki=b.root/"pki-test"/"server")):
            with self.assertRaises(ValueError):_validate_storage(state,candidate)

    def test_file_cleanup_rejects_links_and_wrong_mode(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            target=root/"ledger.sqlite"
            target.write_text("preserve")
            p=root/"db-password"
            p.symlink_to(target)
            with self.assertRaises(ValueError):_remove_file(p,os.getuid(),os.getgid(),0o400)
            self.assertEqual(target.read_text(),"preserve")
            p.unlink()
            os.link(target,p)
            with self.assertRaises(ValueError):_remove_file(p,os.getuid(),os.getgid(),0o400)
            p.unlink()
            p.write_text("synthetic")
            p.chmod(0o600)
            with self.assertRaises(ValueError):_remove_file(p,os.getuid(),os.getgid(),0o400)
            p.chmod(0o400)
            _remove_file(p,os.getuid(),os.getgid(),0o400)
            _remove_file(p,os.getuid(),os.getgid(),0o400)
            self.assertFalse(p.exists())
            self.assertEqual(target.read_text(),"preserve")

    def test_known_paths_only(self):
        with TemporaryDirectory() as tmp:
            b=binding(Path(tmp).resolve())
            b.client_pki.mkdir(parents=True)
            server=b.client_pki.parent/"server"
            server.mkdir()
            ledger=b.root/"ledger.sqlite"
            ledger.write_text("preserve")
            unknown=b.client_pki/"unknown"
            unknown.write_text("preserve")
            with patch("intelligence.research_live_recovery._directory"), patch(
                    "intelligence.research_live_recovery._remove_file") as remove:
                with self.assertRaises(OSError):cleanup_private_files(b)
                self.assertNotIn(unknown,[c.args[0] for c in remove.call_args_list])
                self.assertNotIn(ledger,[c.args[0] for c in remove.call_args_list])
            self.assertEqual(ledger.read_text(),"preserve")
            self.assertEqual(unknown.read_text(),"preserve")

    @unittest.skipUnless(os.geteuid()==0,"root ownership integration")
    def test_manifest_is_durable_and_never_overwritten(self):
        with TemporaryDirectory() as tmp:
            state=Path(tmp).resolve()
            b=binding(state)
            b.root.mkdir(parents=True,mode=0o700)
            b.root.parent.chmod(0o700)
            persist_binding(state,b)
            self.assertEqual(load_binding(state),b)
            with self.assertRaises(FileExistsError):persist_binding(state,b)
            self.assertEqual(load_binding(state),b)
            p=state/"current.json"
            p.write_text('{"schema":"bakata-live-recovery-v1","schema":"duplicate","binding":{}}')
            with self.assertRaises(ValueError):load_binding(state)
            p.unlink()
            p.symlink_to("/etc/passwd")
            with self.assertRaises(OSError):load_binding(state)


if __name__=="__main__":unittest.main()
