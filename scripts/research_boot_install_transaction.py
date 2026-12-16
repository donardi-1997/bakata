#!/usr/bin/env python3
"""Clean-host boot installation transaction for Bakatá Intelligence.

Installs the reviewed boot release, the guarded units, the historical-stop
drop-in and the Docker dependency links. It never starts a service, never
restarts commercial containers and never installs the legacy pilot recovery
unit. Installation requires a separate root-only admission.

The admission's ``full_ci`` is an operator-supplied integer: this offline
transaction does not query GitHub to confirm it. The delivering agent must
state the exact Full CI run in the handoff.
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import research_boot_release_package as package

WORK = Path("/var/lib/bakata-research/boot-install")
RELEASE_ROOT = Path("/opt/bakata/research-boot/releases")
UNITS = Path("/etc/systemd/system")
ADMISSION_SCHEMA = "bakata-boot-install-admission-v1"
JOURNAL_SCHEMA = "bakata-boot-install-journal-v1"
ACCEPTED_SCHEMA = "bakata-boot-install-accepted-v1"
APPROVED = "BOOT_INSTALL_APPROVED"
PASS = "PRODUCTION_PERMANENT_GUARDS_INSTALL_PASS"
DROPIN = UNITS/"bakata-guarded-boot-stop.service.d"/"10-historical-stop.conf"
DROPIN_RAW = b"[Service]\nExecStartPost=/usr/bin/python3 -m intelligence.research_live_historical_stop\n"
LINKS = {
    UNITS/"docker.service.requires"/"bakata-guarded-boot-stop.service":
        UNITS/"bakata-guarded-boot-stop.service",
    UNITS/"docker.service.requires"/"bakata-live-egress-stop.service":
        UNITS/"bakata-live-egress-stop.service",
    UNITS/"multi-user.target.wants"/"bakata-guarded-boot-recovery.service":
        UNITS/"bakata-guarded-boot-recovery.service",
}
ADMISSION_FIELDS = {"schema", "state", "host", "commit", "package_sha256", "full_ci",
                    "approval_ref", "valid_until"}
REF = re.compile(r"[A-Za-z0-9._-]{1,100}")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX = 8*1024*1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return package.sha(raw)


def read_exact(path, mode, limit=MAX):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                and stat.S_IMODE(info.st_mode) == mode and 0 < info.st_size <= limit,
                "Untrusted file: " + str(path))
        raw = stream.read(limit+1)
    require(len(raw) <= limit, "Oversized file")
    return raw


def trusted_dir(path, private=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_gid == os.getegid() and not info.st_mode & 0o022
            and (not private or stat.S_IMODE(info.st_mode) == 0o700),
            "Untrusted directory: " + str(path))


def relative(root, path):
    return Path(root)/Path(path).relative_to("/")


def parents(root, path, *, create=False):
    path = Path(path)
    require(path.is_relative_to(root) and path != root, "Path outside root")
    trusted_dir(root)
    parent = root
    for part in path.relative_to(root).parts[:-1]:
        parent = parent/part
        if not os.path.lexists(parent):
            if not create:
                continue
            parent.mkdir(mode=0o700)
            package.syncdir(parent.parent)
        trusted_dir(parent)


def snapshot(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve() == path
            and info.st_size <= MAX, "Unexpected prior file: " + str(path))
    return {"hex": path.read_bytes().hex(), "mode": stat.S_IMODE(info.st_mode)}


def link_snapshot(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISLNK(info.st_mode) and info.st_uid == os.geteuid(),
            "Unexpected prior link: " + str(path))
    return os.readlink(path)


def admission(data, *, now, hostname, require_current=True):
    """Validate the admission; recovery may proceed after it expires."""
    require(isinstance(data, dict) and set(data) == ADMISSION_FIELDS, "Unexpected admission")
    require(data["schema"] == ADMISSION_SCHEMA and data["state"] == APPROVED,
            "Boot installation admission required")
    require(data["host"] == hostname, "Admission names another host")
    require(isinstance(data["commit"], str) and SHA.fullmatch(data["commit"])
            and isinstance(data["package_sha256"], str) and DIGEST.fullmatch(data["package_sha256"])
            and isinstance(data["approval_ref"], str) and REF.fullmatch(data["approval_ref"])
            and type(data["full_ci"]) is int and data["full_ci"] > 0
            and type(data["valid_until"]) is int
            and (data["valid_until"] <= now+86400 if require_current else data["valid_until"] > 0)
            and (now < data["valid_until"] if require_current else True),
            "Invalid boot installation admission")
    return data


def plan(raw, commit, digest):
    files = package.verify(raw, commit, digest)
    release = {path.removeprefix("release/"): data for path, data in files.items()
               if path.startswith("release/")}
    units = {path.removeprefix("units/"): data for path, data in files.items()
             if path.startswith("units/")}
    require(set(units) == set(package.NAMES) and release, "Boot package inventory mismatch")
    return {"release": release, "units": units}


class Transaction:
    """Root-relative filesystem transaction; host checks live in the caller."""

    def __init__(self, root, plan_value, admission_value, *, docker, commerce):
        self.root = Path(root)
        self.plan = plan_value
        self.admission = admission_value
        self.docker = docker
        self.commerce = commerce
        self.work = relative(self.root, WORK)
        self.release = relative(self.root, RELEASE_ROOT)/admission_value["commit"]
        self.units = relative(self.root, UNITS)
        self.dropin = relative(self.root, DROPIN)
        self.journal = self.work/"transaction.json"
        self.receipt = self.work/"accepted.json"
        self.rolled_back = self.work/"rolled-back.json"
        self.lock = self.work/"lock"

    @contextmanager
    def locked(self):
        self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        trusted_dir(self.work, private=True)
        descriptor = os.open(self.lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)

    def _links(self):
        return {str(relative(self.root, path)): str(relative(self.root, target))
                for path, target in LINKS.items()}

    def candidate(self):
        return {"units": {name: sha(raw) for name, raw in self.plan["units"].items()},
                "dropin": sha(DROPIN_RAW),
                "release": {name: sha(raw) for name, raw in self.plan["release"].items()}}

    def expected(self):
        return {"schema": JOURNAL_SCHEMA, "admission": self.admission,
                "release": str(self.release),
                "previous": {"units": {name: snapshot(self.units/name) for name in package.NAMES},
                             "dropin": snapshot(self.dropin),
                             "links": {path: link_snapshot(self.root/path)
                                       for path in self._links()}},
                "candidate": self.candidate()}

    def accepted(self):
        return {"schema": ACCEPTED_SCHEMA, "state": PASS,
                "commit": self.admission["commit"],
                "package_sha256": self.admission["package_sha256"],
                "release": str(RELEASE_ROOT/self.admission["commit"]),
                "units": {name: sha(raw) for name, raw in self.plan["units"].items()},
                "dropin": sha(DROPIN_RAW), "links": self._links(),
                "docker": self.docker, "commerce": self.commerce}

    def _write_release(self):
        if os.path.lexists(self.release):
            raise ValueError("Existing boot release")
        parents(self.root, self.release, create=True)
        self.release.mkdir(mode=0o700)
        package.syncdir(self.release.parent)
        for name, raw in sorted(self.plan["release"].items()):
            path = self.release/name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            package.atomic(path, raw, 0o400)
        for folder in sorted((p for p in self.release.rglob("*") if p.is_dir()),
                             key=lambda p: len(p.parts), reverse=True):
            folder.chmod(0o555)
            package.syncdir(folder)
        self.release.chmod(0o555)
        package.syncdir(self.release.parent)

    def install(self, *, validate=lambda: None, fault=lambda phase, name: None):
        with self.locked():
            for path in (self.journal, self.receipt, self.rolled_back):
                require(not os.path.lexists(path), "Existing transaction evidence")
            require(not os.path.lexists(self.release), "Existing boot release")
            expected = self.expected()
            package.atomic(self.journal, json.dumps(expected, sort_keys=True).encode(), 0o600)
            fault("journal", "")
            self._write_release()
            fault("release", "")
            for name, raw in sorted(self.plan["units"].items()):
                path = self.units/name
                parents(self.root, path, create=True)
                package.atomic(path, raw, 0o644)
                fault("unit", name)
            parents(self.root, self.dropin, create=True)
            package.atomic(self.dropin, DROPIN_RAW, 0o644)
            for path, target in self._links().items():
                link = self.root/path
                link.parent.mkdir(mode=0o755, exist_ok=True)
                if os.path.lexists(link):
                    require(os.readlink(link) == target, "Conflicting enablement link")
                else:
                    link.symlink_to(target)
                    package.syncdir(link.parent)
            fault("links", "")
            validate()
            package.atomic(self.receipt, json.dumps(self.accepted(), sort_keys=True).encode(), 0o600)
            return self.accepted()

    def rollback(self, *, validate=lambda: None, finalize=lambda: None,
                 fault=lambda phase, name: None):
        with self.locked():
            data = json.loads(read_exact(self.journal, 0o600))
            require(data.get("schema") == JOURNAL_SCHEMA
                    and data.get("admission") == self.admission
                    and data.get("release") == str(self.release)
                    and data.get("candidate") == self.candidate(), "Journal mismatch")
            if os.path.lexists(self.receipt):
                require(read_exact(self.receipt, 0o600) == json.dumps(
                    self.accepted(), sort_keys=True).encode(), "Receipt drift")
            for name in package.NAMES:
                current = snapshot(self.units/name)
                require(current in (data["previous"]["units"][name],
                                    {"hex": self.plan["units"][name].hex(), "mode": 0o644}),
                        "Rollback refused: unit drift")
            require(snapshot(self.dropin) in (data["previous"]["dropin"],
                    {"hex": DROPIN_RAW.hex(), "mode": 0o644}), "Rollback refused: drop-in drift")
            for path, target in self._links().items():
                require(link_snapshot(self.root/path) in (data["previous"]["links"][path], target),
                        "Rollback refused: link drift")
            validate()
            for path in self._links():
                if data["previous"]["links"][path] is None and os.path.lexists(self.root/path):
                    (self.root/path).unlink()
                    package.syncdir((self.root/path).parent)
            for name, prior in data["previous"]["units"].items():
                path = self.units/name
                if prior is None:
                    if os.path.lexists(path):
                        path.unlink()
                else:
                    package.atomic(path, bytes.fromhex(prior["hex"]), prior["mode"])
            if data["previous"]["dropin"] is None:
                if os.path.lexists(self.dropin):
                    self.dropin.unlink()
            else:
                package.atomic(self.dropin, bytes.fromhex(data["previous"]["dropin"]["hex"]),
                               data["previous"]["dropin"]["mode"])
            if self.units.is_dir():
                package.syncdir(self.units)
            # The receipt is written only after a successful daemon-reload:
            # a failed reload leaves the journal for an idempotent retry.
            finalize()
            if not os.path.lexists(self.rolled_back):
                package.atomic(self.rolled_back, json.dumps(
                    {"schema": "bakata-boot-install-rollback-v1",
                     "commit": data["admission"]["commit"], "state": "ROLLED_BACK"},
                    sort_keys=True).encode(), 0o600)
            return {"state": "ROLLED_BACK", "commit": data["admission"]["commit"]}


def post_install_validate(preflight, before, *, names=package.NAMES):
    """Raw unit observation; never the migration policy that requires absence.

    ``before`` is only the comparison target captured by B4 in this same
    execution. The post-install commerce observation is a fresh complete
    ``commerce()`` reading (container IDs/StartedAt, inspected network
    objects and exact mounts against the re-verified admitted release),
    never the B4 observation reused as a snapshot.
    """
    states = preflight.unit_states()
    for name in names:
        state = states.get(name) or {}
        require(state.get("load") == "loaded", "Boot unit not loaded: " + name)
        require(state.get("active") == "inactive", "Boot unit not inactive: " + name)
    require(preflight.daemon() == before["docker"]
            and preflight.commerce() == before["commerce"],
            "Commercial runtime changed during install")


def execute(action, package_path, commit, digest, admission_path, *, root, hostname,
            preflight, command=subprocess.run):
    """Real installation sequence; only host commands are injectable for tests."""
    now = int(time.time())
    admission_value = admission(json.loads(read_exact(admission_path, 0o600)),
                                now=now, hostname=hostname,
                                require_current=action == "install")
    require(admission_value["commit"] == commit
            and admission_value["package_sha256"] == digest,
            "Admission does not bind this package")
    raw = read_exact(package_path, 0o600)
    plan_value = plan(raw, commit, digest)
    if action == "install":
        before = preflight.inspect_production()
        require(before["mode"] == "first-install", "Clean host required for a new boot release")
        for name, state in preflight.boot_units().items():
            if name in package.NAMES:
                require(state.get("active") != "active", "Boot unit already active: " + name)
        docker, commerce = before["docker"], before["commerce"]
    else:
        # Recovery must not re-apply the migration policy that requires the
        # units to be absent; the journal is the authority.
        docker, commerce = preflight.daemon(), preflight.commerce()
    transaction = Transaction(root, plan_value, admission_value,
                              docker=docker, commerce=commerce)

    def validate():
        command(["/usr/bin/systemctl", "daemon-reload"], check=True, timeout=60)
        command(["/usr/bin/systemd-analyze", "verify", "--man=no", "--generators=no",
                 *("/etc/systemd/system/"+name for name in package.NAMES)],
                check=True, timeout=90)
        post_install_validate(preflight, before)

    if action == "install":
        return transaction.install(validate=validate)
    return transaction.rollback(finalize=lambda: command(
        ["/usr/bin/systemctl", "daemon-reload"], check=True, timeout=60))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "rollback"))
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--admission", required=True, type=Path)
    args = parser.parse_args(argv)
    require(os.geteuid() == os.getegid() == 0, "Exact root production host required")
    from intelligence import production_host
    import research_boot_production_preflight as preflight
    result = execute(args.action, args.package, args.commit, args.sha256, args.admission,
                     root=Path("/"), hostname=production_host.verify()["hostname"],
                     preflight=preflight)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
