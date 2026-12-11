#!/usr/bin/env python3
"""Publish three separately attested historical fonts; no runtime activation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

COMMIT = "ee6bccce3425ece18f3a9e4f3415e0e05377e47c"
HASHES = {
    "inter-italic.woff2": "e564f652916db6c139570fefb9524a77c4d48f30c92928de9db19b6b5c7a262a",
    "inter.woff2": "693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3",
    "plus-jakarta-sans.woff2": "49c62cf1fb70f225ea113361f0134a48858c3a7d0175173aa3e38a0c6c8539d2",
}
SOURCE = Path("/var/lib/bakata/restore-staging/rehearsal-20261208/wordpress/wp-content/themes/bakata/assets/fonts")
ROOT = Path("/srv/bakata/auxiliary")
MANIFEST = {"schema": "bakata-historical-auxiliary-fonts-v1", "commit": COMMIT, "files": HASHES}
RAW = (json.dumps(MANIFEST, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
DIGEST = hashlib.sha256(RAW).hexdigest()


def sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    result = {"schema": MANIFEST["schema"], "commit": COMMIT, "manifest_sha256": DIGEST,
              "activated": False}
    try:
        if os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip() != "ip-172-26-0-229":
            raise ValueError("wrong-candidate")
        if ROOT.exists() or ROOT.is_symlink() or SOURCE.is_symlink() or not SOURCE.is_dir():
            raise ValueError("unsafe-auxiliary-root")
        contents = {}
        for name, expected in HASHES.items():
            path = SOURCE / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("unsafe-font")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError("font-digest-mismatch")
            contents[name] = content
        ROOT.mkdir(mode=0o755)
        incoming = ROOT / (".incoming-" + DIGEST)
        incoming.mkdir(mode=0o700)
        for name, content in {**contents, "auxiliary-manifest.json": RAW}.items():
            fd = os.open(incoming / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        incoming.chmod(0o555)
        sync(incoming)
        destination = ROOT / (COMMIT + "-" + DIGEST)
        incoming.rename(destination)
        sync(ROOT)
        if sorted(p.name for p in destination.iterdir()) != sorted([*HASHES, "auxiliary-manifest.json"]):
            raise ValueError("auxiliary-member-drift")
        for name, content in {**contents, "auxiliary-manifest.json": RAW}.items():
            path = destination / name
            if (path.is_symlink() or path.stat().st_uid != 0
                    or path.stat().st_mode & 0o777 != 0o444 or path.read_bytes() != content):
                raise ValueError("auxiliary-byte-or-mode-drift")
        result.update(status="prepared", directory=str(destination), file_count=3)
        return 0
    except Exception as exc:
        result.update(status="blocked", error_class=type(exc).__name__)
        return 2
    finally:
        print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    sys.exit(main())
