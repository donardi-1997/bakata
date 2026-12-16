"""Restore only recorded recurrent emergency stops before Docker starts.

Uses the existing stop primitive; never opens egress, reads credentials,
creates Docker resources or advances the coordinator. In addition to the
recurrent ``window-*`` stops, the two custodied permanent pages stops
(``live-egress-pages-4-13`` and ``live-egress-pages-5-13``) are restored
and verified in this same boot path, through the existing drop-in 30.
Restoring these deny tables never authorizes capture: this module creates
no admission, enables no profile and opens no window.
"""
import json
import os
from pathlib import Path
import re
import stat

from intelligence.research_live_stop import EmergencyStop, load_intent

ROOT = Path("/var/lib/bakata-research/catalog-census")
HOOK = Path("/opt/bakata/research-census/boot/research_live_census_boot.py")
DROPIN = Path("/etc/systemd/system/bakata-live-egress-stop.service.d/30-catalog-census.conf")
UNIT = "[Service]\nExecStartPost=/usr/bin/python3 " + str(HOOK) + "\n"
PAGE_STOPS = (
    Path("/var/lib/bakata-research/live-egress-pages-4-13"),
    Path("/var/lib/bakata-research/live-egress-pages-5-13"),
)


def private_directory(path):
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0 or info.st_gid != 0
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Unexpected recurrent stop directory")


def protected_file(path):
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or info.st_mode & 0o022 or info.st_size > 65536):
        raise ValueError("Unexpected installed recurrent boot hook")
    for parent in path.parents:
        info = parent.lstat()
        if (parent.resolve() != parent or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise ValueError("Untrusted boot hook ancestor")
    return path.read_bytes()


def verify_installation():
    if (protected_file(DROPIN) != UNIT.encode()
            or protected_file(HOOK) != Path(__file__).read_bytes()):
        raise ValueError("Recurrent boot stop is not installed at reviewed source")


def _page_stops(page_states, *, restore, names):
    """The two fixed permanent pages stops; exact custodied intents only.

    Mirrors the historical restore-only exception: when neither intent has
    been placed yet, the restore path alone passes as not-provisioned and
    touches nothing; verify-only callers require both intents. Exactly one
    present intent fails closed in both modes. Permanent stops are never
    excluded by ``active_run``: they are not recurrent windows.
    """
    if not page_states:
        return []
    present = []
    for state in page_states:
        try:
            state.lstat()
        except FileNotFoundError:
            present.append(False)
        else:
            present.append(True)
    if not any(present):
        if restore:
            return []
        raise ValueError("Permanent pages stop intents absent")
    if not all(present):
        raise ValueError("Partial permanent pages stop intents")
    found = []
    for state in page_states:
        private_directory(state)
        stop = EmergencyStop(load_intent(state))
        if stop.table in names:
            raise ValueError("Duplicate recurrent stop")
        names.add(stop.table)
        found.append(stop)
    return found


def stops(root=ROOT, *, restore=False, active_run=None, page_states=PAGE_STOPS):
    if type(restore) is not bool or (restore and active_run is not None):
        raise ValueError("Boot recovery cannot exclude a run")
    private_directory(root)
    found = []
    names = set()
    for window in sorted(root.iterdir()):
        if not re.fullmatch(r"window-[0-9]{4}", window.name):
            if window.name.startswith("window-"):
                raise ValueError("Unknown recurrent window directory")
            continue
        private_directory(window)
        live = window/"live"
        if not os.path.lexists(live):
            continue  # historical receipts do not create live resources
        private_directory(live)
        intent = live/"egress"
        if os.path.lexists(intent):
            private_directory(intent)
        if not os.path.lexists(intent/"current.json"):
            # Shape creation and the kernel grant require a durable stop
            # intent first. A partial preparation without either is harmless.
            if any(os.path.lexists(live/name) for name in ("shape-intent.json","current.json")):
                raise ValueError("Live shape without emergency intent")
            continue
        binding = load_intent(intent)
        plan = json.loads(protected_file(window/"run.json"))
        if plan.get("run") != binding.run:
            raise ValueError("Recurrent stop differs from reserved plan")
        stop = EmergencyStop(binding)
        if stop.table in names:
            raise ValueError("Duplicate recurrent stop")
        names.add(stop.table)
        if binding.run != active_run:
            found.append(stop)
    found.extend(_page_stops(page_states, restore=restore, names=names))
    for stop in found:
        if restore:
            stop.close()
        stop.verify()
    return [stop.table for stop in found]


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("Exact production host required")
    from intelligence.production_host import verify
    verify()
    from intelligence.reader_admission import verify as verify_reader
    verify_reader()
    print(json.dumps({"state":"recurrent-emergency-stops-restored",
                      "tables":stops(restore=True)},sort_keys=True))
