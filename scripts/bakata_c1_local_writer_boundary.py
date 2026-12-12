"""Read-only local-console maintenance boundary evidence.

No masks, service stops, login changes or IAM calls. This is a conservative
precondition for separately authorized local maintenance, not a sandbox
against root. A running process is not trusted just because it is reviewed.
"""
import os
from pathlib import Path
import re
import stat

import bakata_c1_dispatch_admission as dispatch
import bakata_c1_host_install_admission as admission
import bakata_c1_host_containment as host

POLICY = Path("/etc/bakata-commerce/native-writer-boundary.json")
SCHEMA = "bakata-c1-local-writer-boundary-v2"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
INGRESS = (
    "amazon-ssm-agent.service", "snap.amazon-ssm-agent.amazon-ssm-agent.service",
    "ssh.service", "ssh.socket", "sshd.service", "sshd.socket",
)
PROPS = ("LoadState", "ActiveState", "SubState", "UnitFileState", "Job")
PROC = Path("/proc")
MAX_PROCESSES = 4096
require = admission.require


def valid_boot_id(value):
    return isinstance(value, str) and re.fullmatch(
        "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value) is not None


def boot_id():
    value = BOOT_ID.read_text(encoding="ascii").strip()
    require(valid_boot_id(value), "writer-boundary-invalid-boot-id")
    return value


def ingress_row(row):
    # An absent variant is allowed only when systemd reports it absent
    # and there is no job. A loaded, enabled or merely stopped variant
    # is not enough: it could be activated again during recovery.
    require(row["ActiveState"] == "inactive" and row["SubState"] == "dead"
            and row["Job"] in ("", "0")
            and ((row["LoadState"] == "masked" and row["UnitFileState"] == "masked")
                 or (row["LoadState"] == "not-found" and row["UnitFileState"] == "")),
            "writer-boundary-ingress-not-blocked")
    return row


def collect_ingress(command):
    return {name: ingress_row(dispatch.show(command, name, PROPS)) for name in INGRESS}


def start_time(raw):
    # /proc/PID/stat comm may contain spaces or ')' characters.
    tail = raw.rsplit(")", 1)
    require(len(tail) == 2, "writer-boundary-proc-stat")
    fields = tail[1].split()
    require(len(fields) >= 20 and fields[19].isdigit(), "writer-boundary-proc-stat")
    return fields[19]


def process_row(path):
    first = start_time((path / "stat").read_text())
    fields = {}
    for line in (path / "status").read_text().splitlines():
        name, _, value = line.partition(":")
        if name in ("Uid", "CapEff", "CapPrm", "CapAmb"):
            require(name not in fields, "writer-boundary-proc-status")
            fields[name] = value.split()
    require(set(fields) == {"Uid", "CapEff", "CapPrm", "CapAmb"}
            and len(fields["Uid"]) == 4 and all(v.isdigit() for v in fields["Uid"])
            and all(len(fields[k]) == 1 and re.fullmatch("[0-9a-fA-F]{1,16}", fields[k][0])
                    for k in ("CapEff", "CapPrm", "CapAmb")),
            "writer-boundary-proc-status")
    caps = {k: fields[k][0].lower() for k in ("CapEff", "CapPrm", "CapAmb")}
    privileged = "0" in fields["Uid"] or any(int(v, 16) for v in caps.values())
    if not privileged:
        require(start_time((path / "stat").read_text()) == first, "writer-boundary-pid-drift")
        return None
    # Only kernel threads are exempt from executable custody. A userspace
    # process with a missing/deleted executable is not silently omitted.
    try:
        executable = os.readlink(path / "exe")
    except FileNotFoundError:
        stat_fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
        require(len(stat_fields) >= 20 and int(stat_fields[6]) & 0x00200000,
                "writer-boundary-executable-missing")  # PF_KTHREAD
        require(start_time((path / "stat").read_text()) == first,
                "writer-boundary-pid-drift")
        return None
    require(executable.startswith("/") and not executable.endswith(" (deleted)"),
            "writer-boundary-executable-path")
    info = (path / "exe").stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and not info.st_mode & 0o022, "writer-boundary-executable-custody")
    cgroup = (path / "cgroup").read_text().splitlines()
    require(len(cgroup) == 1 and cgroup[0].startswith("0::/"),
            "writer-boundary-cgroup-v2-required")
    require(start_time((path / "stat").read_text()) == first, "writer-boundary-pid-drift")
    return {"start": first, "uids": fields["Uid"], "caps": caps,
            "exe": executable, "device": info.st_dev, "inode": info.st_ino,
            "cgroup": cgroup[0][3:]}


def collect_processes():
    # Snapshot only. A disappearing process fails the observation rather
    # than being skipped; no command lines, environment or secrets are read.
    paths = sorted((p for p in PROC.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
    require(0 < len(paths) <= MAX_PROCESSES, "writer-boundary-process-inventory")
    result = {}
    own = str(os.getpid())
    for path in paths:
        if path.name == own:
            continue
        row = process_row(path)
        if row is not None:
            result[path.name] = row
    require(sorted(p.name for p in PROC.iterdir() if p.name.isdigit())
            == sorted(p.name for p in paths), "writer-boundary-process-drift")
    return result


def read_policy():
    raw = host.read_private(POLICY, private=True)
    metadata = admission.installed_file(POLICY)
    require(metadata is not None and metadata["mode"] in ("0400", "0600")
            and metadata["sha256"] == admission.sha(raw), "writer-boundary-policy-custody")
    return raw


def observe(*, review_sha256, machine):
    """Match the independently reviewed local-console boundary, without writes."""
    require(admission.valid_digest(review_sha256) and admission.valid_digest(machine),
            "writer-boundary-binding")
    require(admission.require_identity() == machine, "writer-boundary-host-drift")
    boot = boot_id()
    raw = read_policy()
    policy = admission.parse(raw)
    require(type(policy) is dict and set(policy) == {
        "schema", "machine_sha256", "maintenance_review_sha256", "boot_id", "review", "expected"
    } and policy["schema"] == SCHEMA and policy["machine_sha256"] == machine
        and policy["maintenance_review_sha256"] == review_sha256
        and isinstance(policy["review"], str) and bool(policy["review"].strip())
        and type(policy["expected"]) is dict
        and set(policy["expected"]) == {"ingress", "processes"},
        "writer-boundary-policy")
    require(policy["boot_id"] == boot, "writer-boundary-boot-drift")
    def collect():
        return {"ingress": collect_ingress(host.command), "processes": collect_processes()}
    actual = collect()
    require(actual == policy["expected"] and collect() == actual
            and read_policy() == raw and admission.require_identity() == machine
            and boot_id() == boot,
            "writer-boundary-inventory-drift")
    return {"state": "reviewed-local-boundary-observed",
            "policy_sha256": admission.sha(raw), "machine_sha256": machine, "boot_id": boot,
            "maintenance_review_sha256": review_sha256,
            "writer_exclusion_proven": False, "installation_authorized": False,
            "deployment_authorized": False, "activation_authorized": False}
