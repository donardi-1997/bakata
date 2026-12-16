#!/usr/bin/env python3
"""Candidate inactive census transaction. No activation or provider operations.

Run only from a reviewed, root-controlled checkout, with an independently
approved exact package and host admission receipt. CI exercises the same
filesystem engine in temporary roots; it does not authorize the host CLI.
"""
import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import zipfile

from research_boot_release_package import MAX, SHA, syncdir
from research_census_release_package import verify
from research_census_install_rehearsal import _plan

STATE = "var/lib/bakata-research/census-install-transaction"
# Stable transaction lock: it must NOT live inside STATE, because
# archive_rolled_back renames that whole directory into HISTORY. A lock
# inside the moved tree would free the original path for a second process
# between the rename and the archive receipt (CORTE-1).
LOCK = "var/lib/bakata-research/census-install-transaction.lock"
HISTORY = "var/lib/bakata-research/census-install-history"
ARCHIVE_OP_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PRIVATE = ("var/lib/bakata-research/catalog-census",
           "var/lib/bakata-research/catalog-census-archive")
UNITS = ("bakata-catalog-census.service", "bakata-catalog-census.timer")
STAGE = ".bakata-census-pending"
MAX_RECORD = 24 * MAX


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encoded(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def exists(path):
    return os.path.lexists(path)


def read_exact(path, mode, limit=MAX_RECORD):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        i = os.fstat(stream.fileno())
        require(stat.S_ISREG(i.st_mode) and i.st_uid == os.geteuid()
                and i.st_gid == os.getegid() and i.st_nlink == 1
                and stat.S_IMODE(i.st_mode) in (mode if isinstance(mode, tuple) else (mode,)) and i.st_size <= limit,
                "Untrusted file: " + str(path))
        raw = stream.read(limit + 1)
        require(len(raw) <= limit, "Oversized file")
        return raw


def trusted_dir(path, private=False):
    i = path.lstat()
    require(stat.S_ISDIR(i.st_mode) and i.st_uid == os.geteuid()
            and i.st_gid == os.getegid() and not i.st_mode & 0o022
            and (not private or stat.S_IMODE(i.st_mode) == 0o700),
            "Untrusted directory: " + str(path))


def parents(root, path, *, create=False):
    require(path.is_relative_to(root) and path != root, "Path outside root")
    trusted_dir(root)
    parent = root
    for part in path.relative_to(root).parts[:-1]:
        parent = parent / part
        if not exists(parent):
            if not create:
                continue
            parent.mkdir(mode=0o700)
            syncdir(parent.parent)
        trusted_dir(parent)
        # CORTE-4: the production research root itself is private-exact
        # (0700), even though other ancestors only require no group/other
        # write. Fixture roots (the common case here) never equal this path.
        if str(parent) == "/etc/bakata/research":
            trusted_dir(parent, private=True)


def stage_for(path):
    return path.with_name(path.name + STAGE)


def rename_new(source, target):
    # Linux atomic no-replace rename: no check/replace race or transient link.
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def publish_new(path, raw, mode, *, interrupted=None):
    staging = stage_for(path)
    require(not exists(path) and not exists(staging), "Existing transaction target")
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if interrupted:
        interrupted()
    rename_new(staging, path)
    syncdir(path.parent)


def package_plan(raw, commit, digest):
    require(SHA.fullmatch(commit) and re.fullmatch("[0-9a-f]{64}", digest),
            "Exact commit and digest required")
    verify(raw, commit, digest)  # compares against the exact reviewed Git tree
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        files = {name: z.read(name) for name in z.namelist() if name != "manifest.json"}
    return _plan(files, commit)


class Transaction:
    def __init__(self, root, plan, commit, digest, admission):
        self.root = Path(root)
        self.plan = plan
        self.state = self.root / STATE
        self.lockfile = self.root / LOCK
        self.journal = self.state / "transaction.json"
        self.receipt = self.state / "installed.json"
        self.recovered = self.state / "rolled-back.json"
        self.record = {"schema": "bakata-census-install-v1", "commit": commit,
                       "package_sha256": digest, "admission": admission,
                       "targets": {n: {"sha256": hashlib.sha256(b).hexdigest(), "mode": m}
                                   for n, (b, m) in plan.items()}}
        self.expected = encoded(self.record)
        self.accepted = encoded({**self.record, "state": "CENSUS_INACTIVE_INSTALL_PASS",
                                 "activation": False})
        self.rolled_back = encoded({**self.record, "state": "CENSUS_INSTALL_ROLLBACK_PASS",
                                    "activation": False})

    @contextmanager
    def locked(self):
        # The lock file lives beside (not inside) the state directory, so
        # it survives the archive rename at a stable path and keeps
        # excluding other processes across the rename/receipt window.
        parents(self.root, self.lockfile, create=True)
        fd = os.open(self.lockfile, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            i = os.fstat(fd)
            require(stat.S_ISREG(i.st_mode) and i.st_uid == os.geteuid()
                    and i.st_gid == os.getegid() and i.st_nlink == 1
                    and stat.S_IMODE(i.st_mode) == 0o600, "Invalid lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def _ensure_state_dir(self):
        # After an archive rename the state directory is gone; a fresh
        # install recreates it private before publishing the journal.
        parents(self.root, self.journal, create=True)
        trusted_dir(self.state, private=True)

    def private_roots(self, create=False):
        for name in PRIVATE:
            p = self.root / name
            parents(self.root, p, create=create)
            if not exists(p) and create:
                p.mkdir(mode=0o700)
                syncdir(p.parent)
            if exists(p):
                trusted_dir(p, private=True)
                require(not any(p.iterdir()), "Census state is not empty; refuse installation/rollback")

    def targets(self, rollback=False):
        for name, (raw, mode) in self.plan.items():
            path = self.root / name
            parents(self.root, path)
            pending = stage_for(path)
            if rollback:
                if exists(path):
                    require(read_exact(path, mode) == raw, "Candidate drift: " + name)
                if exists(pending):
                    # An interrupted write in the protected directory may be
                    # a prefix. Anything else requires operator reconciliation.
                    require(not exists(path) and raw.startswith(read_exact(pending, (0o600, mode))),
                            "Staging drift: " + name)
            else:
                require(not exists(path) and not exists(pending), "Existing target: " + name)

    def _install_locked(self, *, validate=lambda: None, fault=lambda phase, name: None):
        # Body of install(); caller must already hold locked(). Kept
        # byte-for-byte identical in semantics to the original install.
        for p in (self.journal, self.receipt, self.recovered):
            require(not exists(p) and not exists(stage_for(p)), "Existing transaction evidence")
        self.private_roots()
        self.targets()
        self._ensure_state_dir()
        publish_new(self.journal, self.expected, 0o600)
        fault("journal", "")
        self.private_roots(create=True)
        for name, (raw, mode) in self.plan.items():
            path = self.root / name
            parents(self.root, path, create=True)
            publish_new(path, raw, mode, interrupted=lambda: fault("staged", name))
            fault("published", name)
        validate()
        self.targets(rollback=True)
        require(all(exists(self.root / n) for n in self.plan), "Incomplete installation")
        publish_new(self.receipt, self.accepted, 0o600)
        return json.loads(self.accepted)

    def install(self, *, validate=lambda: None, fault=lambda phase, name: None):
        with self.locked():
            return self._install_locked(validate=validate, fault=fault)

    def _history_root(self, create=False):
        root = self.root / HISTORY
        parents(self.root, root / "probe", create=create)
        if not exists(root) and create:
            root.mkdir(mode=0o700)
            syncdir(root.parent)
        if exists(root):
            trusted_dir(root, private=True)
        return root

    def _history_target(self, op_id):
        require(isinstance(op_id, str) and ARCHIVE_OP_RE.match(op_id), "Archive op_id invalid")
        return self._history_root() / (self.record["commit"] + "-" + op_id)

    def _archived_hashes(self, directory):
        # Exact-byte reconciliation of an archived transaction directory:
        # journal and rolled-back receipt are mandatory, the accepted
        # receipt is mandatory when present; nothing else but the lock
        # may accompany them. Any drift/collision is a fail-closed STOP.
        trusted_dir(directory, private=True)
        entries = set(os.listdir(directory))
        require({"transaction.json", "rolled-back.json"} <= entries
                and entries <= {"transaction.json", "rolled-back.json", "installed.json", "lock"},
                "Archived transaction entries drift")
        raw = {"transaction.json": read_exact(directory / "transaction.json", 0o600),
               "rolled-back.json": read_exact(directory / "rolled-back.json", 0o600)}
        require(raw["transaction.json"] == self.expected, "Archived journal mismatch")
        require(raw["rolled-back.json"] == self.rolled_back, "Archived rollback receipt mismatch")
        if "installed.json" in entries:
            raw["installed.json"] = read_exact(directory / "installed.json", 0o600)
            require(raw["installed.json"] == self.accepted, "Archived install receipt mismatch")
        return {name: hashlib.sha256(data).hexdigest() for name, data in sorted(raw.items())}

    def archive_rolled_back(self, op_id, *, validate=lambda: None,
                            fault=lambda phase: None):
        """Archive a rolled-back transaction instead of overwriting evidence.

        Preconditions, all under the exclusive stable transaction lock
        (``LOCK``, outside the directory being moved): journal and
        rolled-back receipt match this exact package byte-for-byte, no
        staging files, no plan targets present, census roots empty, and
        the caller's validate() accredits the inactive pre-B host state
        (CLI: fresh host_inactive plus no boot-adoption receipt). The
        whole state directory is renamed without replacement, on the
        same filesystem, to
        ``census-install-history/<commit>-<op_id>`` (0700 root); both
        rename parents are fsynced before the migration receipt beside
        the history is published. Nothing is deleted or edited, so a
        later install can proceed without destroying rollback evidence.

        Resume (CORTE-1): a cut between the rename and the receipt leaves
        the history durable but no receipt and no journal at STATE.
        Re-running with the same op_id and this exact package validates
        the archived bytes/targets/roots again and publishes (or, when
        already present and exact, returns) the receipt idempotently;
        the rename itself was already accredited by validate() on the
        first attempt, so resume does not re-gate it. Any byte, target
        or root drift on resume is an explicit STOP, never a rewrite.
        """
        require(isinstance(op_id, str) and ARCHIVE_OP_RE.match(op_id), "Archive op_id invalid")
        with self.locked():
            history_root = self._history_root(create=True)
            target = history_root / (self.record["commit"] + "-" + op_id)
            receipt_path = history_root / (target.name + ".json")
            if not exists(self.journal):
                # Resume-after-rename: only this exact package's history
                # may complete its receipt; anything else is drift.
                require(exists(target),
                        "Archive resume requires archived history for this commit/op")
                hashes = self._archived_hashes(target)
                if exists(self.state):
                    require(set(os.listdir(self.state)) <= {"lock"},
                            "Transaction state drift on archive resume")
                require(not exists(stage_for(receipt_path)),
                        "Archive receipt staging present; reconcile first")
                self.targets()
                self.private_roots()
                if exists(receipt_path):
                    doc = json.loads(read_exact(receipt_path, 0o600).decode())
                    require(set(doc) == {"schema", "state", "commit",
                                         "package_sha256", "op_id",
                                         "archived_from", "history",
                                         "files_sha256", "archived_at",
                                         "activation"}
                            and doc.get("schema") == "bakata-census-install-archive-v1"
                            and doc.get("state") == "CENSUS_ROLLED_BACK_ARCHIVED"
                            and doc.get("commit") == self.record["commit"]
                            and doc.get("package_sha256") == self.record["package_sha256"]
                            and doc.get("op_id") == op_id
                            and doc.get("archived_from") == STATE
                            and doc.get("history") == HISTORY + "/" + target.name
                            and doc.get("files_sha256") == hashes
                            and doc.get("activation") is False
                            and type(doc.get("archived_at")) is int,
                            "Archive receipt drift on resume")
                    return doc
                receipt_doc = {"schema": "bakata-census-install-archive-v1",
                               "state": "CENSUS_ROLLED_BACK_ARCHIVED",
                               "commit": self.record["commit"],
                               "package_sha256": self.record["package_sha256"],
                               "op_id": op_id, "archived_from": STATE,
                               "history": HISTORY + "/" + target.name,
                               "files_sha256": hashes,
                               "archived_at": int(time.time()),
                               "activation": False}
                publish_new(receipt_path, encoded(receipt_doc), 0o600)
                fault("archive-receipt-published")
                return receipt_doc
            require(read_exact(self.journal, 0o600) == self.expected, "Journal mismatch")
            require(exists(self.recovered)
                    and read_exact(self.recovered, 0o600) == self.rolled_back,
                    "Rolled-back receipt required before archive")
            if exists(self.receipt):
                require(read_exact(self.receipt, 0o600) == self.accepted, "Receipt drift")
            for p in (self.journal, self.receipt, self.recovered):
                require(not exists(stage_for(p)), "Transaction staging present; reconcile first")
            require(set(os.listdir(self.state))
                    <= {"transaction.json", "installed.json", "rolled-back.json", "lock"},
                    "Transaction state entries drift")
            self.targets()
            self.private_roots()
            validate()
            hashes = {"transaction.json": hashlib.sha256(self.expected).hexdigest(),
                      "rolled-back.json": hashlib.sha256(self.rolled_back).hexdigest()}
            if exists(self.receipt):
                hashes["installed.json"] = hashlib.sha256(self.accepted).hexdigest()
            require(not exists(target) and not exists(stage_for(target))
                    and not exists(receipt_path),
                    "Archive collision; refusing to overwrite history")
            rename_new(self.state, target)
            syncdir(history_root)
            syncdir(self.state.parent)
            fault("archived-renamed")
            receipt_doc = {"schema": "bakata-census-install-archive-v1",
                           "state": "CENSUS_ROLLED_BACK_ARCHIVED",
                           "commit": self.record["commit"],
                           "package_sha256": self.record["package_sha256"],
                           "op_id": op_id, "archived_from": STATE,
                           "history": HISTORY + "/" + target.name,
                           "files_sha256": hashes, "archived_at": int(time.time()),
                           "activation": False}
            publish_new(receipt_path, encoded(receipt_doc), 0o600)
            fault("archive-receipt-published")
            return receipt_doc

    def install_after_archive(self, op_id, *, pre_validate=lambda: None,
                              validate=lambda: None,
                              fault=lambda phase, name: None):
        """Bounded resume: reinstall this exact package after archive.

        Only the accredited pre-B path: the archived history must
        reconcile byte-for-byte, the current transaction state must be
        fresh, census roots empty (no intents), and pre_validate() must
        accredit inactivity/no-boot-adoption BEFORE any write (CLI).
        ``validate`` keeps install()'s post-publish meaning. After B
        adoption or with any intent/state present this refuses and the
        ordinary rollback/install semantics remain the governing path.
        """
        require(isinstance(op_id, str) and ARCHIVE_OP_RE.match(op_id), "Archive op_id invalid")
        with self.locked():
            target = self._history_target(op_id)
            require(exists(target), "Archived history required before resume")
            self._archived_hashes(target)
            for p in (self.journal, self.receipt, self.recovered):
                require(not exists(p) and not exists(stage_for(p)), "Existing transaction evidence")
            self.private_roots()
            pre_validate()
            return self._install_locked(validate=validate, fault=fault)

    def rollback(self, *, validate=lambda: None, fault=lambda phase, name: None):
        with self.locked():
            require(read_exact(self.journal, 0o600) == self.expected, "Journal mismatch")
            self.private_roots()
            # Validate all targets and evidence before any removal.
            for path, raw in ((self.receipt, self.accepted), (self.recovered, self.rolled_back)):
                if exists(path):
                    require(read_exact(path, 0o600) == raw, "Receipt drift")
                if exists(stage_for(path)):
                    require(not exists(path) and raw.startswith(read_exact(stage_for(path), 0o600)),
                            "Receipt staging drift")
            self.targets(rollback=True)
            validate()
            for name, (raw, mode) in reversed(self.plan.items()):
                path = self.root / name
                parents(self.root, path)
                for p in (path, stage_for(path)):
                    if exists(p):
                        data = read_exact(p, mode if p == path else (0o600, mode))
                        require(data == raw if p == path else raw.startswith(data), "Rollback drift")
                        p.unlink()
                        syncdir(p.parent)
                        fault("removed", name)
            self.targets()
            for p in (stage_for(self.receipt), stage_for(self.recovered)):
                if exists(p):
                    p.unlink()
                    syncdir(p.parent)
            if not exists(self.recovered):
                publish_new(self.recovered, self.rolled_back, 0o600)
            return json.loads(self.rolled_back)


def host_inactive(*, fresh=False):
    for unit in UNITS:
        result = subprocess.run(["/usr/bin/systemctl", "show", unit,
                                 "--property=ActiveState,UnitFileState,LoadState"],
                                capture_output=True, text=True, timeout=10, check=True)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines())
        require(values.get("ActiveState") == "inactive"
                and values.get("UnitFileState") in (("", "disabled", "static") if unit.endswith(".service") else ("", "disabled"))
                and values.get("LoadState") in (("not-found",) if fresh else ("loaded", "not-found")),
                "Unexpected unit state: " + unit)
        # Check every system and runtime enablement/override path, including
        # dangling links; not just the normal timers.target.wants location.
        for directory in (Path("/etc/systemd/system"), Path("/run/systemd/system"),
                          Path("/usr/local/lib/systemd/system"), Path("/usr/lib/systemd/system"),
                          Path("/run/systemd/generator"), Path("/run/systemd/generator.early"),
                          Path("/run/systemd/generator.late")):
            if directory.is_dir():
                require(not exists(directory / (unit + ".d")), "Unit override exists")
                if fresh or directory != Path("/etc/systemd/system"):
                    require(not exists(directory / unit), "Unexpected unit file exists")
                for entry in directory.iterdir():
                    if entry.name.endswith((".wants", ".requires", ".upholds")):
                        require(not exists(entry / unit), "Activation link exists")
    for path in ("/etc/bakata/research/catalog-census-controller.json",
                 "/etc/bakata/research/catalog-controller-identity"):
        require(not exists(Path(path)), "Controller already provisioned")


def pre_b_accredited():
    """Pre-B gate for archive/resume: fresh inactivity, no boot adoption.

    host_inactive(fresh=True) already requires the census units absent,
    no links/overrides and no controller identity/config; the boot
    adoption receipt additionally proves B has not been entered. Census
    roots empty (no intents) is enforced by Transaction.private_roots().
    """
    host_inactive(fresh=True)
    require(not exists(Path("/var/lib/bakata-research/boot-install/accepted.json")),
            "Boot adoption present; bounded pre-B archive/resume denied")


def verify_units():
    host_inactive()
    subprocess.run(["/usr/bin/systemd-analyze", "verify", "--man=no", "--generators=no",
                    *("/etc/systemd/system/" + n for n in UNITS),
                    "/etc/systemd/system/bakata-live-egress-stop.service"],
                   check=True, timeout=45)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "rollback", "archive-rolled-back",
                                           "install-after-archive"))
    parser.add_argument("--operation",
                        help="Archive/resume operation id (archive-rolled-back, install-after-archive)")
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--admission", type=Path, required=True)
    args = parser.parse_args()
    if args.action in ("archive-rolled-back", "install-after-archive") \
            and not (args.operation and ARCHIVE_OP_RE.match(args.operation)):
        parser.error("--operation with a valid id is required for archive/resume")
    require(os.geteuid() == os.getegid() == 0,
            "Exact root production host required")
    # The operator must supply a separate root-only admission document from
    # the reviewed preflight/approval channel. It is not a live-reader policy.
    for path in (args.package, args.admission):
        require(path.is_absolute(), "Absolute input required")
        parents(Path("/"), path)
    admission = json.loads(read_exact(args.admission, 0o600, 8192))
    require(set(admission) == {"schema", "state", "host", "commit", "package_sha256",
                              "full_ci", "approval_ref", "valid_until"}
            and admission["schema"] == "bakata-census-install-admission-v1"
            and admission["state"] == "INACTIVE_INSTALL_APPROVED"
            and admission["host"] == os.uname().nodename and admission["commit"] == args.commit
            and admission["package_sha256"] == args.sha256
            and type(admission["full_ci"]) is int and admission["full_ci"] > 0
            and isinstance(admission["approval_ref"], str)
            and re.fullmatch("[A-Za-z0-9._-]{1,100}", admission["approval_ref"])
            and type(admission["valid_until"]) is int,
            "Invalid installation admission")
    if args.action in ("install", "install-after-archive"):
        require(time.time() < admission["valid_until"] <= time.time() + 86400,
                "Installation approval expired or exceeds one day")
    raw = read_exact(args.package, 0o600, MAX)
    # The installer and Git objects must be supplied via the reviewed,
    # root-controlled release channel; do not trust ambient Git overrides.
    parents(Path("/"), Path.cwd() / "checkout-placeholder")
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    require(subprocess.check_output(["/usr/bin/git", "rev-parse", "--show-toplevel"],
                                    text=True, timeout=5).strip() == str(Path.cwd()),
            "Run at reviewed checkout root")
    plan = package_plan(raw, args.commit, args.sha256)
    transaction = Transaction(Path("/"), plan, args.commit, args.sha256, admission)
    host_inactive(fresh=args.action in ("install", "install-after-archive", "archive-rolled-back"))
    if args.action == "install":
        result = transaction.install(validate=verify_units)
    elif args.action == "archive-rolled-back":
        # Recovery/migration may proceed after the original admission
        # expires (as rollback); the journal/bytes and pre-B gate govern.
        result = transaction.archive_rolled_back(args.operation, validate=pre_b_accredited)
    elif args.action == "install-after-archive":
        result = transaction.install_after_archive(args.operation,
                                                   pre_validate=pre_b_accredited,
                                                   validate=verify_units)
    else:
        # Recovery may proceed after the original admission expires; it
        # cannot proceed after adoption/activation or with changed evidence.
        result = transaction.rollback(validate=host_inactive)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
