"""Read-only C1 dispatcher/stopped-writer admission; not a native installer.

Requires an independently reviewed inventory and exact source/archive.
No service control, policy issuance, dispatcher provisioning or live writes.
"""
import contextlib
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import stat

import bakata_c1_host_install_admission as admission
import bakata_c1_host_containment as host
import bakata_prod_release_executor as outer

AUTH = Path("/etc/bakata-commerce/host-dispatch-admission.json")
SCHEMA = "bakata-c1-host-dispatch-admission-v1"
INDEPENDENT = Path("/usr/local/lib/bakata-c1-package-guard")
STATE = admission.GUARD_STATE
LEASE = STATE / "dispatch.lock"
DROPIN = "91-c1-package-dispatch.conf"
UNIT_DIR = Path("/etc/systemd/system")
DISPATCH = "/usr/bin/python3 -I -B " + str(INDEPENDENT / "dispatch.py")
ROUTES = {
    "bakata-prod-runtime.service": ("boot", "stop"),
    "bakata-wordpress-upstream-prepare.service": ("upstream", None),
    "bakata-scheduler-runner.service": ("scheduler", None),
}
COMMAND_PROPS = ("Type", "User", "Group", "DynamicUser", "RemainAfterExit",
                 "ExecStart", "ExecStop", "ExecStartPre", "ExecStartPost",
                 "ExecCondition", "ExecReload", "ExecStopPost")
OPTIONAL_EXEC_PROPS = {"ExecStop", "ExecStartPre", "ExecStartPost",
                       "ExecCondition", "ExecReload", "ExecStopPost"}
SYSTEMD_BUS = "org.freedesktop.systemd1"
KINDS = "service,timer,path,socket"
NAME = re.compile(r"[A-Za-z0-9_.:@\\-]{1,240}\.(?:service|timer|path|socket)")
MAX_UNITS = 768
KEYS = {"units", "containers", "files", "independent", "routes", "writers"}
require = admission.require


def independent_sources():
    rows = {
        "infra/c1-package-guard/check.py": INDEPENDENT / "check.py",
        "infra/c1-package-guard/dispatch.py": INDEPENDENT / "dispatch.py",
    }
    for unit in admission.GUARDED_UNITS:
        suffix = unit + ".d/" + admission.GUARD_DROPIN
        rows["infra/c1-package-guard/systemd/" + suffix] = UNIT_DIR / suffix
    for unit in ROUTES:
        suffix = unit + ".d/" + DROPIN
        rows["infra/c1-package-guard/dispatcher-systemd/" + suffix] = UNIT_DIR / suffix
    return rows


def pinned_independent(repository, source):
    require(isinstance(source, str) and admission.COMMIT.fullmatch(source),
            "dispatch-admission-source")
    result = {}
    for name, target in independent_sources().items():
        raw = admission.package.read_source_blob(repository, source, name, modes=("100644",))
        require(0 < len(raw) <= 32768, "dispatch-admission-source-size")
        result[str(target)] = {"sha256": admission.sha(raw), "bytes": len(raw),
                               "mode": "0644", "uid": 0, "gid": 0}
    require(result[str(INDEPENDENT / "check.py")]["sha256"] == outer.PACKAGE_GUARD_SHA256,
            "dispatch-admission-checker-pin")
    return result


def collect_independent(pins, *, pending=False):
    for parent in reversed(STATE.parents):
        admission.private_directory(parent)
    admission.private_directory(STATE)
    require(stat.S_IMODE(STATE.lstat().st_mode) == 0o700,
            "dispatch-admission-state-mode")
    # Recovery must independently verify the exact pending binding under
    # both leases before using this variant. Do not run the clear-only checker.
    if not pending:
        outer.require_package_clear()
    observed = {path: admission.installed_file(Path(path)) for path in pins}
    require(observed == pins, "dispatch-admission-independent-drift")
    return observed


def lock_identity(fd, path):
    opened, named = os.fstat(fd), path.lstat()
    require(stat.S_ISREG(opened.st_mode) and opened.st_uid == opened.st_gid == 0
            and stat.S_IMODE(opened.st_mode) == 0o600 and opened.st_nlink == 1
            and not os.listxattr(fd)
            and (opened.st_dev, opened.st_ino) == (named.st_dev, named.st_ino),
            "dispatch-admission-lock-custody")
    return opened.st_dev, opened.st_ino


@contextlib.contextmanager
def held_lock(path, busy):
    # Read-only open; neither missing lock may be created by observation.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        identity = lock_identity(fd, path)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(busy) from exc
        require(lock_identity(fd, path) == identity, "dispatch-admission-lock-drift")
        yield fd
        require(lock_identity(fd, path) == identity, "dispatch-admission-lock-drift")
    finally:
        os.close(fd)


@contextlib.contextmanager
def exclusive_lease():
    require(os.geteuid() == os.getegid() == 0, "dispatch-admission-root")
    for parent in reversed(STATE.parents):
        admission.private_directory(parent)
    admission.private_directory(STATE)
    require(stat.S_IMODE(STATE.lstat().st_mode) == 0o700, "dispatch-admission-state-mode")
    with held_lock(LEASE, "dispatch-admission-lease-busy") as fd:
        yield fd


def operations_lease():
    return held_lock(outer.LOCK, "dispatch-admission-operations-busy")


def properties(raw, names, *, allow_missing=()):
    result = {}
    for line in raw.decode("utf-8").splitlines():
        key, sep, value = line.partition("=")
        require(sep and key in names and key not in result,
                "dispatch-admission-properties")
        result[key] = value
    missing = sorted(set(names) - set(result) - set(allow_missing))
    require(not missing, "dispatch-admission-properties-missing:" + ",".join(missing))
    return result


def prove_empty_exec(command, name, missing):
    """Prove omitted Exec arrays are empty using systemd's typed D-Bus API.

    systemctl show --all can omit empty structured arrays. Absence from
    that rendering is not evidence of an empty array.
    """
    require(isinstance(name, str) and NAME.fullmatch(name) and name.endswith(".service")
            and missing and set(missing) <= OPTIONAL_EXEC_PROPS,
            "dispatch-admission-empty-exec-scope")
    bus = ("/usr/bin/busctl", "--system", "--no-pager")
    # GetUnit requires an already resident unit. Inactive units may be
    # garbage-collected immediately after systemctl show. Address the
    # deterministic object path instead; systemd resolves/loads it on
    # property access without starting the service.
    path = "/org/freedesktop/systemd1/unit/" + "".join(
        chr(b) if 48 <= b <= 57 or 65 <= b <= 90 or 97 <= b <= 122
        else f"_{b:02x}" for b in name.encode("ascii"))
    ident = lambda: command(*bus, "get-property", SYSTEMD_BUS, path, SYSTEMD_BUS + ".Unit", "Id")
    expected_id = ('s "' + name + '"').encode()
    require(ident().rstrip(b"\n") == expected_id, "dispatch-admission-bus-unit-identity")
    for prop in sorted(missing):
        raw = command(*bus, "get-property", SYSTEMD_BUS, path, SYSTEMD_BUS + ".Service", prop)
        require(raw.rstrip(b"\n") == b"a(sasbttttuii) 0",
                "dispatch-admission-exec-not-proven-empty:" + prop)
    require(ident().rstrip(b"\n") == expected_id, "dispatch-admission-bus-unit-identity")


def show(command, name, names):
    optional = OPTIONAL_EXEC_PROPS & set(names) if name.endswith(".service") else set()
    args = ("/usr/bin/systemctl", "show", "--all",
            *("--property=" + p for p in names), name)
    row = properties(command(*args), names, allow_missing=optional)
    missing = set(names) - set(row)
    if missing:
        prove_empty_exec(command, name, missing)
        require(properties(command(*args), names, allow_missing=optional) == row,
                "dispatch-admission-properties-drift")
        row.update({prop: "" for prop in missing})
    return row


def unit_row(row, name):
    # Preserve the existing stopped-state validator; the ONLY additional
    # permitted drop-in is the reviewed dispatcher override on three units.
    projected = dict(row)
    if name in ROUTES:
        base = str(UNIT_DIR / (name + ".d") / admission.GUARD_DROPIN)
        extra = str(UNIT_DIR / (name + ".d") / DROPIN)
        require(row["DropInPaths"] == base + " " + extra
                and row["FragmentPath"] == str(UNIT_DIR / name),
                "dispatch-admission-route-dropins")
        projected["DropInPaths"] = base
    admission.unit_row(("\n".join(k + "=" + v for k, v in projected.items()) + "\n").encode(),
                       name, guarded=True)
    return row


def require_exec(value, operation):
    if operation is None:
        require(value == "", "dispatch-admission-unexpected-command")
        return
    # systemctl show renders one command as { path=... ; argv[]=... ;
    # ignore_errors=no ; ... }. No additional executable or argv is accepted.
    prefix = "{ path=/usr/bin/python3 ; argv[]=" + DISPATCH + " " + operation + " ; ignore_errors=no ;"
    require(value.startswith(prefix) and value.endswith("}")
            and value.count("{") == value.count("}") == 1
            and value.count("path=") == value.count("argv[]=") == 1,
            "dispatch-admission-effective-command")


def collect_routes(command):
    result = {}
    for name, (start, stop) in ROUTES.items():
        row = show(command, name, COMMAND_PROPS)
        require(row["Type"] == "oneshot" and row["User"] in ("", "root")
                and row["Group"] in ("", "root") and row["DynamicUser"] == "no"
                and row["RemainAfterExit"] == ("no" if start == "scheduler" else "yes"),
                "dispatch-admission-service-profile")
        require_exec(row["ExecStart"], start)
        require_exec(row["ExecStop"], stop)
        for key in ("ExecStartPre", "ExecStartPost", "ExecCondition", "ExecReload", "ExecStopPost"):
            require_exec(row[key], None)
        result[name] = {"commands": row, "definition_sha256": admission.sha(
            command("/usr/bin/systemctl", "cat", name))}
    return result


def collect_units(command):
    return {name: unit_row(show(command, name, admission.PROPS), name)
            for name in admission.UNITS}


def collect_writers(command):
    """Bounded reviewed inventory, not proof against arbitrary privileged code."""
    flags = ("--no-legend", "--no-pager", "--full")
    installed = command("/usr/bin/systemctl", "list-unit-files", "--type=" + KINDS, *flags)
    loaded = command("/usr/bin/systemctl", "list-units", "--all", "--plain",
                     "--type=" + KINDS, *flags)
    rows, states = {}, {}
    for line in installed.decode().splitlines():
        fields = line.split()
        require(2 <= len(fields) <= 3 and NAME.fullmatch(fields[0])
                and fields[0] not in states, "dispatch-admission-unit-file-inventory")
        states[fields[0]] = fields[1:]
    for line in loaded.decode().splitlines():
        fields = line.split(maxsplit=4)
        require(len(fields) >= 4 and NAME.fullmatch(fields[0]) and fields[0] not in rows,
                "dispatch-admission-loaded-inventory")
        name, load, active, sub = fields[:4]
        require(active in ("active", "inactive") and (active != "active" or load == "loaded"),
                "dispatch-admission-writer-transition")
        if name.endswith((".timer", ".path")):
            require(active == "inactive" and sub == "dead",
                    "dispatch-admission-trigger-active")
        rows[name] = {"load": load, "active": active, "sub": sub}
    require(0 < len(states) <= MAX_UNITS and 0 < len(rows) <= MAX_UNITS,
            "dispatch-admission-writer-inventory-size")
    # Pin effective definitions of active units and every loaded trigger.
    # Inactive missing/masked unit definitions remain explicit in inventory.
    for name, row in sorted(rows.items()):
        if row["load"] == "loaded" and (row["active"] == "active"
                                       or name.endswith((".timer", ".path", ".socket"))):
            row["definition_sha256"] = admission.sha(command("/usr/bin/systemctl", "cat", name))
            if name.endswith((".timer", ".path", ".socket")):
                row["triggers"] = command("/usr/bin/systemctl", "show", "--property=Triggers",
                                          "--value", name).decode().split()
                require(all(NAME.fullmatch(v) for v in row["triggers"])
                        and len(set(row["triggers"])) == len(row["triggers"]),
                        "dispatch-admission-trigger-target")
    jobs = command("/usr/bin/systemctl", "list-jobs", *flags).strip()
    require(jobs in (b"", b"No jobs running."), "dispatch-admission-pending-jobs")
    return {"installed": states, "loaded": rows, "cron_sha256": host.cron_evidence()}


def validate_review(row, *, source, digest, machine, now):
    require(type(row) is dict and row.get("schema") == SCHEMA,
            "dispatch-admission-review-schema")
    admission.validate_authorization(dict(row, schema=admission.SCHEMA),
                                     source=source, digest=digest, machine=machine, now=now)
    require(set(row["expected"]) == KEYS, "dispatch-admission-review-inventory")


def read_review():
    raw = host.read_private(AUTH, private=True)
    metadata = admission.installed_file(AUTH)
    require(metadata is not None and metadata["mode"] in ("0400", "0600")
            and metadata["sha256"] == admission.sha(raw), "dispatch-admission-review-custody")
    return raw


def observe(*, repository, source, archive, digest):
    """No mutations or authorization issuance; lock order matches future installer."""
    machine = admission.require_identity()
    require(admission.sha(archive) == digest, "dispatch-admission-archive-digest")
    admission.package.verify_archive(repository, source, archive)
    pins = pinned_independent(repository, source)
    with exclusive_lease():
        with operations_lease():
            raw = read_review()
            review = admission.parse(raw)
            validate_review(review, source=source, digest=digest, machine=machine,
                            now=dt.datetime.now(dt.timezone.utc))
            def collect():
                return {"independent": collect_independent(pins),
                        "units": collect_units(host.command),
                        "routes": collect_routes(host.command),
                        "containers": admission.collect_containers(host.command),
                        "files": admission.collect_files(),
                        "writers": collect_writers(host.command)}
            observed = collect()
            require(observed == review["expected"] and collect() == observed,
                    "dispatch-admission-inventory-drift")
            require(read_review() == raw and admission.require_identity() == machine,
                    "dispatch-admission-review-drift")
            validate_review(review, source=source, digest=digest, machine=machine,
                            now=dt.datetime.now(dt.timezone.utc))
            return {"schema": "bakata-c1-dispatch-observation-v1",
                    "state": "reviewed-dispatch-inventory-observed",
                    "source_commit": source, "archive_sha256": digest,
                    "review_sha256": admission.sha(raw),
                    "inventory_sha256": admission.sha(json.dumps(
                        observed, sort_keys=True, separators=(",", ":")).encode()),
                    "installation_authorized": False, "installation_performed": False,
                    "activation_authorized": False, "deployment_authorized": False}
