"""Add-only independent provisioning rehearsal in a private temporary root.

No native root, systemd reload, review issuance or live activation. Existing
files must exactly match the candidate; incompatible installations require
a separate migration. Directories and locks are retained even on rollback.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

import bakata_c1_host_install_transaction as fs
import build_c1_independent_provisioning as provision

STATE = ".bakata-c1-independent-provisioning"
LIMIT = provision.contract.MAX_BUNDLE + fs.MAX_FILE
require = fs.require


class Provisioning:
    def __init__(self, root, repository, source, archive, digest):
        self.root = Path(root)
        self.check_root()
        require(hashlib.sha256(archive).hexdigest() == digest, "provisioning-digest")
        receipt = provision.verify(repository, source, archive)
        _, payload = provision.plan(repository, source)
        self.files = {p: (raw, int(mode, 8)) for p, (raw, mode) in payload.items()}
        self.dirs = {p: int(mode, 8) for p, mode in receipt["directories"].items()}
        self.locks = (provision.STATE + "/dispatch.lock", provision.OPERATIONS,
                      provision.STATE + "/lock")
        require(set(self.locks) == set(receipt["locks"]), "provisioning-lock-inventory")
        self.binding = {"schema": provision.SCHEMA, "source": source, "archive_sha256": digest}
        self.state = self.root / STATE

    def check_root(self):
        require(self.root.is_absolute() and self.root.parent == Path(tempfile.gettempdir()).resolve()
                and self.root.resolve() == self.root, "provisioning-isolated-root-required")
        self.directory(self.root, 0o700)

    @staticmethod
    def directory(path, mode=None):
        fs.directory(path, private=mode == 0o700)
        info = path.lstat()
        require(not os.listxattr(path, follow_symlinks=False)
                and (mode is None or stat.S_IMODE(info.st_mode) == mode),
                "provisioning-directory-custody:" + str(path))

    def target(self, name):
        require(name.startswith("/") and all(p not in ("", ".", "..") for p in name[1:].split("/")),
                "provisioning-path")
        self.check_root()
        path = self.root / name[1:]
        for parent in reversed(path.parents):
            if parent == self.root or not parent.is_relative_to(self.root):
                continue
            if fs.exists(parent):
                self.directory(parent)
            else:
                require("/" + str(parent.relative_to(self.root)) in self.dirs,
                        "provisioning-unprepared-parent:" + str(parent))
        return path

    def lock_identity(self, path, fd):
        info, named = os.fstat(fd), path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                and stat.S_IMODE(info.st_mode) == 0o600 and not os.listxattr(fd)
                and (info.st_dev, info.st_ino) == (named.st_dev, named.st_ino),
                "provisioning-lock-custody:" + str(path))
        return [info.st_dev, info.st_ino]

    @contextlib.contextmanager
    def hold(self, path, *, create=False):
        if create and not fs.exists(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                os.fsync(fd)
                fs.syncdir(path.parent)
            finally:
                os.close(fd)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            identity = self.lock_identity(path, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("provisioning-lock-busy:" + str(path)) from exc
            yield fd, identity
            require(self.lock_identity(path, fd) == identity, "provisioning-lock-drift")
        finally:
            os.close(fd)

    def existing_locks(self):
        result = {}
        for name in self.locks:
            path = self.target(name)
            if fs.exists(path):
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    result[name] = self.lock_identity(path, fd)
                finally:
                    os.close(fd)
        return result

    def inspect(self):
        # All existing targets must be safe and already exact. A missing
        # parent is permitted only when the manifest explicitly creates it.
        for name, mode in self.dirs.items():
            path = self.target(name)
            if fs.exists(path):
                self.directory(path, mode)
        for name in self.locks:
            path = self.target(name)
            if fs.exists(path):
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    self.lock_identity(path, fd)
                finally:
                    os.close(fd)
        prior = {}
        for name, desired in self.files.items():
            path = self.target(name)
            actual = fs.snapshot(path, LIMIT)
            require(actual in (None, desired), "provisioning-existing-file-conflict:" + name)
            prior[name] = actual is not None
        return prior

    def require_clear(self):
        path = self.target(provision.STATE)
        if fs.exists(path):
            self.directory(path, 0o700)
            require(not any(p.name.startswith("pending.json") for p in path.iterdir()),
                    "provisioning-package-pending")

    def execute(self, action, *, fault=lambda phase, path: None):
        require(action in ("install", "rollback"), "provisioning-action")
        self.check_root()
        # Preflight before creating any transaction state.
        self.require_clear()
        self.inspect()
        self.directory(self.state.parent)
        if not fs.exists(self.state):
            require(action == "install", "provisioning-intent-required")
            self.state.mkdir(mode=0o700)
            fs.syncdir(self.state.parent)
        self.directory(self.state.parent)
        self.directory(self.state, 0o700)
        with self.hold(self.state / "lock", create=True):
            intent = self.state / "intent.json"
            actual = fs.snapshot(intent, LIMIT)
            if actual is None:
                require(action == "install", "provisioning-intent-required")
                self.require_clear()
                prior = self.inspect()
                for name in self.files:
                    require(not fs.exists(fs.stage(self.target(name))), "provisioning-unbound-stage")
                expected = (fs.encoded({"binding": self.binding, "prior": prior,
                                        "prior_locks": self.existing_locks()}), 0o600)
                fs.clear_stage(intent, (expected,), LIMIT)
                fs.publish(intent, None, expected, fault, LIMIT)
                actual = fs.snapshot(intent, LIMIT)
            row = json.loads(actual[0])
            require(actual[1] == 0o600 and not fs.exists(fs.stage(intent))
                    and type(row) is dict and set(row) == {"binding", "prior", "prior_locks"}
                    and row["binding"] == self.binding and set(row["prior"]) == set(self.files)
                    and all(type(v) is bool for v in row["prior"].values()),
                    "provisioning-intent-drift")
            prior = row["prior"]
            prior_locks = row["prior_locks"]
            require(type(prior_locks) is dict and set(prior_locks) <= set(self.locks)
                    and all(type(v) is list and len(v) == 2 and all(type(n) is int for n in v)
                            for v in prior_locks.values()), "provisioning-prior-locks")
            observed_locks = self.existing_locks()
            require(all(observed_locks.get(k) == v for k, v in prior_locks.items()),
                    "provisioning-prior-lock-drift")
            rolling = self.state / "rolling-back.json"
            terminal = self.state / ("installed.json" if action == "install" else "rolled-back.json")
            marker = lambda name: (fs.encoded({"binding": self.binding, "state": name}), 0o600)
            flags = {}
            for path, name in ((rolling, "rolling-back"),
                               (self.state / "installed.json", "installed"),
                               (self.state / "rolled-back.json", "rolled-back")):
                value = fs.snapshot(path, LIMIT)
                require(value in (None, marker(name)), "provisioning-receipt-drift")
                pending = fs.inspect_stage(path, (marker(name),), LIMIT)
                require(value is None or pending is None, "provisioning-receipt-stage-conflict")
                flags[name] = value is not None
            require(not flags["rolled-back"] or flags["rolling-back"], "provisioning-receipt-order")
            require(action != "install" or not any(fs.exists(p) for p in
                    (rolling, fs.stage(rolling), self.state / "rolled-back.json")),
                    "provisioning-rollback-started")
            # Validate all targets/stages before any payload changes.
            for name, desired in self.files.items():
                path = self.target(name)
                current = fs.snapshot(path, LIMIT)
                require(current in (None, desired) and (not prior[name] or current == desired),
                        "provisioning-prior-drift:" + name)
                staged = fs.inspect_stage(path, (desired,), LIMIT)
                if flags["rolled-back"]:
                    require(current == (desired if prior[name] else None) and staged is None,
                            "provisioning-terminal-drift:" + name)
                elif flags["installed"] and not flags["rolling-back"] and not fs.exists(fs.stage(rolling)):
                    require(current == desired and staged is None, "provisioning-terminal-drift:" + name)
            existing_record = fs.snapshot(self.state / "locks.json", LIMIT)
            if existing_record is not None:
                require(existing_record == (fs.encoded({"binding": self.binding,
                        "locks": observed_locks}), 0o600), "provisioning-lock-record-drift")
            self.require_clear()
            for name, mode in sorted(self.dirs.items(), key=lambda item: (item[0].count("/"), item[0])):
                path = self.target(name)
                if not fs.exists(path):
                    path.mkdir(mode=mode)
                    fs.syncdir(path.parent)
                self.directory(path, mode)
            with contextlib.ExitStack() as stack:
                held = {name: stack.enter_context(self.hold(self.target(name), create=True))
                        for name in self.locks}
                locked_record = self.state / "locks.json"
                expected_locks = (fs.encoded({"binding": self.binding,
                                  "locks": {name: identity for name, (_, identity) in held.items()}}), 0o600)
                previous_locks = fs.snapshot(locked_record, LIMIT)
                require(previous_locks in (None, expected_locks), "provisioning-lock-record-drift")
                fs.clear_stage(locked_record, (expected_locks,), LIMIT)
                fs.publish(locked_record, previous_locks, expected_locks, fault, LIMIT)
                def verify():
                    self.require_clear()
                    require(fs.snapshot(locked_record, LIMIT) == expected_locks,
                            "provisioning-lock-record-drift")
                    require(fs.snapshot(intent, LIMIT) == actual, "provisioning-intent-drift")
                    for name, (fd, identity) in held.items():
                        require(self.lock_identity(self.target(name), fd) == identity,
                                "provisioning-lock-drift")
                verify()
                if action == "rollback":
                    fs.clear_stage(rolling, (marker("rolling-back"),), LIMIT)
                    fs.publish(rolling, fs.snapshot(rolling, LIMIT), marker("rolling-back"), fault, LIMIT)
                for name, desired in self.files.items():
                    verify()
                    path = self.target(name)
                    current = fs.snapshot(path, LIMIT)
                    require(current in (None, desired) and (not prior[name] or current == desired),
                            "provisioning-prior-drift:" + name)
                    fs.clear_stage(path, (desired,), LIMIT)
                    target = desired if action == "install" or prior[name] else None
                    fs.publish(path, current, target, fault, LIMIT)
                verify()
                for name, desired in self.files.items():
                    require(fs.snapshot(self.target(name), LIMIT) ==
                            (desired if action == "install" or prior[name] else None)
                            and not fs.exists(fs.stage(self.target(name))), "provisioning-incomplete")
                state = "installed" if action == "install" else "rolled-back"
                fs.clear_stage(terminal, (marker(state),), LIMIT)
                fs.publish(terminal, fs.snapshot(terminal, LIMIT), marker(state), fault, LIMIT)
                verify()
            return {"state": state, "scope": "isolated-independent-provisioning",
                    "directories_retained": True, "locks_retained": True,
                    "systemd_reload_performed": False, "installation_authorized": False,
                    "activation_authorized": False, "deployment_authorized": False}
