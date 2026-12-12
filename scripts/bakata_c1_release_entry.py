"""Fixed-input C1 release selection and descriptor binding.

Candidate callable only. Not a live CLI or a stage-2 activator. The caller
must supply the reviewed migration-policy resolver, effective application
containment verifier and private smoke. Never infer approval from inventory.
"""
import contextlib
import datetime as dt
import os
from pathlib import Path

import bakata_c1_swap_journal as j
import bakata_prod_upstream as up
import bakata_prod_release_executor as outer
from bakata_c1_descriptor import require_boot_clear
from bakata_c1_native_backend import NativeBackend
from bakata_c1_fenced_release import fenced_install
from bakata_c1_host_containment import verify_host
from bakata_c1_boot_handoff import require_runtime_unit_ready
from bakata_c1_access_fence import AccessFence
import bakata_c1_application_evidence as application
import bakata_c1_live_collector as live


def select_release(sha):
    j.require(isinstance(sha,str) and outer.SHA_TEXT.fullmatch(sha), "invalid-sha")
    matches=sorted(up.RELEASES.glob(sha+"-*"))
    j.require(len(matches)==1, "release-selection-ambiguous")
    release=matches[0]
    j.require(up.RELEASE_NAME.fullmatch(release.name) and release.is_dir()
              and not release.is_symlink(), "release-selection-untrusted")
    outer.verify_release(release)
    j.require((release/"runtime-manifest.json").is_file()
              and not (release/"runtime-manifest.json").is_symlink(),
              "c1-composite-release-required")
    return release


def select_backup(now):
    candidates=sorted(outer.BACKUP_ROOT.glob("backup-*"),reverse=True)
    j.require(bool(candidates),"no-backup")
    # Never silently fall back to an older backup if the newest is invalid.
    outer.verify_backup(candidates[0],now)
    return candidates[0]


def describe(backend, release, transaction):
    """Read-only derivation of the exact descriptor from the live C1 topology."""
    j.require(j.is_id(transaction),"invalid-c1-transaction")
    previous=up.resolve_release(backend.current,up.RELEASES)
    j.require(release.parent==up.RELEASES and release!=previous,"c1-release-target-invalid")
    policy=up.read_commerce_policy()
    j.require(policy is not None,"c1-initial-activation-required")
    wp=backend.one("container",up.WP)
    db=backend.one("container",up.DB)
    net=backend.one("network",up.NETWORK)
    binding=wp["NetworkSettings"]["Networks"][up.NETWORK]
    address=(binding.get("IPAMConfig") or {}).get("IPv4Address")
    j.require(wp["Id"]==policy["wordpress_id"] and wp["State"]["Running"] is True
              and db["State"]["Running"] is True and binding.get("IPAddress")==address,
              "c1-release-live-profile-drift")
    prepared=j.validate(dict(schema=j.SCHEMA,transaction=transaction,phase="prepared",
                      old_release=previous.name,new_release=release.name,old_policy=policy,
                      candidate_id=None,base_ip=address,base_network_id=net["Id"],
                      database_id=db["Id"]))
    inventory=backend.inventory(prepared)
    j.require(inventory["slots"]=={"canonical":policy["wordpress_id"],"previous":None,"next":None}
              and inventory["policy"]==policy and inventory["pointer_release"]==previous.name,
              "c1-release-inventory-drift")
    backend.verify_original(prepared)
    # This is descriptor derivation, not candidate creation. Do not retain
    # the captured environment across preflight/authorization boundaries.
    backend.captured=None
    return prepared


def verify_live_record(backend, record):
    """Choose the exact canonical identity from the bound swap descriptor.

    Called only at explicitly running, fenced phases; the collector itself
    rechecks the full running profile and refuses a stopped runtime.
    """
    j.validate(record)
    data = backend.inventory(record)
    release = data["pointer_release"]
    j.require(release in (record["old_release"],record["new_release"]),
              "c1-live-release-selection-drift")
    identity = (record["old_policy"]["wordpress_id"] if release == record["old_release"]
                else record["candidate_id"])
    j.require(j.is_id(identity) and data["slots"]["canonical"] == identity
              and data["policy"] == dict(record["old_policy"], wordpress_id=identity)
              and data["database_id"] == record["database_id"],
              "c1-live-record-identity-drift")
    return live.collect(transaction=record["transaction"],identity=identity,
                        database_id=record["database_id"],release=release,
                        releases=(record["old_release"],record["new_release"]))


def execute_release(*, sha, correlation_id, migration_policy, verify_application,
                    smoke, lock_factory=outer.operations_lock, backend_factory=NativeBackend,
                    ledger_factory=j.Journal, host_verifier=verify_host,
                    fence_factory=AccessFence, now=None):
    """One fixed SHA and correlation ID, under the existing operations lock.

    All dependency injection is for isolated rehearsals; no CLI exposes it.
    Requires already activated C1, terminal evidence, independently reviewed
    host and application checks, a valid backup and release-specific migration
    policy. The application verifier must cover BOTH release versions and
    remain safe when called during a rollback or an in-progress pointer swap.
    """
    j.require(isinstance(sha,str) and outer.SHA_TEXT.fullmatch(sha),"invalid-sha")
    j.require(j.is_id(correlation_id),"invalid-correlation")
    j.require(callable(migration_policy) and callable(verify_application)
              and callable(smoke),"c1-release-verifiers-required")
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "wrong-host")
    now=now or dt.datetime.now(dt.timezone.utc)
    with lock_factory():
        outer.require_package_clear()
        ledger=ledger_factory()
        backend=backend_factory()
        j.require(up.read_commerce_policy() is not None,"c1-initial-activation-required")
        j.require(outer.activation_state(outer.ACTIVATION)=="active","runtime-activation-pending")
        require_boot_clear(ledger=ledger,outer_path=backend.outer_path,marker=outer.MARKER)
        fence=fence_factory(ledger)
        j.require(not fence.path.exists() and not fence.path.is_symlink(),"c1-access-fence-present")
        require_runtime_unit_ready(fence)
        host_verifier()
        release=select_release(sha)
        backup=select_backup(now)
        policy=migration_policy(release)
        j.require(policy in ("no-data-change","backward-compatible"),"migration-policy-unverified")
        prepared=describe(backend,release,correlation_id)

        def containment():
            host_verifier()
            require_runtime_unit_ready(fence)
            application.verify_release_set((prepared["old_release"], prepared["new_release"]))
            verify_application(prepared)

        containment()
        result=fenced_install(prepared=prepared,ledger=ledger,backend=backend,
                    backup=backup,marker=outer.MARKER,activation=outer.ACTIVATION,
                    migration_policy=policy,lock_factory=contextlib.nullcontext,
                    verify_containment=containment,smoke=smoke,now=now,
                    fence_factory=lambda ledger:fence,
                    verify_live=lambda record:verify_live_record(backend,record))
        j.require(result["state"]=="succeeded","c1-release-not-terminal")
        return {"schema":outer.CLI_SCHEMA,"sha":sha,"correlation_id":correlation_id,
                "state":"succeeded","release":str(release),
                "commercial_recovery_verified":False}
