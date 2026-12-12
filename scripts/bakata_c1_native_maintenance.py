"""Native C1 package transaction candidate, not an installed entrypoint.

Requires a separate native-write review and a trusted external writer fence.
Never infer write authority from the read-only dispatch observation. No service
starts, deployment, policy issuance, CLI or automatic barrier clearance.
"""
import datetime as dt
import os
from pathlib import Path
import stat

import bakata_c1_dispatch_admission as dispatch
import bakata_c1_host_install_admission as admission
import bakata_c1_host_install_transaction as engine
import bakata_c1_package_boot_barrier as guard
import bakata_c1_host_containment as host
import bakata_c1_local_writer_boundary as boundary

AUTH = Path("/etc/bakata-commerce/host-native-maintenance.json")
SCHEMA = "bakata-c1-native-maintenance-v1"
ROOT = Path("/")
ACTIONS = ("install", "rollback", "release-installed", "release-rolled-back")
require = engine.require


class NativeTransaction(engine.FilesystemTransaction):
    def __init__(self, repository, source, archive, digest, *, review_sha256, machine):
        require(admission.valid_digest(review_sha256) and admission.valid_digest(machine),
                "native-binding")
        self.review_sha256 = review_sha256
        super().__init__(ROOT, repository, source, archive, digest)
        self.binding.update(schema=SCHEMA, review_sha256=review_sha256,
                            machine_sha256=machine)

    def check_root(self):
        require(self.root == Path("/") and os.geteuid() == os.getegid() == 0,
                "native-root-required")
        self.check_directory(self.root)

    def state_path(self):
        # Provision the parent independently. A new review cannot replay an
        # earlier journal; historical transactions remain intact.
        return self.root / guard.STATE / "transactions" / self.review_sha256

    def check_state_parent(self):
        super().check_state_parent()
        self.check_directory(self.state.parent.parent, private=True)
        self.check_directory(self.state.parent, private=True)


class NativeBarrier(guard.Barrier):
    def __init__(self, transaction):
        require(isinstance(transaction, NativeTransaction), "native-transaction-required")
        self.tx = transaction
        self.state = transaction.root / guard.STATE
        self.path = self.state / guard.NAME
        self.expected = (engine.encoded({"schema": guard.SCHEMA,
                                         "binding": transaction.binding}), 0o600)
        self.check_state()

    def check_state(self):
        self.tx.check_root()
        path = self.tx.root
        for part in Path(guard.STATE).parts:
            path = path / part
            self.tx.check_directory(path, private=path == self.state)


def inventory_row(value):
    if value is None:
        return None
    raw, mode = value
    return {"sha256": admission.sha(raw), "bytes": len(raw),
            "mode": format(mode, "04o"), "uid": 0, "gid": 0}


def read_review():
    raw = host.read_private(AUTH, private=True)
    metadata = admission.installed_file(AUTH)
    require(metadata is not None and metadata["mode"] in ("0400", "0600")
            and metadata["sha256"] == admission.sha(raw), "native-review-custody")
    return raw


def validate_review(row, *, source, digest, machine, now, recovering):
    require(type(row) is dict and row.get("schema") == SCHEMA
            and set(row) == {"schema", "host", "machine_sha256", "review",
                             "source_commit", "archive_sha256", "issued_at",
                             "expires_at", "expected", "write_scope"}
            and row["write_scope"] == "inactive-host-package-only",
            "native-write-review-required")
    projected = {k: v for k, v in row.items() if k != "write_scope"}
    admission.validate_authorization(dict(projected, schema=admission.SCHEMA),
                                     source=source, digest=digest, machine=machine,
                                     now=now, recovering=recovering)
    require(set(row["expected"]) == dispatch.KEYS, "native-review-inventory")


def unchanged_units(tx, prior):
    """Conservative first native route: never edit loaded unit definitions.

    A different unit requires a separate reload-aware reviewed transaction.
    """
    units = [name for name in tx.plan if name.startswith("etc/systemd/system/")]
    require(bool(units) and all(prior[name] == tx.plan[name] for name in units),
            "native-unit-change-requires-separate-reload-plan")


def prior_inventory(tx, barrier, review, *, recovering):
    tx.check_state_parent()
    if engine.exists(tx.state):
        tx.check_directory(tx.state, private=True)
    if engine.exists(tx.journal):
        barrier.bound()
        prior = tx.record(False, lambda *_: None)
    else:
        # A pending barrier without a durable prior journal cannot authorize
        # rollback after expiry. A fresh, still-valid install can resume.
        require(not recovering, "native-recovery-journal-required")
        prior = {}
        for name in tx.plan:
            path = tx.target(name)
            require(not engine.exists(engine.stage(path)), "native-unbound-stage")
            prior[name] = engine.snapshot(path)
    require({"/" + name: inventory_row(value) for name, value in prior.items()}
            == review["expected"]["files"], "native-prior-inventory-drift")
    unchanged_units(tx, prior)
    tx.check_targets(prior)
    return prior


def execute(*, action, repository, source, archive, digest, review_sha256,
            writer_fence, boundary_sha256, original_boot_id):
    """Hold independent writer exclusion, package lease and operations lease.

    writer_fence is a mandatory trusted context manager supplied by a future
    independently installed host entrypoint, not a CLI flag. Its yielded
    verifier must raise if privileged/control writers are not excluded.
    This candidate is deliberately not wired to any live entrypoint.
    """
    require(action in ACTIONS and callable(writer_fence), "native-writer-fence-required")
    require(admission.valid_digest(review_sha256), "native-review-digest")
    require(admission.valid_digest(boundary_sha256), "native-writer-boundary-digest")
    require(boundary.valid_boot_id(original_boot_id) and boundary.boot_id() == original_boot_id,
            "native-boot-changed-cold-review-required")
    recovering = action in ("rollback", "release-rolled-back")
    machine = admission.require_identity()
    raw = read_review()
    require(admission.sha(raw) == review_sha256, "native-review-digest")
    review = admission.parse(raw)
    def validate():
        require(admission.require_identity() == machine and read_review() == raw,
                "native-review-drift")
        validate_review(review, source=source, digest=digest, machine=machine,
                        now=dt.datetime.now(dt.timezone.utc), recovering=recovering)
    validate()
    tx = NativeTransaction(repository, source, archive, digest,
                           review_sha256=review_sha256, machine=machine)
    tx.binding["writer_boundary_sha256"] = boundary_sha256
    tx.binding["original_boot_id"] = original_boot_id
    pins = dispatch.pinned_independent(repository, source)
    barrier = NativeBarrier(tx)
    expected = review["expected"]

    with writer_fence() as verify_writers:
        require(callable(verify_writers), "native-writer-verifier-required")
        with dispatch.exclusive_lease() as package_fd, dispatch.operations_lease() as ops_fd:
            package_identity = dispatch.lock_identity(package_fd, dispatch.LEASE)
            ops_identity = dispatch.lock_identity(ops_fd, dispatch.outer.LOCK)

            def verify_locked(*, pending, arming=False):
                require(dispatch.lock_identity(package_fd, dispatch.LEASE) == package_identity
                        and dispatch.lock_identity(ops_fd, dispatch.outer.LOCK) == ops_identity,
                        "native-lease-drift")
                verify_writers()
                validate()
                evidence = boundary.observe(review_sha256=review_sha256, machine=machine)
                require(evidence["policy_sha256"] == boundary_sha256
                        and evidence["boot_id"] == original_boot_id,
                        "native-writer-boundary-drift")
                if arming:
                    require(action == "install" and pending
                            and not engine.exists(tx.state)
                            and guard.pending_names(barrier.state) == {engine.stage(barrier.path).name},
                            "native-unbound-arming-stage")
                    require(engine.inspect_stage(barrier.path, (barrier.expected,), engine.MAX_RECORD)
                            is not None, "native-arming-stage-missing")
                elif pending:
                    barrier.bound()
                else:
                    guard.require_clear(barrier.state)
                actual = {
                    "independent": dispatch.collect_independent(pins, pending=pending),
                    "units": dispatch.collect_units(host.command),
                    "routes": dispatch.collect_routes(host.command),
                    "containers": admission.collect_containers(host.command),
                    "writers": dispatch.collect_writers(host.command),
                }
                require(actual == {k: expected[k] for k in actual},
                        "native-runtime-inventory-drift")
                verify_writers()
                validate()
                evidence = boundary.observe(review_sha256=review_sha256, machine=machine)
                require(evidence["policy_sha256"] == boundary_sha256
                        and evidence["boot_id"] == original_boot_id
                        and boundary.boot_id() == original_boot_id,
                        "native-writer-boundary-drift")

            names = guard.pending_names(barrier.state)
            pending = bool(names)
            arming = names == {engine.stage(barrier.path).name}
            # Resume only a prefix of this exact arming record, with no
            # transaction state and a still-valid review. Foreign pending
            # suffixes and ambiguous expired arming remain blocked.
            verify_locked(pending=pending, arming=arming)
            prior = prior_inventory(tx, barrier, review, recovering=recovering)
            verify_locked(pending=pending, arming=arming)
            if action == "install" and (not pending or arming):
                barrier.arm()
            barrier.bound()

            def checkpoint(phase, path):
                # Every durable write boundary checks the same live evidence.
                # Full target validation remains the engine's responsibility.
                verify_locked(pending=True)

            if action.startswith("release-"):
                # No daemon-reload: unchanged_units already proves identical
                # unit bytes/modes. Recheck effective loaded routes before
                # clearing the latch; no operation starts the runtime.
                verify_locked(pending=True)
                result = barrier.release(action[len("release-"):],
                                         before_clear=lambda: verify_locked(pending=True))
            else:
                result = barrier.execute(action, fault=checkpoint,
                                         before_change=lambda: verify_locked(pending=True))
                verify_locked(pending=True)
                tx.check_targets(prior, exact=tx.plan if action == "install" else prior)

            return {**result, "scope": "native-inactive-package-candidate",
                    "installation_authorized": False, "activation_authorized": False,
                    "deployment_authorized": False, "deployment_performed": False}
