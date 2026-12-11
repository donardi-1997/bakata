"""Treat cached .deb files as untrusted bytes, not installed dependencies.

APT indexes must be refreshed by the caller with normal signature verification.
Only exact size and SHA256 matches from the current package metadata are copied.
Never parse a cached archive with dpkg, execute it, or restore APT metadata.
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

NAME = re.compile(r"([a-z0-9][a-z0-9+.-]{0,127})_([A-Za-z0-9.+~:%-]{1,180})_(amd64|all)\.deb")
HEX = re.compile(r"[0-9a-f]{64}")
MAX_FILES = 128
MAX_BYTES = 128 * 1024 * 1024


def records(text):
    """Return only package identities with a complete cryptographic record."""
    valid = {}
    for block in text.split("\n\n"):
        fields = {}
        duplicate = False
        for line in block.splitlines():
            if not line or line[0].isspace() or ": " not in line:
                continue
            key, value = line.split(": ", 1)
            if key in fields:
                duplicate = True
            fields[key] = value
        if duplicate or not {"Package", "Version", "Architecture", "Size", "SHA256", "Filename"} <= fields.keys():
            continue
        name = "{}_{}_{}.deb".format(fields["Package"], fields["Version"].replace(":", "%3a"), fields["Architecture"])
        if not NAME.fullmatch(name) or not HEX.fullmatch(fields["SHA256"]):
            continue
        if not fields["Size"].isdigit() or len(fields["Size"]) > 9:
            continue
        size = int(fields["Size"])
        if not 0 < size <= MAX_BYTES or not fields["Filename"].endswith(".deb"):
            continue
        valid.setdefault(name, set()).add((size, fields["SHA256"]))
    # Ambiguous same-version metadata is not eligible for a cache hit.
    return {name: next(iter(items)) for name, items in valid.items() if len(items) == 1}


def candidates(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Expected a regular cache directory")
    files = {}
    size = 0
    for path in sorted(directory.iterdir()):
        if not NAME.fullmatch(path.name):
            continue
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= MAX_BYTES:
            continue
        if len(files) >= MAX_FILES or size + st.st_size > MAX_BYTES:
            break
        files[path.name] = path
        size += st.st_size
    return files


def metadata(files):
    packages = sorted({NAME.fullmatch(name)[1] for name in files})
    if not packages:
        return {}
    # Names are bounded and matched to Debian's package-name alphabet above.
    # An absent package (or unavailable index) is a miss, not a trust exception.
    result = subprocess.run(["/usr/bin/apt-cache", "show", *packages],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=False, timeout=30)
    if len(result.stdout) > 16 * 1024 * 1024:
        return {}
    return records(result.stdout.decode("utf-8", errors="strict"))


def copy_verified(source, destination, expected):
    if expected is None:
        return False
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != expected[0]:
            return False
        # Bound reads even if the original file is concurrently modified.
        raw = handle.read(expected[0] + 1)
    if len(raw) != expected[0] or hashlib.sha256(raw).hexdigest() != expected[1]:
        return False
    # Never overwrite an existing file; use the very bytes that were hashed.
    try:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
    return True


def transfer(source, target):
    if target.is_symlink() or not target.is_dir():
        raise ValueError("Expected a regular target directory")
    files = candidates(source)
    available = metadata(files)
    return sum(copy_verified(path, target / name, available.get(name)) for name, path in files.items())


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in ("restore", "export"):
        raise SystemExit("Expected restore/export and source/target")
    mode, source, target = sys.argv[1:]
    if (mode == "restore") != (os.geteuid() == 0):
        raise ValueError("Unexpected privilege for cache transfer")
    print(transfer(Path(source), Path(target)))


if __name__ == "__main__":
    main()
