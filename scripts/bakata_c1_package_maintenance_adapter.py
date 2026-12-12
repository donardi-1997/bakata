"""Integrated maintenance protocol for C1, isolated rehearsal only.

The real shared-lock primitive, admission validators, package engine and
persistent barrier run together. The runtime observer is a fixture seam;
there is no native write entrypoint and no service or Docker mutation.
"""
import datetime as dt
import hashlib
import os
from pathlib import Path
import stat

import bakata_c1_host_install_admission as admission
import bakata_c1_host_install_transaction as engine
import bakata_c1_package_boot_barrier as guard
import bakata_prod_release_executor as outer

LOCK = "run/lock/bakata-candidate-ops.lock"
DROPIN = ("[Unit]\n"
          "AssertPathIsDirectory=/var/lib/bakata-c1-package-barrier\n"
          "AssertPathExists=!/var/lib/bakata-c1-package-barrier/pending.json\n"
          "AssertPathExists=!/var/lib/bakata-c1-package-barrier/pending.json.bakata-c1-stage\n").encode()
ACTIONS = ("install", "rollback", "release-installed", "release-rolled-back")


def inventory_row(value):
    if value is None:
        return None
    raw, mode = value
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "mode": format(mode, "04o"), "uid": os.geteuid(), "gid": os.getegid()}


class Maintenance:
    def __init__(self, *, root, repository, source, archive, digest,
                 review_raw, review_sha256, machine, observe_runtime):
        self.tx = engine.Transaction(root, repository, source, archive, digest)
        engine.require(isinstance(review_raw, bytes)
                       and hashlib.sha256(review_raw).hexdigest() == review_sha256,
                       "maintenance-review-digest")
        engine.require(callable(observe_runtime), "maintenance-observer-required")
        self.review = admission.parse(review_raw)
        self.machine = machine
        self.source = source
        self.digest = digest
        self.observe_runtime = observe_runtime
        self.tx.binding["review_sha256"] = review_sha256
        self.tx.binding["machine_sha256"] = machine
        self.barrier = guard.Barrier(self.tx)
        self.lock = self.tx.root / LOCK

    def custody(self, path):
        engine.require(path.is_relative_to(self.tx.root), "maintenance-outside-root")
        engine.directory(self.tx.root, private=True)
        current = self.tx.root
        for part in path.relative_to(self.tx.root).parts[:-1]:
            current = current / part
            engine.directory(current)
            engine.require(not os.listxattr(current, follow_symlinks=False),
                           "maintenance-parent-metadata")
        if engine.exists(path):
            value = engine.snapshot(path, engine.MAX_RECORD)
            engine.require(value is not None and not os.listxattr(path, follow_symlinks=False),
                           "maintenance-file-metadata")
            return value
        return None

    def verify_guard(self):
        self.barrier.check_state()
        for unit in admission.GUARDED_UNITS:
            path = (self.tx.root / "etc/systemd/system" /
                    (unit + ".d") / admission.GUARD_DROPIN)
            engine.require(self.custody(path) == (DROPIN, 0o644),
                           "maintenance-guard-drift:" + unit)

    def verify_runtime(self):
        self.verify_guard()
        observed = self.observe_runtime()
        engine.require(type(observed) is dict and set(observed) == {"units", "containers"}
                       and type(observed["units"]) is dict
                       and set(observed["units"]) == set(admission.UNITS)
                       and type(observed["containers"]) is dict
                       and 0 < len(observed["containers"]) <= 64,
                       "maintenance-runtime-inventory")
        # Do not accept an observer's assertion of quiescence without running
        # the same validators used by the native observation candidate.
        for name, row in observed["units"].items():
            engine.require(type(row) is dict and all(isinstance(v, str) for v in row.values()),
                           "maintenance-unit-row")
            raw = ("\n".join(k + "=" + v for k, v in row.items()) + "\n").encode()
            admission.unit_row(raw, name, guarded=True)
        for ident, row in observed["containers"].items():
            admission.container_row(engine.encoded(row), ident)
        expected = self.review["expected"]
        engine.require(set(expected) == {"units", "containers", "files"}
                       and observed["units"] == expected["units"]
                       and observed["containers"] == expected["containers"],
                       "maintenance-runtime-drift")

    def verify_prior(self, *, recovering):
        # Prior inventory remains fixed after the journal becomes durable.
        # A changed current inventory is allowed only as an exact transaction
        # prefix checked by the engine; a fresh admission never trusts it.
        if engine.exists(self.tx.state):
            engine.directory(self.tx.state, private=True)
        if engine.exists(self.tx.journal):
            self.barrier.bound()
            prior = self.tx.record(False, lambda *_: None)
        else:
            engine.require(not recovering, "maintenance-recovery-journal-required")
            prior = {}
            for name in self.tx.plan:
                path = self.tx.target(name)
                engine.require(not engine.exists(engine.stage(path)), "maintenance-unbound-stage")
                prior[name] = self.custody(path)
        expected = {"/" + name: inventory_row(value) for name, value in prior.items()}
        engine.require(expected == self.review["expected"]["files"], "maintenance-prior-drift")
        for name in self.tx.plan:
            path = self.tx.target(name)
            self.custody(path)
            self.custody(engine.stage(path))
        self.tx.check_targets(prior)
        return prior

    def validate_review(self, *, recovering, now):
        admission.validate_authorization(self.review, source=self.source,
                                         digest=self.digest, machine=self.machine,
                                         now=now, recovering=recovering)

    def execute(self, action, *, now=None, fault=lambda phase, path: None):
        engine.require(action in ACTIONS, "maintenance-invalid-action")
        recovering = action in ("rollback", "release-rolled-back")
        clock = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.validate_review(recovering=recovering, now=clock())
        engine.require(self.custody(self.lock) is not None, "maintenance-shared-lock-missing")
        info = self.lock.lstat()
        engine.require(stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                       "maintenance-shared-lock-unsafe")
        # The fixture uses the same flock primitive as PROD, at a different
        # path under its isolated root. Order: shared -> barrier -> engine.
        with outer.operations_lock(self.lock):
            self.validate_review(recovering=recovering, now=clock())
            self.verify_runtime()
            self.verify_prior(recovering=recovering)
            self.verify_runtime()
            if recovering:
                self.barrier.bound()
            if action == "install":
                self.barrier.arm(fault=fault)
            self.barrier.bound()

            def checked_fault(phase, path):
                # Called at durable write boundaries, not an atomic proof
                # against uncoordinated privileged host writers.
                self.verify_runtime()
                if not recovering:
                    self.validate_review(recovering=False, now=clock())
                fault(phase, path)

            if action.startswith("release-"):
                self.verify_runtime()
                self.validate_review(recovering=recovering, now=clock())
                result = self.barrier.release(action[len("release-"):])
            else:
                result = self.barrier.execute(action, fault=checked_fault)
                self.verify_runtime()
                self.verify_prior(recovering=recovering)
            return {**result, "scope": "isolated-maintenance-rehearsal",
                    "installation_authorized": False, "activation_authorized": False,
                    "deployment_authorized": False, "deployment_performed": False}
