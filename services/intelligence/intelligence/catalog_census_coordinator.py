"""Private real-catalog census checkpoints; no implicit reader authorization.

Reuse the bounded connector archive/audit and local autocensus lock. Fixture
receipts/schedules remain fixture-only. A tick cannot invoke a missing or
unapproved live window adapter.

Recurring sweeps (P2/P3): each complete page-1-to-observed-terminal sweep
freezes a snapshot bound to that sweep's own page hashes/receipts (never to
the bridge latest). A partial sweep, a goal stop before terminal, or a
budget ceiling before terminal freezes nothing and assesses no absences.
A changed policy digest is a *renewal* (new approval_ref + current validity
window): accumulated charges, budget_days and checkpoint counters are
preserved, the lifetime budget cap is re-based at the verified charged
total when the renewal takes effect (so previous charges are never reset
nor charged twice), and a renewal after a completed sweep starts the next
sweep at page 1. A previously consumed digest, or a new digest under an
already consumed approval_ref, is not a renewal: the tick pauses without
charging. A durable policy floor outside the checkpoint rejects restored
checkpoints and regressive clocks. With no renewal (same digest, expired,
missing or WP paused/absent request) the tick pauses without charging.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import tempfile
import time

from .dropify_capture import durable, policy, read_record
from .dropify_catalog import MAX_BYTES
from .dropify_bridge import APP_ID as BRIDGE_APP_ID, FIELDS as BRIDGE_FIELDS, decode
from .dropify_census import audit
from .research_local_autocensus import _lock
from .research_local_history import changed
from .research_local_receipts import LocalReceipts
from .research_local_schedule import MIN_INTERVAL, MAX_INTERVAL
from .research_live_pilot import PilotLedger
from .storage import encode

ROOT = Path("/var/lib/bakata-research/catalog-census")
POLICY = Path("/etc/bakata/research/catalog-census-policy.json")
KEY = {"pk": {"S": "OBSERVED#STORE#1"}, "sk": {"S": "CENSUS"}}
MAX_WINDOW = 10
MAX_SEED_BYTES = 32 * 1024 * 1024
REFERENCE_TOTAL = 9999
STATUS_SCHEMA = "bakata-catalog-capture-status-v1"
PRISTINE_SCHEMA = "bakata-census-pristine-v1"
SNAPSHOT_SCHEMA = "bakata-census-snapshot-v1"
SWEEP_START_SCHEMA = "bakata-census-sweep-start-v1"
DELTA_SCHEMA = "bakata-census-snapshot-delta-v1"
HOST_PLANE = "v2"
# Real 9-field bridge observation schema (dropify_bridge.FIELDS), ordered.
SNAPSHOT_FIELDS = ("external_id", "sku", "title", "type", "base_price",
                   "suggested_price", "simple_stock", "categories", "warehouse")
PRICE_FIELDS = ("base_price", "suggested_price")
if set(SNAPSHOT_FIELDS) != set(BRIDGE_FIELDS):
    raise ValueError("Snapshot fields differ from the bridge 9-field schema")
MAX_HISTORY = 20
STATUS_AWS_SERVICES = ("sts", "rolesanywhere", "scheduler", "secretsmanager")


def private_root(root):
    root = Path(root)
    LocalReceipts._path(root/"coordinator.sqlite")
    return root


@contextmanager
def ledger(root):
    with closing(LocalReceipts(private_root(root)/"coordinator.sqlite")) as receipts:
        yield receipts


def initialize(root, *, name, archive, now):
    root = private_root(root)
    if not re.fullmatch(r"catalog-[a-z0-9-]{1,40}", name):
        raise ValueError("Explicit catalog census identity required")
    archive = Path(archive)
    if not archive.is_absolute() or archive.is_symlink() or not archive.is_file():
        raise ValueError("Existing private bridge archive required")
    info = archive.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise ValueError("Private bridge archive required")
    if any(root.iterdir()):
        raise ValueError("Fresh coordinator root required; never reset a checkpoint")
    with closing(LocalReceipts.initialize(root/"coordinator.sqlite")) as r:
        state = {"schema": "bakata-real-census-checkpoint-v1", "name": name,
                 "archive": str(archive), "archive_device": info.st_dev,
                 "archive_inode": info.st_ino, "windows": 0, "active": None,
                 "state": "ready", "next_page": 1, "pages_completed": 0,
                 "unique_products": 0, "requests_observed": 0, "requests_new": 0,
                  "errors": 0, "duplicates": 0, "initialized_at": now,
                  "budget_charged": 0, "budget_days": {}, "policy_digest": None,
                  "policy_approval_ref": None, "budget_baseline": 0,
                  "policy_sequence": 0, "policy_history": [],
                  "sweep_number": 0, "sweep_complete": False,
                  "snapshots": [], "last_delta": None,
                 "next_due": None, "recurrence_authorized": False,
                  "goal_reached": False, "history_new": 0, "history_updated": 0,
                  "history_unchanged": 0, "last_checkpoint_at": None,
                  "authorized_total": None, "authorized_max_page": None,
                  "authorized_goal": None}
        r._txn(r._put(KEY, None, state))
    return status(root, now=now)


def verify_empty_bridge(archive, *, state=None):
    """SHA-256 of a native bridge proven empty and intact; else ValueError.

    PRISTINE bootstrap only: private regular file, pinned dev/inode when a
    checkpoint state is given, SQLite integrity ok, native application_id/
    user_version, and zero pages/observations (and their dependent rows).
    """
    archive = Path(archive)
    try:
        info = archive.lstat()
    except OSError as error:
        raise ValueError("Pristine bridge archive required") from error
    if (archive.is_symlink() or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1):
        raise ValueError("Pristine bridge archive required")
    if state is not None and (info.st_dev, info.st_ino) != (
            state.get("archive_device"), state.get("archive_inode")):
        raise ValueError("Archive identity changed")
    try:
        with closing(sqlite3.connect(archive.as_uri()+"?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Archive integrity failure")
            if (db.execute("PRAGMA application_id").fetchone()[0] != BRIDGE_APP_ID
                    or db.execute("PRAGMA user_version").fetchone()[0] != 1):
                raise ValueError("Native bridge archive required")
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"pages", "observations", "page_rows", "score_links"} <= tables:
                raise ValueError("Native bridge archive required")
            for table in ("pages", "observations", "page_rows", "score_links"):
                if db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != 0:
                    raise ValueError("Pristine bridge must be empty")
    except sqlite3.Error as error:
        raise ValueError("Pristine bridge archive required") from error
    digest = hashlib.sha256()
    with archive.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pristine_source_ref(*, checkpoint_name, archive_sha256, source_commit):
    """Canonical 64-hex source_ref for page 1 (PilotLedger _plan format).

    sha256 over storage.encode() (sorted keys, fixed separators) of
    {schema, checkpoint_name, archive_sha256, source_commit}, where
    archive_sha256 is the verified empty-bridge digest above and
    source_commit is the executing census release SHA. The 40-hex commit
    itself is not the digest; no WP request provenance is invented here
    (the WP request is a separate tick gate, not an input to this digest).
    Deterministic for a given checkpoint/bridge/release, so an allowed
    retry after abandon-before-provider derives the same source_ref.
    """
    if (not isinstance(checkpoint_name, str)
            or not re.fullmatch(r"catalog-[a-z0-9-]{1,40}", checkpoint_name)
            or not re.fullmatch(r"[0-9a-f]{64}", archive_sha256 or "")
            or not re.fullmatch(r"[0-9a-f]{40}", source_commit or "")):
        raise ValueError("Pristine source evidence required")
    canonical = {"schema": PRISTINE_SCHEMA, "checkpoint_name": checkpoint_name,
                 "archive_sha256": archive_sha256, "source_commit": source_commit}
    return hashlib.sha256(encode(canonical).encode()).hexdigest()


def _git_file_head(root):
    """HEAD commit read from .git files (linked worktrees included), or None."""
    dotgit = root/".git"
    gitdirs = []
    try:
        if dotgit.is_file():
            for line in dotgit.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("gitdir:"):
                    raw = line.split(":", 1)[1].strip()
                    candidate = Path(raw)
                    if not candidate.is_absolute():
                        candidate = (root/candidate).resolve()
                    gitdirs.append(candidate)
                    drive = re.match(r"([A-Za-z]):/(.*)\Z", raw, re.DOTALL)
                    if drive:  # Windows worktree gitdir seen from WSL/Linux
                        gitdirs.append(Path("/mnt")/drive.group(1).lower()
                                       /drive.group(2))
                    break
        elif dotgit.is_dir():
            gitdirs.append(dotgit)
    except OSError:
        return None
    for gitdir in gitdirs:
        bases = [gitdir]
        try:
            common = (gitdir/"commondir").read_text(
                encoding="utf-8", errors="ignore").strip()
            if common:
                common_path = Path(common)
                bases.append(common_path if common_path.is_absolute()
                             else (gitdir/common_path).resolve())
        except OSError:
            pass
        for base in bases:
            try:
                head = (base/"HEAD").read_text(
                    encoding="utf-8", errors="ignore").strip()
            except OSError:
                continue
            if re.fullmatch(r"[0-9a-f]{40}", head):
                return head
            if not head.startswith("ref:"):
                continue
            ref = head[4:].strip()
            for reference_base in bases:
                loose = reference_base/ref
                try:
                    value = loose.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    value = ""
                if re.fullmatch(r"[0-9a-f]{40}", value):
                    return value
                try:
                    packed = (reference_base/"packed-refs").read_text(
                        encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for packed_line in packed.splitlines():
                    fields = packed_line.split()
                    if len(fields) == 2 and fields[1] == ref \
                            and re.fullmatch(r"[0-9a-f]{40}", fields[0]):
                        return fields[0]
            break
    return None


def _executing_source_commit(injected=None):
    """Executing census release SHA: release-dir name, else git HEAD of tree.

    ``injected`` is the test-only seam: callers that explicitly construct
    the coordinator/tick with a 40-hex commit (the Docker fixture, which
    ships no ``.git``) supply it; production callers never pass it and
    keep the fail-closed filesystem/git resolution below. An injected
    value that is not exactly 40-hex is rejected like a missing source.
    """
    if injected is not None:
        if not isinstance(injected, str) \
                or not re.fullmatch(r"[0-9a-f]{40}", injected):
            raise ValueError("Verified executing source commit required")
        return injected
    path = Path(__file__).resolve()
    for parent in path.parents:
        if re.fullmatch(r"[0-9a-f]{40}", parent.name):
            return parent.name
    for parent in path.parents:
        if (parent/".git").exists() or (parent/"infra"/"research-worker").is_dir():
            commit = _git_file_head(parent)
            if commit:
                return commit
            try:
                result = subprocess.run(
                    ["git", "-C", str(parent), "rev-parse", "HEAD"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=10, check=False)
            except (OSError, subprocess.SubprocessError):
                result = None
            if result is not None:
                commit = result.stdout.decode("ascii", "ignore").strip()
                if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", commit):
                    return commit
            break
    raise ValueError("Verified executing source commit required")


def verify_pristine_claim(active, *, executing_source_commit=None):
    """Re-verify an initial (predecessorless) runtime claim; no side effects."""
    plan = active.get("plan") if isinstance(active, dict) else None
    initial = active.get("initial") if isinstance(active, dict) else None
    if (not isinstance(active, dict) or active.get("kind") != "runtime"
            or active.get("predecessor_ledger") is not None
            or not isinstance(plan, dict) or not isinstance(initial, dict)
            or plan.get("first") != 1 or plan.get("store") != "1"
            or type(plan.get("last")) is not int or not 1 <= plan["last"] <= MAX_WINDOW
            or initial.get("schema") != PRISTINE_SCHEMA
            or initial.get("source_ref") != plan.get("source_ref")):
        raise ValueError("Pristine claim required for predecessorless window")
    digest = verify_empty_bridge(initial.get("archive") or "")
    expected = pristine_source_ref(
        checkpoint_name=initial.get("checkpoint_name"),
        archive_sha256=digest,
        source_commit=_executing_source_commit(executing_source_commit))
    if digest != initial.get("archive_sha256") or expected != initial.get("source_ref"):
        raise ValueError("Pristine claim evidence changed")
    return digest


def verify_sweep_claim(root, active, *, now):
    """Re-verify a sweep-start claim against the frozen previous sweep.

    No side effects. The claim must be exactly the active checkpoint claim,
    its policy digest/sweep number must match the checkpoint, the frozen
    previous snapshot digest must match its embedded digest, and a fresh
    audit must reproduce that snapshot from the previous sweep's own
    pages/receipts. This is the runtime gate for a predecessorless page-1
    window that is NOT pristine (bridge already holds earlier sweeps).
    """
    marker = active.get("sweep_start") if isinstance(active, dict) else None
    plan = active.get("plan") if isinstance(active, dict) else None
    if (not isinstance(active, dict) or active.get("kind") != "runtime"
            or active.get("predecessor_ledger") is not None or "initial" in active
            or not isinstance(marker, dict) or not isinstance(plan, dict)
            or marker.get("schema") != SWEEP_START_SCHEMA
            or plan.get("first") != 1 or plan.get("store") != "1"
            or type(plan.get("last")) is not int or not 1 <= plan["last"] <= MAX_WINDOW
            or type(marker.get("sweep")) is not int
            or type(marker.get("previous_sweep")) is not int
            or marker.get("sweep") != marker.get("previous_sweep") + 1
            or not re.fullmatch(r"[0-9a-f]{64}", marker.get("previous_snapshot_sha256") or "")
            or marker.get("policy_digest") != active.get("policy_digest")):
        raise ValueError("Sweep-start claim required for predecessorless sweep window")
    root = private_root(root)
    try:
        with ledger(root) as r:
            state = r._read(KEY)
            if state is None or encode(state.get("active")) != encode(active):
                raise ValueError("Sweep-start claim is not the active checkpoint claim")
            if (state.get("policy_digest") != active.get("policy_digest")
                    or state.get("sweep_number") != marker.get("sweep")):
                raise ValueError("Sweep-start claim policy or sweep changed")
            frozen = [item for item in (state.get("snapshots") or [])
                      if isinstance(item, dict)
                      and item.get("sweep") == marker.get("previous_sweep")]
            if len(frozen) != 1 or snapshot_digest(frozen[0]) != marker["previous_snapshot_sha256"]:
                raise ValueError("Previous sweep snapshot changed")
            result, _archive = verified(root, r, state, now=now)
    except ValueError:
        raise
    except (KeyError, TypeError, OSError, sqlite3.Error) as error:
        raise ValueError("Sweep-start claim required for predecessorless sweep window") from error
    sweeps = result.get("sweeps") or []
    last = sweeps[-1] if sweeps else None
    if (last is None or last.get("sweep") != marker.get("previous_sweep")
            or not last.get("terminal")
            or last.get("page_hashes") != frozen[0].get("page_hashes")
            or last.get("unique_products") != frozen[0].get("unique_products")
            or last.get("pages") != frozen[0].get("pages")):
        raise ValueError("Previous sweep evidence changed")
    return marker["previous_snapshot_sha256"]


def window_key(number):
    return {"pk": {"S": "OBSERVED#STORE#1"}, "sk": {"S": f"WINDOW#{number:04d}"}}


def verified(root, r, state, *, now):
    archive = Path(state["archive"])
    info = archive.lstat()
    if (archive.is_symlink() or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1
            or (info.st_dev, info.st_ino) != (state["archive_device"], state["archive_inode"])):
        raise ValueError("Archive identity changed")
    windows = []
    for n in range(1, state["windows"]+1):
        receipt = r._read(window_key(n))
        if receipt is None or receipt["state"] != "adopted":
            raise ValueError("Window receipt missing or unresolved")
        directory = root/receipt["directory"]
        if directory.parent != root or directory.is_symlink():
            raise ValueError("Window outside coordinator root")
        windows.append(directory)
    if not windows:
        return None, None
    with closing(sqlite3.connect(archive.as_uri()+"?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Archive integrity failure")
        result = audit(db, windows, now=datetime.fromtimestamp(now, timezone.utc))
        archive_counts = {
            "pages": db.execute("SELECT COUNT(*) FROM pages").fetchone()[0],
            "observations": db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],
            "identities": db.execute("SELECT COUNT(DISTINCT id) FROM observations").fetchone()[0],
            "first_at": db.execute("SELECT MIN(at) FROM pages").fetchone()[0],
            "last_at": db.execute("SELECT MAX(at) FROM pages").fetchone()[0],
        }
    if (result["pages_archived"] != state["pages_completed"]
            or result["unique_products_observed"] != state["unique_products"]
            or result["next_page"] != state["next_page"]):
        raise ValueError("Checkpoint differs from reverified census")
    frozen = state.get("snapshots") or []
    if frozen:
        by_sweep = {item.get("sweep"): item for item in result.get("sweeps") or []}
        for snapshot in frozen:
            entry = by_sweep.get(snapshot.get("sweep")) if isinstance(snapshot, dict) else None
            if (entry is None or not entry.get("terminal")
                    or entry.get("page_hashes") != snapshot.get("page_hashes")
                    or entry.get("unique_products") != snapshot.get("unique_products")
                    or entry.get("pages") != snapshot.get("pages")):
                raise ValueError("Frozen snapshot differs from audited sweep")
    return result, archive_counts


DELTA_COUNT_FIELDS = ("new", "removed", "modified", "unchanged", "previous",
                      "current", "duplicates_collapsed", "excluded_non_host")
HISTORY_COUNT_FIELDS = ("new", "updated", "unchanged", "duplicates")
FLOOR_SCHEMA = "bakata-census-policy-floor-v1"
POLICY_HISTORY_STATE = 16
POLICY_HISTORY_FLOOR = 128
FLOOR_LIMIT = 65536
# Checkpoint fields that may carry catalog identities/values. Their public
# projection is aggregate-only; the private values stay in the checkpoint.
PRIVATE_STATE_FIELDS = ("last_delta", "last_history", "snapshots")


def _aggregate_counts(value, fields, *, label):
    if not isinstance(value, dict):
        raise ValueError(f"Invalid private {label}")
    result = {}
    for name in fields:
        count = value.get(name)
        if type(count) is not int or count < 0:
            raise ValueError(f"Invalid private {label}")
        result[name] = count
    return result


def public_delta(delta):
    """Aggregate-only projection of a private snapshot delta; never identities.

    The comparator result (external ids, old/new field values, titles, SKUs,
    warehouses) remains private in the checkpoint and window receipt. stdout,
    the journal, status and reconciliation output receive only these counts.
    """
    if delta is None:
        return None
    if not isinstance(delta, dict) or delta.get("schema") != DELTA_SCHEMA:
        raise ValueError("Invalid private delta")
    return {"schema": DELTA_SCHEMA,
            "previous_complete": bool(delta.get("previous_complete")),
            "current_complete": bool(delta.get("current_complete")),
            "absence_assessed": bool(delta.get("absence_assessed")),
            "counts": _aggregate_counts(delta.get("counts"), DELTA_COUNT_FIELDS,
                                        label="delta")}


def public_history(history):
    """Aggregate-only projection of per-window history counts."""
    if history is None:
        return None
    counts = _aggregate_counts(history, HISTORY_COUNT_FIELDS, label="history")
    return {**counts, "absence_assessed": bool(history.get("absence_assessed"))}


def public_snapshots(snapshots):
    """Frozen snapshot descriptors reduced to counts and page digests."""
    result = []
    for item in snapshots or []:
        if (not isinstance(item, dict) or item.get("schema") != SNAPSHOT_SCHEMA
                or type(item.get("sweep")) is not int or item["sweep"] < 1
                or type(item.get("pages")) is not int or item["pages"] < 0
                or type(item.get("unique_products")) is not int
                or item["unique_products"] < 0
                or item.get("terminal") is not True
                or not isinstance(item.get("page_hashes"), list)
                or any(not isinstance(digest, str)
                       or not re.fullmatch(r"[0-9a-f]{64}", digest)
                       for digest in item["page_hashes"])):
            raise ValueError("Invalid private snapshot descriptor")
        result.append({"schema": SNAPSHOT_SCHEMA, "sweep": item["sweep"],
                       "pages": item["pages"],
                       "unique_products": item["unique_products"],
                       "page_hashes": list(item["page_hashes"]),
                       "terminal": True})
    return result


def _policy_entry(value):
    """One consumed policy admission: sequence, canonical digest, approval."""
    if (not isinstance(value, dict)
            or set(value) != {"sequence", "digest", "approval_ref"}
            or type(value["sequence"]) is not int or value["sequence"] < 1
            or not isinstance(value["digest"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["digest"])
            or not isinstance(value["approval_ref"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value["approval_ref"])):
        raise ValueError("Invalid policy admission entry")
    return {"sequence": value["sequence"], "digest": value["digest"],
            "approval_ref": value["approval_ref"]}


def _policy_history(state):
    history = state.get("policy_history")
    if history is None:
        return []
    if not isinstance(history, list) or len(history) > POLICY_HISTORY_STATE:
        raise ValueError("Invalid policy admission history")
    entries = [_policy_entry(item) for item in history]
    if [item["sequence"] for item in entries] != sorted(
            {item["sequence"] for item in entries}):
        raise ValueError("Policy admission history is not monotonic")
    return entries


def _committed_budget(state):
    """Budget already spent and not refundable by releasing a reservation."""
    charged = state.get("budget_charged")
    if type(charged) is not int or charged < 0:
        raise ValueError("Invalid charged budget")
    active = state.get("active")
    reserved = active.get("reserved") if isinstance(active, dict) \
        and active.get("kind") == "runtime" else 0
    if type(reserved) is not int or not 0 <= reserved <= charged:
        raise ValueError("Invalid reserved budget")
    return charged - reserved


def _policy_floor(root):
    path = Path(root)/"policy-floor.json"
    if not path.exists():
        return None
    value = json.loads(read_record(path, FLOOR_LIMIT))
    if (not isinstance(value, dict)
            or set(value) != {"schema", "sequence", "digest", "approval_ref",
                              "committed", "last_charged_at", "history"}
            or value["schema"] != FLOOR_SCHEMA
            or type(value["sequence"]) is not int or value["sequence"] < 1
            or not isinstance(value["digest"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["digest"])
            or not isinstance(value["approval_ref"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value["approval_ref"])
            or type(value["committed"]) is not int or value["committed"] < 0
            or type(value["last_charged_at"]) is not int
            or not isinstance(value["history"], list)
            or len(value["history"]) > POLICY_HISTORY_FLOOR):
        raise ValueError("Invalid policy floor")
    history = [_policy_entry(item) for item in value["history"]]
    if [item["sequence"] for item in history] != sorted(
            {item["sequence"] for item in history}):
        raise ValueError("Policy floor history is not monotonic")
    if history and history[-1]["sequence"] > value["sequence"]:
        raise ValueError("Policy floor history exceeds its sequence")
    return value


def _write_floor(root, value):
    """Atomically replace the floor; it may only move forward."""
    root = Path(root)
    if (not isinstance(value, dict) or value.get("schema") != FLOOR_SCHEMA
            or type(value.get("sequence")) is not int or value["sequence"] < 1
            or not isinstance(value.get("digest"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["digest"])
            or not isinstance(value.get("approval_ref"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value["approval_ref"])
            or type(value.get("committed")) is not int or value["committed"] < 0
            or type(value.get("last_charged_at")) is not int
            or not isinstance(value.get("history"), list)
            or len(value["history"]) > POLICY_HISTORY_FLOOR):
        raise ValueError("Invalid policy floor")
    value = dict(value, history=[_policy_entry(item) for item in value["history"]])
    previous = _policy_floor(root)
    if previous is not None:
        if (value["sequence"] < previous["sequence"]
                or value["committed"] < previous["committed"]
                or value["last_charged_at"] < previous["last_charged_at"]
                or value["history"][:len(previous["history"])] != previous["history"]):
            raise ValueError("Policy floor regression")
        if (value["sequence"] == previous["sequence"]
                and value["digest"] != previous["digest"]):
            raise ValueError("Policy floor digest changed without a new sequence")
    handle, temporary = tempfile.mkstemp(dir=root, prefix=".floor-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(encode(value).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, root/"policy-floor.json")
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def _floor_sync(root, state, *, now):
    """Advance the floor from a checkpoint that is legitimately ahead."""
    floor = _policy_floor(root)
    sequence = state.get("policy_sequence")
    if type(sequence) is not int or sequence < 0:
        raise ValueError("Invalid policy sequence")
    committed = _committed_budget(state)
    digest = state.get("policy_digest")
    approval_ref = state.get("policy_approval_ref")
    valid = (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
             and isinstance(approval_ref, str)
             and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", approval_ref))
    if floor is not None and sequence <= floor["sequence"] \
            and committed <= floor["committed"]:
        return floor
    if not valid:
        if floor is None:
            return None
        raise ValueError("Checkpoint policy missing under a durable floor")
    history = [] if floor is None else floor["history"]
    known = {item["sequence"] for item in history}
    history = history + [item for item in _policy_history(state)
                         if item["sequence"] not in known]
    history.sort(key=lambda item: item["sequence"])
    _write_floor(root, {"schema": FLOOR_SCHEMA, "sequence": sequence,
                        "digest": digest, "approval_ref": approval_ref,
                        "committed": committed,
                        "last_charged_at": max(now, 0 if floor is None else floor["last_charged_at"]),
                        "history": history[-POLICY_HISTORY_FLOOR:]})
    return None


def _policy_guard(root, r, state, *, now):
    """Reason to stop when checkpoint/clock is behind durable evidence."""
    days = state.get("budget_days") or {}
    if (not isinstance(days, dict)
            or any(not isinstance(day, str)
                   or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                   or type(count) is not int or count < 0
                   for day, count in days.items())):
        raise ValueError("Invalid budget days")
    # A UTC day before an already charged day is a regressive clock: it must
    # not reopen that day's cap nor a previous pulse. Reserved days of an
    # active claim are not yet consumed, so they are ignored until closed.
    if state.get("active") is None:
        charged_days = [day for day, count in days.items() if count]
        if charged_days and _day(now) < max(charged_days):
            return "blocked-clock-regression"
    floor = _policy_floor(root)
    if floor is not None:
        sequence = state.get("policy_sequence")
        if type(sequence) is not int or sequence < 0:
            raise ValueError("Invalid policy sequence")
        if (sequence < floor["sequence"]
                or _committed_budget(state) < floor["committed"]
                or (sequence == floor["sequence"]
                    and state.get("policy_digest") != floor["digest"])):
            return "blocked-restored-checkpoint"
        if now < floor["last_charged_at"]:
            return "blocked-clock-regression"
    # Adopted receipts beyond the checkpoint prove it was restored.
    following = r._read(window_key(state["windows"]+1))
    if following is not None and following.get("state") == "adopted":
        return "blocked-restored-checkpoint"
    archived = 0
    for number in range(1, state["windows"]+1):
        receipt = r._read(window_key(number))
        pages = receipt.get("pages") if isinstance(receipt, dict) else None
        if type(pages) is not int or pages < 0:
            raise ValueError("Invalid window receipt")
        archived += pages
    if archived > state["budget_charged"]:
        return "blocked-restored-checkpoint"
    return None


def status(root, *, now):
    """Operational status: aggregates only, never catalog identities/values."""
    root = private_root(root)
    with ledger(root) as r:
        state = r._read(KEY)
        if state is None or state.get("schema") != "bakata-real-census-checkpoint-v1":
            raise ValueError("Missing real census checkpoint")
        result, archive = verified(root, r, state, now=now)
        public = {key: value for key, value in state.items()
                  if key not in PRIVATE_STATE_FIELDS}
        public["delta"] = public_delta(state.get("last_delta"))
        public["last_history"] = public_history(state.get("last_history"))
        public["snapshots"] = public_snapshots(state.get("snapshots"))
        return {**public, "audit": result, "archive": archive,
                "coverage_verified": False, "provider_total_verified": False,
                "global_snapshot": False, "provider_calls_this_execution": 0}


def window_history(root, r, state, limit=MAX_HISTORY):
    """Bounded adopted-window receipts; missing fields remain unknown."""
    rows = []
    for n in range(max(1, state["windows"]-limit+1), state["windows"]+1):
        receipt = r._read(window_key(n))
        if receipt is None or receipt.get("state") != "adopted":
            raise ValueError("Window receipt missing or unresolved")
        rows.append({"window": n, "run": receipt.get("run"), "kind": receipt.get("kind"),
                     "pages": receipt.get("pages"), "products": receipt.get("products"),
                     "captured_at": receipt.get("captured_at"),
                     "reader_state": receipt.get("reader_state"),
                     "aws_services": receipt.get("aws_services")})
    return rows


def metrics(state, archive=None, history=(), *, reference=REFERENCE_TOTAL):
    """Derived progress from durable records only; never a provider total."""
    archive = archive or {}
    def count(name):
        value = state.get(name)
        return value if type(value) is int and value >= 0 else None
    discovered = count("unique_products")
    observations = archive.get("observations") if type(archive.get("observations")) is int else None
    identities = archive.get("identities") if type(archive.get("identities")) is int else None
    repeated = (observations-identities if observations is not None and identities is not None
                and observations >= identities else None)
    pending = max(reference-discovered, 0) if discovered is not None else None
    speed = eta = basis = None
    first_at, last_at = archive.get("first_at"), archive.get("last_at")
    if observations and isinstance(first_at, str) and isinstance(last_at, str):
        try:
            elapsed = (datetime.fromisoformat(last_at.replace("Z", "+00:00"))
                       - datetime.fromisoformat(first_at.replace("Z", "+00:00"))).total_seconds()
        except (ValueError, TypeError):
            elapsed = 0
        if elapsed >= 60:
            rate = observations/elapsed
            speed = round(rate*3600, 2)
            goal = state.get("authorized_goal")
            if type(goal) is int and discovered is not None and goal > discovered:
                target, basis = goal, "goal"
            else:
                target, basis = reference, "reference"
            if discovered is not None and target > discovered:
                estimate = int(round((target-discovered)/rate))
                eta = estimate if estimate <= 100*366*86400 else None
    audit = state.get("audit") if isinstance(state.get("audit"), dict) else {}
    stock_unknown = audit.get("stock_unknown") if type(audit.get("stock_unknown")) is int else None
    state_name = state.get("state")
    return {
        "discovered": discovered,
        "sweep_number": count("sweep_number") or 0,
        "sweep_complete": bool(state.get("sweep_complete")),
        "snapshots_completed": len(state.get("snapshots") or []),
        "captured_pages": count("pages_completed"),
        "captured_observations": observations,
        "new": count("history_new"),
        "updated": count("history_updated"),
        "unchanged": count("history_unchanged"),
        "pending_reference": pending,
        "failed_windows": count("errors"),
        "uncertain_windows": 1 if state.get("active") is not None else 0,
        "duplicates": count("duplicates"),
        "repeated_observations": repeated,
        "stock_unknown": stock_unknown,
        "speed_products_per_hour": speed,
        "last_checkpoint_at": (last_at if isinstance(last_at, str) else state.get("last_checkpoint_at")),
        "eta_seconds": eta,
        "eta_basis": basis,
        "next_page": state.get("next_page") if type(state.get("next_page")) is int else None,
        "state": state_name if isinstance(state_name, str) else "unknown",
        "reference_total": reference,
        "coverage_verified": False,
        "provider_total_verified": False,
        "global_snapshot": False,
    }


def snapshot(root, *, now, reference=REFERENCE_TOTAL):
    """Read-only operator status contract; no provider or commerce access."""
    root = private_root(root)
    with ledger(root) as r:
        state = r._read(KEY)
        if state is None or state.get("schema") != "bakata-real-census-checkpoint-v1":
            raise ValueError("Missing real census checkpoint")
        result, archive = verified(root, r, state, now=now)
        history = window_history(root, r, state)
        capture = metrics({**state, "audit": result}, archive, history, reference=reference)
        reader = "unknown"
        services = {name: "unknown" for name in STATUS_AWS_SERVICES}
        for item in reversed(history):
            if item["reader_state"] == "reader-disabled-verified":
                reader = "disabled-verified"
            for name in item["aws_services"] or []:
                if name in services:
                    services[name] = "verified"
        return {"schema": STATUS_SCHEMA, "published_at": now,
                "source_sha": state.get("source_sha"),
                "capture": capture, "history": history,
                "components": {"reader": reader, "aws": services}}


def adopt_pilot(root, pilot_path, *, now):
    """Adopt archived BIF-01 evidence, never reissue a consumed reader page."""
    root = private_root(root)
    with _lock(root), ledger(root) as r, closing(PilotLedger(Path(pilot_path), read_only=True)) as pilot:
        state = r._read(KEY)
        if state is None or state["windows"] or state["active"] is not None:
            raise ValueError("Historical seed requires a pristine census checkpoint")
        s = pilot.status()
        if (s["store"] != "1" or s["state"] not in ("pilot-limit", "terminal-page-observed")
                or s["next_page"] != s["last"]+1 or not 1 <= s["last"] <= 3):
            raise ValueError("Closed dedicated-reader pilot required")
        rows = pilot.db.execute(
            "SELECT page,reserved_at,state,raw,sha,rows FROM pages ORDER BY page"
        ).fetchall()
        if len(rows) != s["last"] or [row["page"] for row in rows] != list(range(1, s["last"]+1)):
            raise ValueError("Incomplete pilot page sequence")
        plan = policy(s["run"], s["store"], 1, s["last"], s["until"],
                      s["operator"], s["source_ref"])
        claim = dict(state, state="adopting", active={"kind": "historical-seed", "run": s["run"]})
        r._txn(r._put(KEY, state, claim))
        directory = root/"window-0001"
        directory.mkdir(mode=0o700)
        durable(directory/"run.json", encode(plan).encode())
        hashes = []
        for row in rows:
            raw = row["raw"]
            if (row["state"] != "archived" or not isinstance(raw, bytes)
                    or hashlib.sha256(raw).hexdigest() != row["sha"]):
                raise ValueError("Pilot evidence not archived or changed; claim retained")
            page = row["page"]
            durable(directory/f"attempt-{page:03d}.json",
                    encode({"run": s["run"], "page": page, "at": row["reserved_at"]}).encode())
            durable(directory/f"page-{page:03d}.json", raw)
            hashes.append(row["sha"])
        with closing(sqlite3.connect(Path(state["archive"]).as_uri()+"?mode=ro", uri=True)) as db:
            result = audit(db, [directory], now=datetime.fromtimestamp(now, timezone.utc))
        receipt = {"state": "adopted", "directory": directory.name, "kind": "historical-seed",
                   "run": s["run"], "pages": len(rows), "page_hashes": hashes,
                   "pilot_ledger": str(pilot.path),
                   "provider_calls_this_execution": 0, "original_requests": len(rows)}
        updated = dict(state, windows=1, state=result["state"], active=None,
                       next_page=result["next_page"], pages_completed=result["pages_archived"],
                       unique_products=result["unique_products_observed"],
                       requests_observed=len(rows), budget_charged=len(rows),
                       budget_days=_days([row["reserved_at"] for row in rows]),
                       **_adopted_sweep_fields(result, now=now))
        r._txn(r._put(window_key(1), None, receipt), r._put(KEY, claim, updated))
    return status(root, now=now)


def _freeze_sweep(descriptor, *, now):
    """Freeze a terminal-observed sweep descriptor; partial sweeps never freeze."""
    if not isinstance(descriptor, dict) or not descriptor.get("terminal"):
        raise ValueError("Only a terminal-observed sweep can be frozen as a snapshot")
    return {"schema": SNAPSHOT_SCHEMA, "sweep": descriptor["sweep"],
            "pages": descriptor["pages"],
            "unique_products": descriptor["unique_products"],
            "page_hashes": list(descriptor["page_hashes"]),
            "first_at": descriptor.get("first_at"),
            "last_at": descriptor.get("last_at"), "terminal": True,
            "frozen_at": int(now)}


def _adopted_sweep_fields(result, *, now):
    sweeps = result.get("sweeps") or []
    last = sweeps[-1] if sweeps else None
    terminal = bool(last and last.get("terminal"))
    return {"sweep_number": 1 if sweeps else 0, "sweep_complete": terminal,
            "snapshots": [_freeze_sweep(last, now=now)] if terminal else [],
            "last_delta": None}


def snapshot_digest(descriptor):
    """Canonical digest of a frozen snapshot descriptor."""
    return hashlib.sha256(encode(descriptor).encode()).hexdigest()


def snapshot_rows(db, descriptor):
    """Observations bound to THIS sweep's pages (by hash join), never latest.

    Every frozen page hash must be present in the bridge archive; rows are
    marked with the host plane (``v2``) because bridge pages are archived by
    the dedicated host reader and published as v2 frames.
    """
    hashes = list(descriptor.get("page_hashes") or [])
    if not hashes:
        return []
    found = set()
    joined = []
    for start in range(0, len(hashes), 500):  # stay below SQLite variable caps
        chunk = hashes[start:start+500]
        placeholders = ",".join("?" for _ in chunk)
        found.update(row[0] for row in db.execute(
            f"SELECT sha FROM pages WHERE sha IN ({placeholders})", chunk))
        joined.extend(db.execute(
            f"""SELECT o.id,o.at,o.payload FROM page_rows r JOIN observations o
                ON (r.store,r.id,r.at)=(o.store,o.id,o.at)
                WHERE r.sha IN ({placeholders})""", chunk).fetchall())
    if found != set(hashes):
        raise ValueError("Snapshot pages missing from bridge archive")
    joined.sort(key=lambda row: (row[1], len(row[0]), row[0]))
    return [{"external_id": ident, "observed_at": at, "plane": HOST_PLANE,
             "payload": json.loads(payload)} for ident, at, payload in joined]


def _normalized_price(value):
    # "7000.00" == "7000" == Decimal("7000"); never rounds beyond input form.
    try:
        return format(Decimal(value).normalize(), "f")
    except (InvalidOperation, ValueError, TypeError) as error:
        raise ValueError("Invalid raw price") from error


def _at_key(value):
    if value is None:
        return ""
    if type(value) is int:
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    text = str(value)
    return text[:-1] + "+00:00" if text.endswith("Z") else text


def _observation_parts(row):
    if not isinstance(row, dict):
        raise ValueError("Observation must be a mapping")
    payload = row.get("payload")
    if not isinstance(payload, dict):
        payload = {field: row[field] for field in SNAPSHOT_FIELDS if field in row}
    if set(payload) != set(SNAPSHOT_FIELDS):
        raise ValueError("Exact 9-field observation required")
    identity = payload["external_id"]
    if not isinstance(identity, str) or not re.fullmatch(r"[1-9][0-9]{0,29}", identity):
        raise ValueError("Invalid observation identity")
    observed_at = None
    for key in ("observed_at", "at", "captured_at"):
        if row.get(key) is not None:
            observed_at = row[key]
            break
    return identity, observed_at, payload, row.get("plane")


def _observation_digest(payload):
    normalized = {}
    for field in SNAPSHOT_FIELDS:
        value = payload[field]
        if field in PRICE_FIELDS and value is not None:
            value = _normalized_price(value)
        normalized[field] = value
    return hashlib.sha256(encode(normalized).encode()).hexdigest(), normalized


def _latest_by_identity(rows, *, label):
    """Dedup by identity; latest observed_at wins; conflicts never collapse.

    Rows collapsing only when (identity, observed_at, normalized digest) are
    identical. Same (identity, observed_at) with a different digest is an
    explicit conflict error. Rows carrying a non-host ``plane`` marker are
    excluded from the exact delta (D9: only host v2 observations count);
    unmarked bridge rows are host rows by construction (snapshot_rows).
    """
    latest = {}
    seen = {}
    collapsed = 0
    excluded = 0
    for row in rows or []:
        identity, observed_at, payload, plane = _observation_parts(row)
        if plane is not None and plane != HOST_PLANE:
            excluded += 1
            continue
        digest, normalized = _observation_digest(payload)
        key = (identity, _at_key(observed_at))
        if key in seen:
            if seen[key] != digest:
                raise ValueError(
                    f"Conflicting {label} observations at the same observed_at")
            collapsed += 1
            continue
        seen[key] = digest
        entry = (_at_key(observed_at), payload, normalized, digest)
        current = latest.get(identity)
        if current is None or entry[0] > current[0]:
            latest[identity] = entry
    return latest, collapsed, excluded


def _identity_sort(identities):
    # Canonical decimal strings without leading zeros: length, then lexical.
    return sorted(identities, key=lambda value: (len(value), value))


def compare_snapshots(previous, current, *, previous_complete=False, current_complete=False):
    """Exact delta latest(S0) vs latest(S1), by identity (P3).

    Classification is by external identity only (never page position or
    offset). ``removed`` and absence assessment require BOTH sweeps complete
    (terminal observed and frozen); otherwise identities only in the
    previous snapshot are reported as ``unassessed_absences``, never as
    deletions. Price equality uses Decimal normalization ("7000.00" ==
    "7000"), matching research_local_history.changed() semantics for
    base_price/suggested_price; a normalized-digest equality is unchanged.
    """
    before, before_collapsed, before_excluded = _latest_by_identity(
        previous, label="previous snapshot")
    after, after_collapsed, after_excluded = _latest_by_identity(
        current, label="current snapshot")
    absence = bool(previous_complete and current_complete)
    new_ids = _identity_sort(set(after) - set(before))
    only_before = _identity_sort(set(before) - set(after))
    modified = []
    unchanged = 0
    for identity in _identity_sort(set(before) & set(after)):
        _old_at, old_payload, old_norm, old_digest = before[identity]
        _new_at, new_payload, new_norm, new_digest = after[identity]
        if old_digest == new_digest:
            unchanged += 1
            continue
        fields = [field for field in SNAPSHOT_FIELDS
                  if old_norm[field] != new_norm[field]]
        detail = {field: {"old": old_payload[field], "new": new_payload[field]}
                  for field in fields}
        entry = {"external_id": identity, "changed_fields": fields,
                 "fields": detail}
        price = {field: detail[field] for field in fields if field in PRICE_FIELDS}
        if price:
            entry["price_changes"] = price
        if "simple_stock" in detail:
            entry["stock_changes"] = {"simple_stock": detail["simple_stock"]}
        modified.append(entry)
    removed = only_before if absence else []
    counts = {"new": len(new_ids), "removed": len(removed),
              "modified": len(modified), "unchanged": unchanged,
              "previous": len(before), "current": len(after),
              "duplicates_collapsed": before_collapsed + after_collapsed,
              "excluded_non_host": before_excluded + after_excluded}
    return {"schema": DELTA_SCHEMA,
            "previous_complete": bool(previous_complete),
            "current_complete": bool(current_complete),
            "absence_assessed": absence,
            "new": new_ids, "removed": removed,
            "unassessed_absences": [] if absence else only_before,
            "modified": modified, "unchanged": unchanged,
            "counts": counts,
            "duplicates_collapsed": counts["duplicates_collapsed"],
            "excluded_non_host": counts["excluded_non_host"]}


def compare_observations(previous, current):
    """Per-window history counts (legacy _finalize semantics, P3 dedup core).

    Reuses existing history semantics without treating fixture rounds as
    real: exact duplicates collapse (counted), conflicting duplicates at
    one observed_at raise, Decimal-equal prices are unchanged. A bounded
    or partial window cannot establish supplier deletions/absence.
    """
    before, _, _ = _latest_by_identity(previous, label="previous window")
    after, collapsed, _ = _latest_by_identity(current, label="current window")
    result = {"new": 0, "updated": 0, "unchanged": 0, "duplicates": collapsed}
    for identity, entry in after.items():
        if identity not in before:
            result["new"] += 1
        elif entry[3] != before[identity][3]:
            result["updated"] += 1
        else:
            result["unchanged"] += 1
    return {**result, "absence_assessed": False}


def mode_policy(data, *, now):
    """Validated separate policy modes; approval is never inferred from mode."""
    expected = {"schema", "mode", "approved", "store", "interval_seconds", "pages_per_window",
                "max_requests_per_day", "total_request_budget", "max_catalog_page",
                "valid_until", "approval_ref", "goal_unique_products"}
    if set(data) != expected or data["schema"] != "bakata-real-census-policy-v2":
        raise ValueError("Unexpected modal census policy")
    mode = data["mode"]
    if mode not in ("initial", "maintenance"):
        raise ValueError("Explicit initial or maintenance mode required")
    if data["approved"] is not True:
        return None
    ints = ("interval_seconds", "pages_per_window", "max_requests_per_day",
            "total_request_budget", "max_catalog_page", "valid_until")
    if any(type(data[k]) is not int for k in ints):
        raise ValueError("Invalid numeric authorization")
    if mode == "initial":
        valid = (data["interval_seconds"] == 300 and data["pages_per_window"] == MAX_WINDOW
                 and 10 <= data["max_requests_per_day"] <= 2880
                 and data["max_requests_per_day"] <= data["total_request_budget"] <= 20160
                 and type(data["goal_unique_products"]) is int
                 and 1 <= data["goal_unique_products"] <= 20000)
    else:
        valid = (MIN_INTERVAL <= data["interval_seconds"] <= MAX_INTERVAL
                 and 1 <= data["pages_per_window"] <= MAX_WINDOW
                 and data["pages_per_window"] <= data["max_requests_per_day"] <= 40
                 and data["max_requests_per_day"] <= data["total_request_budget"] <= 280
                 and data["goal_unique_products"] is None)
    if (not valid or data["store"] != "1" or not 1 <= data["max_catalog_page"] <= 2000
            or not now < data["valid_until"] <= now+7*86400
            or not isinstance(data["approval_ref"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["approval_ref"])):
        raise ValueError("Expired, missing or excessive modal authorization")
    return data


def read_policy(path, *, now):
    path = Path(path)
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 8192):
        raise ValueError("Root-only explicit census policy required")
    data = json.loads(read_record(path, 8192))
    if data.get("schema") == "bakata-real-census-policy-v2":
        return mode_policy(data, now=now)
    expected = {"schema", "approved", "store", "interval_seconds", "pages_per_window",
                "max_requests_per_day", "total_request_budget", "max_catalog_page",
                "valid_until", "approval_ref"}
    if set(data) != expected or data["schema"] != "bakata-real-census-policy-v1":
        raise ValueError("Unexpected census policy")
    if data["approved"] is not True:
        return None
    ints = ("interval_seconds", "pages_per_window", "max_requests_per_day",
            "total_request_budget", "max_catalog_page", "valid_until")
    if (any(type(data[k]) is not int for k in ints) or data["store"] != "1"
            or not MIN_INTERVAL <= data["interval_seconds"] <= MAX_INTERVAL
            or not 1 <= data["pages_per_window"] <= MAX_WINDOW
            or not data["pages_per_window"] <= data["max_requests_per_day"] <= 40
            or not data["max_requests_per_day"] <= data["total_request_budget"] <= 280
            or not 1 <= data["max_catalog_page"] <= 2000
            or not now < data["valid_until"] <= now+7*86400
            or not isinstance(data["approval_ref"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["approval_ref"])):
        raise ValueError("Expired, missing or excessive recurrent authorization")
    return data


def _day(now):
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def _days(times):
    result = {}
    for at in times:
        day = _day(at)
        result[day] = result.get(day, 0)+1
    return result


def _plan_from_ledger(pilot):
    s = pilot.status()
    return policy(s["run"], s["store"], s.get("first", 1), s["last"],
                  s["until"], s["operator"], s["source_ref"])


def materialize_window(directory, pilot):
    """Only immutable archived evidence; never call a transport or retry a page."""
    s = pilot.status()
    if s["state"] not in ("pilot-limit", "terminal-page-observed", "window-sealed"):
        raise ValueError("Close/reconcile the runtime before publishing its checkpoint")
    rows = pilot.db.execute("SELECT * FROM pages ORDER BY page").fetchall()
    if (not rows or [r["page"] for r in rows] != list(range(s.get("first", 1), s["next_page"]))
            or any(r["state"] != "archived" or hashlib.sha256(r["raw"]).hexdigest() != r["sha"] for r in rows)):
        raise ValueError("Uncertain or changed page; never skip it")
    plan_raw = encode(_plan_from_ledger(pilot)).encode()
    plan_path = directory/"run.json"
    if os.path.lexists(plan_path):
        if read_record(plan_path, 8192) != plan_raw:
            raise ValueError("Reserved plan changed")
    else:
        durable(plan_path, plan_raw)
    for row in rows:
        durable(directory/f"attempt-{row['page']:03d}.json",
                encode({"run": s["run"], "page": row["page"], "at": row["reserved_at"]}).encode())
        durable(directory/f"page-{row['page']:03d}.json", row["raw"])
    if s["state"] == "window-sealed":
        durable(directory/"closed.json", encode(pilot.seal_window()).encode())


def _historical_audit(archive, directories, *, now):
    with closing(sqlite3.connect(Path(archive).as_uri()+"?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Historical archive integrity failure")
        return audit(db, directories, now=datetime.fromtimestamp(now, timezone.utc))


def _historical_snapshot(directories):
    """Read only the bounded, canonical records already admitted by audit."""
    snapshots = []
    total_bytes = 0
    for directory in directories:
        source = Path(directory)
        raw = read_record(source/"run.json", 8192)
        plan = json.loads(raw)
        if plan != policy(plan["run"], plan["store"], plan["first"], plan["last"],
                          plan["until"], plan["operator"], plan["source_ref"]):
            raise ValueError("Invalid historical snapshot plan")
        records = {"run.json": raw}
        hashes, times = [], []
        for page in range(plan["first"], plan["last"]+1):
            path = source/f"page-{page:03d}.json"
            marker = source/f"attempt-{page:03d}.json"
            if not os.path.lexists(path):
                if os.path.lexists(marker):
                    raise ValueError("Uncertain historical reservation")
                break
            page_raw = read_record(path, MAX_BYTES)
            attempt_raw = read_record(marker, 8192)
            records[path.name] = page_raw
            records[marker.name] = attempt_raw
            hashes.append(hashlib.sha256(page_raw).hexdigest())
            times.append(json.loads(attempt_raw)["at"])
        close = source/"closed.json"
        if os.path.lexists(close):
            records[close.name] = read_record(close, 8192)
        total_bytes += sum(len(value) for value in records.values())
        if total_bytes > MAX_SEED_BYTES:
            raise ValueError("Historical snapshot exceeds bounded adoption size")
        snapshots.append((plan, records, hashes, times))
    return snapshots


def _verify_final_seed(pilot, snapshot, result, *, now):
    plan, records, hashes, times = snapshot
    state = pilot.status()
    rows = pilot.db.execute("SELECT * FROM pages ORDER BY page").fetchall()
    if (_plan_from_ledger(pilot) != plan or plan["store"] != "1"
            or state["state"] not in ("pilot-limit", "terminal-page-observed")
            or not rows or len(rows) != len(hashes)
            or [row["page"] for row in rows] != list(range(plan["first"], state["next_page"]))
            or (state["state"] == "pilot-limit" and state["next_page"] != plan["last"]+1)
            or "closed.json" in records):
        raise ValueError("Exact final closed seed ledger required")
    for row, digest, reserved_at in zip(rows, hashes, times):
        raw = records[f"page-{row['page']:03d}.json"]
        at, page = decode(raw, datetime.fromtimestamp(now, timezone.utc))
        if (row["state"] != "archived" or row["raw"] != raw
                or row["sha"] != digest or row["reserved_at"] != reserved_at
                or row["rows"] != len(page["rows"])
                or row["captured_at"] != int(datetime.fromisoformat(at).timestamp())):
            raise ValueError("Final seed ledger differs from audited evidence")
    if (state["last_at"] != rows[-1]["captured_at"]
            or (state["state"] == "terminal-page-observed") != (result["state"] == "terminal-page-observed")
            or (result["next_page"] is not None and state["next_page"] != result["next_page"])):
        raise ValueError("Final seed boundary mismatch")
    # Empty terminal pages retain the preceding ID; compare the last nonempty
    # row in the final window when present. Audit checks the global ordering.
    for row in reversed(rows):
        _, page = decode(row["raw"], datetime.fromtimestamp(now, timezone.utc))
        if page["rows"]:
            if state["last_id"] != page["rows"][-1]["external_id"]:
                raise ValueError("Final seed ID mismatch")
            break


def adopt_windows(root, directories, pilot_path, *, now):
    """Adopt an audited closed traversal; never replay or repair source evidence."""
    root = private_root(root)
    directories = tuple(Path(p) for p in directories)
    with _lock(root), ledger(root) as r, closing(PilotLedger(Path(pilot_path), read_only=True)) as pilot:
        state = r._read(KEY)
        if (state is None or state["windows"] or state["active"] is not None
                or not directories or state["requests_observed"] or state["requests_new"]
                or state["budget_charged"]):
            raise ValueError("Pristine checkpoint and explicit ordered seed windows required")
        verified(root, r, state, now=now)  # revalidate the pinned archive inode
        if any(os.path.lexists(root/f"window-{n:04d}") for n in range(1, len(directories)+1)):
            raise ValueError("Existing seed destination; never overwrite evidence")
        result = _historical_audit(state["archive"], directories, now=now)
        snapshots = _historical_snapshot(directories)
        _verify_final_seed(pilot, snapshots[-1], result, now=now)
        if sum(len(s[2]) for s in snapshots) != result["pages_archived"]:
            raise ValueError("Seed inventory differs from audit")
        claim = dict(state, active={"kind": "historical-traversal"}, state="adopting")
        r._txn(r._put(KEY, state, claim))
        operations, times, copied = [], [], []
        for n, (plan, records, hashes, attempts) in enumerate(snapshots, 1):
            directory = root/f"window-{n:04d}"
            directory.mkdir(mode=0o700)
            for name, raw in records.items():
                durable(directory/name, raw)
            copied.append(directory)
            times.extend(attempts)
            receipt = {"state": "adopted", "kind": "historical-seed", "directory": directory.name,
                       "run": plan["run"], "pages": len(hashes), "page_hashes": hashes,
                       "pilot_ledger": str(pilot.path) if n == len(directories) else None}
            operations.append(r._put(window_key(n), None, receipt))
        # Re-audit the actual durable copies before advancing the checkpoint.
        # On failure the active adoption claim persists for manual review.
        if (_historical_snapshot(copied) != snapshots
                or _historical_audit(state["archive"], copied, now=now) != result
                or _historical_snapshot(directories) != snapshots):
            raise ValueError("Historical source or durable copy changed")
        updated = dict(state, windows=len(directories), active=None, state=result["state"],
                       next_page=result["next_page"], pages_completed=result["pages_archived"],
                       unique_products=result["unique_products_observed"], requests_observed=len(times),
                       budget_charged=len(times), budget_days=_days(times),
                       **_adopted_sweep_fields(result, now=now))
        r._txn(*operations, r._put(KEY, claim, updated))
    return status(root, now=now)


def _finalize(root, r, claim, *, adapter, read_only, now):
    """Re-read the actual ledger/archive, never trust executor-reported counts."""
    current = r._read(KEY)
    if (current is None
            or current.get("policy_sequence") != claim.get("policy_sequence")
            or current.get("policy_digest") != claim.get("policy_digest")):
        raise ValueError("Checkpoint authority changed during the window")
    active = claim["active"]
    directory = root/active["directory"]
    plan = json.loads(read_record(directory/"run.json", 8192))
    if plan != active["plan"]:
        raise ValueError("Claimed authorization changed")
    receipt = json.loads(read_record(directory/"runtime-receipt.json", 8192))
    path = Path(receipt["pilot_ledger"])
    if path.resolve() != path or root not in path.parents:
        raise ValueError("Runtime ledger outside private coordinator root")
    with closing(PilotLedger(path)) as pilot:
        if (_plan_from_ledger(pilot) != plan or pilot.status()["state"] not in
                ("pilot-limit", "terminal-page-observed") or receipt["reader_state"] != "reader-disabled-verified"
                or receipt["egress_closed"] is not True):
            raise ValueError("Runtime not independently closed/reconciled")
        rows = pilot.db.execute("SELECT * FROM pages ORDER BY page").fetchall()
        if (not rows or [row["page"] for row in rows] != list(range(plan["first"], pilot.status()["next_page"]))
                or any(row["state"] != "archived" or
                    read_record(directory/f"page-{row['page']:03d}.json", 262144) != row["raw"]
                    or hashlib.sha256(row["raw"]).hexdigest() != row["sha"] for row in rows)):
            raise ValueError("Uncertain page or changed runtime evidence")
        attempts = [row["reserved_at"] for row in rows]
        if any(not active["started_at"] <= at < plan["until"] for at in attempts):
            raise ValueError("Request outside charged window")
        hashes = [row["sha"] for row in rows]
    windows = [root/r._read(window_key(n))["directory"] for n in range(1, claim["windows"]+1)]
    with closing(sqlite3.connect(Path(claim["archive"]).as_uri()+"?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Archive integrity failure")
        result = audit(db, windows+[directory], now=datetime.fromtimestamp(now, timezone.utc))
        current, previous = [], []
        for row in rows:
            at, page = decode(row["raw"], datetime.fromtimestamp(now, timezone.utc))
            for product in page["rows"]:
                current.append(product)
                old = db.execute("SELECT payload FROM observations WHERE store=? AND id=? AND at<? ORDER BY at DESC LIMIT 1",
                                 ("1", product["external_id"], at)).fetchone()
                if old:
                    previous.append(json.loads(old[0]))
        # P2/P3: freeze only a terminal-observed sweep, bound to its own
        # pages; goal/budget stops before terminal freeze nothing. The
        # snapshot delta (previous frozen vs this frozen) is computed here,
        # in memory, from sweep-joined bridge rows; no commercial writes.
        sweeps = result.get("sweeps") or []
        current_sweep = sweeps[-1] if sweeps else None
        sweep_number = claim.get("sweep_number") or (current_sweep or {}).get("sweep") or 1
        snapshots_frozen = list(claim.get("snapshots") or [])
        delta = claim.get("last_delta")
        frozen = None
        sweep_complete = False
        if current_sweep is not None and current_sweep.get("terminal"):
            if current_sweep.get("sweep") != sweep_number:
                raise ValueError("Sweep numbering differs from audit")
            frozen = _freeze_sweep(current_sweep, now=now)
            snapshots_frozen = sorted(
                [item for item in snapshots_frozen if item.get("sweep") != sweep_number]
                + [frozen], key=lambda item: item.get("sweep", 0))
            sweep_complete = True
            if len(snapshots_frozen) >= 2:
                delta = compare_snapshots(
                    snapshot_rows(db, snapshots_frozen[-2]),
                    snapshot_rows(db, frozen),
                    previous_complete=True, current_complete=True)
    history = compare_observations(previous, current)
    if not read_only:
        durable(directory/"publication-attempt.json", encode({"page_hashes": hashes}).encode())
    publication = adapter.verify_publication(directory, hashes) if read_only else adapter.publish(directory, hashes)
    if publication != {"state": "intelligence-verified", "page_hashes": hashes, "products": len(current)}:
        raise ValueError("Exact Intelligence readback required before advancing checkpoint")
    charges = dict(claim["budget_days"])
    for day in active["charged_days"]:
        charges[day] -= active["reserved"]
    for day, count in _days(attempts).items():
        charges[day] = charges.get(day, 0)+count
    adopted = {"state": "adopted", "kind": "runtime", "directory": directory.name,
               "run": plan["run"], "pages": len(rows), "page_hashes": hashes,
               "products": len(current), "captured_at": at,
               "reader_state": receipt["reader_state"],
               "aws_services": ["sts", "rolesanywhere", "scheduler"],
               "pilot_ledger": str(path), "publication": publication, "history": history,
               "sweep": sweep_number, "snapshot": frozen, "delta": delta,
               "policy_sequence": claim.get("policy_sequence")}
    target = active.get("goal_target")
    reached = target is not None and result["unique_products_observed"] >= target
    updated = dict(claim, active=None, state="goal-reached" if reached else result["state"],
                   windows=claim["windows"]+1,
                   goal_reached=reached,
                   next_page=result["next_page"], pages_completed=result["pages_archived"],
                   unique_products=result["unique_products_observed"],
                   requests_observed=claim["requests_observed"]+len(rows),
                   requests_new=claim["requests_new"]+len(rows),
                   budget_charged=claim["budget_charged"]-active["reserved"]+len(rows),
                   budget_days=charges,
                   next_due=None if reached or result["next_page"] is None else now+active["interval_seconds"],
                   sweep_number=sweep_number, sweep_complete=sweep_complete,
                   snapshots=snapshots_frozen, last_delta=delta,
                   last_history=history,
                   history_new=claim.get("history_new", 0)+history["new"],
                   history_updated=claim.get("history_updated", 0)+history["updated"],
                   history_unchanged=claim.get("history_unchanged", 0)+history["unchanged"],
                   duplicates=claim.get("duplicates", 0)+history["duplicates"],
                   last_checkpoint_at=at)
    r._txn(r._put(window_key(updated["windows"]), active, adopted), r._put(KEY, claim, updated))


def _verify_retained_stop(directory):
    from .research_live_stop import EmergencyStop, load_intent
    boundary = load_intent(Path(directory)/"live"/"egress")
    if EmergencyStop(boundary).verify() is not True:
        raise ValueError("Retained stop not verified")
    return True


def abandon_active(root, *, now, stop_verifier=_verify_retained_stop):
    """Release a claim that failed before any provider request.

    Preconditions are re-derived from disk, never trusted from a report. The
    budget stays conservatively charged and the traversal does not advance.
    """
    root = private_root(root)
    with _lock(root), ledger(root) as r:
        state = r._read(KEY)
        active = state["active"]
        if active is None or active.get("kind") != "runtime":
            raise ValueError("No active runtime claim")
        directory = root/active["directory"]
        number = state["windows"]+1
        materialized = os.path.lexists(directory)
        if materialized:
            if os.path.lexists(directory/"runtime-receipt.json"):
                raise ValueError("Runtime receipt exists; reconcile instead")
            if os.path.lexists(directory/"abandoned.json"):
                raise ValueError("Claim already abandoned")
            plan = json.loads(read_record(directory/"run.json", 8192))
        else:
            plan = active["plan"]
        if plan != active["plan"]:
            raise ValueError("Claimed authorization changed")
        archive = Path(state["archive"])
        info = archive.lstat()
        if (archive.is_symlink() or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1
                or (info.st_dev, info.st_ino) != (state["archive_device"], state["archive_inode"])):
            raise ValueError("Archive identity changed")
        if materialized:
            ledgers = list(directory.rglob("ledger.sqlite"))
            if len(ledgers) != 1:
                raise ValueError("Single pilot ledger required")
            with closing(PilotLedger(ledgers[0])) as pilot:
                pilot_state = pilot.status()
                pages = pilot.db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
            if (pages != 0 or pilot_state["state"] != "ready"
                    or pilot_state["next_page"] != plan["first"]):
                raise ValueError("Pilot advanced; never abandon captured evidence")
        if state["budget_charged"] < active["reserved"]:
            raise ValueError("Reservation was not charged")
        if materialized and stop_verifier(directory) is not True:
            raise ValueError("Retained stop not verified")
        receipt = {"schema": "bakata-census-claim-abort-v1",
                   "state": "aborted-before-provider", "run": plan["run"],
                   "first": plan["first"], "last": plan["last"],
                   "reserved": active["reserved"], "refunded_minor": 0,
                   "budget_policy": "conservative",
                   "budget_charged_before": state["budget_charged"],
                   "budget_charged_after": state["budget_charged"],
                   "checkpoint": {"next_page": state["next_page"],
                                  "pages_completed": state["pages_completed"],
                                  "unique_products": state["unique_products"]},
                   "preconditions": {"no_runtime_receipt": True, "no_pages": True,
                                     "archive_identity_verified": True,
                                     "reservation_charged": True,
                                     "retained_stop_verified": materialized,
                                     "window_directory_absent": not materialized},
                   "provider_calls": 0, "receipt_fabricated": False, "aborted_at": now}
        preserved = None
        if materialized:
            durable(directory/"abandoned.json", encode(receipt).encode())
            preserved = root/f"abandoned-{number:04d}-{now}"
            if os.path.lexists(preserved):
                raise ValueError("Abandoned evidence path exists")
            os.rename(directory, preserved)
        record = {"state": "abandoned", "kind": "runtime", "directory": directory.name,
                  "run": plan["run"], "pages": 0, "page_hashes": [],
                  "abandoned_at": now, "reason": "aborted-before-provider"}
        updated = dict(state, active=None,
                       retry_hold={"reason": "aborted-before-provider", "at": now})
        try:
            r._txn(r._put(window_key(number), active, record), r._put(KEY, state, updated))
        except BaseException:
            if preserved is not None:
                os.rename(preserved, directory)
            raise
    return {"state": "ABANDONED_BEFORE_PROVIDER", "run": plan["run"],
            "budget_charged": receipt["budget_charged_after"],
            "checkpoint": receipt["checkpoint"], "retry_hold": True,
            "evidence_directory": preserved.name if preserved is not None else None}


def clear_retry_hold(root, *, now, approval_ref):
    """Remove the retry hold after an explicit operator authorization.

    Only the hold is cleared: budget, checkpoint and captured evidence keep
    their exact values, and an active claim blocks the operation.
    """
    root = private_root(root)
    if (not isinstance(approval_ref, str)
            or re.fullmatch(r"[A-Za-z0-9._-]{1,100}", approval_ref) is None):
        raise ValueError("Explicit approval reference required")
    with _lock(root), ledger(root) as r:
        state = r._read(KEY)
        if state["active"] is not None:
            raise ValueError("Active claim must be reconciled first")
        hold = state.get("retry_hold")
        if hold is None:
            raise ValueError("No retry hold to clear")
        receipt = {"schema": "bakata-retry-hold-clear-v1", "cleared_at": now,
                   "approval_ref": approval_ref, "hold": hold,
                   "checkpoint": {"next_page": state["next_page"],
                                  "pages_completed": state["pages_completed"],
                                  "unique_products": state["unique_products"]},
                   "budget_charged": state["budget_charged"]}
        path = root/f"retry-hold-cleared-{now}.json"
        if os.path.lexists(path):
            raise ValueError("Retry hold already cleared")
        durable(path, encode(receipt).encode())
        r._txn(r._put(KEY, state, dict(state, retry_hold=None)))
    return {"state": "RETRY_HOLD_CLEARED", "approval_ref": approval_ref,
            "checkpoint": receipt["checkpoint"],
            "budget_charged": receipt["budget_charged"]}


def repair_abandoned_window(root, *, number, now, approval_ref):
    """Rebind an already-abandoned window receipt without deleting evidence.

    For windows abandoned before the receipt CAS existed: requires the
    recorded abandoned.json, the matching superseded receipt and an explicit
    approval reference. Budget and checkpoint numbers never change.
    """
    root = private_root(root)
    if type(number) is not int or not 1 <= number <= 2000:
        raise ValueError("Exact window number required")
    if (not isinstance(approval_ref, str)
            or re.fullmatch(r"[A-Za-z0-9._-]{1,100}", approval_ref) is None):
        raise ValueError("Explicit approval reference required")
    with _lock(root), ledger(root) as r:
        state = r._read(KEY)
        if state["active"] is not None:
            raise ValueError("Active claim must be reconciled first")
        directory = root/f"window-{number:04d}"
        abandoned_path = directory/"abandoned.json"
        evidence_path = directory/"abandoned-repair.json"
        abandoned = json.loads(read_record(abandoned_path, 8192))
        if (not isinstance(abandoned, dict) or abandoned.get("state") != "aborted-before-provider"
                or abandoned.get("receipt_fabricated") is not False):
            raise ValueError("Not an abandoned-before-provider window")
        current = r._read(window_key(number))
        if (not isinstance(current, dict) or current.get("state") == "adopted"
                or (current.get("plan") or {}).get("run") != abandoned.get("run")
                or current.get("directory") != directory.name):
            raise ValueError("Window receipt does not match the abandoned claim")
        record = {"state": "abandoned", "kind": "runtime", "directory": directory.name,
                  "run": abandoned["run"], "pages": 0, "page_hashes": [],
                  "abandoned_at": abandoned.get("aborted_at", now),
                  "reason": "aborted-before-provider"}
        evidence = {"schema": "bakata-abandoned-window-repair-v1", "repaired_at": now,
                    "approval_ref": approval_ref, "window": number,
                    "previous_sha256": hashlib.sha256(encode(current).encode()).hexdigest(),
                    "replacement_sha256": hashlib.sha256(encode(record).encode()).hexdigest()}
        if os.path.lexists(evidence_path):
            prior = json.loads(read_record(evidence_path, 8192))
            if (prior.get("previous_sha256") != evidence["previous_sha256"]
                    or prior.get("replacement_sha256") != evidence["replacement_sha256"]):
                raise ValueError("Existing repair evidence differs")
        else:
            durable(evidence_path, encode(evidence).encode())
        preserved = root/f"abandoned-{number:04d}-{now}"
        if os.path.lexists(preserved):
            raise ValueError("Abandoned evidence path exists")
        os.rename(directory, preserved)
        try:
            r._txn(r._put(window_key(number), current, record))
        except BaseException:
            os.rename(preserved, directory)
            raise
    return {"state": "ABANDONED_WINDOW_REPAIRED", "window": number,
            "approval_ref": approval_ref, "evidence_directory": preserved.name}


def reconcile_active(root, *, adapter, now):
    """Explicit read-only recovery. Never executes the runtime or replays persist."""
    root = private_root(root)
    with _lock(root), ledger(root) as r:
        claim = r._read(KEY)
        if claim["active"] is None or claim["active"].get("kind") != "runtime":
            raise ValueError("No active runtime claim")
        if _policy_guard(root, r, claim, now=now) is not None:
            raise ValueError("Checkpoint authority is behind durable evidence")
        _finalize(root, r, claim, adapter=adapter, read_only=True, now=now)
    return status(root, now=now)


def _pristine_claim(root, r, state, *, approved, count, until, now, days, goal, digest,
                    request_check, executing_source_commit=None):
    """Explicit initial claim for page 1; every failed gate keeps the old motive.

    Caller (tick) has already returned awaiting-* for a missing/rejected WP
    request or unapproved policy, so this branch only runs for a current
    approved policy whose request_check passed. request_check=None here
    means no WP request was verified at all, which PRISTINE never accepts.
    """
    import uuid
    motive = "Adopt the verified predecessor before recurring continuation"
    try:
        if (state.get("windows") != 0 or state.get("next_page") != 1
                or state.get("active") is not None
                or approved.get("mode") != "initial" or request_check is None
                or any(state.get(name) != 0 for name in
                       ("pages_completed", "unique_products",
                        "requests_observed", "requests_new"))
                or os.path.lexists(root/"window-0001")):
            raise ValueError(motive)
        target = r._read(window_key(1))
        if target is not None and not (
                isinstance(target, dict) and target.get("state") == "abandoned"
                and target.get("reason") == "aborted-before-provider"
                and target.get("pages") == 0 and target.get("page_hashes") == []):
            raise ValueError(motive)
        archive_sha256 = verify_empty_bridge(Path(state["archive"]), state=state)
        source_ref = pristine_source_ref(
            checkpoint_name=state.get("name"), archive_sha256=archive_sha256,
            source_commit=_executing_source_commit(executing_source_commit))
    except ValueError as error:
        if str(error) == motive:
            raise
        raise ValueError(motive) from error
    except (KeyError, TypeError, OSError, sqlite3.Error) as error:
        raise ValueError(motive) from error
    plan = policy("pilot-"+uuid.uuid4().hex[:16], "1", 1, count, until,
                  approved["approval_ref"], source_ref)
    active = {"kind": "runtime", "plan": plan, "directory": "window-0001",
              "reserved": count, "charged_days": days, "started_at": now,
              "interval_seconds": approved["interval_seconds"],
              "goal_target": goal, "policy_digest": digest,
              "predecessor_ledger": None,
              "initial": {"schema": PRISTINE_SCHEMA,
                          "checkpoint_name": state["name"],
                          "archive": str(state["archive"]),
                          "archive_sha256": archive_sha256,
                          "source_ref": source_ref}}
    return active


def tick(root, *, policy_path=POLICY, now, adapter=None, clock=None, request_check=None,
         control_check=None, executing_source_commit=None):
    """One durable bounded tick; no implicit deployment/identity/transport.

    ``executing_source_commit`` is the test-only injection seam forwarded
    to the pristine claim (see ``_executing_source_commit``); production
    entry points never pass it, so page 1 stays fail-closed on the
    executing release/git source there.
    """
    root = private_root(root)
    clock = (lambda: now) if clock is None else clock
    with _lock(root), ledger(root) as r:
        result = status(root, now=now)
        state = r._read(KEY)
        guard = _policy_guard(root, r, state, now=now)
        if guard is not None:
            return {**result, "tick_state": guard, "next_update": None,
                    "reader_activated": False}
        _floor_sync(root, state, now=now)
        if result["active"] is not None:
            return {**result, "tick_state": "blocked-active-claim", "next_update": None}
        if result.get("retry_hold") is not None:
            return {**result, "tick_state": "retry-parked", "next_update": None}
        if not Path(policy_path).exists():
            return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
        try:
            approved = read_policy(policy_path, now=now)
        except ValueError:
            # Expired/malformed approval: pause without charging (P2). A
            # current renewal (approval_ref + validity window) resumes;
            # accumulated charges/counters are never reset by expiry.
            return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
        if approved is None:
            return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
        control = control_check(now) if control_check is not None else "run"
        if control not in ("run", "pause", "cancel"):
            raise ValueError("Unexpected capture control")
        if control != "run":
            return {**result, "tick_state": "paused" if control == "pause" else "cancelled",
                    "next_update": None, "reader_activated": False}
        if adapter is None:
            return {**result, "tick_state": "blocked-runtime-admission", "next_update": None,
                    "recurrence_authorized": True, "reader_activated": False}
        digest = hashlib.sha256(encode(approved).encode()).hexdigest()
        # Renewal (P2, anti-replay): a different digest only takes effect as a
        # renewal with a *new* approval reference. A previously consumed
        # policy (restored file), or a new date/digest under the approval that
        # already authorized the current policy, is not a new grant: pause
        # without charging. First adoption keeps the lifetime cumulative cap
        # (baseline 0, so seed/adoption charges count); a renewal re-bases the
        # cap at the verified charged total, preserving every previous charge
        # (reservation release stays in _finalize) and never resetting them.
        history = _policy_history(state)
        sequence = state.get("policy_sequence")
        if type(sequence) is not int or sequence < 0:
            raise ValueError("Invalid policy sequence")
        current = state.get("policy_digest")
        if current is not None and sequence == 0:
            # Pre-sequence checkpoint: admit its current policy as sequence 1.
            sequence = 1
            if not history:
                history = [{"sequence": 1, "digest": current,
                            "approval_ref": state.get("policy_approval_ref")}]
        if current is None and history:
            return {**result, "tick_state": "blocked-restored-checkpoint", "next_update": None}
        if current == digest:
            renewed = False
        elif any(item["digest"] == digest for item in history):
            return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
        elif current is not None:
            if (approved["approval_ref"] == state.get("policy_approval_ref")
                    or any(item["approval_ref"] == approved["approval_ref"]
                           for item in history)):
                return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
            renewed = True
            sequence += 1
            history = (history + [{"sequence": sequence, "digest": digest,
                                   "approval_ref": approved["approval_ref"]}])[-POLICY_HISTORY_STATE:]
        else:
            renewed = False
            sequence = 1
            history = [{"sequence": sequence, "digest": digest,
                        "approval_ref": approved["approval_ref"]}]
        baseline = state["budget_charged"] if renewed else (
            state["budget_baseline"] if type(state.get("budget_baseline")) is int else 0)
        goal = approved.get("goal_unique_products")
        audit_result = result.get("audit") if isinstance(result.get("audit"), dict) else {}
        sweeps = audit_result.get("sweeps") or []
        last_sweep = sweeps[-1] if sweeps else None
        sweep_complete = bool(state.get("sweep_complete")) or (
            state.get("next_page") is None and bool(state.get("windows"))
            and last_sweep is not None and last_sweep.get("terminal"))
        start_new_sweep = bool(sweep_complete and renewed)
        if sweep_complete and not start_new_sweep:
            return {**result, "tick_state": "terminal-page-observed", "next_update": None}
        if not start_new_sweep and goal is not None and result["unique_products"] >= goal:
            return {**result, "tick_state": "goal-reached", "next_update": None}
        if state.get("next_page") is None and not start_new_sweep:
            # Page-ceiling (or legacy terminal) without an observed terminal:
            # no new sweep may start and nothing is frozen (P2).
            return {**result, "tick_state": "terminal-page-observed", "next_update": None}
        if state["next_due"] is not None and now < state["next_due"]:
            return {**result, "tick_state": "not-due", "next_update": state["next_due"]}
        if request_check is not None and request_check(approved, now) is not True:
            return {**result, "tick_state": "awaiting-admin-request", "next_update": None}
        # Charge the entire possible window BEFORE activation/provisioning.
        # At a UTC rollover charge both possible days conservatively; only a
        # fully reconciled ledger may release proven unused reservations.
        until = min(now+270, approved["valid_until"])
        days = sorted({_day(now), _day(until-1)})
        first_page = 1 if start_new_sweep else state["next_page"]
        current_unique = 0 if start_new_sweep else result["unique_products"]
        remaining = [approved["pages_per_window"],
                     approved["max_catalog_page"]-first_page+1,
                     approved["total_request_budget"]-(state["budget_charged"]-baseline)]
        if goal is not None:
            remaining.append((goal-current_unique+9)//10)
        remaining.extend(approved["max_requests_per_day"]-state["budget_days"].get(day, 0) for day in days)
        count = min(remaining)
        if count <= 0 or until-now < 30:
            return {**result, "tick_state": "authorization-budget-or-deadline-limit",
                    "next_update": None}
        sweep_number = state.get("sweep_number")
        if type(sweep_number) is not int or sweep_number < 0:
            sweep_number = len(sweeps) or (1 if state.get("windows") else 0)
        if start_new_sweep:
            sweep_number += 1
        elif sweep_number == 0:
            sweep_number = 1
        snapshots_frozen = list(state.get("snapshots") or [])
        if sweep_complete and last_sweep is not None and last_sweep.get("terminal") and all(
                item.get("sweep") != last_sweep["sweep"] for item in snapshots_frozen):
            # Legacy checkpoint completed before snapshots existed: freeze
            # the audited last sweep (its own page hashes) before renewing.
            snapshots_frozen = sorted(
                snapshots_frozen + [_freeze_sweep(last_sweep, now=now)],
                key=lambda item: item.get("sweep", 0))
        previous_snapshot = None
        if start_new_sweep:
            matching = [item for item in snapshots_frozen
                        if item.get("sweep") == sweep_number-1]
            if len(matching) != 1:
                raise ValueError("Completed sweep snapshot required to start a new sweep")
            previous_snapshot = matching[0]
        if not state["windows"]:
            # PRISTINE page 1 only via _pristine_claim gates; any failure
            # rejects before reserving with the pre-existing motive.
            active = _pristine_claim(root, r, state, approved=approved, count=count,
                                     until=until, now=now, days=days, goal=goal,
                                     digest=digest, request_check=request_check,
                                     executing_source_commit=executing_source_commit)
            sweep_number = 1
        elif start_new_sweep:
            # New sweep from page 1: predecessorless ledger chain (the prior
            # sweep's ledger ended at its terminal), bound to the frozen
            # previous snapshot instead of a pristine empty bridge.
            previous = r._read(window_key(state["windows"]))
            import uuid
            prior_plan = json.loads(read_record(root/previous["directory"]/"run.json", 8192))
            plan = policy("pilot-"+uuid.uuid4().hex[:16], "1", 1, count,
                          until, approved["approval_ref"], prior_plan["source_ref"])
            active = {"kind": "runtime", "plan": plan,
                      "directory": f"window-{state['windows']+1:04d}",
                      "reserved": count, "charged_days": days, "started_at": now,
                      "interval_seconds": approved["interval_seconds"],
                      "goal_target": goal, "policy_digest": digest,
                      "predecessor_ledger": None,
                      "sweep_start": {"schema": SWEEP_START_SCHEMA,
                                      "sweep": sweep_number,
                                      "previous_sweep": previous_snapshot["sweep"],
                                      "previous_snapshot_sha256": snapshot_digest(previous_snapshot),
                                      "policy_digest": digest}}
        else:
            previous = r._read(window_key(state["windows"]))
            if not previous.get("pilot_ledger"):
                raise ValueError("Exact closed predecessor ledger required")
            import uuid
            prior_plan = json.loads(read_record(root/previous["directory"]/"run.json", 8192))
            plan = policy("pilot-"+uuid.uuid4().hex[:16], "1", state["next_page"],
                          state["next_page"]+count-1, until, approved["approval_ref"], prior_plan["source_ref"])
            active = {"kind": "runtime", "plan": plan, "directory": f"window-{state['windows']+1:04d}",
                      "reserved": count, "charged_days": days, "started_at": now,
                      "interval_seconds": approved["interval_seconds"],
                      "goal_target": goal, "policy_digest": digest,
                      "predecessor_ledger": previous["pilot_ledger"]}
        charges = dict(state["budget_days"])
        for day in days:
            charges[day] = charges.get(day, 0)+count
        active["policy_sequence"] = sequence
        claim = dict(state, active=active, policy_digest=digest,
                     policy_approval_ref=approved["approval_ref"],
                     policy_sequence=sequence, policy_history=history,
                     budget_baseline=baseline, sweep_number=sweep_number,
                     sweep_complete=False, snapshots=snapshots_frozen,
                     goal_reached=False,
                     budget_charged=state["budget_charged"]+count, budget_days=charges,
                     recurrence_authorized=True,
                     authorized_total=approved["total_request_budget"],
                     authorized_max_page=approved["max_catalog_page"],
                     authorized_goal=goal)
        target_key = window_key(state["windows"]+1)
        target = r._read(target_key)
        if target is not None and not (
                isinstance(target, dict) and target.get("state") == "abandoned"
                and target.get("reason") == "aborted-before-provider"
                and target.get("pages") == 0 and target.get("page_hashes") == []):
            raise ValueError("Existing window receipt requires reconciliation")
        r._txn(r._put(target_key, target, active), r._put(KEY, state, claim))
        _floor_sync(root, claim, now=now)
        try:
            adapter.execute(root=root, claim=active, archive=Path(state["archive"]), policy_path=policy_path)
            _finalize(root, r, claim, adapter=adapter, read_only=False, now=int(clock()))
        except BaseException:
            blocked = dict(claim, errors=claim["errors"]+1)
            r._txn(r._put(KEY, claim, blocked))
            raise
        _floor_sync(root, r._read(KEY), now=int(clock()))
    return {**status(root, now=int(clock())), "tick_state": "window-reconciled",
            "next_update": status(root, now=int(clock()))["next_due"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--name", required=True)
    init.add_argument("--archive", required=True, type=Path)
    seed = sub.add_parser("adopt-pilot")
    seed.add_argument("--ledger", required=True, type=Path)
    sub.add_parser("status")
    sub.add_parser("tick")
    a = parser.parse_args()
    now = int(time.time())
    if a.action == "init":
        result = initialize(a.root, name=a.name, archive=a.archive, now=now)
    elif a.action == "adopt-pilot":
        result = adopt_pilot(a.root, a.ledger, now=now)
    elif a.action == "tick":
        result = tick(a.root, now=now)
    else:
        result = status(a.root, now=now)
    print(encode(result))


if __name__ == "__main__":
    main()
