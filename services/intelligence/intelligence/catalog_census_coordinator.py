"""Private real-catalog census checkpoints; no implicit reader authorization.

Reuse the bounded connector archive/audit and local autocensus lock. Fixture
receipts/schedules remain fixture-only. A tick cannot invoke a missing or
unapproved live window adapter.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from .dropify_capture import durable, policy, read_record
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
                 "next_due": None, "recurrence_authorized": False}
        r._txn(r._put(KEY, None, state))
    return status(root, now=now)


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
        return None
    with closing(sqlite3.connect(archive.as_uri()+"?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Archive integrity failure")
        result = audit(db, windows, now=datetime.fromtimestamp(now, timezone.utc))
    if (result["pages_archived"] != state["pages_completed"]
            or result["unique_products_observed"] != state["unique_products"]
            or result["next_page"] != state["next_page"]):
        raise ValueError("Checkpoint differs from reverified census")
    return result


def status(root, *, now):
    root = private_root(root)
    with ledger(root) as r:
        state = r._read(KEY)
        if state is None or state.get("schema") != "bakata-real-census-checkpoint-v1":
            raise ValueError("Missing real census checkpoint")
        result = verified(root, r, state, now=now)
        return {**state, "audit": result, "coverage_verified": False,
                "provider_total_verified": False, "global_snapshot": False,
                "provider_calls_this_execution": 0}


def adopt_pilot(root, pilot_path, *, now):
    """Adopt archived BIF-01 evidence, never reissue a consumed reader page."""
    root = private_root(root)
    with _lock(root), ledger(root) as r, closing(PilotLedger(Path(pilot_path))) as pilot:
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
                   "provider_calls_this_execution": 0, "original_requests": len(rows)}
        updated = dict(state, windows=1, state=result["state"], active=None,
                       next_page=result["next_page"], pages_completed=result["pages_archived"],
                       unique_products=result["unique_products_observed"],
                       requests_observed=len(rows))
        r._txn(r._put(window_key(1), None, receipt), r._put(KEY, claim, updated))
    return status(root, now=now)


def compare_observations(previous, current):
    """Reuse existing history semantics without treating fixture rounds as real."""
    before = {row["external_id"]: row for row in previous}
    after = {}
    result = {"new": 0, "updated": 0, "unchanged": 0, "duplicates": 0}
    for row in current:
        ident = row["external_id"]
        if ident in after:
            raise ValueError("Duplicate current observation; never silently deduplicate")
        after[ident] = row
        key = "new" if ident not in before else "updated" if changed(before[ident], row) else "unchanged"
        result[key] += 1
    # A bounded or partial window cannot establish supplier deletions/absence.
    return {**result, "absence_assessed": False}


def read_policy(path, *, now):
    path = Path(path)
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 8192):
        raise ValueError("Root-only explicit census policy required")
    data = json.loads(read_record(path, 8192))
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


def tick(root, *, policy_path=POLICY, now):
    """Fail closed until a policy and the extended real-reader adapter are admitted."""
    root = private_root(root)
    with _lock(root):
        result = status(root, now=now)
        if not Path(policy_path).exists():
            return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
        approved = read_policy(policy_path, now=now)
        if approved is None:
            return {**result, "tick_state": "awaiting-recurring-policy", "next_update": None}
        # A reviewed source extension is not deployment admission. Until the
        # rebuilt immutable worker/proxy and window controller are admitted,
        # never downgrade to a fixture or bypass the deployed runtime contract.
        return {**result, "tick_state": "blocked-reader-window-extension",
                "next_update": None, "required_next_page": result["next_page"],
                "requested_window_pages": approved["pages_per_window"],
                "recurrence_authorized": True, "reader_activated": False}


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
