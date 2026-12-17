"""Read-only native trust manifest validation; not an execution authorization."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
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
