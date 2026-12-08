"""Filesystem-only census installation rehearsal; never targets a real host.

The public entry point owns every TemporaryDirectory. No systemctl, Docker,
AWS, provider calls, real credential material or production installation.
"""
import io
import json
import os
from pathlib import Path
import tempfile
import zipfile

from research_boot_release_package import atomic, snapshot, syncdir
from research_census_release_package import (verify, ROOT, SERVICE, TIMER,
                                             DROP, INITIAL)


class InjectedFailure(RuntimeError):
    pass


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _plan(files, commit):
    # Every source has already been compared against the exact Git tree.
    release = ROOT.lstrip("/") + commit + "/"
    result = {release + p.removeprefix("release/"): (raw, 0o400)
              for p, raw in sorted(files.items()) if p.startswith("release/")}
    # Install the recovery hook before its drop-in; the inactive policy is
    # intentionally unapproved. No enablement links are part of this plan.
    for source, target, mode in (
        ("boot/research_live_census_boot.py",
         "opt/bakata/research-census/boot/research_live_census_boot.py", 0o400),
        ("deployment/" + SERVICE, "etc/" + SERVICE, 0o644),
        ("deployment/" + TIMER, "etc/" + TIMER, 0o644),
        ("deployment/" + INITIAL, "etc/bakata/research/catalog-census-policy.json", 0o600),
        ("deployment/" + DROP, "etc/" + DROP, 0o644),
    ):
        # Packaged systemd paths start with systemd/; installed ones include system/.
        if target.startswith("etc/systemd/"):
            target = target.replace("etc/systemd/", "etc/systemd/system/", 1)
        result[target] = (files[source], mode)
    return result


def _candidate(plan):
    return {name: {"hex": raw.hex(), "mode": mode}
            for name, (raw, mode) in plan.items()}


def _journal(root, plan, commit, digest):
    return {"schema": "bakata-census-install-rehearsal-v1",
            "commit": commit, "package_sha256": digest,
            "candidate": _candidate(plan), "previous": {name: None for name in plan}}


def _check_targets(root, plan):
    for name in plan:
        path = root/name
        for parent in path.parents:
            if parent == root:
                break
            if os.path.lexists(parent):
                _require(parent.is_dir() and parent.resolve() == parent,
                         "Unexpected target ancestor")
        _require(snapshot(path) is None, "Existing census target: " + name)


def _install(root, plan, commit, digest, fail_after=None):
    journal = root/"transaction.json"
    _require(not os.path.lexists(journal), "Existing installation journal")
    _check_targets(root, plan)
    atomic(journal, json.dumps(_journal(root, plan, commit, digest),
                              sort_keys=True).encode(), 0o600)
    if fail_after == 0:
        raise InjectedFailure("after journal")
    for index, (name, (raw, mode)) in enumerate(plan.items(), 1):
        _require(snapshot(root/name) is None, "Target drift before write")
        atomic(root/name, raw, mode)
        if fail_after == index:
            raise InjectedFailure("after write " + str(index))


def _rollback(root, plan, commit, digest, fail_after=None):
    # Reconstruct the allowlist from the verified package, not paths supplied
    # by a damaged journal. Check EVERY target before making any deletion.
    journal = root/"transaction.json"
    expected = json.dumps(_journal(root, plan, commit, digest), sort_keys=True).encode()
    _require(snapshot(journal) == {"hex": expected.hex(), "mode": 0o600},
             "Journal differs from reviewed package")
    candidate = _candidate(plan)
    for name in plan:
        path = root/name
        for parent in path.parents:
            if parent == root:
                break
            if os.path.lexists(parent):
                _require(parent.is_dir() and parent.resolve() == parent,
                         "Rollback refused: ancestor drift")
        _require(snapshot(path) in (None, candidate[name]),
                 "Rollback refused: target drift")
    removed = 0
    for name in reversed(plan):
        path = root/name
        if snapshot(path) is not None:
            _require(snapshot(path) == candidate[name], "Rollback target changed")
            path.unlink()
            syncdir(path.parent)
            removed += 1
            if fail_after == removed:
                raise InjectedFailure("during rollback")
    _require(all(snapshot(root/name) is None for name in plan),
             "Rollback incomplete")
    # Preserve journal, existing state and empty directories as evidence.


def _scenario(plan, commit, digest, fail_after, *, recovery_interrupt=False):
    with tempfile.TemporaryDirectory(prefix="bk-census-install-rehearsal-") as temp:
        root = Path(temp).resolve()
        markers = {
            "var/lib/bakata-research/catalog-census/checkpoint.json": b"historical checkpoint fixture",
            "var/lib/bakata-research/catalog-census-archive/history.sqlite": b"historical ledger fixture",
            "etc/systemd/system/bakata-live-egress-stop.service": b"existing permanent guard",
            "etc/systemd/system/bakata-live-egress-stop.service.d/25-stock-pilot-069c6f9.conf": b"existing stock guard",
            "etc/systemd/system/docker.service": b"commercial runtime fixture",
        }
        for name, raw in markers.items():
            atomic(root/name, raw, 0o600)
        timer_link = root/"etc/systemd/system/timers.target.wants/bakata-catalog-census.timer"
        controller = root/"etc/bakata/research/catalog-census-controller.json"
        identity = root/"etc/bakata/research/catalog-controller-identity"
        if fail_after is None:
            # First admission must reject an existing target without touching
            # it or creating a journal. Test the real policy target.
            policy = root/"etc/bakata/research/catalog-census-policy.json"
            atomic(policy, b"existing policy fixture", 0o600)
            try:
                _install(root, plan, commit, digest)
            except ValueError:
                pass
            else:
                raise AssertionError("Existing policy was not rejected")
            _require(policy.read_bytes() == b"existing policy fixture"
                     and not (root/"transaction.json").exists(), "Conflict changed state")
            policy.unlink()
        try:
            _install(root, plan, commit, digest, fail_after)
        except InjectedFailure:
            _require(fail_after is not None, "Unexpected installation failure")
        else:
            _require(fail_after is None, "Missing injected failure")
            _require(all(snapshot(root/name) == item for name, item in _candidate(plan).items()),
                     "Installed bytes or modes differ")
            policy = json.loads((root/"etc/bakata/research/catalog-census-policy.json").read_text())
            _require(policy["approved"] is False and policy["approval_ref"] is None
                     and policy["valid_until"] is None, "Live authority in rehearsal")
            # Reject a changed late target BEFORE touching any earlier one.
            last = next(reversed(plan))
            raw, mode = plan[last]
            atomic(root/last, b"unexpected external drift", mode)
            before = {name: snapshot(root/name) for name in plan}
            try:
                _rollback(root, plan, commit, digest)
            except ValueError:
                pass
            else:
                raise AssertionError("Rollback accepted drift")
            _require(before == {name: snapshot(root/name) for name in plan},
                     "Drift rejection made partial writes")
            atomic(root/last, raw, mode)
            # A corrupted journal is likewise never accepted.
            journal = root/"transaction.json"
            original = journal.read_bytes()
            atomic(journal, b"{}", 0o600)
            try:
                _rollback(root, plan, commit, digest)
            except ValueError:
                pass
            else:
                raise AssertionError("Corrupt journal accepted")
            atomic(journal, original, 0o600)
            _require(all(snapshot(root/name) == item for name, item in _candidate(plan).items()),
                     "Journal rejection changed candidate")
        if recovery_interrupt:
            try:
                _rollback(root, plan, commit, digest, fail_after=1)
            except InjectedFailure:
                pass
            else:
                raise AssertionError("Missing rollback interruption")
        _rollback(root, plan, commit, digest)
        _rollback(root, plan, commit, digest)  # idempotent recovery
        _require(all((root/name).read_bytes() == raw for name, raw in markers.items()),
                 "Historical or commercial marker changed")
        _require(not any(os.path.lexists(p) for p in (timer_link, controller, identity)),
                 "Unexpected activation or identity material")
        _require((root/"transaction.json").is_file(), "Lost recovery evidence")


def rehearse(raw, commit, digest):
    """Verify a commit-bound package, then exercise only synthetic roots."""
    verify(raw, commit, digest)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()
                 if name != "manifest.json"}
    plan = _plan(files, commit)
    # Interruption after durable journal, midway through the release, and
    # after each subsequent hook/unit/policy/drop-in boundary.
    release_count = sum(name.startswith(ROOT.lstrip("/")) for name in plan)
    boundaries = sorted({0, 1, release_count//2, *range(release_count, len(plan)+1)})
    for boundary in boundaries:
        _scenario(plan, commit, digest, boundary)
    _scenario(plan, commit, digest, None, recovery_interrupt=True)
    return {"state": "CENSUS_INSTALL_RECOVERY_REHEARSAL_PASS",
            "commit": commit, "package_sha256": digest,
            "candidate_files": len(plan), "fault_boundaries": boundaries,
            "rollback_interrupt_recovered": True, "activation": False}
