#!/usr/bin/env python3
"""GA-10 rehearsal driver: recover(), install B from A, rollback to A.

Runs the REAL release executor (``bakata_prod_release_executor``) inside an
isolated ``--base`` tree, with no network, no AWS, no SSM and no Docker. The
runtime callback re-verifies every release file against its manifest and the
smoke test re-verifies that ``current`` resolves to the expected release, so
the proven scope is: atomic pointer switch, journal/marker/ledger transitions,
recovery of an interrupted transaction and rollback, while SSM is masked. It
does NOT prove commercial state (no WordPress/DB stack on the sandbox) and it
does NOT exercise the pull path (no signed approval, latch or broker).

Usage (root, POSIX): ga10_rehearsal.py --base DIR [--evidence FILE]
The base must not exist. The evidence is one JSON document (no secrets).
"""
import argparse
import contextlib
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bakata_prod_release_executor as executor  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
CID = "c" * 64
CID_ROLLBACK = "d" * 64


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def make_release(releases, sha, label):
    release = releases / ("%s-%s" % (sha, hashlib.sha256(label.encode()).hexdigest()))
    files = {"app/index.txt": ("release %s\n" % label).encode(),
             "app/version": (label + "\n").encode()}
    manifest = {"schema": executor.RELEASE_SCHEMA,
                "files": {name: _write(release / name, data)
                          for name, data in files.items()}}
    _write(release / "release-manifest.json",
           json.dumps(manifest, sort_keys=True).encode())
    return release


def make_backup(backups, now):
    folder = backups / ("backup-%s" % now.strftime("%Y%m%dT%H%M%SZ"))
    folder.mkdir(parents=True)
    database = gzip.compress(b"CREATE TABLE rehearsal (id int);\n")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        payload = b"<?php // rehearsal\n"
        info = tarfile.TarInfo("wordpress/wp-config.php")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    sums = []
    for name, data in (("database.sql.gz", database),
                       ("wordpress.tar.gz", buffer.getvalue())):
        sums.append("%s  %s" % (_write(folder / name, data), name))
    _write(folder / "SHA256SUMS", ("\n".join(sums) + "\n").encode("ascii"))
    return folder


def build_fixture(base, now):
    base = Path(base)
    if base.exists():
        raise SystemExit("refused: base exists")
    base.mkdir(parents=True, mode=0o700)
    release_a = make_release(base / "releases", SHA_A, "A")
    make_release(base / "releases", SHA_B, "B")
    make_backup(base / "backups", now)
    os.symlink(str(release_a), str(base / "current"))
    return release_a


def systemd_ssm_state():
    def ask(verb):
        run = subprocess.run(["systemctl", verb, "amazon-ssm-agent"],
                             capture_output=True, text=True, check=False)
        return run.stdout.strip() or run.stderr.strip()
    return {"is_active": ask("is-active"), "is_enabled": ask("is-enabled")}


def _current(base):
    return os.path.realpath(str(Path(base) / "current"))


def run(base, *, ssm_state=systemd_ssm_state, clock=None):
    clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
    base = Path(base)
    started = clock()
    release_a = build_fixture(base, started)
    release_b = next((base / "releases").glob(SHA_B + "-*"))
    applied = []
    evidence = {"schema": "bakata-ga10-rehearsal-v1", "started": started.isoformat(),
                "scope": "pointer-and-journal; no commercial state; no pull path",
                "executor_sha256": hashlib.sha256(
                    Path(executor.__file__).read_bytes()).hexdigest(),
                "steps": []}

    def step(name, **data):
        evidence["steps"].append(dict(data, step=name, at=clock().isoformat(),
                                      current=_current(base),
                                      ssm=ssm_state()))

    def runtime_apply(release):
        executor.verify_release(release)
        applied.append(str(release))

    def smoke():
        executor.verify_release(os.path.realpath(str(base / "current")))

    lock = lambda: executor.operations_lock(base / "ops.lock")  # noqa: E731
    journal = base / "journal.json"
    marker = base / "installation-in-progress"
    step("baseline", expected=str(release_a))

    clean = executor.recover(current=base / "current", journal=journal)
    step("recover-clean-journal", result=clean)
    assert clean == {"state": "nothing-to-recover"}, clean

    def install(sha, cid):
        row = executor.cli_install(
            sha=sha, correlation_id=cid, base=str(base), smoke=smoke,
            runtime_apply=runtime_apply, migration_policy="no-data-change",
            now=clock())
        return {key: row.get(key) for key in (
            "state", "verified", "verification_scope", "release", "reason")}

    installed_b = install(SHA_B, CID)
    step("install-B", result=installed_b)
    assert installed_b["state"] == "succeeded", installed_b
    assert _current(base) == os.path.realpath(str(release_b))

    # Interrupted transaction: a crash after the pointer moved to A and before
    # the journal closed. recover() must restore B and clear the marker.
    executor.write_journal(journal, {
        "schema": executor.RECEIPT_SCHEMA, "state": "verifying",
        "target": str(release_a), "previous": str(release_b),
        "runtime_required": True, "migration_policy": "no-data-change"})
    executor._point(base / "current", release_a)
    marker.touch(mode=0o600)
    blocked = executor.cli_install(
        sha=SHA_A, correlation_id=CID_ROLLBACK, base=str(base), smoke=smoke,
        runtime_apply=runtime_apply, migration_policy="no-data-change")
    step("interrupted-state-blocks-new-install", result={
        key: blocked.get(key) for key in ("state", "reason")})
    assert blocked["state"] == "blocked", blocked
    recovered = executor.recover(
        current=base / "current", journal=journal, smoke=smoke,
        runtime_apply=runtime_apply, lock_factory=lock, marker=marker)
    step("recover-interrupted", result=recovered, marker_exists=marker.exists())
    assert recovered["state"] == "rolled-back", recovered
    assert _current(base) == os.path.realpath(str(release_b))
    assert not marker.exists()

    rolled = install(SHA_A, CID_ROLLBACK)
    step("rollback-to-A", result=rolled)
    assert rolled["state"] == "succeeded", rolled
    assert _current(base) == os.path.realpath(str(release_a))

    final = executor.read_journal(journal)
    evidence.update(
        finished=clock().isoformat(),
        final_journal_state=final["state"],
        ledger_rows=[json.loads(line) for line in
                     (base / "ledger.jsonl").read_text().splitlines()],
        runtime_applied=applied,
        activation=executor.activation_state(base / "runtime-consumes-current"),
        marker_present=marker.exists())
    assert final["state"] == "succeeded" and not marker.exists()
    return evidence


@contextlib.contextmanager
def no_network():
    original = socket.socket

    def refuse(*args, **kwargs):
        raise OSError("network-disabled-in-rehearsal")
    socket.socket = refuse
    try:
        yield
    finally:
        socket.socket = original


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--evidence")
    args = parser.parse_args(argv)
    with no_network():
        evidence = run(args.base)
    text = json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    if args.evidence:
        with open(args.evidence, "x", encoding="utf-8") as stream:
            stream.write(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
