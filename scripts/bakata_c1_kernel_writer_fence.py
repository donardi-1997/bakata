"""Kernel freezer admission for a pre-established maintenance boundary.

No freeze/thaw, service control, or policy issuance here. The trusted local
operator establishes the boundary independently. The kernel and the exact
reviewed platform processes remain trusted; this is not a root sandbox.
"""
import contextlib
import os
from pathlib import Path
import re
import stat

import bakata_c1_local_writer_boundary as boundary

admission = boundary.admission
host = boundary.host
require = boundary.require
ROOT = Path("/sys/fs/cgroup")
PROC = Path("/proc")
POLICY = Path("/etc/bakata-commerce/native-writer-fence.json")
SCHEMA = "bakata-c1-kernel-writer-fence-v1"
ACTIONS = ("install", "rollback", "release-installed", "release-rolled-back",
           "cold-rollback", "cold-release-rolled-back", "cold-restore-operations-lock")


def valid_group(value):
    return (isinstance(value, str) and value.startswith("/") and value != "/"
            and len(value) <= 1024
            and all(re.fullmatch(r"[-A-Za-z0-9_.:@]+", part) and part not in (".", "..")
                    for part in value[1:].split("/")))


def within(group, parent):
    return group == parent or group.startswith(parent + "/")


def mount_identity():
    # Require the host's full cgroup-v2 hierarchy, not a subtree or a
    # separate namespace view with missing processes.
    for namespace in ("pid", "mnt", "cgroup"):
        require((PROC / "self/ns" / namespace).stat().st_ino ==
                (PROC / "1/ns" / namespace).stat().st_ino,
                "writer-fence-namespace")
    rows = []
    for line in (PROC / "self/mountinfo").read_text().splitlines():
        left, sep, right = line.partition(" - ")
        parts, fs = left.split(), right.split()
        if sep and len(parts) >= 6 and parts[4] == str(ROOT):
            rows.append((parts, fs))
    require(len(rows) == 1 and rows[0][0][3] == "/" and rows[0][1][0] == "cgroup2",
            "writer-fence-full-cgroup2-required")
    info = ROOT.stat()
    return (rows[0][0][0], info.st_dev, info.st_ino)


def group_path(group):
    require(valid_group(group), "writer-fence-group-path")
    path = ROOT
    device = ROOT.stat().st_dev
    for component in group[1:].split("/"):
        path = path / component
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                and info.st_dev == device and not info.st_mode & 0o022,
                "writer-fence-group-custody")
    return path


def group_identity(group, *, frozen):
    path = group_path(group)
    info = path.stat()
    value = (path / "cgroup.freeze").read_text().strip()
    lines = (path / "cgroup.events").read_text().splitlines()
    events = {}
    for line in lines:
        fields = line.split()
        require(len(fields) == 2 and fields[0] not in events, "writer-fence-cgroup-events")
        events[fields[0]] = fields[1]
    want = "1" if frozen else "0"
    require(value == want and events.get("frozen") == want,
            "writer-fence-kernel-state:" + group)
    return (info.st_dev, info.st_ino)


def process_inventory():
    """All userspace processes, including nonprivileged potential writers."""
    paths = sorted((p for p in PROC.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
    require(0 < len(paths) <= boundary.MAX_PROCESSES, "writer-fence-process-limit")
    result = {}
    for path in paths:
        raw = (path / "stat").read_text()
        first = boundary.start_time(raw)
        fields = raw.rsplit(")", 1)[1].split()
        if int(fields[6]) & 0x00200000:  # PF_KTHREAD
            require(boundary.start_time((path / "stat").read_text()) == first,
                    "writer-fence-pid-drift")
            continue
        rows = (path / "cgroup").read_text().splitlines()
        require(len(rows) == 1 and rows[0].startswith("0::/"), "writer-fence-cgroup")
        group = rows[0][3:]
        require(group == "/" or valid_group(group), "writer-fence-cgroup")
        require(boundary.start_time((path / "stat").read_text()) == first,
                "writer-fence-pid-drift")
        result[path.name] = {"start": first, "group": group}
    require(sorted(p.name for p in PROC.iterdir() if p.name.isdigit()) ==
            sorted(p.name for p in paths), "writer-fence-process-drift")
    return result


def platform_identity(pid):
    path = PROC / pid
    first = boundary.start_time((path / "stat").read_text())
    exe = os.readlink(path / "exe")
    info = (path / "exe").stat()
    require(exe.startswith("/") and not exe.endswith(" (deleted)")
            and stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and not info.st_mode & 0o022, "writer-fence-platform-executable")
    require(boundary.start_time((path / "stat").read_text()) == first,
            "writer-fence-pid-drift")
    return {"start": first, "exe": exe, "device": info.st_dev, "inode": info.st_ino}


def classify(processes, *, own_pid, maintenance, frozen, platform):
    require(own_pid in processes and processes[own_pid]["group"] == maintenance,
            "writer-fence-maintenance-process")
    require(own_pid not in platform and "1" in platform, "writer-fence-platform-set")
    require(set(platform) <= set(processes), "writer-fence-platform-missing")
    for pid, row in processes.items():
        group = row["group"]
        if pid == own_pid:
            continue
        require(not within(group, maintenance), "writer-fence-foreign-maintenance-process")
        if pid in platform:
            require(row == {"start": platform[pid]["start"], "group": platform[pid]["group"]}
                    and not any(within(group, g) for g in frozen),
                    "writer-fence-platform-drift")
        else:
            require(any(within(group, g) for g in frozen),
                    "writer-fence-uncontained-process:" + pid)


def read_policy():
    raw = host.read_private(POLICY, private=True)
    info = admission.installed_file(POLICY)
    require(info is not None and info["mode"] in ("0400", "0600")
            and info["sha256"] == admission.sha(raw), "writer-fence-policy-custody")
    return raw


@contextlib.contextmanager
def held(*, source, archive_sha256, action, action_review_sha256, policy_sha256):
    """Verify an existing kernel boundary throughout a candidate operation.

    Policy pins every unfrozen platform PID, cgroup and executable identity.
    All other userspace processes must be within actually frozen subtrees.
    The recovery process must be the sole member of its dedicated subtree
    at verification boundaries; synchronous subprocesses must have exited.
    """
    require(action in ACTIONS and isinstance(source, str) and admission.COMMIT.fullmatch(source)
            and all(admission.valid_digest(v) for v in
                    (archive_sha256, action_review_sha256, policy_sha256)),
            "writer-fence-binding")
    machine, boot = admission.require_identity(), boundary.boot_id()
    raw = read_policy()
    require(admission.sha(raw) == policy_sha256, "writer-fence-policy-digest")
    row = admission.parse(raw)
    require(type(row) is dict and set(row) == {
        "schema", "machine_sha256", "boot_id", "source_commit", "archive_sha256",
        "action", "action_review_sha256", "review", "maintenance_group",
        "frozen_groups", "platform"
    } and row["schema"] == SCHEMA and row["machine_sha256"] == machine
        and row["boot_id"] == boot and row["source_commit"] == source
        and row["archive_sha256"] == archive_sha256 and row["action"] == action
        and row["action_review_sha256"] == action_review_sha256
        and isinstance(row["review"], str) and bool(row["review"].strip()),
        "writer-fence-policy-binding")
    maintenance, frozen, platform = row["maintenance_group"], row["frozen_groups"], row["platform"]
    require(valid_group(maintenance) and type(frozen) is list and 0 < len(frozen) <= 128
            and all(valid_group(g) and not within(g, maintenance) and not within(maintenance, g)
                    for g in frozen) and len(set(frozen)) == len(frozen)
            and all(not within(a, b) for a in frozen for b in frozen if a != b)
            and type(platform) is dict and 0 < len(platform) <= 64,
            "writer-fence-layout")
    for pid, item in platform.items():
        require(isinstance(pid, str) and re.fullmatch("[1-9][0-9]*", pid)
                and type(item) is dict and set(item) == {"start", "group", "exe", "device", "inode"},
                "writer-fence-platform-policy")
    mount = mount_identity()
    def groups():
        return {maintenance: group_identity(maintenance, frozen=False),
                **{g: group_identity(g, frozen=True) for g in frozen}}
    identities = groups()

    def verify():
        require(read_policy() == raw and admission.require_identity() == machine
                and boundary.boot_id() == boot and mount_identity() == mount,
                "writer-fence-context-drift")
        require(groups() == identities, "writer-fence-group-drift")
        # Reuse persistent ingress admission; freezing a remote agent is
        # not a substitute for withdrawing its ability to restart.
        boundary.collect_ingress(host.command)
        observed = process_inventory()
        classify(observed, own_pid=str(os.getpid()), maintenance=maintenance,
                 frozen=frozen, platform=platform)
        for pid, expected in platform.items():
            actual = platform_identity(pid)
            require(actual == {k: v for k, v in expected.items() if k != "group"},
                    "writer-fence-platform-identity-drift")
        require(process_inventory() == observed and groups() == identities
                and read_policy() == raw and boundary.boot_id() == boot,
                "writer-fence-observation-drift")

    verify()
    yield verify
