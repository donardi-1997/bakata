#!/usr/bin/env python3
"""Independent native entrypoint dispatcher candidate. No provisioning CLI.

A shared package lease spans the executed process; a future installer must
hold its exclusive counterpart across the entire maintenance transaction.
The operations lock remains the responsibility of the runtime entrypoints.
"""
import contextlib
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

STATE = Path("/var/lib/bakata-c1-package-barrier")
CHECKER = Path("/usr/local/lib/bakata-c1-package-guard/check.py")
CHECKER_SHA256 = "b112c942d6262e91fd7a78b02a7957d10f740454804e6fb52b1fe4f2892820dd"
LEASE = "dispatch.lock"
PYTHON = "/usr/bin/python3"
ROOT = Path("/usr/local/lib/bakata")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "HOME": "/root"}
TARGETS = {
    "boot": ROOT / "scripts/bakata_prod_boot.py",
    "stop": ROOT / "scripts/bakata_prod_boot.py",
    "upstream": ROOT / "scripts/bakata_prod_upstream.py",
    "scheduler": ROOT / "scripts/bakata_scheduler_runner.py",
    "release": ROOT / "release_executor.py",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def directory(path, *, private=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
            and not info.st_mode & 0o022
            and (not private or stat.S_IMODE(info.st_mode) == 0o700)
            and not os.listxattr(path, follow_symlinks=False), "dispatcher-directory-custody")


def ancestors(path):
    for parent in reversed(path.parents):
        directory(parent)


def same_file(fd, path, mode):
    opened = os.fstat(fd)
    named = path.lstat()
    require(stat.S_ISREG(opened.st_mode) and opened.st_uid == opened.st_gid == 0
            and opened.st_nlink == 1 and stat.S_IMODE(opened.st_mode) == mode
            and not os.listxattr(fd)
            and (opened.st_dev, opened.st_ino) == (named.st_dev, named.st_ino),
            "dispatcher-file-custody")
    return opened


@contextlib.contextmanager
def package_lease(*, exclusive):
    require(type(exclusive) is bool and os.geteuid() == os.getegid() == 0,
            "dispatcher-root-required")
    ancestors(STATE)
    directory(STATE, private=True)
    path = STATE / LEASE
    # Provisioned separately, never created/replaced by this dispatcher.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        same_file(fd, path, 0o600)
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("dispatcher-package-lease-busy") from exc
        same_file(fd, path, 0o600)
        yield fd
    finally:
        # Closing (not LOCK_UN) preserves an inherited open-file-description
        # lease until its last holder exits.
        os.close(fd)


def check_clear():
    ancestors(CHECKER)
    fd = os.open(CHECKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = same_file(stream.fileno(), CHECKER, 0o644)
        require(0 < info.st_size <= 8192, "dispatcher-checker-size")
        raw = stream.read(8193)
        require(len(raw) == info.st_size
                and hashlib.sha256(raw).hexdigest() == CHECKER_SHA256,
                "dispatcher-checker-drift")
    result = subprocess.run((PYTHON, "-I", "-B", "-"), input=raw,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10, env=ENV, cwd="/")
    require(result.returncode == 0, "dispatcher-package-pending")


def command(args):
    require(bool(args) and args[0] in TARGETS, "dispatcher-operation-denied")
    operation, *values = args
    if operation == "release":
        require(len(values) == 2 and re.fullmatch("[0-9a-f]{40}", values[0])
                and re.fullmatch("[0-9a-f]{64}", values[1]), "dispatcher-release-identity")
        tail = ("--sha", values[0], "--correlation-id", values[1])
    else:
        require(not values, "dispatcher-arguments-denied")
        tail = (("start",) if operation == "boot" else
                ("stop",) if operation == "stop" else ())
    target = TARGETS[operation]
    # -E and -s exclude ambient Python configuration and user site packages;
    # the installed scripts still require imports relative to their own path.
    return operation, (PYTHON, "-E", "-s", "-B", str(target), *tail)


def dispatch(args):
    operation, argv = command(args)
    with package_lease(exclusive=False) as fd:
        # Shutdown is possible while a durable barrier is pending, but never
        # while the exclusive package writer owns the lease.
        if operation != "stop":
            check_clear()
        target = TARGETS[operation]
        ancestors(target)
        target_fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            same_file(target_fd, target, 0o644)
        finally:
            os.close(target_fd)
        # Exec rather than parent/child supervision: the lease stays with
        # the runtime process even if it is terminated abruptly. No arbitrary
        # command, cwd, env or script path can be supplied through the CLI.
        os.chdir("/")
        os.set_inheritable(fd, True)
        os.execve(PYTHON, argv, ENV)


def main():
    try:
        dispatch(sys.argv[1:])
    except (ValueError, OSError, subprocess.SubprocessError):
        print("c1-dispatcher-blocked", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
