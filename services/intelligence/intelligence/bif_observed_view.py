"""Bounded observed-funnel view from the persistent Dropi bridge.

Deterministic only: no model, no network and no commercial write. The view
explains the triage order and never certifies catalog coverage.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import time

from .bif_filter import FilterPolicy, screen_bridge
from .operational_publish import regular
from .storage import encode

NAME = "observed-funnel.json"
SCHEMA = "bakata-bif-observed-view-v1"
MAX_BYTES = 256*1024
MAX_DECISIONS = 10
ORDER = {"shortlisted": 0, "eligible": 1, "watch": 2, "review": 3,
         "excluded": 4, "blocked": 5}
COUNT_KEYS = ("blocked", "review", "excluded", "watch", "shortlisted")
FIELDS = ("schema", "mode", "as_of", "store_id", "policy_digest", "input_digest",
          "evaluated", "counts", "shortlist", "ranking", "ranking_truncated",
          "coverage_verified", "commercial_authorized", "provider_queries")


def _counts(value):
    return (isinstance(value, dict) and set(value) == set(COUNT_KEYS)
            and all(type(item) is int and item >= 0 for item in value.values()))


def project(path, store, *, now, policy=None, limit=60, offset=0):
    """One bounded page, ranked by existing state then reported stock and id."""
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    policy = FilterPolicy() if policy is None else policy
    result = screen_bridge(path, store, now=now, policy=policy,
                           limit=limit, offset=offset)
    summary = result.summary()
    decisions = sorted(result.decisions,
                       key=lambda d: (ORDER[d.state], -(d.stock_reported or 0), d.candidate_id))
    view = {"schema": SCHEMA, "mode": summary["mode"], "as_of": now,
            "store_id": store, "policy_digest": summary["policy_digest"],
            "input_digest": summary["input_digest"], "evaluated": summary["evaluated"],
            "counts": summary["counts"], "shortlist": list(summary["shortlist"]),
            "ranking": [{"position": n, "candidate_id": d.candidate_id,
                         "state": d.state, "reasons": list(d.reasons),
                         "stock_reported": d.stock_reported}
                        for n, d in enumerate(decisions[:MAX_DECISIONS], 1)],
            "ranking_truncated": len(decisions) > MAX_DECISIONS,
            "coverage_verified": False, "commercial_authorized": False,
            "provider_queries": 0}
    return valid(view)


def valid(view):
    if (not isinstance(view, dict) or set(view) != set(FIELDS)
            or view["schema"] != SCHEMA or view["mode"] != "observed-bridge"
            or type(view["as_of"]) is not int or not 0 < view["as_of"] < 4102444800
            or not isinstance(view["store_id"], str)
            or re.fullmatch(r"[1-9][0-9]{0,9}", view["store_id"]) is None
            or not isinstance(view["policy_digest"], str) or len(view["policy_digest"]) != 64
            or not isinstance(view["input_digest"], str) or len(view["input_digest"]) != 64
            or type(view["evaluated"]) is not int or not 0 <= view["evaluated"] <= 60
            or not _counts(view["counts"]) or sum(view["counts"].values()) != view["evaluated"]
            or not isinstance(view["shortlist"], list) or len(view["shortlist"]) > 20
            or any(not isinstance(item, str) for item in view["shortlist"])
            or not isinstance(view["ranking"], list) or len(view["ranking"]) > MAX_DECISIONS
            or type(view["ranking_truncated"]) is not bool
            or view["coverage_verified"] is not False
            or view["commercial_authorized"] is not False
            or view["provider_queries"] != 0):
        raise ValueError("Invalid observed funnel view")
    previous = 0
    for entry in view["ranking"]:
        if (not isinstance(entry, dict)
                or set(entry) != {"position", "candidate_id", "state", "reasons", "stock_reported"}
                or entry["position"] != previous + 1 or entry["state"] not in ORDER
                or not isinstance(entry["candidate_id"], str)
                or not isinstance(entry["reasons"], list)
                or any(not isinstance(reason, str) for reason in entry["reasons"])
                or not (entry["stock_reported"] is None or type(entry["stock_reported"]) is int)):
            raise ValueError("Invalid ranking entry")
        previous = entry["position"]
    return view


def publish(view, directory, *, now):
    """Publish atomically without rolling back the previous projection."""
    view = valid(view)
    if type(now) is not int or now < view["as_of"]:
        raise ValueError("Invalid publication time")
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute private view directory required")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = tmp = None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise ValueError("Unsafe observed view directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=fd)
        regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            prior = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            with os.fdopen(prior, "rb") as stream:
                size = regular(stream.fileno()).st_size
                if not 0 < size <= MAX_BYTES:
                    raise ValueError("Invalid previous observed view")
                old = json.loads(stream.read(MAX_BYTES+1))
            if (old.get("schema") != SCHEMA or old["as_of"] > view["as_of"]
                    or (old["as_of"] == view["as_of"]
                        and old["input_digest"] != view["input_digest"])):
                raise ValueError("Observed view would roll back or change scope")
        raw = encode(view).encode("utf-8")
        if not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("Observed view size exceeded")
        tmp = ".observed-" + secrets.token_hex(16)
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
        os.replace(tmp, NAME, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        os.fsync(fd)
        return {"status": "published", "as_of": view["as_of"],
                "input_digest": view["input_digest"]}
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", required=True, type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    now = int(time.time())
    view = project(args.bridge, args.store, now=now, limit=args.limit, offset=args.offset)
    print(json.dumps(publish(view, args.directory, now=now), sort_keys=True))


if __name__ == "__main__":
    main()
