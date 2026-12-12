"""C1 inactive filesystem transaction protocol.

Transaction remains isolated-only. The abstract filesystem protocol also
supports the separately reviewed native adapter; it is not an entrypoint.
No systemd, Docker, activation, policy writes or provider calls here.
"""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

import build_c1_host_package as package

MAX_FILE = 2 * 1024 * 1024
MAX_RECORD = 160 * 1024 * 1024
STATE = ".bakata-c1-install"
SUFFIX = ".bakata-c1-stage"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def exists(path):
    return os.path.lexists(path)


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def directory(path, private=False):
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid()
            and s.st_gid == os.getegid() and not s.st_mode & 0o022
            and (not private or stat.S_IMODE(s.st_mode) == 0o700),
            "untrusted-directory:" + str(path))


def snapshot(path, limit=MAX_FILE):
    if not exists(path):
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        s = os.fstat(stream.fileno())
        mode = stat.S_IMODE(s.st_mode)
        require(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid()
                and s.st_gid == os.getegid() and s.st_nlink == 1
                and not mode & 0o7022 and s.st_size <= limit
                and not os.listxattr(stream.fileno()),
                "untrusted-file:" + str(path))
        raw = stream.read(limit + 1)
        require(len(raw) <= limit, "oversized-file")
        identity = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_mode,
                                row.st_uid, row.st_gid, row.st_nlink,
                                row.st_mtime_ns, row.st_ctime_ns)
        require(identity(s) == identity(os.fstat(stream.fileno())) == identity(path.lstat())
                and len(raw) == s.st_size, "snapshot-drift:" + str(path))
        return raw, mode


def stage(path):
    return path.with_name(path.name + SUFFIX)


def inspect_stage(path, candidates, limit=MAX_FILE):
    pending = snapshot(stage(path), limit)
    if pending is not None:
        require(any(value is not None and value[0].startswith(pending[0])
                    and pending[1] in (0o600, value[1]) for value in candidates),
                "staging-drift:" + str(path))
    return pending


def clear_stage(path, candidates, limit=MAX_FILE):
    if inspect_stage(path, candidates, limit) is not None:
        stage(path).unlink()
        syncdir(path.parent)


def publish(path, current, desired, fault, limit=MAX_FILE):
    require(snapshot(path, limit) == current, "target-drift:" + str(path))
    require(not exists(stage(path)), "unexpected-staging:" + str(path))
    if current == desired:
        return
    if desired is None:
        path.unlink()
        syncdir(path.parent)
        fault("published", str(path))
        return
    raw, mode = desired
    fd = os.open(stage(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    fault("staged", str(path))
    require(snapshot(path, limit) == current, "target-drift:" + str(path))
    os.replace(stage(path), path)
    syncdir(path.parent)
    fault("published", str(path))


def pack(value):
    if value is None:
        return None
    return {"mode": value[1], "data": base64.b64encode(value[0]).decode("ascii")}


def unpack(value):
    if value is None:
        return None
    require(type(value) is dict and set(value) == {"mode", "data"}
            and type(value["mode"]) is int and 0 <= value["mode"] <= 0o777
            and not value["mode"] & 0o022, "invalid-prior-mode")
    raw = base64.b64decode(value["data"], validate=True)
    require(len(raw) <= MAX_FILE, "oversized-prior")
    return raw, value["mode"]


class FilesystemTransaction:
    """Install/resume/rollback the same exact archive within a reviewed layout.

    All target parent directories must already exist. No directory creation
    in the target layout, so rollback restores exactly the prior file set.
    The private journal and historical receipts are intentionally retained.
    """
    def __init__(self, root, repository, source, raw, digest):
        self.root = Path(root)
        self.check_root()
        require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                and hashlib.sha256(raw).hexdigest() == digest, "archive-digest-mismatch")
        package.verify_archive(repository, source, raw)
        self.plan = {}
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            for row in manifest["files"]:
                name = row["destination"].lstrip("/")
                self.plan[name] = (bundle.read("payload/" + name), int(row["mode"], 8))
        self.binding = {"schema": "bakata-c1-isolated-install-v1",
                        "source": source, "archive_sha256": digest,
                        "targets": {n: {"sha256": hashlib.sha256(v[0]).hexdigest(),
                                        "mode": v[1]} for n, v in self.plan.items()}}
        self.state = self.state_path()
        self.journal = self.state / "journal.json"

    def check_root(self):
        raise ValueError("filesystem-root-policy-required")

    def state_path(self):
        raise ValueError("filesystem-state-policy-required")

    def check_directory(self, path, *, private=False):
        directory(path, private=private)
        require(not os.listxattr(path, follow_symlinks=False),
                "untrusted-directory-metadata:" + str(path))

    def check_state_parent(self):
        self.check_root()
        for part in reversed(self.state.parent.parents):
            if part.is_relative_to(self.root):
                self.check_directory(part)
        self.check_directory(self.state.parent)

    def target(self, name):
        path = self.root / name
        require(path.is_relative_to(self.root) and ".." not in path.parts,
                "outside-root")
        self.check_root()
        parent = self.root
        for part in path.relative_to(self.root).parts[:-1]:
            parent = parent / part
            self.check_directory(parent)
        return path

    @contextmanager
    def locked(self):
        self.check_state_parent()
        if not exists(self.state):
            try:
                self.state.mkdir(mode=0o700)
                syncdir(self.state.parent)
            except FileExistsError:
                pass
        self.check_directory(self.state, private=True)
        fd = os.open(self.state / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                     | os.O_NONBLOCK, 0o600)
        try:
            s = os.fstat(fd)
            require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                    and s.st_uid == os.geteuid() and s.st_gid == os.getegid()
                    and stat.S_IMODE(s.st_mode) == 0o600
                    and not os.listxattr(fd), "untrusted-lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def marker(self, name):
        return self.state / (name + ".json"), (
            encoded({"binding": self.binding, "state": name,
                     "activation_authorized": False, "deployment_authorized": False,
                     "deployment_performed": False}), 0o600)

    def markers(self):
        result = {}
        for name in ("installed", "rolling-back", "rolled-back"):
            path, desired = self.marker(name)
            actual = snapshot(path, MAX_RECORD)
            require(actual in (None, desired), "receipt-drift:" + name)
            pending = inspect_stage(path, (desired,), MAX_RECORD)
            require(actual is None or pending is None, "receipt-stage-conflict:" + name)
            result[name] = actual is not None
        require(not result["rolled-back"] or result["rolling-back"], "receipt-order")
        return result

    def record(self, create, fault):
        actual = snapshot(self.journal, MAX_RECORD)
        if actual is None:
            require(create and not any(self.markers().values()), "journal-required")
            prior = {}
            for name in self.plan:
                path = self.target(name)
                require(not exists(stage(path)), "preexisting-staging")
                prior[name] = pack(snapshot(path))
            raw = encoded({"binding": self.binding, "prior": prior})
            desired = (raw, 0o600)
            require(len(raw) <= MAX_RECORD, "oversized-journal")
            clear_stage(self.journal, (desired,), MAX_RECORD)
            publish(self.journal, None, desired, fault, MAX_RECORD)
            actual = snapshot(self.journal, MAX_RECORD)
        require(actual[1] == 0o600 and not exists(stage(self.journal)), "journal-custody")
        row = json.loads(actual[0])
        require(type(row) is dict and set(row) == {"binding", "prior"}
                and row["binding"] == self.binding
                and set(row["prior"]) == set(self.plan), "journal-binding")
        return {name: unpack(value) for name, value in row["prior"].items()}

    def check_targets(self, prior, *, exact=None):
        for name, candidate in self.plan.items():
            path = self.target(name)
            actual = snapshot(path)
            require(actual in (prior[name], candidate), "target-drift:" + name)
            pending = inspect_stage(path, (prior[name], candidate))
            if exact is not None:
                require(actual == exact[name] and pending is None, "incomplete:" + name)

    def finish(self, name, fault):
        path, desired = self.marker(name)
        clear_stage(path, (desired,), MAX_RECORD)
        publish(path, snapshot(path, MAX_RECORD), desired, fault, MAX_RECORD)
        return json.loads(desired[0])

    def install(self, *, fault=lambda phase, path: None, before_change=lambda: None):
        with self.locked():
            flags = self.markers()
            rollback_path, _ = self.marker("rolling-back")
            require(not flags["rolling-back"] and not flags["rolled-back"]
                    and not exists(stage(rollback_path)), "rollback-already-started")
            before_change()
            prior = self.record(True, fault)
            self.check_targets(prior, exact=self.plan if flags["installed"] else None)
            for name, candidate in self.plan.items():
                before_change()
                path = self.target(name)
                clear_stage(path, (candidate,))
                current = snapshot(path)
                require(current in (prior[name], candidate), "target-drift:" + name)
                publish(path, current, candidate, fault)
            self.check_targets(prior, exact=self.plan)
            before_change()
            return self.finish("installed", fault)

    def rollback(self, *, fault=lambda phase, path: None, before_change=lambda: None):
        with self.locked():
            flags = self.markers()
            prior = self.record(False, fault)
            self.check_targets(prior, exact=prior if flags["rolled-back"] else None)
            before_change()
            self.finish("rolling-back", fault)
            for name, candidate in reversed(tuple(self.plan.items())):
                before_change()
                path = self.target(name)
                clear_stage(path, (prior[name], candidate))
                current = snapshot(path)
                require(current in (prior[name], candidate), "target-drift:" + name)
                publish(path, current, prior[name], fault)
            self.check_targets(prior, exact=prior)
            before_change()
            path, desired = self.marker("installed")
            clear_stage(path, (desired,), MAX_RECORD)
            before_change()
            return self.finish("rolled-back", fault)


class Transaction(FilesystemTransaction):
    """Original isolated-only entrypoint; no option to select a native root."""
    def check_root(self):
        temp = Path(tempfile.gettempdir()).resolve()
        require(self.root.is_absolute() and self.root.parent == temp
                and self.root.resolve() == self.root, "isolated-root-required")
        self.check_directory(self.root, private=True)

    def state_path(self):
        return self.root / STATE
