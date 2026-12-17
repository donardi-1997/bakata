"""Read-only candidate inventory; not a trusted manifest or authorization."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import bab_native_trust as trust

MAX_FILES = 50000

def shell_digest(shell, *, system_sha256=None, system_signer_sha256=None):
    if system_sha256 is None and system_signer_sha256 is None:
        return trust.digest(shell)
    import bab_system_policy as policy
    evidence=policy.inspect_system(shell,approved_sha256=system_sha256,
                                   approved_signer_sha256=system_signer_sha256)
    if (evidence.get("status")!="system-shell-preflight-verified"
            or evidence.get("execution_authorized") is not False
            or evidence.get("sha256")!=system_sha256
            or evidence.get("signer_sha256")!=system_signer_sha256):
        raise ValueError("system shell evidence rejected")
    return evidence["sha256"]

def inventory(interpreter, powershell, *, system_sha256=None, system_signer_sha256=None):
    exe = trust.absolute(str(interpreter))
    shell = trust.absolute(str(powershell))
    if exe.name.lower() != "python.exe" or shell.name.lower() != "powershell.exe":
        raise ValueError("explicit runtime executables required")
    root = exe.parent
    files = {}
    def fail(error):
        raise error
    for directory, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        for name in sorted(dirs):
            path = trust.absolute(str(Path(directory)/name))
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise ValueError("unsafe runtime directory")
        for name in sorted(names):
            path = Path(directory)/name
            key = path.relative_to(root).as_posix()
            if len(files) >= MAX_FILES:
                raise ValueError("runtime inventory limit exceeded")
            files[key] = trust.digest(path)
    if exe.name not in files:
        raise ValueError("interpreter absent from inventory")
    return {"schema":"bab-native-runtime-inventory-v1",
            "runtime_root":str(root),"files":files,
            "powershell":str(shell),"powershell_sha256":shell_digest(shell,system_sha256=system_sha256,system_signer_sha256=system_signer_sha256),
            "execution_authorized":False,"status":"candidate-inventory"}

MAX_MANIFEST_BYTES = 32 * 1024 * 1024

def verify(approved, expected_sha256, *, interpreter, powershell, system_sha256=None, system_signer_sha256=None):
    """Compare against independently pinned bytes; never authorize execution."""
    if not isinstance(expected_sha256,str) or not trust.HEX.fullmatch(expected_sha256):
        raise ValueError("invalid approved inventory digest")
    path, before = trust.checked_file(trust.absolute(str(approved)))
    with path.open("rb") as stream:
        if not os.path.samestat(before,os.fstat(stream.fileno())):
            raise ValueError("approved inventory replaced")
        raw = stream.read(MAX_MANIFEST_BYTES+1)
    if len(raw)>MAX_MANIFEST_BYTES or not hmac.compare_digest(
            hashlib.sha256(raw).hexdigest(),expected_sha256):
        raise ValueError("approved inventory digest mismatch")
    expected = json.loads(raw.decode("utf-8"),object_pairs_hook=trust.unique)
    if not isinstance(expected,dict) or set(expected)!={
            "schema","runtime_root","files","powershell","powershell_sha256",
            "execution_authorized","status"}:
        raise ValueError("invalid approved inventory fields")
    if (expected["schema"]!="bab-native-runtime-inventory-v1"
            or expected["status"]!="candidate-inventory"
            or expected["execution_authorized"] is not False
            or not isinstance(expected["files"],dict)
            or not 1<=len(expected["files"])<=MAX_FILES
            or not isinstance(expected["powershell_sha256"],str)
            or not trust.HEX.fullmatch(expected["powershell_sha256"])
            or any(not isinstance(v,str) or not trust.HEX.fullmatch(v)
                   for v in expected["files"].values())):
        raise ValueError("invalid approved inventory")
    current = (inventory(interpreter,powershell) if system_sha256 is None and system_signer_sha256 is None else inventory(interpreter,powershell,system_sha256=system_sha256,system_signer_sha256=system_signer_sha256))
    if current!=expected:
        raise ValueError("runtime differs from approved inventory")
    if trust.digest(path)!=expected_sha256:
        raise ValueError("approved inventory changed")
    return {"status":"runtime-inventory-verified",
            "inventory_sha256":expected_sha256,
            "checked_files":len(current["files"])+1,
            "execution_authorized":False}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interpreter",required=True)
    parser.add_argument("--powershell",required=True)
    args = parser.parse_args()
    try:
        report = inventory(args.interpreter,args.powershell)
    except (ValueError,OSError,RuntimeError) as exc:
        parser.exit(2,"inventory blocked: "+str(exc)+"\n")
    print(json.dumps(report,sort_keys=True,ensure_ascii=True))

if __name__ == "__main__":
    main()
