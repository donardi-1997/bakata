#!/usr/bin/env python3
"""Candidate inactive census transaction. No activation or provider operations.

Run only from a reviewed, root-controlled checkout, with an independently
approved exact package and host admission receipt. CI exercises the same
filesystem engine in temporary roots; it does not authorize the host CLI.
"""
import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import zipfile

from research_boot_release_package import MAX, SHA, syncdir
from research_census_release_package import verify
from research_census_install_rehearsal import _plan

HOST = "ip-172-26-0-229"
STATE = "var/lib/bakata-research/census-install-transaction"
PRIVATE = ("var/lib/bakata-research/catalog-census",
           "var/lib/bakata-research/catalog-census-archive")
UNITS = ("bakata-catalog-census.service", "bakata-catalog-census.timer")
STAGE = ".bakata-census-pending"
MAX_RECORD = 24 * MAX


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encoded(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def exists(path):
    return os.path.lexists(path)


def read_exact(path, mode, limit=MAX_RECORD):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        i = os.fstat(stream.fileno())
        require(stat.S_ISREG(i.st_mode) and i.st_uid == os.geteuid()
                and i.st_gid == os.getegid() and i.st_nlink == 1
                and stat.S_IMODE(i.st_mode) in (mode if isinstance(mode, tuple) else (mode,)) and i.st_size <= limit,
                "Untrusted file: " + str(path))
        raw = stream.read(limit + 1)
        require(len(raw) <= limit, "Oversized file")
        return raw


def trusted_dir(path, private=False):
    i = path.lstat()
    require(stat.S_ISDIR(i.st_mode) and i.st_uid == os.geteuid()
            and i.st_gid == os.getegid() and not i.st_mode & 0o022
            and (not private or stat.S_IMODE(i.st_mode) == 0o700),
            "Untrusted directory: " + str(path))


def parents(root, path, *, create=False):
    require(path.is_relative_to(root) and path != root, "Path outside root")
    trusted_dir(root)
    parent = root
    for part in path.relative_to(root).parts[:-1]:
        parent = parent / part
        if not exists(parent):
            if not create:
                continue
            parent.mkdir(mode=0o700)
            syncdir(parent.parent)
        trusted_dir(parent)


def stage_for(path):
    return path.with_name(path.name + STAGE)


def rename_new(source, target):
    # Linux atomic no-replace rename: no check/replace race or transient link.
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def publish_new(path, raw, mode, *, interrupted=None):
    staging = stage_for(path)
    require(not exists(path) and not exists(staging), "Existing transaction target")
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if interrupted:
        interrupted()
    rename_new(staging, path)
    syncdir(path.parent)


def package_plan(raw, commit, digest):
    require(SHA.fullmatch(commit) and re.fullmatch("[0-9a-f]{64}", digest),
            "Exact commit and digest required")
    verify(raw, commit, digest)  # compares against the exact reviewed Git tree
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        files = {name: z.read(name) for name in z.namelist() if name != "manifest.json"}
    return _plan(files, commit)


class Transaction:
    def __init__(self, root, plan, commit, digest, admission):
        self.root = Path(root)
        self.plan = plan
        self.state = self.root / STATE
        self.journal = self.state / "transaction.json"
        self.receipt = self.state / "installed.json"
        self.recovered = self.state / "rolled-back.json"
        self.record = {"schema": "bakata-census-install-v1", "commit": commit,
                       "package_sha256": digest, "admission": admission,
                       "targets": {n: {"sha256": hashlib.sha256(b).hexdigest(), "mode": m}
                                   for n, (b, m) in plan.items()}}
        self.expected = encoded(self.record)
        self.accepted = encoded({**self.record, "state": "CENSUS_INACTIVE_INSTALL_PASS",
                                 "activation": False})
        self.rolled_back = encoded({**self.record, "state": "CENSUS_INSTALL_ROLLBACK_PASS",
                                    "activation": False})

    @contextmanager
    def locked(self):
        parents(self.root, self.state / "lock", create=True)
        trusted_dir(self.state, private=True)
        lock = self.state / "lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            i = os.fstat(fd)
            require(stat.S_ISREG(i.st_mode) and i.st_uid == os.geteuid()
                    and i.st_gid == os.getegid() and i.st_nlink == 1
                    and stat.S_IMODE(i.st_mode) == 0o600, "Invalid lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def private_roots(self, create=False):
        for name in PRIVATE:
            p = self.root / name
            parents(self.root, p, create=create)
            if not exists(p) and create:
                p.mkdir(mode=0o700)
                syncdir(p.parent)
            if exists(p):
                trusted_dir(p, private=True)
                require(not any(p.iterdir()), "Census state is not empty; refuse installation/rollback")

    def targets(self, rollback=False):
        for name, (raw, mode) in self.plan.items():
            path = self.root / name
            parents(self.root, path)
            pending = stage_for(path)
            if rollback:
                if exists(path):
                    require(read_exact(path, mode) == raw, "Candidate drift: " + name)
                if exists(pending):
                    # An interrupted write in the protected directory may be
                    # a prefix. Anything else requires operator reconciliation.
                    require(not exists(path) and raw.startswith(read_exact(pending, (0o600, mode))),
                            "Staging drift: " + name)
            else:
                require(not exists(path) and not exists(pending), "Existing target: " + name)

    def install(self, *, validate=lambda: None, fault=lambda phase, name: None):
        with self.locked():
            for p in (self.journal, self.receipt, self.recovered):
                require(not exists(p) and not exists(stage_for(p)), "Existing transaction evidence")
            self.private_roots()
            self.targets()
            publish_new(self.journal, self.expected, 0o600)
            fault("journal", "")
            self.private_roots(create=True)
            for name, (raw, mode) in self.plan.items():
                path = self.root / name
                parents(self.root, path, create=True)
                publish_new(path, raw, mode, interrupted=lambda: fault("staged", name))
                fault("published", name)
            validate()
            self.targets(rollback=True)
            require(all(exists(self.root / n) for n in self.plan), "Incomplete installation")
            publish_new(self.receipt, self.accepted, 0o600)
            return json.loads(self.accepted)

    def rollback(self, *, validate=lambda: None, fault=lambda phase, name: None):
        with self.locked():
            require(read_exact(self.journal, 0o600) == self.expected, "Journal mismatch")
            self.private_roots()
            # Validate all targets and evidence before any removal.
            for path, raw in ((self.receipt, self.accepted), (self.recovered, self.rolled_back)):
                if exists(path):
                    require(read_exact(path, 0o600) == raw, "Receipt drift")
                if exists(stage_for(path)):
                    require(not exists(path) and raw.startswith(read_exact(stage_for(path), 0o600)),
                            "Receipt staging drift")
            self.targets(rollback=True)
            validate()
            for name, (raw, mode) in reversed(self.plan.items()):
                path = self.root / name
                parents(self.root, path)
                for p in (path, stage_for(path)):
                    if exists(p):
                        data = read_exact(p, mode if p == path else (0o600, mode))
                        require(data == raw if p == path else raw.startswith(data), "Rollback drift")
                        p.unlink()
                        syncdir(p.parent)
                        fault("removed", name)
            self.targets()
            for p in (stage_for(self.receipt), stage_for(self.recovered)):
                if exists(p):
                    p.unlink()
                    syncdir(p.parent)
            if not exists(self.recovered):
                publish_new(self.recovered, self.rolled_back, 0o600)
            return json.loads(self.rolled_back)


def host_inactive(*, fresh=False):
    for unit in UNITS:
        result = subprocess.run(["/usr/bin/systemctl", "show", unit,
                                 "--property=ActiveState,UnitFileState,LoadState"],
                                capture_output=True, text=True, timeout=10, check=True)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines())
        require(values.get("ActiveState") == "inactive"
                and values.get("UnitFileState") in (("", "disabled", "static") if unit.endswith(".service") else ("", "disabled"))
                and values.get("LoadState") in (("not-found",) if fresh else ("loaded", "not-found")),
                "Unexpected unit state: " + unit)
        # Check every system and runtime enablement/override path, including
        # dangling links; not just the normal timers.target.wants location.
        for directory in (Path("/etc/systemd/system"), Path("/run/systemd/system"),
                          Path("/usr/local/lib/systemd/system"), Path("/usr/lib/systemd/system"),
                          Path("/run/systemd/generator"), Path("/run/systemd/generator.early"),
                          Path("/run/systemd/generator.late")):
            if directory.is_dir():
                require(not exists(directory / (unit + ".d")), "Unit override exists")
                if fresh or directory != Path("/etc/systemd/system"):
                    require(not exists(directory / unit), "Unexpected unit file exists")
                for entry in directory.iterdir():
                    if entry.name.endswith((".wants", ".requires", ".upholds")):
                        require(not exists(entry / unit), "Activation link exists")
    for path in ("/etc/bakata/research/catalog-census-controller.json",
                 "/etc/bakata/research/catalog-controller-identity"):
        require(not exists(Path(path)), "Controller already provisioned")


def verify_units():
    host_inactive()
    subprocess.run(["/usr/bin/systemd-analyze", "verify", "--man=no", "--generators=no",
                    *("/etc/systemd/system/" + n for n in UNITS),
                    "/etc/systemd/system/bakata-live-egress-stop.service"],
                   check=True, timeout=45)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "rollback"))
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--admission", type=Path, required=True)
    args = parser.parse_args()
    require(os.geteuid() == os.getegid() == 0 and os.uname().nodename == HOST,
            "Exact root production host required")
    # The operator must supply a separate root-only admission document from
    # the reviewed preflight/approval channel. It is not a live-reader policy.
    for path in (args.package, args.admission):
        require(path.is_absolute(), "Absolute input required")
        parents(Path("/"), path)
    admission = json.loads(read_exact(args.admission, 0o600, 8192))
    require(set(admission) == {"schema", "state", "host", "commit", "package_sha256",
                              "full_ci", "approval_ref", "valid_until"}
            and admission["schema"] == "bakata-census-install-admission-v1"
            and admission["state"] == "INACTIVE_INSTALL_APPROVED"
            and admission["host"] == HOST and admission["commit"] == args.commit
            and admission["package_sha256"] == args.sha256
            and type(admission["full_ci"]) is int and admission["full_ci"] > 0
            and isinstance(admission["approval_ref"], str)
            and re.fullmatch("[A-Za-z0-9._-]{1,100}", admission["approval_ref"])
            and type(admission["valid_until"]) is int,
            "Invalid installation admission")
    if args.action == "install":
        require(time.time() < admission["valid_until"] <= time.time() + 86400,
                "Installation approval expired or exceeds one day")
    raw = read_exact(args.package, 0o600, MAX)
    # The installer and Git objects must be supplied via the reviewed,
    # root-controlled release channel; do not trust ambient Git overrides.
    parents(Path("/"), Path.cwd() / "checkout-placeholder")
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    require(subprocess.check_output(["/usr/bin/git", "rev-parse", "--show-toplevel"],
                                    text=True, timeout=5).strip() == str(Path.cwd()),
            "Run at reviewed checkout root")
    plan = package_plan(raw, args.commit, args.sha256)
    transaction = Transaction(Path("/"), plan, args.commit, args.sha256, admission)
    host_inactive(fresh=args.action == "install")
    if args.action == "install":
        result = transaction.install(validate=verify_units)
    else:
        # Recovery may proceed after the original admission expires; it
        # cannot proceed after adoption/activation or with changed evidence.
        result = transaction.rollback(validate=host_inactive)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
