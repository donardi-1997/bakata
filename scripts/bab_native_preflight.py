"""Read-only composition of native trust checks; not a launch gate."""
import os
from pathlib import Path
import bab_native_trust as trust
import bab_native_runtime_inventory as runtime

def inspect(manifest, manifest_sha256, *, approved_inventory,
            inventory_sha256, powershell, probe_sha256,
            system_sha256=None, system_signer_sha256=None):
    if os.name != "nt":
        raise ValueError("native Windows preflight required")
    shell_options = {}
    if system_sha256 is not None or system_signer_sha256 is not None:
        for value in (system_sha256,system_signer_sha256):
            if not isinstance(value,str) or not trust.HEX.fullmatch(value):
                raise ValueError("both system shell digests required")
        shell_options=dict(system_sha256=system_sha256,
                           system_signer_sha256=system_signer_sha256)
    initial = trust.inspect(manifest, manifest_sha256)
    def verify_runtime():
        result = runtime.verify(approved_inventory, inventory_sha256,
                                interpreter=initial["interpreter"],
                                powershell=powershell, **shell_options)
        if (result["status"] != "runtime-inventory-verified"
                or result["execution_authorized"] is not False):
            raise ValueError("runtime verification failed")
        return result
    before = verify_runtime()
    acl = trust.inspect_native(manifest, manifest_sha256,
                               powershell=powershell, probe_sha256=probe_sha256, **shell_options)
    if (acl["status"] != "native-preflight-pass"
            or acl["execution_authorized"] is not False
            or any(acl[key] != initial[key] for key in
                   ("interpreter", "receiver", "root"))):
        raise ValueError("native trust evidence mismatch")
    after = verify_runtime()
    if before != after or trust.inspect(manifest, manifest_sha256) != initial:
        raise ValueError("preflight inputs changed")
    return {"status":"combined-preflight-pass",
            "manifest_sha256":manifest_sha256,
            "inventory_sha256":inventory_sha256,
            "probe_sha256":probe_sha256,
            "runtime_files_checked":after["checked_files"],
            "acl_paths_checked":acl["acl_checked"],
            "execution_authorized":False}
