#!/usr/bin/env python3
"""Independent read-only package guard; installed separately from the mutable package.

No dynamic root/path arguments, service changes, recovery or policy issuance.
The caller must provide reviewed root custody and appropriate serialization.
"""
import os
from pathlib import Path
import stat
import sys

STATE = Path("/var/lib/bakata-c1-package-barrier")


def trusted_directory(path, *, private=False):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
            or info.st_mode & 0o022
            or (private and stat.S_IMODE(info.st_mode) != 0o700)
            or os.listxattr(path, follow_symlinks=False)):
        raise ValueError("package-guard-custody")


def require_clear(state):
    for parent in reversed(state.parents):
        trusted_directory(parent)
    trusted_directory(state, private=True)
    if any(path.name.startswith("pending.json") for path in state.iterdir()):
        raise ValueError("package-guard-pending")


def main():
    if len(sys.argv) != 1 or os.geteuid() != 0 or os.getegid() != 0:
        return 2
    try:
        require_clear(STATE)
    except (ValueError, OSError):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
