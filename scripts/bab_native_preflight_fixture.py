"""Isolated Windows fixture; no operational bus or runtime execution."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import bab_native_preflight as preflight
import bab_native_trust as trust
import bab_native_runtime_inventory as runtime

def main():
    if os.name != "nt":
        raise SystemExit("native Windows required")
    parser=argparse.ArgumentParser()
    parser.add_argument("--system-sha256",required=True)
    parser.add_argument("--system-signer-sha256",required=True)
    args=parser.parse_args()
    options=dict(system_sha256=args.system_sha256,
                 system_signer_sha256=args.system_signer_sha256)
    shell = Path(os.environ["SystemRoot"])/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    base = Path(tempfile.mkdtemp(prefix="bab-preflight-",dir=Path.home())).resolve()
    print("Synthetic evidence retained:",base,flush=True)
    root = base/"bus"
    checkout = base/"checkout"
    exe = base/"runtime"/"python.exe"
    for directory in (root,checkout/"scripts",exe.parent):
        directory.mkdir(parents=True)
    exe.write_bytes(b"synthetic interpreter")
    dll = exe.parent/"python310.dll"
    dll.write_bytes(b"synthetic dll")
    files = {}
    for name in trust.FILES:
        path = checkout/"scripts"/name
        path.write_bytes(name.encode())
        files[name] = trust.digest(path)
    manifest = base/"trust.json"
    manifest.write_text(json.dumps(dict(schema="bab-native-trust-v1",
        interpreter=str(exe),checkout=str(checkout),root=str(root),
        interpreter_sha256=trust.digest(exe),files=files)),encoding="utf-8")
    approved = base/"runtime.json"
    approved.write_text(json.dumps(runtime.inventory(exe,shell,**options)),encoding="utf-8")
    manifest_sha = trust.digest(manifest)
    inventory_sha = trust.digest(approved)
    probe_sha = trust.digest(Path(trust.__file__).with_name("bab_native_acl_probe.ps1"))
    def check():
        return preflight.inspect(manifest,manifest_sha,approved_inventory=approved,
            inventory_sha256=inventory_sha,powershell=shell,probe_sha256=probe_sha,**options)
    def positive(label):
        result = check()
        if result["status"]!="combined-preflight-pass" or result["execution_authorized"] is not False:
            raise RuntimeError("unexpected preflight result")
        print("PASS",label,flush=True)
    def negative(label):
        try:
            check()
        except ValueError as exc:
            print("PASS",label,str(exc),flush=True)
        else:
            raise RuntimeError("unexpected acceptance: "+label)
    before = {p:p.read_bytes() for p in base.rglob("*") if p.is_file()}
    positive("baseline")
    for label,path in (("runtime-drift",dll),("source-drift",checkout/"scripts"/"bab.py"),
                       ("manifest-drift",manifest)):
        try:
            path.write_bytes(before[path]+b"changed")
            negative(label)
        finally:
            path.write_bytes(before[path])
    # Grant an incompatible ACE only on the synthetic manifest.
    acl_script = """
$ErrorActionPreference='Stop'
$p=$env:BAB_FIXTURE_MANIFEST
$a=Get-Acl -LiteralPath $p
$sid=[System.Security.Principal.SecurityIdentifier]::new('S-1-5-11')
$r=[System.Security.AccessControl.FileSystemAccessRule]::new($sid,'Modify','Allow')
$a.AddAccessRule($r)
Set-Acl -LiteralPath $p -AclObject $a
"""
    env = dict(os.environ,BAB_FIXTURE_MANIFEST=str(manifest))
    def ps(code):
        return subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",code],
                              env=env,check=True,capture_output=True,text=True).stdout.strip()
    original = ps("(Get-Acl -LiteralPath $env:BAB_FIXTURE_MANIFEST).Sddl")
    env["BAB_FIXTURE_SDDL"]=original
    try:
        ps(acl_script)
        negative("acl-drift")
    finally:
        ps("$ErrorActionPreference='Stop'; $a=Get-Acl -LiteralPath $env:BAB_FIXTURE_MANIFEST; $a.SetSecurityDescriptorSddlForm($env:BAB_FIXTURE_SDDL); Set-Acl -LiteralPath $env:BAB_FIXTURE_MANIFEST -AclObject $a")
    positive("restored")
    if before != {p:p.read_bytes() for p in base.rglob("*") if p.is_file()}:
        raise RuntimeError("fixture content changed")
    print("PASS content-integrity")
    print("COMBINED PREFLIGHT: 7/7 PASS")

if __name__ == "__main__":
    main()
