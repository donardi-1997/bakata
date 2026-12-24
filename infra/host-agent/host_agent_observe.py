"""Fixed observe profiles for the Host Agent.

Only three read-only profiles are wired: ``host-health`` reads the documents
the existing ``infra/prod4gb/bakata-prod-health`` timer already exports,
``release-state`` reuses ``scripts/bakata_ops_ssm.build_observe_script()`` and
``backup-status`` reuses ``scripts/backup_status.status()``. Every output is a
closed schema: no raw logs, rows, hooks, argv or environment.

``bcs`` and ``scheduler-counts`` are declared in the Sol catalog but not wired
here; they are a STOP. ``release.stage`` is dispatched by the runtime to
``host_agent_stage.py``; release installation and backup publication remain
declared operation contracts, also a STOP in this increment.
"""
import datetime as dt
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import subprocess

import backup_status
import bakata_ops_ssm as ssm
import host_agent_catalog as catalog
import host_agent_envelope as envelope

OBSERVATION_SCHEMA = "bakata-host-agent-observation-v1"
MAX_DOC_BYTES = 8192
MAX_HOST_EVIDENCE_BYTES = 2048
HEALTH_SCHEMA = "bakata-prod-health-v1"
HOST_EVIDENCE_SCHEMA = "bakata-control-host-v1"
BACKUP_ID = re.compile(r"backup-[0-9]{8}T[0-9]{6}Z")
SERVICE_STATE = re.compile(r"[a-z-]{0,32}")
SHA40 = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")


class ObserveBlocked(RuntimeError):
    """No effect and no trustworthy observation; sanitized reason only."""


class ObserveFailed(RuntimeError):
    """The fixed observation ran but its result is not admissible."""


@dataclass(frozen=True)
class ObservePaths:
    status_root: Path = Path("/var/lib/bakata/status")
    backup_evidence_root: Path | None = None


def _read(path, limit):
    path = Path(path)
    if path.is_symlink():
        raise ObserveBlocked("evidence-unsafe")
    try:
        info = path.stat()
    except OSError:
        raise ObserveBlocked("evidence-unavailable") from None
    if not 0 < info.st_size <= limit or not path.is_file():
        raise ObserveBlocked("evidence-unsafe")
    raw = path.read_bytes()
    if len(raw) != info.st_size:
        raise ObserveBlocked("evidence-unavailable")
    return raw


def _document(path, schema, limit):
    raw = _read(path, limit)
    try:
        row = envelope.json_object(raw)
    except envelope.Invalid:
        raise ObserveBlocked("evidence-invalid") from None
    if row.get("schema") != schema:
        raise ObserveBlocked("evidence-invalid")
    return row, hashlib.sha256(raw).hexdigest()


def _stamp(value):
    if not isinstance(value, str):
        raise ObserveBlocked("evidence-invalid")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ObserveBlocked("evidence-invalid") from None
    if parsed.tzinfo is None:
        raise ObserveBlocked("evidence-invalid")
    return value


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ObserveBlocked("evidence-invalid")
    return value


def _state(value):
    if value not in ("healthy", "unhealthy", "unknown"):
        raise ObserveBlocked("evidence-invalid")
    return value


def host_health(paths):
    """Closed aggregate of the two existing host documents (no raw text)."""
    health, health_sha = _document(paths.status_root / "current.json",
                                   HEALTH_SCHEMA, MAX_DOC_BYTES)
    evidence, evidence_sha = _document(paths.status_root / "host-evidence.json",
                                       HOST_EVIDENCE_SCHEMA, MAX_HOST_EVIDENCE_BYTES)
    captured = _stamp(health.get("captured"))
    wordpress = health.get("wordpress")
    mariadb = health.get("mariadb")
    memory = health.get("memory")
    disk = health.get("root_disk")
    backup = health.get("backup")
    certificate = health.get("certificate")
    services = health.get("services")
    production = evidence.get("production")
    if not all(type(value) is dict for value in (
            wordpress, mariadb, memory, disk, backup, certificate, services,
            production)):
        raise ObserveBlocked("evidence-invalid")
    _stamp(evidence.get("captured"))
    if mariadb.get("healthy") not in (True, False):
        raise ObserveBlocked("evidence-invalid")
    latest = backup.get("latest")
    if latest is not None and (not isinstance(latest, str) or not BACKUP_ID.fullmatch(latest)):
        raise ObserveBlocked("evidence-invalid")
    age = backup.get("age_hours")
    if age is not None:
        _int(age, 0, 24 * 3650)
    days = certificate.get("days_left")
    if days is not None:
        _int(days, -3650, 3650)
    commit = production.get("commit")
    if commit is not None and (not isinstance(commit, str) or not SHA40.fullmatch(commit)):
        raise ObserveBlocked("evidence-invalid")
    observed_services = {}
    for name in ("nginx", "docker", "containerd", "ssm_agent", "wp_proxy",
                 "wp_proxy_permanent"):
        value = services.get(name)
        if not isinstance(value, str) or not SERVICE_STATE.fullmatch(value):
            raise ObserveBlocked("evidence-invalid")
        observed_services[name] = value
    return {
        "schema": OBSERVATION_SCHEMA, "profile": "host-health",
        "captured": captured,
        "wordpress": _state(wordpress.get("state")),
        "database": "healthy" if mariadb["healthy"] else "unknown",
        "cpu_pct": None if health.get("cpu_pct") is None else _int(health["cpu_pct"], 0, 100),
        "memory_pct": _int(memory.get("used_pct"), 0, 100),
        "root_disk_pct": _int(disk.get("used_pct"), 0, 100),
        "backup": {"latest": latest, "age_hours": age},
        "certificate_days_left": days,
        "services": observed_services,
        "release": {
            "commit": commit,
            "mounts": production.get("mounts") if production.get("mounts") in (
                "verified", "unknown") else "unknown",
            "release_marker": production.get("release_marker") if production.get(
                "release_marker") in ("clear", "present") else "unknown",
            "wordpress": _state(production.get("wordpress")),
            "database": _state(production.get("database")),
        },
        "source_sha256": {"health": health_sha, "host_evidence": evidence_sha},
    }


def _parse_release_tags(stdout):
    """Same tagged-line discipline as ssm._parse_observe_output, no SSM ids."""
    allowed = {"current_target", "runtime_manifest_sha256", "journal_state",
               "journal_target", "journal_previous"}
    rows = {}
    for line in str(stdout).splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in allowed:
            continue
        if key in rows:
            raise ObserveFailed("observe-invalid-output")
        rows[key] = value
    if set(rows) != allowed:
        raise ObserveFailed("observe-invalid-output")
    target = ssm.RELEASE_TARGET.fullmatch(rows["current_target"])
    if target is None or not ssm.HEX64.fullmatch(rows["runtime_manifest_sha256"]):
        raise ObserveFailed("observe-invalid-output")
    if (not ssm.JOURNAL_STATE.fullmatch(rows["journal_state"])
            or not ssm.RELEASE_PATH.fullmatch(rows["journal_target"])):
        raise ObserveFailed("observe-invalid-output")
    previous = rows["journal_previous"]
    if previous in ("", "None"):
        previous = None
    elif not ssm.RELEASE_PATH.fullmatch(previous):
        raise ObserveFailed("observe-invalid-output")
    return {
        "schema": OBSERVATION_SCHEMA, "profile": "release-state",
        "current_target": rows["current_target"], "current_sha": target.group(1),
        "runtime_manifest_sha256": rows["runtime_manifest_sha256"],
        "journal": {"state": rows["journal_state"],
                    "target": rows["journal_target"], "previous": previous},
    }


def run_fixed_script(script, *, timeout=60, run=subprocess.run):
    """Execute the compiled, caller-free observe script with a hard timeout."""
    try:
        result = run(["/bin/bash", "-c", script], capture_output=True,
                     text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ObserveBlocked("observe-timeout") from None
    except OSError:
        raise ObserveBlocked("observe-unavailable") from None
    if result.returncode != 0:
        raise ObserveFailed("observe-failed")
    return result.stdout


def release_state(runner=run_fixed_script):
    """Reuse the single allowlisted observation script, executed locally."""
    script = ssm.build_observe_script()
    stdout = runner(script)
    return _parse_release_tags(stdout)


def backup_status_profile(paths, now=None):
    """Reuse scripts/backup_status.py and project only its closed fields."""
    if paths.backup_evidence_root is None:
        raise ObserveBlocked("backup-evidence-unconfigured")
    document = backup_status.status(paths.backup_evidence_root, now=now)
    if type(document) is not dict or document.get("schema") != backup_status.SCHEMA:
        raise ObserveFailed("observe-invalid-output")
    status = document.get("status")
    if status not in ("ok", "blocked"):
        raise ObserveFailed("observe-invalid-output")
    error = document.get("error_code")
    if error is not None and (not isinstance(error, str)
                              or not re.fullmatch(r"[a-z0-9-]{1,64}", error)):
        raise ObserveFailed("observe-invalid-output")
    pin = document.get("pin_sha256")
    remote = document.get("remote_receipt_sha256")
    for value in (pin, remote):
        if value is not None and not HEX64.fullmatch(str(value)):
            raise ObserveFailed("observe-invalid-output")
    backup_id = document.get("backup_id")
    if backup_id is not None and (not isinstance(backup_id, str)
                                  or not BACKUP_ID.fullmatch(backup_id)):
        raise ObserveFailed("observe-invalid-output")
    age = document.get("age_hours")
    if age is not None and (type(age) not in (int, float) or not 0 <= age <= 24 * 3650):
        raise ObserveFailed("observe-invalid-output")
    for value in (document.get("objects"), document.get("bytes")):
        if value is not None and (type(value) is not int or value < 0):
            raise ObserveFailed("observe-invalid-output")
    return {
        "schema": OBSERVATION_SCHEMA, "profile": "backup-status",
        "status": status, "error_code": error,
        "backup_id": backup_id,
        "age_hours": age,
        "restore_verified": document.get("restore_verified") is True,
        "pin_sha256": pin, "remote_receipt_sha256": remote,
        "objects": document.get("objects"), "bytes": document.get("bytes"),
    }


def execute(operation, paths, runner=run_fixed_script, now=None):
    """Run one implemented profile; declared catalog entries are a STOP."""
    if type(operation) is not dict or operation.get("type") != catalog.OBSERVE:
        raise ObserveBlocked("unsupported-operation")
    profile = operation.get("parameters", {}).get("profile")
    if not catalog.profile_supported(profile):
        # backup.publish and bcs/scheduler-counts stop here until their own
        # reviewed phase; release.stage is dispatched by the runtime instead.
        raise ObserveBlocked("operation-declared-not-implemented")
    if profile == "host-health":
        return host_health(paths)
    if profile == "release-state":
        return release_state(runner)
    return backup_status_profile(paths, now=now)
