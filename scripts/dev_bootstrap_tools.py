#!/usr/bin/env python3
"""Install pinned, checksum-verified developer binaries into tools/bin.

Only free local tools are installed, and every download is verified before it
is published. ``tools/`` binaries and shims are gitignored: the catalog and its
checksums are the reproducible contract.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BIN = ROOT / "tools" / "bin"

CATALOG = {
    "composer": {
        "version": "2.11.4",
        "url": "https://getcomposer.org/download/2.11.4/composer.phar",
        "filename": "composer.phar",
        "sha256": "564e8ef1c09f08d3e3244b652e61379ee5153a8ea014debce0490ac9f81ec8de",
        "purpose": "PHP dependency management",
    },
    "wp-cli": {
        "version": "3.0.1",
        "url": "https://github.com/wp-cli/wp-cli/releases/download/v3.0.1/wp-cli-3.0.1.phar",
        "filename": "wp-cli.phar",
        "sha512": (
            "1483f4d6e463633adf961044b8dee3d231e74a5b44351cc37705ae42d4831426"
            "2bd8f026218347211fab8b515d270f678d9665b97359de90c050403c70b6b66d"
        ),
        "purpose": "WordPress inspection inside sandboxes",
    },
}


def digest_matches(data, expected_hex, algorithm):
    return hashlib.new(algorithm, data).hexdigest().lower() == expected_hex.lower()


def verify(data, entry):
    if "sha256" in entry and not digest_matches(data, entry["sha256"], "sha256"):
        raise ValueError("sha256 mismatch")
    if "sha512" in entry and not digest_matches(data, entry["sha512"], "sha512"):
        raise ValueError("sha512 mismatch")
    if "sha256" not in entry and "sha512" not in entry:
        raise ValueError("catalog entry has no checksum")
    return True


def shim_content(name, entry, windows):
    phar = entry["filename"]
    if windows:
        return f'@echo off\r\nphp "%~dp0{phar}" %*\r\n'
    return f'#!/usr/bin/env sh\nexec php "$(dirname "$0")/{phar}" "$@"\n'


def install(name, bin_dir=DEFAULT_BIN, opener=urllib.request.urlopen, force=False):
    entry = CATALOG[name]
    bin_dir = Path(bin_dir)
    target = bin_dir / entry["filename"]
    if target.exists() and not force:
        data = target.read_bytes()
        verify(data, entry)
        return {"tool": name, "status": "already-installed", "path": str(target)}
    with opener(entry["url"], timeout=60) as response:
        data = response.read()
    verify(data, entry)
    bin_dir.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=bin_dir, prefix=".download-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    windows = os.name == "nt"
    shim = bin_dir / (f"{name}.cmd" if windows else name)
    shim.write_text(shim_content(name, entry, windows), encoding="utf-8", newline="")
    if not windows:
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {"tool": name, "status": "installed", "version": entry["version"],
            "path": str(target), "shim": str(shim)}


def check(name, bin_dir=DEFAULT_BIN):
    entry = CATALOG[name]
    target = Path(bin_dir) / entry["filename"]
    if not target.exists():
        return {"tool": name, "status": "missing", "expected": entry["version"]}
    try:
        verify(target.read_bytes(), entry)
    except ValueError as exc:
        return {"tool": name, "status": "corrupt", "reason": str(exc)}
    return {"tool": name, "status": "ok", "version": entry["version"], "path": str(target)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="show the pinned catalog")
    parser.add_argument("--check", action="store_true", help="verify installed files")
    parser.add_argument("--install", action="append", choices=sorted(CATALOG), metavar="TOOL")
    parser.add_argument("--all", action="store_true", help="install every catalog entry")
    parser.add_argument("--force", action="store_true", help="re-download even when valid")
    parser.add_argument("--bin-dir", type=Path, default=DEFAULT_BIN)
    args = parser.parse_args(argv)

    try:
        if args.list or not (args.check or args.install or args.all):
            for name, entry in CATALOG.items():
                print(f"{name:<10} {entry['version']:<10} {entry['purpose']}")
            return 0
        if args.check:
            results = [check(name, args.bin_dir) for name in CATALOG]
        else:
            selected = sorted(CATALOG) if args.all else (args.install or [])
            results = [install(name, args.bin_dir, force=args.force) for name in selected]
    except (OSError, ValueError) as exc:
        print(f"tool bootstrap failed: {exc}", file=sys.stderr)
        return 1
    import json
    print(json.dumps(results, indent=2, sort_keys=True))
    return 0 if not any(item["status"] in {"missing", "corrupt"} for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
