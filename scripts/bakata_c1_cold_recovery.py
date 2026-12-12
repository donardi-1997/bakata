"""Read-only post-reboot admission for an interrupted native C1 package.

Retain original transaction identity, prior bytes and original review.
A fresh cold review is observational only, never authority for native writes.
No service starts, lock creation, barrier changes or recovery execution.
"""
import datetime as dt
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
GROUPS = (dispatch.KEYS - {"files"}) | {"ingress", "processes"}


def read_review():
    raw = host.read_private(AUTH, private=True)
    info = admission.installed_file(AUTH)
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


def observe(*, repository, source, archive, digest, review_sha256,
            boundary_sha256, original_boot_id, cold_review_sha256):
    """Observe rollback eligibility under both existing exclusive leases.

    The original review may have expired, but a new cold review must be fresh.
    Neither a partial barrier arm nor a missing prior journal is sufficient.
    The current boot inventory is never substituted into the original journal.
    """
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
    raw = read_review()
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
                and read_review() == raw, "cold-review-drift")
        now = dt.datetime.now(dt.timezone.utc)
        native.validate_review(review, source=source, digest=digest, machine=machine,
                               now=now, recovering=True)
        validate_review(row, tx=tx, boot=boot, machine=machine, now=now)

    def collect():
        barrier.bound()
        prior = native.prior_inventory(tx, barrier, review, recovering=True)
        flags = tx.markers()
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

    with dispatch.exclusive_lease() as pkg, dispatch.operations_lease() as ops:
        identities = (dispatch.lock_identity(pkg, dispatch.LEASE),
                      dispatch.lock_identity(ops, dispatch.outer.LOCK))
        verify_reviews()
        observed = collect()
        require(collect() == observed, "cold-observation-drift")
        verify_reviews()
        require(identities == (dispatch.lock_identity(pkg, dispatch.LEASE),
                               dispatch.lock_identity(ops, dispatch.outer.LOCK)),
                "cold-lease-drift")
        return {"schema": SCHEMA, "state": "cold-rollback-evidence-observed",
                "source_commit": source, "archive_sha256": digest,
                "original_binding_sha256": admission.sha(engine.encoded(tx.binding)),
                "cold_review_sha256": cold_review_sha256,
                "boot_id": boot, "inventory_sha256": admission.sha(engine.encoded(observed)),
                "barrier_retained": True, "writer_exclusion_proven": False,
                "rollback_authorized": False, "rollback_performed": False,
                "activation_authorized": False, "deployment_authorized": False}
