"""Pure boot readmission assessment for the effective production host.

No filesystem mutation, no systemd control and no authorization. Callers
observe state and pass it here; the CLI owns the unavoidable side reads.
The six permanent stops are reported per phase by exact table name and
intent SHA (expected where custodied), never as a bare boolean.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .wordpress_runtime import select_wordpress_container

BASE = Path("/var/lib/bakata-research")
BOOT_ROOT = Path("/opt/bakata/research-boot")
ENGINE = Path("/var/lib/docker/engine-id")
POLICY = Path("/etc/bakata/research/catalog-census-policy.json")
UNITS = ("bakata-guarded-boot-stop.service", "bakata-live-egress-stop.service",
         "bakata-guarded-boot-recovery.service")
STOPS = ("live-egress", "live-egress-pages-4-13", "live-egress-pages-5-13")
SCHEMA = "bakata-boot-readmission-preflight-v1"
# The six permanent stops, in report order: (report name, state directory
# relative to BASE). The first three live directly under BASE; the two
# historical audit stops and the corrective stock stop keep their
# custodied locations. EXPECTED_SHA256 pins the custodied intents;
# mirroring research_live_historical_stop.ENTRIES and
# catalog_census_runtime.STOCK_STOP_SHA is guarded by tests.
PERMANENT_STOPS = (
    ("live-egress", Path("live-egress")),
    ("live-egress-pages-4-13", Path("live-egress-pages-4-13")),
    ("live-egress-pages-5-13", Path("live-egress-pages-5-13")),
    ("guarded-boot-audit-c8c018e", Path("guarded-boot-audit-c8c018e/state/stop")),
    ("guarded-rehearsal-kill-audit", Path("guarded-rehearsal-kill-audit/stop")),
    ("live-egress-stock-pilot-069c6f9", Path("live-egress-stock-pilot-069c6f9")),
)
EXPECTED_SHA256 = {
    "guarded-boot-audit-c8c018e":
        "9fc6f0c7ddbd084172147180d8723db94ff44964fa7df88708a8959861d34a30",
    "guarded-rehearsal-kill-audit":
        "fca91e3cce231b03dd7859d4a7345bc22fcd4c9689bb8a1824234d95f4dada0f",
    "live-egress-stock-pilot-069c6f9":
        "93fa9b92649614d7dab6bb54fdb2d486400801326cd585f32cd5c92e5c23804c",
}


# Custody contract for a stop intent, mirroring research_live_stop's
# loader, with this exact division of labour:
# - research_live_stop._state(state) requires the loader's state
#   directory -- the directory holding current.json, i.e. path.parent
#   here -- to resolve to itself (no symlink component), be a real
#   directory, and be root:root 0700. Only that final state directory
#   carries the 0700/root custody requirement; intermediate components
#   below BASE are subject only to the no-symlink/real-directory half
#   of _state (the resolve()==state half), which _stop_report checks
#   per component below.
# - research_live_stop.load_intent requires current.json to be a
#   regular root-owned 0600 file with a single link, bounded by the
#   loader's 4096-byte size limit.
# Checked from lstat before any byte is read, so a symlink (in the
# file or in a component below the custodied base), a non-private
# state directory, or a wrong file mode/owner is reported by name
# and never followed.
MAX_INTENT_BYTES = 4096


def _stop_report(base, name, relative):
    """Per-stop report: exact table name and intent SHA, never a boolean."""
    expected = EXPECTED_SHA256.get(name)
    report = {"name": name, "state": "missing", "table": None,
              "intent_sha256": None, "expected_sha256": expected}
    base = Path(base)
    relative = Path(relative)
    path = base/relative/"current.json"
    current = base
    parts = relative.parts
    for index, part in enumerate(parts):
        current = current/part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return report, "permanent-stop-missing:"+name
        except OSError:
            report["state"] = "invalid"
            return report, "permanent-stop-intent-invalid:"+name
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            report["state"] = "invalid"
            return report, "permanent-stop-intent-invalid:"+name
        # The final component is path.parent, the loader's state
        # directory: _state demands root:root 0700 there (see the
        # contract note above). A 0755 or non-root parent must block
        # here by name, never report present/ready and fail later in
        # the real loader.
        if (index == len(parts) - 1
                and (info.st_uid != 0 or info.st_gid != 0
                     or stat.S_IMODE(info.st_mode) != 0o700)):
            report["state"] = "invalid"
            return report, "permanent-stop-intent-invalid:"+name
    try:
        info = path.lstat()
    except FileNotFoundError:
        return report, "permanent-stop-missing:"+name
    except OSError:
        report["state"] = "invalid"
        return report, "permanent-stop-intent-invalid:"+name
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= MAX_INTENT_BYTES):
        report["state"] = "invalid"
        return report, "permanent-stop-intent-invalid:"+name
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0))
    try:
        descriptor = os.open(path, flags)
    except OSError:
        report["state"] = "invalid"
        return report, "permanent-stop-intent-invalid:"+name
    try:
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if ((opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
                    or not stat.S_ISREG(opened.st_mode)):
                report["state"] = "invalid"
                return report, "permanent-stop-intent-invalid:"+name
            raw = stream.read(info.st_size + 1)
    except OSError:
        report["state"] = "invalid"
        return report, "permanent-stop-intent-invalid:"+name
    if len(raw) != info.st_size:
        report["state"] = "invalid"
        return report, "permanent-stop-intent-invalid:"+name
    report["intent_sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        record = json.loads(raw)
        if (not isinstance(record, dict) or set(record) != {"schema", "binding"}
                or record["schema"] != "bakata-live-stop-intent-v1"
                or not isinstance(record["binding"], dict)
                or not isinstance(record["binding"].get("run"), str)
                or len(record["binding"]["run"]) < 16):
            raise ValueError("Unexpected permanent stop intent")
    except (ValueError, TypeError, KeyError):
        report["state"] = "invalid"
        return report, "permanent-stop-intent-invalid:"+name
    report["table"] = "bk_stop_"+record["binding"]["run"][-16:]
    if expected is not None and report["intent_sha256"] != expected:
        report["state"] = "sha-drift"
        return report, "permanent-stop-sha-drift:"+name
    report["state"] = "present"
    return report, None


def database_container(mounts):
    """Exactly one running container owns a writable MariaDB data volume."""
    if not isinstance(mounts, dict):
        raise ValueError("Container inventory required")
    matches = []
    for ident, items in mounts.items():
        if not isinstance(ident, str) or not isinstance(items, list):
            raise ValueError("Invalid container inventory")
        for mount in items:
            if (isinstance(mount, dict) and mount.get("Type") == "volume"
                    and mount.get("Destination") == "/var/lib/mysql"
                    and mount.get("RW") is True):
                matches.append(ident)
                break
    if len(matches) != 1:
        raise ValueError("Exactly one MariaDB data-volume container required")
    return matches[0]


def evaluate(*, hostname, admission, engine, mounts, units, base, boot_root, policy):
    """Pure assessment of observed state; no mutation and no authorization."""
    blocked = []
    if not isinstance(engine, str) or re.fullmatch(r"[0-9a-f-]{36}", engine) is None:
        blocked.append("engine-identity-invalid")
    release = Path(admission["composite_runtime"]["manifest"]).parent
    try:
        wordpress = select_wordpress_container(mounts, release)
    except ValueError:
        wordpress = None
        blocked.append("wordpress-discovery-not-unique")
    try:
        database = database_container(mounts)
    except ValueError:
        database = None
        blocked.append("database-discovery-not-unique")
    if not Path(boot_root).is_dir():
        blocked.append("boot-runtime-missing")
    for name in UNITS:
        state = units.get(name) or {}
        if state.get("load") != "loaded":
            blocked.append("boot-unit-missing:"+name)
        elif state.get("active") != "inactive":
            blocked.append("boot-unit-active:"+name)
    stop_reports = []
    seen_tables = set()
    for name, relative in PERMANENT_STOPS:
        report, reason = _stop_report(base, name, relative)
        if reason is not None:
            blocked.append(reason)
        if report["table"] is not None:
            if report["table"] in seen_tables:
                blocked.append("permanent-stop-table-duplicate:"+report["table"])
            seen_tables.add(report["table"])
        stop_reports.append(report)
    if not isinstance(policy, dict):
        blocked.append("policy-missing")
    elif policy.get("approved") is not False:
        blocked.append("policy-already-approved")
    egress_installed = (units.get("bakata-live-egress-stop.service") or {}).get("load") == "loaded"
    return {"schema": SCHEMA, "host": hostname,
            "runtime": admission["composite_runtime"]["sha256"],
            "wordpress": wordpress, "database": database, "engine": engine,
            "units": units, "stops": stop_reports,
            "blocked": blocked, "ready": blocked == [],
            "legacy_preflight_compatible": not egress_installed,
            "installation_authorized": False, "activation": False}
