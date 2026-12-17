"""Read-only native trust manifest validation; not an execution authorization."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import bbr_fs

FILES = ("bab_native_writer.py", "bab.py", "bbr_fs.py")
HEX = re.compile(r"[0-9a-f]{64}")
LIMIT = 16384

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result

def checked_file(path):
    path = bbr_fs.check_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("untrusted file type")
    return path, info

def digest(path):
    path, before = checked_file(path)
    h = hashlib.sha256()
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("file replaced")
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
        after = os.fstat(stream.fileno())
    _, current = checked_file(path)
    if not os.path.samestat(before, current) or any(
        (x.st_size, x.st_mtime_ns) != (before.st_size, before.st_mtime_ns)
        for x in (after, current)
    ):
        raise ValueError("file changed during hashing")
    return h.hexdigest()

def absolute(value):
    if not isinstance(value, str):
        raise ValueError("path must be a string")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("absolute canonical path required")
    return bbr_fs.check_path(path)

def inspect(manifest, expected_sha256):
    """Expected manifest digest must come from an independent trusted source."""
    if not isinstance(expected_sha256, str) or not HEX.fullmatch(expected_sha256):
        raise ValueError("invalid manifest digest")
    path, before = checked_file(absolute(str(manifest)))
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("manifest replaced")
        raw = stream.read(LIMIT+1)
    if len(raw)>LIMIT or hashlib.sha256(raw).hexdigest()!=expected_sha256:
        raise ValueError("manifest digest mismatch")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(data,dict) or set(data)!={"schema","interpreter","checkout","root","interpreter_sha256","files"}:
        raise ValueError("invalid manifest fields")
    if data["schema"]!="bab-native-trust-v1":
        raise ValueError("invalid schema")
    exe, checkout, root = (absolute(data[k]) for k in ("interpreter","checkout","root"))
    if exe.suffix.lower()!=".exe" or not checkout.is_dir() or not root.is_dir():
        raise ValueError("invalid configured paths")
    hashes = data["files"]
    if not isinstance(hashes,dict) or set(hashes)!=set(FILES):
        raise ValueError("invalid source inventory")
    for value in [data["interpreter_sha256"], *hashes.values()]:
        if not isinstance(value,str) or not HEX.fullmatch(value):
            raise ValueError("invalid file digest")
    if digest(exe)!=data["interpreter_sha256"]:
        raise ValueError("interpreter digest mismatch")
    for name in FILES:
        if digest(checkout/"scripts"/name)!=hashes[name]:
            raise ValueError("source digest mismatch: "+name)
    if digest(path)!=expected_sha256:
        raise ValueError("manifest changed")
    return {"status":"manifest-verified","interpreter":str(exe),
            "receiver":str(checkout/"scripts"/FILES[0]),"root":str(root),
            "execution_authorized":False}


def inspect_native(manifest, expected_sha256, *, powershell, probe_sha256, system_sha256=None, system_signer_sha256=None):
    """Read-only native ACL and integrity preflight; never grants execution."""
    if os.name != "nt":
        raise ValueError("native Windows ACL inspection required")
    if not isinstance(probe_sha256,str) or not HEX.fullmatch(probe_sha256):
        raise ValueError("invalid ACL probe digest")
    shell = absolute(str(powershell))
    if shell.name.lower() != "powershell.exe":
        raise ValueError("explicit PowerShell executable required")
    def check_shell():
        if system_sha256 is None and system_signer_sha256 is None:
            checked_file(shell)
            return None
        import bab_system_policy as policy
        evidence=policy.inspect_system(shell,approved_sha256=system_sha256,
                                       approved_signer_sha256=system_signer_sha256)
        if (evidence.get("status")!="system-shell-preflight-verified"
                or evidence.get("execution_authorized") is not False
                or evidence.get("sha256")!=system_sha256
                or evidence.get("signer_sha256")!=system_signer_sha256):
            raise ValueError("system shell evidence rejected")
        return evidence
    shell_before=check_shell()
    probe = Path(__file__).resolve().with_name("bab_native_acl_probe.ps1")
    if digest(probe) != probe_sha256:
        raise ValueError("ACL probe digest mismatch")
    report = inspect(manifest,expected_sha256)
    checkout = Path(report["receiver"]).parent.parent
    if check_shell()!=shell_before:
        raise ValueError("system shell evidence changed before probe")
    result = subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-File", str(probe),
         "-Manifest", str(manifest), "-Interpreter", report["interpreter"],
         "-Checkout", str(checkout), "-Root", report["root"]],
        capture_output=True, timeout=30, check=False)
    if result.returncode != 0 or len(result.stdout)>LIMIT:
        raise ValueError("native ACL preflight blocked")
    acl = json.loads(result.stdout.decode("utf-8-sig"),object_pairs_hook=unique)
    if (not isinstance(acl,dict) or set(acl)!={"status","checked","findings"}
            or acl["status"]!="acl-preflight-pass" or acl["findings"]!=[]
            or type(acl["checked"]) is not int or acl["checked"]<7):
        raise ValueError("invalid native ACL evidence")
    if inspect(manifest,expected_sha256)!=report or digest(probe)!=probe_sha256:
        raise ValueError("trust inputs changed during ACL inspection")
    if check_shell()!=shell_before:
        raise ValueError("system shell evidence changed during probe")
    return dict(report,status="native-preflight-pass",acl_checked=acl["checked"])
