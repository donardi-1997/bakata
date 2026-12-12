"""Fixed initial-activation and recovery candidate entrypoint.

No live CLI, SSM document, or systemd dispatch yet. A root-private reviewed
authorization binds one exact prepared descriptor, the backup receipt, and
the three containment policies. The independently implemented writer check
is mandatory; never replace it with a no-op or issue policy from inventory.
All operations, including reading authorization, share the operations lock.
"""
import contextlib
import datetime as dt
import json
import os
from pathlib import Path

import bakata_c1_initial_activation as initial
import bakata_c1_application_evidence as app
import bakata_c1_live_collector as live
import bakata_c1_host_containment as host
import bakata_c1_backup_evidence as backup
import bakata_c1_swap_journal as j
import bakata_prod_upstream as up
import bakata_prod_release_executor as outer
from bakata_c1_initial_executor import InitialExecutor
from bakata_c1_initial_backend import InitialBackend
from bakata_c1_boot_handoff import require_runtime_unit_ready
from bakata_c1_access_fence import AccessFence

AUTH = Path("/etc/bakata-commerce/initial-authorization.json")
SCHEMA = "bakata-c1-initial-authorization-v1"
OPERATIONS = ("activate", "recover", "recover-cold", "reopen-after-boot")
POLICIES = {"host":host.POLICY, "application":app.POLICY, "probe":live.POLICY}


def validate_authorization(value, transaction, now, *, activating):
    j.require(type(value) is dict and set(value) == {
        "schema","host","review","prepared","issued_at","expires_at","backup","policies"
    } and value["schema"] == SCHEMA and value["host"] == up.HOST
        and isinstance(value["review"],str) and bool(value["review"].strip()),
        "c1-initial-authorization-invalid")
    row = initial.validate(value["prepared"])
    j.require(row["transaction"] == transaction and row["phase"] == "prepared",
              "c1-initial-authorization-transaction-drift")
    b = value["backup"]
    j.require(type(b) is dict and set(b) == {"name","manifest_sha256","receipt_sha256"}
              and isinstance(b["name"],str) and outer._stamp(b["name"]) is not None
              and j.is_id(b["manifest_sha256"]) and j.is_id(b["receipt_sha256"]),
              "c1-initial-authorization-backup-invalid")
    pins = value["policies"]
    j.require(type(pins) is dict and set(pins) == set(POLICIES)
              and all(j.is_id(v) for v in pins.values()), "c1-initial-authorization-policy-invalid")
    try:
        issued = dt.datetime.fromisoformat(value["issued_at"])
        expires = dt.datetime.fromisoformat(value["expires_at"])
        duration = expires-issued
        valid = (issued.utcoffset() == dt.timedelta(0) and expires.utcoffset() == dt.timedelta(0)
                 and now.utcoffset() == dt.timedelta(0) and issued <= now
                 and dt.timedelta(0) < duration <= dt.timedelta(hours=24)
                 and (not activating or now < expires))
    except (TypeError, ValueError, OverflowError):
        valid = False
    j.require(valid, "c1-initial-authorization-time-invalid")
    return value


def require_binding(row, prepared):
    initial.validate(row)
    j.require(all(row[key] == value for key,value in prepared.items()
                  if key not in ("phase","candidate_id")), "c1-initial-authorization-descriptor-drift")


def run(*, operation, transaction, verify_writers):
    """Root-only fixed candidate dispatcher; no automatic authorization.

    Activation requires a fresh restored backup; recovery of an already
    durable transaction remains possible after the approval window expires.
    Recovery never restores database data or admits a new activation.
    """
    j.require(operation in OPERATIONS and j.is_id(transaction) and callable(verify_writers),
              "c1-initial-entry-invalid")
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "wrong-host")
    j.require(outer.LOCK.is_file() and not outer.LOCK.is_symlink(),"c1-initial-lock-unavailable")
    with outer.operations_lock():
        outer.require_package_clear()
        activating = operation == "activate"
        now = dt.datetime.now(dt.timezone.utc)
        raw = host.read_private(AUTH, private=True)
        authorization = validate_authorization(json.loads(raw,object_pairs_hook=j.unique),
                                                transaction,now,activating=activating)
        prepared = authorization["prepared"]
        ledger = initial.ActivationJournal()
        backend = InitialBackend()
        fence = AccessFence(ledger)

        def containment(row):
            require_binding(row,prepared)
            j.require(host.read_private(AUTH,private=True)==raw,"c1-initial-authorization-drift")
            for key,path in POLICIES.items():
                j.require(host.sha(host.read_private(path,private=True))==authorization["policies"][key],
                          "c1-initial-reviewed-policy-drift")
            j.require(outer.activation_state(outer.ACTIVATION)=="active",
                      "c1-initial-existing-runtime-required")
            host.verify_host()
            app.verify_release_set((row["release"],))
            live.probe_policy(live.parse(host.read_private(live.POLICY,private=True)),(row["release"],))
            verify_writers(row)

        def preflight(row):
            containment(row)
            if activating:
                # Expiry is checked again just before the durable journal begins.
                check_time = dt.datetime.now(dt.timezone.utc)
                validate_authorization(authorization,transaction,check_time,activating=True)
                b=authorization["backup"]
                backup.verify(b["name"],b["manifest_sha256"],b["receipt_sha256"],
                              now=check_time,fresh=True)
                require_runtime_unit_ready(fence)
            # Recovery is journal-bound and never restores the database.
            # A later backup rotation or expired activation window must not
            # convert an already-started rollback into a new activation.

        def verify_live(row,identity):
            require_binding(row,prepared)
            data=backend.inventory(row)
            expected=(row["original_id"] if identity==row["original_id"] else row["candidate_id"])
            j.require(j.is_id(expected) and identity==expected and data["slots"]["canonical"]==identity
                      and data["database_id"]==row["database_id"]
                      and data["pointer_release"]==row["release"]
                      and data["policy"]==(None if identity==row["original_id"] else initial.expected_policy(row)),
                      "c1-initial-live-identity-drift")
            return live.collect(transaction=transaction,identity=identity,database_id=row["database_id"],
                                release=row["release"],releases=(row["release"],))

        executor=InitialExecutor(ledger,backend,lock_factory=contextlib.nullcontext,
                    preflight=preflight,verify_containment=containment,
                    verify_live=verify_live,fence_factory=lambda ledger:fence)
        if activating:
            return executor.activate(prepared)
        if operation=="reopen-after-boot":
            return executor.reopen_after_boot(transaction)
        return executor.recover(transaction,cold=operation=="recover-cold",
                                 defer_reopen=operation=="recover-cold")
