#!/usr/bin/env python3
"""BCO-11a: direct contract transaction rehearsal, no live executor.

No CLI, credentials, remote adapter, shell, or caller-provided destination path.
The only write target is an internally created disposable directory.
"""
import copy
import hashlib
import os
from pathlib import Path
import tempfile

from bakata_ops_direct_release import validate, digest, target_digest, GATES
from bpr_release_gate import artifact_set_sha256
from bpr_durable_lease import DurableLeaseStore, LeaseReconciliationRequired
from bpr_promotion import (
    PromotionError, _execute_validated_transaction, _safe_packet_file,
    verify_packet_files, PREFLIGHT_CHECKS, APPLICATION_SMOKE_CHECKS,
)

MAX_FIXTURE_BYTES = 1024 * 1024
FAULTS = frozenset(("none", "locked", "backup", "smoke", "rollback", "partial"))


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _read_fixture(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_FIXTURE_BYTES + 1)
    if len(raw) > MAX_FIXTURE_BYTES:
        raise PromotionError("fixture-size-limit")
    return raw


def _check_binding(manifest, ci, receipt, preparation):
    outer = receipt.get("github_artifact_sha256")
    if (not isinstance(outer, str) or len(outer) != 64
            or any(c not in "0123456789abcdef" for c in outer)):
        raise PromotionError("invalid-preparation-artifact-digest")
    expected = {
        "schema": "bakata-bco-preparation-binding-v1",
        "source_commit": manifest["source"]["commit"], "target": manifest["target"],
        "target_ref_sha256": target_digest(manifest["target"]),
        "ci_run_id": ci["run_id"], "ci_run_attempt": ci["run_attempt"],
        "publisher_run_id": receipt["builder_run_id"],
        "publisher_run_attempt": receipt["builder_run_attempt"],
        "github_artifact_id": receipt["github_artifact_id"],
        "github_artifact_sha256": "sha256:" + outer,
        "receipt_sha256": digest(receipt), "deployment_authorized": False,
    }
    if preparation != dict(expected, binding_sha256=digest(expected)):
        raise PromotionError("preparation-binding-mismatch")


class _DisposableTarget:
    """Synthetic commerce checks; real file bytes, fsync, lock and atomic switch."""
    def __init__(self, root, manifest, prior, fault):
        self.root = root
        self.target_ref_sha256 = target_digest(manifest["target"])
        self.prior = _sha(prior)
        self.candidate = manifest["artifacts"][0]["sha256"]
        if self.prior == self.candidate:
            raise PromotionError("fixture-already-current")
        self.fault = fault
        self.current = root / "current"
        self.backup = root / "backup"
        self.lock = root / "lock"
        self.events = []
        self._write(self.current, prior)

    @staticmethod
    def _write(path, raw):
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        path.chmod(0o400)

    def _switch(self, raw):
        path = self.root / "next"
        self._write(path, raw)
        os.replace(path, self.current)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def acquire_lock(self, release_ref):
        import fcntl
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        self.events.append("lock")
        return fd

    def release_lock(self, fd):
        os.close(fd)
        self.events.append("unlock")

    def preflight(self, manifest):
        self.events.append("preflight")
        current = _sha(_read_fixture(self.current))
        if current != manifest["rollback"]["artifact_sha256"]:
            raise PromotionError("fixture-prior-drift")
        return {"status":"pass", "target_ref_sha256":self.target_ref_sha256,
                "observed_fingerprint_sha256":current,
                "checks":dict.fromkeys(PREFLIGHT_CHECKS,"pass")}

    def create_backup(self, manifest):
        self.events.append("backup")
        raw = _read_fixture(self.current)
        self._write(self.backup, raw)
        restored = self.root / "restore-probe"
        self._write(restored, _read_fixture(self.backup))
        same = _sha(_read_fixture(restored)) == self.prior
        return {"snapshot_ref":"fixture:backup", "sha256":_sha(raw),
                "target_ref_sha256":self.target_ref_sha256,
                "restore_status":"pass" if same and self.fault!="backup" else "blocked",
                "pre_backup_fingerprint_sha256":_sha(raw)}

    def deploy(self, files, expected_artifacts):
        self.events.append("deploy")
        raw = _read_fixture(files[0]["path"])
        if _sha(raw) != self.candidate or _sha(_read_fixture(self.current)) != self.prior:
            raise PromotionError("fixture-deploy-drift")
        self._switch(raw)
        if self.fault == "partial":
            raise RuntimeError("injected-after-switch")

    def read_only_smoke(self, manifest):
        self.events.append("smoke")
        if self.fault in ("smoke","rollback"):
            raise RuntimeError("injected-smoke-fault")
        actual = _sha(_read_fixture(self.current))
        artifact = dict(manifest["artifacts"][0], sha256=actual, digest="sha256:"+actual)
        fingerprint = artifact_set_sha256([artifact])
        return {"result":"pass","mutating":False,"target_ref_sha256":self.target_ref_sha256,
                "artifact_set_sha256":fingerprint,"observed_fingerprint_sha256":fingerprint,
                "checks":dict.fromkeys(APPLICATION_SMOKE_CHECKS,"pass")}

    def rollback(self, backup, rollback_manifest, files):
        self.events.append("rollback")
        if self.fault == "rollback":
            raise RuntimeError("injected-rollback-fault")
        raw = _read_fixture(files[0]["path"])
        if (_sha(raw) != self.prior or _sha(_read_fixture(self.backup)) != backup["sha256"]
                or raw != _read_fixture(self.backup)
                or _sha(_read_fixture(self.current)) not in (self.prior,self.candidate)):
            raise PromotionError("fixture-rollback-drift")
        self._switch(raw)
        observed = _sha(_read_fixture(self.current))
        return {"result":"pass","target_ref_sha256":self.target_ref_sha256,
                "artifact_sha256":observed,"observed_fingerprint_sha256":observed,
                "checks":dict.fromkeys(APPLICATION_SMOKE_CHECKS,"pass")}


def rehearse(manifest, packet_root, *, ci, receipt, preparation, now=None, fault="none"):
    """Exercise direct workflow only against private throwaway files.

    Synthetic evidence cannot authorize real deployment. QA's live pause remains.
    Returns observed journal state before the disposable directory is deleted.
    """
    if os.name != "posix" or fault not in FAULTS:
        raise PromotionError("invalid-rehearsal-configuration")
    manifest, ci, receipt, preparation = copy.deepcopy((manifest,ci,receipt,preparation))
    gate = validate(manifest, ci=ci, receipt=receipt, now=now)
    if any(manifest["gates"][k] != "pass" for k in GATES):
        raise PromotionError("direct-release-gates-blocked")
    _check_binding(manifest, ci, receipt, preparation)
    packet_root = Path(packet_root)
    verify_packet_files(manifest, packet_root)
    prior_path = _safe_packet_file(packet_root.resolve(strict=True),
                                 "artifacts/"+manifest["rollback"]["artifact_name"])
    prior = _read_fixture(prior_path)
    if _sha(prior) != manifest["rollback"]["artifact_sha256"]:
        raise PromotionError("fixture-prior-drift")
    candidate_path = _safe_packet_file(packet_root.resolve(strict=True),"artifacts/store.zip")
    if _sha(_read_fixture(candidate_path)) != manifest["artifacts"][0]["sha256"]:
        raise PromotionError("fixture-candidate-drift")
    with tempfile.TemporaryDirectory(prefix="bco-direct-rehearsal-") as tmp:
        root = Path(tmp).resolve()
        stage, journal, target = (root/name for name in ("stage","journal","target"))
        for path in (stage,journal,target):
            path.mkdir(mode=0o700)
        adapter = _DisposableTarget(target,manifest,prior,fault)
        lease = DurableLeaseStore(journal,adapter.target_ref_sha256,required_uid=os.geteuid())
        kwargs = dict(private_staging_root=stage,lease_store=lease,run_ref="fixture:direct:attempt-1")
        held = None
        if fault == "locked":
            held = adapter.acquire_lock("fixture:competing")
            if held is None:
                raise PromotionError("fixture-lock-setup-failed")
            adapter.events.clear()
        error = None
        try:
            outcome = _execute_validated_transaction(manifest,packet_root,adapter,**kwargs)
            status = outcome["decision"]
        except PromotionError as exc:
            error = str(exc)
            status = "blocked-or-failed"
        finally:
            if held is not None:
                os.close(held)
        state = lease.inspect()
        retry_blocked = False
        if state and state["status"] == "active":
            # Probe the journal itself using a new attempt. Prior-state drift
            # must not be mistaken for proof that the durable lease blocks.
            try:
                unexpected = lease.acquire(
                    release_ref=manifest["release_ref"],run_ref="fixture:direct:attempt-2",
                    previous_fingerprint=state["previous_fingerprint"],
                    candidate_fingerprint=state["candidate_fingerprint"],
                )
            except LeaseReconciliationRequired:
                retry_blocked = True
            else:
                unexpected.close()
                raise PromotionError("fixture-active-lease-accepted-retry")
        return {"schema":"bakata-bco-direct-rehearsal-v1", "mode":"disposable-fixture",
                "target":manifest["target"],"target_ref_sha256":gate["target_ref_sha256"],
                "manifest_sha256":gate["manifest_sha256"],"preparation_sha256":preparation["binding_sha256"],
                "status":status,"error":error,"events":adapter.events,
                "observed_sha256":_sha(_read_fixture(adapter.current)),
                "lease_status":state["status"] if state else None,
                "retained_staging":bool(list(stage.iterdir())), "retry_blocked":retry_blocked,
                "synthetic_smoke":True,"deployment_authorized":False,"deployment_performed":False}
