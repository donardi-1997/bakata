#!/usr/bin/env python3
"""Cross-process heavy-suite slots so parallel agents do not exhaust RAM.

Leases are atomic lock files under ``.cache/bakata/slots`` (override with
``BAKATA_LOCK_DIR``). A crashed owner is reclaimed after ``BAKATA_SLOT_TTL``
seconds or as soon as its process is gone. Defaults are sized from RAM and
CPUs; override the count with ``BAKATA_TEST_SLOTS``.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import uuid

import dev_common as common

EX_TEMPFAIL = 75


class SlotTimeout(RuntimeError):
    pass


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            code = ctypes.c_ulong()
            try:
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        return ctypes.get_last_error() == 5  # access denied: it exists
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class SlotManager:
    def __init__(self, root=None, slots=None, ttl=None, owner=None, poll=0.5):
        self.root = Path(root) if root is not None else common.lock_root()
        raw_slots = slots if slots is not None else os.environ.get(common.SLOTS_ENV)
        self.slots = int(raw_slots) if raw_slots else common.default_slots()
        self.ttl = float(ttl if ttl is not None else os.environ.get("BAKATA_SLOT_TTL", 7200))
        self.owner = owner or os.environ.get("OPENCODE_SESSION_ID") or f"pid-{os.getpid()}"
        self.poll = float(poll)
        self._held = None
        self._stop = None

    def path(self, index):
        return self.root / f"slot-{index}.lock"

    @staticmethod
    def _read(path):
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _stale(self, path, payload):
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return True
        if age > self.ttl:
            return True
        if isinstance(payload, dict) and not pid_alive(payload.get("pid")):
            return True
        return False

    def acquire(self, timeout=0, command=""):
        self.root.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + max(0.0, float(timeout))
        announced = False
        while True:
            for index in range(self.slots):
                path = self.path(index)
                try:
                    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    if self._stale(path, self._read(path)):
                        try:
                            path.unlink()
                        except OSError:
                            pass
                    continue
                except OSError:
                    continue
                token = uuid.uuid4().hex
                payload = {
                    "slot": index, "token": token, "pid": os.getpid(),
                    "owner": self.owner, "command": command,
                    "acquired_at": common.utc_now(),
                }
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(payload, stream, sort_keys=True)
                self._held = (path, token)
                self._start_heartbeat()
                return payload
            if time.monotonic() >= deadline:
                raise SlotTimeout(
                    f"no free heavy-suite slot within {timeout}s "
                    f"(slots={self.slots}, owner={self.owner})"
                )
            if not announced and timeout:
                print(f"waiting for a heavy-suite slot ({self.slots} total)...",
                      file=sys.stderr, flush=True)
                announced = True
            time.sleep(self.poll)

    def _start_heartbeat(self):
        self._stop = threading.Event()
        interval = max(5.0, self.ttl / 3)

        def beat():
            while not self._stop.wait(interval):
                try:
                    os.utime(self._held[0], None)
                except OSError:
                    return

        threading.Thread(target=beat, name="bakata-slot-heartbeat", daemon=True).start()

    def release(self):
        if not self._held:
            return False
        path, token = self._held
        payload = self._read(path)
        released = False
        if isinstance(payload, dict) and payload.get("token") == token:
            try:
                path.unlink()
                released = True
            except OSError:
                pass
        if self._stop is not None:
            self._stop.set()
        self._held = None
        return released

    def status(self):
        leases = []
        for index in range(self.slots):
            path = self.path(index)
            payload = self._read(path) if path.exists() else None
            leases.append({
                "slot": index,
                "path": str(path),
                "lease": payload,
                "stale": self._stale(path, payload) if path.exists() else False,
            })
        return {"slots": self.slots, "root": str(self.root), "owner": self.owner,
                "ttl_seconds": self.ttl, "leases": leases}

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc_info):
        self.release()
        return False


def run_in_slot(command, slots=None, timeout=0, ttl=None, owner=None):
    manager = SlotManager(slots=slots, ttl=ttl, owner=owner)
    try:
        manager.acquire(timeout=timeout, command=" ".join(command))
    except SlotTimeout as exc:
        print(f"slot command failed: {exc}", file=sys.stderr)
        return EX_TEMPFAIL
    process = None
    previous = {}

    def handle(signum, _frame):
        if process is not None and process.poll() is None:
            process.terminate()
        raise SystemExit(128 + signum)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            previous[signum] = signal.signal(signum, handle)
        except (OSError, ValueError):
            continue
    try:
        process = subprocess.Popen(command)
        return process.wait()
    finally:
        if process is not None and process.poll() is None:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except (OSError, ValueError):
                pass
        manager.release()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slots", type=int, help="number of heavy-suite slots")
    parser.add_argument("--ttl", type=float, help="seconds before a silent lease is stale")
    parser.add_argument("--owner", help="lease owner label")
    subparsers = parser.add_subparsers(dest="command", required=True)
    status_parser = subparsers.add_parser("status", help="show current leases")
    status_parser.add_argument("--json", action="store_true")
    run_parser = subparsers.add_parser("run", help="run a command inside a slot")
    run_parser.add_argument("--timeout", type=float, default=0, help="seconds to wait for a slot")
    run_parser.add_argument("argv", nargs=argparse.REMAINDER, help="command after --")
    subparsers.add_parser("prune", help="remove stale leases")
    args = parser.parse_args(argv)

    manager = SlotManager(slots=args.slots, ttl=args.ttl, owner=args.owner)
    if args.command == "status":
        payload = manager.status()
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"Heavy-suite slots: {payload['slots']} ({payload['root']})")
            for lease in payload["leases"]:
                owner = (lease["lease"] or {}).get("owner", "free")
                suffix = " (stale)" if lease["stale"] else ""
                print(f"  slot-{lease['slot']}: {owner}{suffix}")
        return 0
    if args.command == "prune":
        removed = []
        for lease in manager.status()["leases"]:
            if lease["stale"] and Path(lease["path"]).exists():
                try:
                    Path(lease["path"]).unlink()
                    removed.append(lease["path"])
                except OSError:
                    pass
        print(json.dumps({"removed": removed}, indent=2))
        return 0
    command = list(args.argv)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("run requires a command after --")
    return run_in_slot(command, slots=args.slots, timeout=args.timeout, ttl=args.ttl,
                       owner=args.owner)


if __name__ == "__main__":
    sys.exit(main())
