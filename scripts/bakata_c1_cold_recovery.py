"""Post-reboot admission and separately reviewed inactive-package rollback.

Observation never grants write authority. Write actions require a distinct
review and a trusted external writer fence. No live CLI or service starts.
"""
import contextlib
import datetime as dt
import os
import stat
from pathlib import Path

import bakata_c1_native_maintenance as native

admission = native.admission
dispatch = native.dispatch
boundary = native.boundary
engine = native.engine
host = native.host
require = engine.require
AUTH = Path("/etc/bakata-commerce/host-cold-recovery.json")
SCHEMA = "bakata-c1-cold-recovery-observation-v1"
WRITE_AUTH = Path("/etc/bakata-commerce/host-cold-rollback.json")
WRITE_SCHEMA = "bakata-c1-cold-rollback-v1"
RESTORE_LOCK = "restore-operations-lock"
ACTIONS = ("rollback", "release-rolled-back", RESTORE_LOCK)
GROUPS = (dispatch.KEYS - {"files"}) | {"ingress", "processes"}


def read_review():
    return private_review(AUTH)


def read_write_review():
    return private_review(WRITE_AUTH)


def private_review(path):
    raw = host.read_private(path, private=True)
    info = admission.installed_file(path)
    require(info is not None and info["mode"] in ("0400", "0600")
            and info["sha256"] == admission.sha(raw), "cold-review-custody")
    return raw


def validate_review(row, *, tx, boot, machine, now):
    require(type(row) is dict and set(row) == {
        "schema", "host", "machine_sha256", "review", "source_commit",
        "archive_sha256", "issued_at", "expires_at", "expected",
        "original_binding_sha256", "boot_id", "scope"
    } and row["schema"] == SCHEMA and row["scope"] == "observe-rollback-only"
        and row["original_binding_sha256"] == admission.sha(engine.encoded(tx.binding))
        and boundary.valid_boot_id(boot) and row["boot_id"] == boot
        and boot != tx.binding["original_boot_id"], "cold-review-binding")
    projected = {k: v for k, v in row.items()
                 if k not in ("original_binding_sha256", "boot_id", "scope")}
    admission.validate_authorization(dict(projected, schema=admission.SCHEMA),
                                     source=tx.binding["source"],
                                     digest=tx.binding["archive_sha256"],
                                     machine=machine, now=now)
    require(set(row["expected"]) == GROUPS, "cold-review-inventory")


def validate_write_review(row, *, action, tx, boot, machine, now):
    require(type(row) is dict and row.get("schema") == WRITE_SCHEMA
            and row.get("scope") == action and action in ACTIONS
            and admission.valid_digest(row.get("journal_sha256")),
            "cold-write-review-required")
    if action == RESTORE_LOCK:
        identity = row.get("dispatch_lock_identity")
        require(type(identity) is list and len(identity) == 2
                and all(type(v) is int and v >= 0 for v in identity),
                "cold-lock-review-identity")
    else:
        require("dispatch_lock_identity" not in row, "cold-write-review-required")
    projected = {k: v for k, v in row.items() if k not in ("journal_sha256", "dispatch_lock_identity")}
    validate_review(dict(projected, schema=SCHEMA, scope="observe-rollback-only"),
                    tx=tx, boot=boot, machine=machine, now=now)


def verify_lock_parent(path):
    """Fixed boot-local lock location; root-owned sticky /run/lock allowed."""
    require(path == Path("/run/lock/bakata-candidate-ops.lock"),
            "cold-lock-fixed-path")
    for parent in reversed(path.parent.parents):
        admission.private_directory(parent)
    info = path.parent.lstat()
    mode = stat.S_IMODE(info.st_mode)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
            and not os.listxattr(path.parent, follow_symlinks=False)
            and mode in (0o700, 0o755, 0o1777),
            "cold-lock-parent-custody")
    return (info.st_dev, info.st_ino)


def create_operations_lock(path, verify):
    """Create once under package lease and reviewed writer exclusion.

    No truncation, replacement or unlink. An interruption after creation
    leaves a valid lock for a separately reviewed cold rollback to acquire.
    """
    parent = verify_lock_parent(path)
    require(not engine.exists(path), "cold-operations-lock-already-present")
    verify()
    require(verify_lock_parent(path) == parent and not engine.exists(path),
            "cold-operations-lock-already-present-or-parent-drift")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600)
    try:
        os.fchmod(fd, 0o600)
        identity = dispatch.lock_identity(fd, path)
        os.fsync(fd)
        engine.syncdir(path.parent)
        require(dispatch.lock_identity(fd, path) == identity
                and verify_lock_parent(path) == parent, "cold-operations-lock-drift")
    finally:
        os.close(fd)
    return identity


def observe(*, repository, source, archive, digest, review_sha256,
            boundary_sha256, original_boot_id, cold_review_sha256):
    """Observe only; no native write authority is accepted here."""
    return _run(repository=repository, source=source, archive=archive, digest=digest,
                review_sha256=review_sha256, boundary_sha256=boundary_sha256,
                original_boot_id=original_boot_id, cold_review_sha256=cold_review_sha256)


def execute(*, action, repository, source, archive, digest, review_sha256,
            boundary_sha256, original_boot_id, cold_review_sha256, writer_fence):
    """Candidate callable for the independently reviewed recovery entrypoint.

    No install or forward release. The caller must supply an independently
    enforced external exclusion context, never an observation-only callback.
    Each invocation requires the action-specific private write review.
    """
    require(action in ACTIONS and callable(writer_fence), "cold-writer-fence-required")
    return _run(repository=repository, source=source, archive=archive, digest=digest,
                review_sha256=review_sha256, boundary_sha256=boundary_sha256,
                original_boot_id=original_boot_id, cold_review_sha256=cold_review_sha256,
                action=action, writer_fence=writer_fence)


def _run(*, repository, source, archive, digest, review_sha256,
         boundary_sha256, original_boot_id, cold_review_sha256,
         action=None, writer_fence=None):
    """Retain the original binding; refresh only new-boot admission."""
    writing = action is not None
    read_current_review = read_write_review if writing else read_review
    require(all(admission.valid_digest(v) for v in
                (review_sha256, boundary_sha256, cold_review_sha256)),
            "cold-digest")
    machine = admission.require_identity()
    boot = boundary.boot_id()
    require(boundary.valid_boot_id(original_boot_id) and boot != original_boot_id,
            "cold-reboot-required")
    original = native.read_review()
    require(admission.sha(original) == review_sha256, "cold-original-review-drift")
    original_boundary = boundary.read_policy()
    require(admission.sha(original_boundary) == boundary_sha256,
            "cold-original-boundary-drift")
    old = admission.parse(original_boundary)
    require(old.get("schema") == boundary.SCHEMA
            and old.get("boot_id") == original_boot_id
            and old.get("machine_sha256") == machine
            and old.get("maintenance_review_sha256") == review_sha256,
            "cold-original-boundary-binding")
    review = admission.parse(original)
    raw = read_current_review()
    require(admission.sha(raw) == cold_review_sha256, "cold-review-digest")
    row = admission.parse(raw)
    tx = native.NativeTransaction(repository, source, archive, digest,
                                  review_sha256=review_sha256, machine=machine)
    tx.binding.update(writer_boundary_sha256=boundary_sha256,
                      original_boot_id=original_boot_id)
    barrier = native.NativeBarrier(tx)
    pins = dispatch.pinned_independent(repository, source)

    def verify_reviews():
        require(admission.require_identity() == machine and boundary.boot_id() == boot
                and native.read_review() == original and boundary.read_policy() == original_boundary
                and read_current_review() == raw, "cold-review-drift")
        now = dt.datetime.now(dt.timezone.utc)
        native.validate_review(review, source=source, digest=digest, machine=machine,
                               now=now, recovering=True)
        if writing:
            validate_write_review(row, action=action, tx=tx, boot=boot, machine=machine, now=now)
        else:
            validate_review(row, tx=tx, boot=boot, machine=machine, now=now)

    def collect():
        barrier.bound()
        prior = native.prior_inventory(tx, barrier, review, recovering=True)
        flags = tx.markers()
        if writing:
            journal = engine.snapshot(tx.journal, engine.MAX_RECORD)
            require(journal is not None and admission.sha(journal[0]) == row["journal_sha256"],
                    "cold-write-journal-drift")
        # Capture current file and stage identities, not just the fact that
        # they belong to the original plan. A changed observation is blocked.
        files = {}
        for name in tx.plan:
            path = tx.target(name)
            files[name] = {
                "target": native.inventory_row(engine.snapshot(path)),
                "stage": native.inventory_row(engine.snapshot(engine.stage(path))),
            }
        state = {}
        for name in ("journal.json", "installed.json", "rolling-back.json", "rolled-back.json"):
            path = tx.state / name
            for item in (path, engine.stage(path)):
                value = engine.snapshot(item, engine.MAX_RECORD)
                state[item.name] = native.inventory_row(value)
        actual = {
            "independent": dispatch.collect_independent(pins, pending=True),
            "units": dispatch.collect_units(host.command),
            "routes": dispatch.collect_routes(host.command),
            "containers": admission.collect_containers(host.command),
            "writers": dispatch.collect_writers(host.command),
            "ingress": boundary.collect_ingress(host.command),
            "processes": boundary.collect_processes(),
        }
        require(actual == row["expected"], "cold-runtime-inventory-drift")
        # Static custody and Docker identity must still match the original.
        for key in ("independent", "containers"):
            require(actual[key] == review["expected"][key], "cold-original-inventory-drift")
        tx.check_targets(prior, exact=prior if flags["rolled-back"] else None)
        barrier.bound()
        return {"files": files, "state": state, "runtime": actual, "flags": flags}

    fence = writer_fence() if writing else contextlib.nullcontext(None)
    with fence as verify_writers, dispatch.exclusive_lease() as pkg, contextlib.ExitStack() as stack:
        if action == RESTORE_LOCK:
            require(callable(verify_writers), "cold-writer-verifier-required")
            package_identity = dispatch.lock_identity(pkg, dispatch.LEASE)
            def verify_before_create():
                verify_writers()
                verify_reviews()
                require(list(package_identity) == row["dispatch_lock_identity"]
                        and dispatch.lock_identity(pkg, dispatch.LEASE) == package_identity,
                        "cold-lock-dispatch-identity-drift")
                observed = collect()
                require(collect() == observed, "cold-observation-drift")
                verify_reviews()
                verify_writers()
                require(dispatch.lock_identity(pkg, dispatch.LEASE) == package_identity,
                        "cold-lock-dispatch-identity-drift")
            created = create_operations_lock(dispatch.outer.LOCK, verify_before_create)
        ops = stack.enter_context(dispatch.operations_lease())
        if action == RESTORE_LOCK:
            require(dispatch.lock_identity(ops, dispatch.outer.LOCK) == created,
                    "cold-operations-lock-drift")
        require(not writing or callable(verify_writers), "cold-writer-verifier-required")
        identities = (dispatch.lock_identity(pkg, dispatch.LEASE),
                      dispatch.lock_identity(ops, dispatch.outer.LOCK))
        def verify_locked():
            require(identities == (dispatch.lock_identity(pkg, dispatch.LEASE),
                                   dispatch.lock_identity(ops, dispatch.outer.LOCK)),
                    "cold-lease-drift")
            if writing:
                verify_writers()
            verify_reviews()
            observed = collect()
            require(collect() == observed, "cold-observation-drift")
            verify_reviews()
            if writing:
                verify_writers()
            require(identities == (dispatch.lock_identity(pkg, dispatch.LEASE),
                                   dispatch.lock_identity(ops, dispatch.outer.LOCK)),
                    "cold-lease-drift")
            return observed

        observed = verify_locked()
        if writing:
            if action == RESTORE_LOCK:
                require(verify_lock_parent(dispatch.outer.LOCK)
                        and dispatch.lock_identity(ops, dispatch.outer.LOCK) == created,
                        "cold-operations-lock-drift")
                return {"state": "cold-operations-lock-restored", "scope": RESTORE_LOCK,
                        "boot_id": boot, "cold_review_sha256": cold_review_sha256,
                        "lock_identity": list(created), "barrier_retained": True,
                        "rollback_performed": False, "activation_authorized": False,
                        "deployment_authorized": False, "deployment_performed": False}
            if action == "rollback":
                def checkpoint(phase, path):
                    verify_locked()
                result = barrier.execute("rollback", fault=checkpoint, before_change=verify_locked)
                observed = verify_locked()
                require(observed["flags"]["rolled-back"], "cold-rollback-not-terminal")
                prior = native.prior_inventory(tx, barrier, review, recovering=True)
                tx.check_targets(prior, exact=prior)
                return {**result, "scope": "cold-inactive-package-rollback",
                        "cold_review_sha256": cold_review_sha256, "boot_id": boot,
                        "barrier_retained": True, "rollback_performed": True}
            require(observed["flags"]["rolling-back"] and observed["flags"]["rolled-back"],
                    "cold-rollback-not-terminal")
            # Only a separately reviewed release action can remove the latch.
            # The barrier rechecks terminal receipts and exact prior bytes.
            result = barrier.release("rolled-back", before_clear=verify_locked)
            return {**result, "scope": "cold-rollback-barrier-release",
                    "cold_review_sha256": cold_review_sha256, "boot_id": boot,
                    "rollback_performed": False}
        return {"schema": SCHEMA, "state": "cold-rollback-evidence-observed",
                "source_commit": source, "archive_sha256": digest,
                "original_binding_sha256": admission.sha(engine.encoded(tx.binding)),
                "cold_review_sha256": cold_review_sha256,
                "boot_id": boot, "inventory_sha256": admission.sha(engine.encoded(observed)),
                "barrier_retained": True, "writer_exclusion_proven": False,
                "rollback_authorized": False, "rollback_performed": False,
                "activation_authorized": False, "deployment_authorized": False}
