import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import bab_native_runtime_inventory as runtime
import bab_native_preflight as preflight
import bab_system_policy as policy

class IntegrationTests(unittest.TestCase):
    def test_default_digest(self):
        with patch.object(runtime.trust,"digest",return_value="ordinary") as digest:
            self.assertEqual(runtime.shell_digest("shell"),"ordinary")
            digest.assert_called_once_with("shell")

    def test_explicit_policy(self):
        evidence=dict(status="system-shell-preflight-verified",execution_authorized=False,
                      sha256="a"*64,signer_sha256="b"*64)
        with patch.object(policy,"inspect_system",return_value=evidence) as inspect:
            self.assertEqual(runtime.shell_digest("shell",system_sha256="a"*64,
                             system_signer_sha256="b"*64),"a"*64)
            inspect.assert_called_once_with("shell",approved_sha256="a"*64,
                                            approved_signer_sha256="b"*64)

    def test_reject_evidence(self):
        base=dict(status="system-shell-preflight-verified",execution_authorized=False,
                  sha256="a"*64,signer_sha256="b"*64)
        for change in (dict(execution_authorized=True),dict(status="blocked"),
                       dict(sha256="c"*64),dict(signer_sha256="c"*64)):
            with self.subTest(change=change), patch.object(policy,"inspect_system",return_value={**base,**change}):
                with self.assertRaises(ValueError):
                    runtime.shell_digest("shell",system_sha256="a"*64,system_signer_sha256="b"*64)

    def test_no_fallback(self):
        with patch.object(policy,"inspect_system",side_effect=ValueError("ACL rejected")), patch.object(runtime.trust,"digest") as digest:
            with self.assertRaises(ValueError):
                runtime.shell_digest("shell",system_sha256="a"*64,system_signer_sha256="b"*64)
            digest.assert_not_called()

    def test_partial_pins(self):
        for options in (dict(system_sha256="a"*64),dict(system_signer_sha256="b"*64)):
            with self.subTest(options=options), patch.object(preflight.os,"name","nt"), patch.object(preflight.trust,"inspect") as inspect:
                with self.assertRaises(ValueError):
                    preflight.inspect("manifest","digest",approved_inventory="inventory",
                                      inventory_sha256="digest",powershell="shell",probe_sha256="digest",**options)
                inspect.assert_not_called()

    def test_propagation(self):
        initial=dict(interpreter="python",receiver="receiver",root="root")
        verified=dict(status="runtime-inventory-verified",execution_authorized=False,checked_files=3)
        native=dict(initial,status="native-preflight-pass",execution_authorized=False,acl_checked=9)
        with patch.object(preflight.os,"name","nt"), patch.object(preflight.trust,"inspect",return_value=initial), patch.object(preflight.runtime,"verify",return_value=verified) as verify, patch.object(preflight.trust,"inspect_native",return_value=native) as inspect:
            result=preflight.inspect("manifest","digest",approved_inventory="inventory",
                         inventory_sha256="digest",powershell="shell",probe_sha256="digest",
                         system_sha256="a"*64,system_signer_sha256="b"*64)
        self.assertIs(result["execution_authorized"],False)
        self.assertEqual(verify.call_count,2)
        for call in [*verify.call_args_list,inspect.call_args]:
            self.assertEqual(call.kwargs["system_sha256"],"a"*64)
            self.assertEqual(call.kwargs["system_signer_sha256"],"b"*64)
