"""One-shot synthetic scheduled census -> verified history, without manual files.

No live transport, credentials, shell commands, network or installed timer.
Existing durable admission/window/import controls remain the authority.
Any interrupted bound census is blocked for operator review, never retried.
"""
import argparse
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import time
import uuid

from .research_local_managed_censuses import ManagedCensuses, name_checked
from .research_local_schedule import LocalSchedule, GRACE, MAX_RUNTIME
from .research_local_receipts import LocalReceipts
from .research_receipts import timestamp
from .storage import encode

CAPTURE_SECONDS = 100
PAUSE_SECONDS = 10


def _root(root):
    root = Path(root)
    LocalReceipts._path(root / "autocensus.lock")
    return root


@contextmanager
def _lock(root):
    fd = os.open(root / "autocensus.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("Private coordinator lock required")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def initialize(root, *, name, first_due, interval, runs, until, now):
    root = _root(root)
    name_checked(name)
    name_checked(name + "-r0001")
    # Validate primitive types before arithmetic. LocalSchedule enforces its
    # existing bounds independently.
    if any(type(v) is not int for v in (first_due, interval, runs, until, now)):
        raise ValueError("Explicit bounded fixture schedule required")
    if until < first_due + (runs-1)*interval + CAPTURE_SECONDS + MAX_RUNTIME:
        raise ValueError("Schedule must reserve capture and import time")
    if any(root.iterdir()):
        raise ValueError("Fresh private coordinator directory required")
    with _lock(root):
        if {p.name for p in root.iterdir()} != {"autocensus.lock"}:
            raise ValueError("Coordinator initialization conflict")
        (root / "schedule").mkdir(mode=0o700)
        (root / "capture").mkdir(mode=0o700)
        with closing(LocalSchedule.initialize(root / "schedule", name=name, first_due=first_due,
                   interval=interval, runs=runs, until=until, now=now)), closing(
                   ManagedCensuses.initialize(root / "capture")):
            pass


def status(root):
    root = _root(root)
    with closing(LocalSchedule(root / "schedule")) as schedule, closing(
            ManagedCensuses(root / "capture")) as managed:
        reg = managed.status()
        s = schedule.status()
        return {"mode": "synthetic-only", "schedule_state": s["state"], "slot": s["slot"],
                "due": s["due"], "capture_state": reg["state"],
                "last_import": s["last"], "provider_queries": 0, "live_authorized": False}


def tick(root, *, clock=time.time, sleep=time.sleep):
    root = _root(root)
    with _lock(root), closing(LocalSchedule(root / "schedule")) as schedule, closing(
            ManagedCensuses(root / "capture")) as managed:
        s = schedule.status()
        reg = managed.status()
        now = timestamp(int(clock()))
        # A crash after admission, import or release must never start another
        # census. Review the existing ledgers; no reset/retry in this command.
        if reg["state"] != "idle" or s["state"] == "claimed":
            raise ValueError("Existing census or import claim requires review")
        if s["state"] != "ready" or now < s["due"]:
            return {"state": s["state"], "slot": s["slot"], "worker_calls": 0,
                    "provider_queries": 0, "live_authorized": False}
        deadline = min(s["due"] + GRACE - MAX_RUNTIME, s["until"] - MAX_RUNTIME)
        # Do not start a round that cannot fit its bounded capture budget.
        if now + CAPTURE_SECONDS > deadline:
            schedule.ledger._txn(schedule.ledger._put(schedule.key, s, dict(s, state="expired")))
            return {"state": "expired", "slot": s["slot"], "worker_calls": 0,
                    "provider_queries": 0, "live_authorized": False}
        name = name_checked(schedule._name(s))
        managed.claim(name, now=now)
        calls = 0
        for first, last in ((1, 2), (3, 3)):
            if calls:
                sleep(PAUSE_SECONDS)
            at = timestamp(int(clock()))
            until = min(now + CAPTURE_SECONDS, deadline)
            if at >= until:
                raise ValueError("Fixture capture deadline; review bound census")
            # This authorization is exclusively for the fixed synthetic worker.
            # It is not an authorization for Dropi, other stores, or a wrapper.
            authorization = dict(schema="bakata-fixture-window-v1", mode="synthetic-only",
                census=name, store="7", first=first, last=last, until=until,
                operator="fixture-scheduled", nonce=uuid.uuid4().hex)
            result = managed.run(name, authorization, clock=clock, sleep=sleep)
            calls += result["worker_calls"]
            if result["provider_queries"] != 0 or result["live_authorized"] is not False:
                raise ValueError("Unexpected fixture result")
        with managed.active(name) as census:
            state = census.status()
            if state["state"] != "terminal-page-observed" or state["rows"] != 23 or calls != 3:
                raise ValueError("Incomplete synthetic census")
        result = schedule.tick(clock=clock, managed=managed)
        event = result["last"]
        if (result["state"] not in ("ready", "complete") or not event
                or event["census"] != name or not event["on_time"]):
            raise ValueError("Import not confirmed; retain managed census for review")
        released = managed.release(name, now=timestamp(int(clock())))
        if released["digest"] != event["digest"]:
            raise ValueError("Unexpected release evidence digest")
        return {"state": result["state"], "slot": s["slot"], "census": name,
                "worker_calls": calls, "import": event["summary"], "provider_queries": 0,
                "live_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--name", required=True)
    for field in ("first-due", "interval", "runs", "until"):
        init.add_argument("--" + field, type=int, required=True)
    sub.add_parser("status")
    sub.add_parser("tick")
    a = parser.parse_args()
    if a.command == "init":
        initialize(a.root, name=a.name, first_due=a.first_due, interval=a.interval,
                   runs=a.runs, until=a.until, now=int(time.time()))
        result = status(a.root)
    elif a.command == "tick":
        result = tick(a.root)
    else:
        result = status(a.root)
    print(encode(result))


if __name__ == "__main__":
    main()
