#!/usr/bin/env python3
"""Verify the exact observed WooCommerce archive and publisher file manifest."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import zipfile

EXPECTED = "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09"

def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def verify(archive, manifest, expected=EXPECTED):
    if sha256_file(archive) != expected:
        raise ValueError("archive hash mismatch")
    files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    with zipfile.ZipFile(archive) as z:
        rows = z.infolist()
        if len(rows) >= 50000 or sum(r.file_size for r in rows) >= 500*1024*1024:
            raise ValueError("archive exceeds limits")
        seen, actual = set(), set()
        for r in rows:
            p = PurePosixPath(r.filename)
            if (not p.parts or p.is_absolute() or p.parts[0] != "woocommerce"
                    or ".." in p.parts or "\\" in r.filename
                    or stat.S_ISLNK(r.external_attr >> 16) or r.filename in seen):
                raise ValueError("unsafe archive member")
            seen.add(r.filename)
            if r.is_dir():
                continue
            name = r.filename.removeprefix("woocommerce/")
            actual.add(name)
            if hashlib.sha256(z.read(r)).hexdigest() != files.get(name, {}).get("sha256"):
                raise ValueError("publisher checksum mismatch")
        if set(files) != actual:
            raise ValueError("publisher file coverage mismatch")
        header = z.read("woocommerce/woocommerce.php")[:8192].decode("utf-8",errors="replace")
        if not re.search(r"^\s*\*?\s*Version:\s*11\.3\.1\s*$",header,re.M):
            raise ValueError("plugin version mismatch")
    return len(rows)

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: verifier ZIP MANIFEST")
    try:
        count = verify(Path(sys.argv[1]), Path(sys.argv[2]))
        print(f"Verified WooCommerce 11.3.1: {count} archive entries")
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        sys.exit("Artifact rejected: " + str(exc))
