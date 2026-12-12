"""Persistent package-install barrier rehearsal, independent of replaced files.

Only the existing isolated transaction engine is supported here. No real
host paths, native installation, systemd changes, policy issuance or CLI.
The future host adapter must independently install and prove the guard
before it can arm any native package transaction.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat

import bakata_c1_host_install_transaction as engine

STATE = "var/lib/bakata-c1-package-barrier"
NAME = "pending.json"
SCHEMA = "bakata-c1-package-barrier-v1"


def require_clear(state):
    """Read-only, fail closed on missing custody, pending or staged record."""
    state = Path(state)
    engine.directory(state, private=True)
    engine.require(not pending_names(state), "c1-package-barrier-pending")


def pending_names(state):
    # Match the independent systemd glob, including dangling symlinks and
    # unknown suffixes. Directory iteration errors must propagate.
    return {p.name for p in Path(state).iterdir() if p.name.startswith(NAME)}


class Barrier:
    """A single isolated package transaction; caller holds no other lock.

    Lock ordering is barrier then filesystem transaction. No automatic
    release after a successful install: a separate exact terminal check
    must establish that every target matches the chosen terminal state.
    """
    def __init__(self, transaction):
        engine.require(type(transaction) is engine.Transaction, "isolated-transaction-required")
        self.tx = transaction
        self.state = transaction.root / STATE
        self.path = self.state / NAME
        self.expected = (engine.encoded({"schema": SCHEMA, "binding": transaction.binding}), 0o600)
        self.check_state()

    def check_state(self):
        engine.directory(self.tx.root, private=True)
        path = self.tx.root
        for part in Path(STATE).parts:
            path = path / part
            engine.directory(path, private=path == self.state)

    @contextmanager
    def locked(self):
        self.check_state()
        fd = os.open(self.state / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                     | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            engine.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                           and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                           and stat.S_IMODE(info.st_mode) == 0o600, "barrier-lock-unsafe")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def bound(self):
        self.check_state()
        engine.require(pending_names(self.state) == {NAME}
                       and engine.snapshot(self.path, engine.MAX_RECORD) == self.expected, "barrier-binding-missing-or-drifted")

    def arm(self, *, fault=lambda phase, path: None):
        with self.locked():
            engine.require(pending_names(self.state) <= {NAME, engine.stage(self.path).name},
                           "barrier-unknown-pending-entry")
            actual = engine.snapshot(self.path, engine.MAX_RECORD)
            if actual is not None:
                self.bound()
                return
            # An already-started transaction cannot retroactively acquire
            # a barrier. A staged arming record may be resumed only while
            # no transaction filesystem state exists.
            engine.require(not engine.exists(self.tx.state), "barrier-transaction-already-started")
            engine.clear_stage(self.path, (self.expected,), engine.MAX_RECORD)
            engine.publish(self.path, None, self.expected, fault, engine.MAX_RECORD)
            self.bound()

    def execute(self, action, *, fault=lambda phase, path: None, before_change=None):
        engine.require(action in ("install", "rollback"), "barrier-invalid-action")
        engine.require(before_change is None or (action == "rollback" and callable(before_change)),
                       "barrier-invalid-rollback-verifier")
        with self.locked():
            self.bound()
            kwargs = {"fault": fault}
            if before_change is not None:
                kwargs["before_change"] = before_change
            result = (self.tx.install if action == "install" else self.tx.rollback)(**kwargs)
            self.bound()
            return result

    def release(self, terminal, *, before_clear=lambda: None):
        """Verify persisted terminal evidence and exact on-disk files.

        No caller-supplied success boolean or receipt can clear the barrier.
        Historical installed evidence is insufficient after rollback begins.
        Any failure leaves the pending record in place.
        """
        engine.require(terminal in ("installed", "rolled-back"), "barrier-invalid-terminal")
        with self.locked():
            self.bound()
            with self.tx.locked():
                flags = self.tx.markers()
                for name in ("installed", "rolling-back", "rolled-back"):
                    marker, _ = self.tx.marker(name)
                    engine.require(not engine.exists(engine.stage(marker)), "barrier-terminal-staging")
                if terminal == "installed":
                    engine.require(flags["installed"] and not flags["rolling-back"]
                                   and not flags["rolled-back"], "barrier-install-not-terminal")
                else:
                    engine.require(flags["rolling-back"] and flags["rolled-back"],
                                   "barrier-rollback-not-terminal")
                prior = self.tx.record(False, lambda *_: None)
                self.tx.check_targets(prior, exact=self.tx.plan if terminal == "installed" else prior)
                self.bound()
                before_clear()
                self.bound()
                self.tx.check_targets(prior, exact=self.tx.plan if terminal == "installed" else prior)
                self.path.unlink()
                engine.syncdir(self.state)
                require_clear(self.state)
        return {"schema": SCHEMA, "terminal": terminal, "barrier_cleared": True,
                "activation_authorized": False, "deployment_authorized": False,
                "deployment_performed": False}
